"""L1 接入层：HTTP 接口。

POST /v1/chat              主对话入口（CP6 增加 SSE 流式）
POST /v1/nlu               只跑认知层（意图 + 槽位），调试用，不写会话
GET  /v1/audit/{trace_id}  决策链回放
GET  /v1/sessions/{id}/traces  会话内的全部 trace
GET  /healthz              健康检查（LLM 模式、数据库计数）
"""
from __future__ import annotations

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from app.audit.trace import AuditStore
from app.cognition.nlu import IntentFunnel
from app.common.pii import mask_pii
from app.config import ROOT, Settings, get_settings
from app.data.db import ensure_db
from app.identity.session import SessionStore, resolve_user
from app.llm.gateway import LLMGateway
from app.orchestrator.skeleton import MAX_INPUT_CHARS, SkeletonPipeline


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_INPUT_CHARS)
    session_id: str | None = None


class ChatOut(BaseModel):
    session_id: str
    trace_id: str
    reply: str
    action: str
    trust_level: str
    intents: list[str] = []
    auth_required: str = "L1"
    need_clarify: list[str] = []


class NluIn(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_INPUT_CHARS)


def create_app(settings: Settings | None = None, llm: LLMGateway | None = None) -> FastAPI:
    s = settings or get_settings()
    conn = ensure_db(s)
    sessions = SessionStore(conn)
    audit = AuditStore(conn)
    gateway = llm or LLMGateway.from_settings(s)
    funnel = IntentFunnel.build(conn, gateway, s.sim_now.date(), ROOT)
    pipeline = SkeletonPipeline(conn, sessions, gateway, audit, funnel)

    app = FastAPI(title="Temu 英国站 AI 客服智能体（学习演示）", version="0.3.0")

    @app.get("/healthz")
    def healthz():
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("orders", "policy")}
        return {"status": "ok", "llm_provider": gateway.provider.name, "llm_chains": gateway.chains,
                "sim_now": s.sim_now.isoformat(), "db": counts}

    @app.post("/v1/chat", response_model=ChatOut)
    def chat(body: ChatIn, authorization: str | None = Header(default=None)):
        user_id = resolve_user(authorization, conn)
        st = sessions.get_or_create(body.session_id, user_id)
        r = pipeline.handle(st, body.message)
        return ChatOut(**r.__dict__)

    @app.post("/v1/nlu")
    def nlu(body: NluIn):
        return funnel.analyze(mask_pii(body.message)).to_dict()

    @app.get("/v1/audit/{trace_id}")
    def audit_get(trace_id: str):
        d = audit.get(trace_id)
        if not d:
            raise HTTPException(404, "trace 不存在")
        return d

    @app.get("/v1/sessions/{session_id}/traces")
    def session_traces(session_id: str):
        return audit.list_by_session(session_id)

    return app


app = create_app() if __name__ != "__main__" else None
