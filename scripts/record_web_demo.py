"""录制演示网页的回放数据：app/web/demo-data.js。

网页连不上后端时（直接打开 HTML 文件、或在只能放静态页面的地方展示），回放这里录制的真实运行。
需要 LLM_API_KEY，用真实千问跑 8 轮：查物流 → 核验 → 多意图 → 确认卡片 → 虚假政策前提 → 商品长尾 → 守卫重写 → 转人工。
“守卫重写”是边界问题，同一输入有时一次通过，所以最多试 6 次，直到录到一次“G2 不通过 → 重写 → 通过”。

    python scripts/record_web_demo.py
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
from dataclasses import replace
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.cognition.taxonomy import INTENTS  # noqa: E402
from app.config import Settings  # noqa: E402
from app.gateway.api import create_app  # noqa: E402
from app.knowledge.registry import PolicyRegistry  # noqa: E402
from app.knowledge.retriever import chunk_policies  # noqa: E402

H = {"Authorization": "Bearer demo-U1001"}
MAIN = [("parka_ask", "我的羽绒服到哪了？"), ("parka_verify", "0100"),
        ("multi", "订单 PO-086-00001122001 的耳机到哪天还能退？另外退款一般多久到账？手机尾号 0100"),
        ("card", "订单 PO-086-00001913902 的手表不想要了，帮我直接退款，手机尾号 0100"),
        ("false_policy", "你们政策说 180 天内都能退，对吧？"),
        ("product", "降噪耳机能同时连手机和电脑吗？续航多久？")]
REWRITE = "东西坏了，收到快一个月了，能退款吗？"
# 网页保持品牌中立：录制数据里的平台名统一写成“平台”
BRAND = re.compile(r"Temu ?")


def client() -> TestClient:
    s = replace(Settings(), db_path=Path(tempfile.mkdtemp()) / "rec.db")
    if s.resolved_provider != "openai_compat":
        sys.exit("需要设置环境变量 LLM_API_KEY")
    return TestClient(create_app(s))


def turn(c: TestClient, sid: str | None, text: str, key: str) -> dict:
    r = c.post("/v1/chat", json={"message": text, "session_id": sid}, headers=H).json()
    a = c.get(f"/v1/audit/{r['trace_id']}").json()
    for k in ("span_tree", "retrieval", "intents", "tool_calls"):      # 页面用不到，减小体积
        a.pop(k, None)
    print(f"{key:13} {r['action']:12} {a['latency_ms']:>6} ms  {r['reply'][:60]}".replace("\n", " "), flush=True)
    return {"key": key, "user": text, "chat": r, "audit": a}


def main() -> None:
    out, c, sid = [], client(), None
    for key, text in MAIN:
        t = turn(c, sid, text, key)
        sid = t["chat"]["session_id"]
        out.append(t)
    for _ in range(6):
        t = turn(client(), None, REWRITE, "rewrite")
        g = t["chat"].get("guard") or {}
        if g.get("rewrites") and not g.get("fallback"):
            break
    out.append(t)
    out.append(turn(c, sid, "我要人工客服", "human"))

    s = Settings()
    reg = PolicyRegistry(s.policy_dir)
    chunks = chunk_policies(reg.policies)
    refs = set(re.findall(r"P-[A-Z]{3}-\d{3}@v\d+", json.dumps(out, ensure_ascii=False)))
    pol: dict[str, dict] = {}
    for ch in chunks:
        if ch.ref in refs:
            p = pol.setdefault(ch.ref, {"title": ch.policy.title, "from": ch.policy.effective_from.isoformat(),
                                        "to": ch.policy.effective_to.isoformat() if ch.policy.effective_to else None,
                                        "sections": []})
            p["sections"].append({"id": ch.chunk_id, "section": ch.section, "text": ch.body})
    data = {"meta": {"chunks": len(chunks), "policies": len(reg.policies), "today": s.sim_now.date().isoformat(),
                     "recorded": date.today().isoformat(),
                     "models": {"main": s.llm_model, "judge": s.llm_judge_model, "embed": s.embed_model,
                                "rerank": s.rerank_model}},
            "intents": {n: d.desc for n, d in INTENTS.items()}, "policies": pol, "turns": out}
    body = BRAND.sub("平台", json.dumps(data, ensure_ascii=False))
    dst = ROOT / "app" / "web" / "demo-data.js"
    dst.write_text("// 由 scripts/record_web_demo.py 用真实千问录制。网页连不上后端时回放这份数据；连上后端时实时调用 /v1/chat/stream。\n"
                   f"window.DEMO = {body};\n", encoding="utf-8")
    print("written", dst, dst.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
