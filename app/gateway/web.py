"""演示网页（CP6）：根路径返回网页，另外提供页面需要的几个只读接口。

GET /                      演示网页：左边手机客服，右边智能体运行可视化
GET /demo-data.js          录制好的运行数据。页面连不上后端时（比如单独打开 HTML 文件）用它回放
GET /v1/ui/bootstrap       页面启动信息：模型、条款数、意图中文名、意图分类和建议问题
GET /v1/policies/{ref}     政策原文（ref 形如 P-RET-001@v1），点回复里的引用时展示

对话本身走 /v1/chat/stream（见 api.py），每个节点执行完就推送一次，页面边收边画。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

from app.cognition.taxonomy import INTENTS
from app.config import ROOT, Settings
from app.knowledge.registry import PolicyRegistry
from app.knowledge.retriever import chunk_policies

WEB_DIR = ROOT / "app" / "web"
SUGGESTIONS = ROOT / "data" / "ui" / "suggestions.yaml"
DEMO_SCRIPT = '<script src="demo-data.js"></script>'
DEMO_USERS = [{"token": "demo-U1001", "label": "演示账号 U1001"}, {"token": None, "label": "游客"}]


@lru_cache(maxsize=1)
def load_suggestions(path: Path = SUGGESTIONS) -> dict:
    d = yaml.safe_load(path.read_text(encoding="utf-8"))
    for c in d["categories"]:
        unknown = [i for i in c.get("intents", []) if i not in INTENTS]
        if unknown:
            raise ValueError(f"suggestions.yaml 里的意图不存在：{unknown}")
    return d


def build_web_router(s: Settings, registry: PolicyRegistry, provider: str) -> APIRouter:
    r = APIRouter()
    chunks = chunk_policies(registry.policies)
    policies: dict[str, dict] = {}
    for c in chunks:
        p = policies.setdefault(c.ref, {
            "ref": c.ref, "title": c.policy.title, "from": c.policy.effective_from.isoformat(),
            "to": c.policy.effective_to.isoformat() if c.policy.effective_to else None, "sections": []})
        p["sections"].append({"id": c.chunk_id, "section": c.section, "text": c.body})
    sug = load_suggestions()
    show_demo = s.accept_demo_login              # 演示账号、演示订单号、“尾号都是 0100”，只在能用演示账号时出现

    @r.get("/", include_in_schema=False)
    def index():
        if s.pilot:                              # 试点环境没有录制数据，不让浏览器去请求它
            html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
            return HTMLResponse(html.replace(DEMO_SCRIPT, ""), headers={"Cache-Control": "no-cache"})
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @r.get("/demo-data.js", include_in_schema=False)
    def demo_data():
        if s.pilot:                              # 录制数据里有完整的决策过程，试点环境不需要
            raise HTTPException(404)
        return FileResponse(WEB_DIR / "demo-data.js", media_type="text/javascript")

    @r.get("/v1/ui/bootstrap")
    def bootstrap():
        return {
            "mode": s.app_mode,
            "meta": {"chunks": len(chunks), "policies": len(registry.policies), "today": s.sim_now.date().isoformat(),
                     "llm_provider": provider,
                     "models": {"main": s.llm_model, "judge": s.llm_judge_model, "embed": s.embed_model,
                                "rerank": s.rerank_model}},
            "intents": {n: d.desc for n, d in INTENTS.items()},
            "categories": [{"key": c["key"], "name": c["name"], "intents": c.get("intents", []),
                            "questions": [q for q in c["questions"] if show_demo or "PO-" not in q]}
                           for c in sug["categories"]],
            "verify_hint": sug.get("verify_hint") if show_demo else None,
            "users": DEMO_USERS if show_demo else DEMO_USERS[-1:],
            "version": sug.get("version"),
        }

    @r.get("/v1/policies/{ref}")
    def policy(ref: str):
        p = policies.get(ref)
        if p is None:
            raise HTTPException(404, "政策不存在")
        return p

    return r
