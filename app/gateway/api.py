"""L1 接入层：HTTP 接口。

POST /v1/chat              主对话入口（CP5 起走 LangGraph 状态图）
POST /v1/chat/stream       同上，SSE 流式：每个节点开始推 enter、结束推 node（附 span），最后推 done（回复 + 审计）
POST /v1/cards/{id}/confirm  确认写操作卡片（取消订单、退货申请、改地址；演示环境只记录，不真正执行）
POST /v1/nlu               只跑认知层（意图 + 槽位），调试用，不写会话
POST /v1/session/verify    L3 强核验（订单号 + 收货手机尾号）
POST /v1/retrieve          只跑政策检索，调试用
GET  /                     演示网页（CP6，见 web.py；接口文档在 /docs）
GET  /v1/audit/{trace_id}  决策链回放
GET  /v1/sessions/{id}/traces  会话内的全部 trace
GET  /healthz              进程活着吗、是哪一版（版本号、提交号、提示词和模板版本）
GET  /readyz               能接用户吗（业务数据读得到才算）。负载均衡按它决定要不要把流量发过来
GET  /metrics              运行指标，Prometheus 格式，见 app/ops/metrics.py
/v1/ops/*                  灰度状态和转人工工单，要带值班令牌，见 ops.py

APP_MODE=pilot（灰度试点）时：接口文档关闭；nlu、retrieve、audit、traces、metrics 要带值班令牌；
对话接口不返回决策依据，流式接口只说“到哪一步了”。默认 demo，本地演示什么都能看。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app.audit.trace import AuditStore
from app.cognition.nlu import IntentFunnel
from app.common.pii import mask_pii
from app.config import ROOT, Settings, get_settings
from app.data.db import ensure_db
from app.gateway.concurrency import Admission, Busy, SessionLocks
from app.gateway.ops import build_ops_router, require_token
from app.gateway.web import build_web_router
from app.facts.collector import FactCollector
from app.identity.session import SessionStore, resolve_user
from app.identity.verify import FAIL_TEXT, Verifier
from app.knowledge.registry import PolicyRegistry
from app.knowledge.retriever import PolicyRetriever
from app.llm.budget import turn_budget
from app.llm.embed import EmbeddingClient, RerankClient
from app.llm.gateway import LLMGateway
from app.ops.log import OpsLog
from app.ops.metrics import Metrics
from app.ops.rollout import Rollout, RolloutConfig
from app.ops.tickets import TicketStore
from app.orchestrator.graph import MAX_INPUT_CHARS, GraphPipeline, TurnResult
from app.version import __version__, assets, commit

log = logging.getLogger(__name__)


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
    ticket_id: str | None = None          # 转人工时的工单号；动作是 handoff 而这里为空，说明没转成功
    ticket_due_at: str | None = None


# 试点模式下留空的字段。它们说明了规则和守卫怎么判断，知道的人可以照着绕过去
DECISION_FIELDS = {"intents": [], "tools_called": [], "policy_refs": [], "template_ids": [], "guard": None,
                   "rule_id": None, "dialog_state": None}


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


def build_rollout(s: Settings, ops_log: OpsLog) -> Rollout:
    """灰度开关。每次生效都留痕：运行中改的由热加载触发；停机期间改的，启动时和上一次记录对比后补记。"""
    def record(before: RolloutConfig | None, after: RolloutConfig) -> None:
        ops_log.record("rollout.change", after.updated_by, after.reason, before and before.to_dict(), after.to_dict())

    rollout = Rollout(s.rollout_file, on_change=record,
                      on_error=lambda msg: ops_log.record("rollout.rejected", "-", msg))
    now, last = rollout.current(), ops_log.last("rollout.change")
    keys = ("ai_enabled", "llm_enabled", "traffic_percent", "handoff_intents")
    if last is None or any(last["after"].get(k) != now.to_dict()[k] for k in keys):
        ops_log.record("rollout.change", now.updated_by, now.reason, last and last["after"], now.to_dict())
    return rollout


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
    ops_log = OpsLog(conn)
    rollout = build_rollout(s, ops_log)
    gateway.gates.append(rollout.llm_blocked)
    for client in (retriever.embedder, retriever.reranker):      # 向量和重排也是模型调用，跟着同一道闸门停
        if client is not None:
            client.gate = gateway.blocked
    tickets = TicketStore(conn, s.sla_high_h, s.sla_normal_h)
    pipeline = GraphPipeline(conn, sessions, gateway, audit, funnel, facts, retriever.registry, rollout, tickets)
    # 对话在专用线程池里跑，线程数等于并发上限：不占用 FastAPI 自己的线程池，满了能立刻拒绝，而不是悄悄排队
    admission, locks = Admission(s.max_inflight), SessionLocks()
    workers = ThreadPoolExecutor(max_workers=s.max_inflight, thread_name_prefix="turn")
    versions = assets(pipeline.renderer.version)
    metrics = Metrics(admission=admission, sessions=sessions, tickets=tickets, rollout=rollout,
                      build={"version": __version__, "commit": commit(), "templates": versions["templates"]})
    verifier.on_result = lambda reason: metrics.verifications.labels(reason).inc()
    if s.pilot and not s.accept_demo_login:
        log.warning("试点模式还没有接统一登录，所有人都是游客，查不了订单。本地演练时设置 DEMO_LOGIN=1")

    app = FastAPI(title="Temu 英国站 AI 客服智能体（学习演示）", version=__version__,
                  **(dict(docs_url=None, redoc_url=None, openapi_url=None) if s.pilot else {}))
    internal = [Depends(require_token(s.ops_token))] if s.pilot else []      # 只给值班人员看的接口

    def login(authorization: str | None) -> str | None:
        return resolve_user(authorization, conn, s.accept_demo_login)

    def reply_of(r: TurnResult) -> ChatOut:
        return ChatOut(**{**r.__dict__, **(DECISION_FIELDS if s.pilot else {})})

    @app.exception_handler(Busy)
    def on_busy(_: Request, e: Busy):
        metrics.rejected.labels(e.reason).inc()
        return JSONResponse({"detail": e.message}, e.status, headers={"Retry-After": "3"})

    app.include_router(build_web_router(s, retriever.registry, gateway.provider.name))
    app.include_router(build_ops_router(s.ops_token, rollout, tickets, ops_log))

    @app.get("/healthz")
    def healthz():
        """活着吗、是哪一版。不检查大模型：供应商故障时系统会自动降级，重启自己解决不了问题。"""
        d = {"status": "ok", "version": __version__, "commit": commit(), "assets": versions, "mode": s.app_mode}
        if s.pilot:
            return d
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("orders", "policy")}
        return {**d, "llm_provider": gateway.provider.name, "llm_chains": gateway.chains,
                "sim_now": s.sim_now.isoformat(), "db": counts}

    @app.get("/readyz")
    def readyz():
        checks = {"database": False}
        try:
            checks["database"] = all(conn.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in ("orders", "policy"))
        except Exception:                        # noqa: BLE001
            log.exception("就绪检查失败")          # 细节只进日志，不返回给外面
        ok = all(checks.values())
        return JSONResponse({"ready": ok, "checks": checks}, 200 if ok else 503)

    @app.get("/metrics", include_in_schema=False, dependencies=internal)
    def prometheus_metrics():
        return Response(metrics.render(), media_type="text/plain; version=0.0.4; charset=utf-8")

    def run_turn(body: ChatIn, authorization: str | None, emit=None) -> TurnResult:
        """处理一轮对话。只有这里能进入主链路，普通接口和流式接口共用。"""
        t0 = time.perf_counter()
        try:
            user_id = login(authorization)
            st = sessions.get_or_create(body.session_id, user_id)
            if emit is not None:
                emit("start", {"session_id": st.session_id})
            # 锁会话，不锁全局：别人在聊天不影响我（AC-4.1、AC-4.2）。排到自己之后才开始计时
            with locks.hold(st.session_id), turn_budget(s.turn_budget_s):
                r = pipeline.handle(st, body.message, emit=emit)
        except Busy:
            raise
        except Exception:
            metrics.errors.inc()
            raise
        metrics.turn(r.trace, r.action, r.rule_id, time.perf_counter() - t0)
        return r

    @app.post("/v1/chat", response_model=ChatOut)
    async def chat(body: ChatIn, authorization: str | None = Header(default=None)):
        admission.enter()

        def work() -> TurnResult:
            try:
                return run_turn(body, authorization)
            finally:
                admission.leave()

        r = await asyncio.get_running_loop().run_in_executor(workers, work)
        return reply_of(r)

    @app.post("/v1/chat/stream")
    async def chat_stream(body: ChatIn, authorization: str | None = Header(default=None)):
        """SSE 流式对话。事件依次为：
        start {session_id} → 每个节点 enter {node} / node {node, spans} → done {chat, audit}；出错时推 error {message}。
        回复要等守卫通过后才能给用户，所以不逐字流式输出正文，推的是“运行到哪一步了”。"""
        admission.enter()
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()

        def emit(event: str | None, data: dict | None = None) -> None:
            if s.pilot and event == "node":
                data = {"node": data["node"]}        # 只说到哪一步了，不带 span 里的内部数据
            loop.call_soon_threadsafe(q.put_nowait, (event, data))

        def work() -> None:
            try:
                r = run_turn(body, authorization, emit)
                done = {"chat": reply_of(r).model_dump()}
                if not s.pilot:
                    done["audit"] = audit.get(r.trace_id) or {}
                    done["audit"].pop("span_tree", None)
                emit("done", done)
            except Busy as e:
                metrics.rejected.labels(e.reason).inc()
                emit("error", {"message": e.message})
            except Exception:                       # noqa: BLE001
                log.exception("chat stream failed")
                emit("error", {"message": "服务暂时不可用，请稍后再试"})
            finally:
                admission.leave()
                emit(None)

        task = loop.run_in_executor(workers, work)

        async def events():
            try:
                while True:
                    event, data = await q.get()
                    if event is None:
                        break
                    yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            finally:
                await task                          # 浏览器中途断开也让这一轮跑完、落库

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/v1/cards/{card_id}/confirm")
    def confirm_card(card_id: str, body: CardConfirmIn, authorization: str | None = Header(default=None)):
        """用户点击确认卡片。写操作在真实系统里调用订单服务；演示环境只做权限复核并记录，不改订单数据。"""
        user_id = login(authorization)
        st = sessions.get(body.session_id)
        if st is None or st.user_id != user_id:
            raise HTTPException(404, "会话不存在或已过期")
        with locks.hold(st.session_id):              # “先看状态、再改状态”必须在同一把锁里，否则连点会重复提交（AC-4.3）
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

    @app.post("/v1/nlu", dependencies=internal)
    def nlu(body: NluIn):
        return funnel.analyze(mask_pii(body.message)).to_dict()

    @app.post("/v1/session/verify")
    def verify(body: VerifyIn, authorization: str | None = Header(default=None)):
        user_id = login(authorization)
        st = sessions.get(body.session_id)
        if st is None or st.user_id != user_id:
            raise HTTPException(404, "会话不存在或已过期")
        with locks.hold(st.session_id):              # 失败次数要逐次累加，并发尝试也不能多试
            r = verifier.verify(st, body.order_id.strip(), body.phone_last4.strip())
            msg, ticket_id = "核验通过" if r.ok else FAIL_TEXT, None
            if r.locked:
                try:
                    ticket_id = tickets.open(
                        st, reason="BR-01 核验锁定：" + Verifier.why_locked(r), question="（在核验表单里提交）",
                        orders=[{"order_id": body.order_id.strip()[:40], "verified": False}]).ticket_id
                    msg = "核验失败次数过多，已为您转接人工客服"
                except Exception:                # noqa: BLE001
                    log.exception("建工单失败 session=%s", st.session_id)
                    msg = "核验失败次数过多，已暂停核验。转接人工客服暂时失败，请稍后重试"
            sessions.save(st)
        return {"ok": r.ok, "message": msg, "trust_level": st.trust_level, "locked": r.locked, "ticket_id": ticket_id}

    @app.post("/v1/retrieve", dependencies=internal)
    def retrieve(body: RetrieveIn):
        return retriever.search(body.query, on=body.on or today, intents=body.intents, category=body.category,
                                k=body.k).to_dict()

    @app.get("/v1/audit/{trace_id}", dependencies=internal)
    def audit_get(trace_id: str):
        d = audit.get(trace_id)
        if not d:
            raise HTTPException(404, "trace 不存在")
        return d

    @app.get("/v1/sessions/{session_id}/traces", dependencies=internal)
    def session_traces(session_id: str):
        return audit.list_by_session(session_id)

    return app


app = create_app() if __name__ != "__main__" else None
