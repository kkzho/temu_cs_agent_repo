"""L1 接入层：HTTP 接口。

POST /v1/chat              主对话入口（CP5 起走 LangGraph 状态图；CP6 增加 SSE 流式）
POST /v1/cards/{id}/confirm  确认写操作卡片（取消订单、退货申请、改地址；演示环境只记录，不真正执行）
POST /v1/nlu               只跑认知层（意图 + 槽位），调试用，不写会话
POST /v1/session/verify    L3 强核验（订单号 + 收货手机尾号）
POST /v1/retrieve          只跑政策检索，调试用
GET  /                     跳转到 /docs（CP6 换成演示网页）
GET  /v1/audit/{trace_id}  决策链回放
GET  /v1/sessions/{id}/traces  会话内的全部 trace
GET  /healthz              健康检查（LLM 模式、数据库计数）
"""
from __future__ import annotations

from datetime import date

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.audit.trace import AuditStore
from app.cognition.nlu import IntentFunnel
from app.common.pii import mask_pii
from app.config import ROOT, Settings, get_settings
from app.data.db import ensure_db
from app.facts.collector import FactCollector
from app.identity.session import SessionStore, resolve_user
from app.identity.verify import FAIL_TEXT, Verifier
from app.knowledge.registry import PolicyRegistry
from app.knowledge.retriever import PolicyRetriever
from app.llm.embed import EmbeddingClient, RerankClient
from app.llm.gateway import LLMGateway
from app.orchestrator.graph import MAX_INPUT_CHARS, GraphPipeline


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
    tools_called: list[str] = []
    policy_refs: list[str] = []
    citations: list[str] = []
    template_ids: list[str] = []
    card: dict | None = None
    guard: dict | None = None
    dialog_state: str | None = None
    rule_id: str | None = None


class CardConfirmIn(BaseModel):
    session_id: str


class NluIn(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_INPUT_CHARS)


class VerifyIn(BaseModel):
    session_id: str
    order_id: str = Field(max_length=40)
    phone_last4: str = Field(max_length=8)


class RetrieveIn(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    on: date | None = Field(default=None, description="参考日期（下单日）；不填为模拟今天")
    intents: list[str] = []
    category: str | None = None
    k: int = Field(default=4, ge=1, le=12)


def build_retriever(s: Settings) -> PolicyRetriever:
    """有 Key 时用完整方案（BM25 + 千问向量 + 意图先验 + 千问重排）；没有 Key 时降级为 BM25 + 意图先验。"""
    emb = rr = None
    if s.resolved_provider == "openai_compat":
        emb = EmbeddingClient(s.llm_base_url, s.llm_api_key, s.embed_model, s.index_dir)
        rr = RerankClient(s.resolved_rerank_url, s.llm_api_key, s.rerank_model)
    return PolicyRetriever(PolicyRegistry(s.policy_dir), emb, rr)


def create_app(settings: Settings | None = None, llm: LLMGateway | None = None) -> FastAPI:
    s = settings or get_settings()
    conn = ensure_db(s)
    sessions = SessionStore(conn)
    audit = AuditStore(conn)
    gateway = llm or LLMGateway.from_settings(s)
    today = s.sim_now.date()
    funnel = IntentFunnel.build(conn, gateway, today, ROOT)
    verifier = Verifier(conn)
    retriever = build_retriever(s)
    facts = FactCollector(conn, verifier, retriever, today)
    pipeline = GraphPipeline(conn, sessions, gateway, audit, funnel, facts, retriever.registry)

    app = FastAPI(title="Temu 英国站 AI 客服智能体（学习演示）", version="0.5.0")

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/docs")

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

    @app.post("/v1/cards/{card_id}/confirm")
    def confirm_card(card_id: str, body: CardConfirmIn, authorization: str | None = Header(default=None)):
        """用户点击确认卡片。写操作在真实系统里调用订单服务；演示环境只做权限复核并记录，不改订单数据。"""
        user_id = resolve_user(authorization, conn)
        st = sessions.get(body.session_id)
        if st is None or st.user_id != user_id:
            raise HTTPException(404, "会话不存在或已过期")
        card = (st.slots.get("cards") or {}).get(card_id)
        if card is None:
            raise HTTPException(404, "卡片不存在或已过期")
        if card["status"] != "pending":
            return {"card_id": card_id, "status": card["status"], "message": "这张卡片已经处理过了"}
        if not Verifier.is_verified(st, card.get("order_id")):
            raise HTTPException(403, "订单核验已过期，请重新核验后再确认")
        card["status"] = "confirmed"
        sessions.save(st)
        done = {"cancel_order": "取消申请", "return_request": "退货申请", "modify_address": "改地址申请"}
        return {"card_id": card_id, "status": "confirmed", "simulated": True,
                "message": f"已记录您对订单 {card['order_id']} 的{done.get(card['type'], '操作')}（演示环境，未真实执行）。"}

    @app.post("/v1/nlu")
    def nlu(body: NluIn):
        return funnel.analyze(mask_pii(body.message)).to_dict()

    @app.post("/v1/session/verify")
    def verify(body: VerifyIn, authorization: str | None = Header(default=None)):
        user_id = resolve_user(authorization, conn)
        st = sessions.get(body.session_id)
        if st is None or st.user_id != user_id:
            raise HTTPException(404, "会话不存在或已过期")
        r = verifier.verify(st, body.order_id.strip(), body.phone_last4.strip())
        sessions.save(st)
        msg = "核验通过" if r.ok else ("核验失败次数过多，已为您转接人工客服" if r.locked else FAIL_TEXT)
        return {"ok": r.ok, "message": msg, "trust_level": st.trust_level, "locked": r.locked}

    @app.post("/v1/retrieve")
    def retrieve(body: RetrieveIn):
        return retriever.search(body.query, on=body.on or today, intents=body.intents, category=body.category,
                                k=body.k).to_dict()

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
