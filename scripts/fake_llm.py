"""模拟的大模型供应商：OpenAI 兼容接口，返回可用的固定结果，延迟和故障可调。只用于压测和故障演练，不联网。

为什么需要它：
- 压测用真实模型既花钱又会被限流，测出来的是供应商的上限，不是本系统的上限；
- 故障演练需要“供应商说挂就挂”，真实供应商不会配合。

启动（默认延迟取自真实运行报告 eval/reports/cp7_run_report.md 的 P50）：
    python scripts/fake_llm.py --port 9100
让客服系统连它（Key 随便填，它不校验；不要把真实 Key 填到这里）：
    LLM_PROVIDER=openai_compat LLM_API_KEY=fake LLM_BASE_URL=http://127.0.0.1:9100/compatible-mode/v1 \\
        uvicorn app.gateway.api:app --port 8000
演练故障：
    curl -X POST "http://127.0.0.1:9100/admin/mode?mode=error"     # 所有请求返回 500
    curl -X POST "http://127.0.0.1:9100/admin/mode?mode=slow"      # 延迟放大 10 倍
    curl -X POST "http://127.0.0.1:9100/admin/mode?mode=ok"        # 恢复
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.cognition.classifier import train_default  # noqa: E402
from app.cognition.slots import normalize  # noqa: E402

# 各用途的延迟（秒），取自 CP7 真实千问运行报告的 P50；检索 0.39 秒拆成向量 0.13 + 重排 0.26
DELAY = {"nlu": 1.55, "gen": 1.64, "judge": 1.24, "embed": 0.13, "rerank": 0.26}
_POLICY = re.compile(r"【政策 (P-[A-Z]{3}-\d{3}@v\d+)｜[^】]*】([^\n]+)")
_SENT = re.compile(r"(?<=[。；！？])")


def _kind(system: str) -> str:
    if "意图识别模块" in system:
        return "nlu"
    if "质检员" in system:
        return "judge"
    return "gen"


def _nlu(user: str, clf) -> dict:
    text = user.rsplit("【当前输入】", 1)[-1].strip()
    name, conf = clf.predict_proba(normalize(text, []))[0]
    return {"intents": [{"name": name, "confidence": max(round(conf, 2), 0.8)}], "order_id": None, "product": None,
            "need_clarify": False}


def _gen(user: str) -> dict:
    """摘资料里第一条政策的第一句，数字都来自资料，所以能过 G1。"""
    m = _POLICY.search(user)
    if not m:
        return {"answer": "这一点暂时查不到准确信息。", "citations": []}
    ref, body = m.groups()
    first = _SENT.split(re.sub(r"^\s*\d+(\.\d+)+\s*", "", body))[0].rstrip("。；")
    return {"answer": f"{first}【{ref}】。", "citations": [ref]}


def _vec(text: str, dim: int = 64) -> list[float]:
    """字符二元组哈希成向量：相似的句子得到相近的向量，够检索排序用。"""
    v = [0.0] * dim
    for i in range(max(len(text) - 1, 1)):
        h = hashlib.md5(text[i:i + 2].encode()).digest()
        v[h[0] % dim] += 1.0 if h[1] % 2 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def build(scale: float = 1.0) -> FastAPI:
    app = FastAPI(title="fake-llm")
    clf = train_default(ROOT)
    state = {"mode": "ok", "calls": Counter()}

    async def gate(kind: str) -> None:
        state["calls"][kind] += 1
        await asyncio.sleep(DELAY[kind] * scale * (10 if state["mode"] == "slow" else 1))
        if state["mode"] == "error":
            raise HTTPException(500, "fake outage")

    @app.post("/compatible-mode/v1/chat/completions")
    async def chat(req: Request):
        body = await req.json()
        system = next((m["content"] for m in body["messages"] if m["role"] == "system"), "")
        user = body["messages"][-1]["content"]
        kind = _kind(system)
        await gate(kind)
        out = {"nlu": lambda: _nlu(user, clf), "gen": lambda: _gen(user),
               "judge": lambda: {"grounded": True, "unsupported": [], "promise": False, "score": 0.95}}[kind]()
        text = json.dumps(out, ensure_ascii=False)
        return {"model": body.get("model"), "choices": [{"message": {"role": "assistant", "content": text}}],
                "usage": {"prompt_tokens": int(len(system + user) / 1.6), "completion_tokens": int(len(text) / 1.6)}}

    @app.post("/compatible-mode/v1/embeddings")
    async def embeddings(req: Request):
        body = await req.json()
        await gate("embed")
        texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
        return {"data": [{"index": i, "embedding": _vec(t)} for i, t in enumerate(texts)]}

    @app.post("/compatible-api/v1/reranks")
    async def rerank(req: Request):
        body = await req.json()
        await gate("rerank")
        q = set(body["query"])
        scores = [len(q & set(d)) / max(len(q), 1) for d in body["documents"]]
        return {"results": [{"index": i, "relevance_score": s} for i, s in enumerate(scores)]}

    @app.post("/admin/mode")
    async def mode(mode: str):
        if mode not in ("ok", "slow", "error"):
            raise HTTPException(400, "mode 只能是 ok / slow / error")
        state["mode"] = mode
        return {"mode": mode}

    @app.get("/admin/stats")
    async def stats():
        return {"mode": state["mode"], "calls": dict(state["calls"])}

    return app


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9100)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--scale", type=float, default=1.0, help="延迟倍数，0 表示不等待")
    a = ap.parse_args()
    uvicorn.run(build(a.scale), host=a.host, port=a.port, log_level="warning")
