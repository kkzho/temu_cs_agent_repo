"""CP2 最小链路：会话装载 → 输入检查 → LLM 生成 → 守卫占位 → 落库。

目的是先把“一条请求从进来到出去、全程可回放”的骨架跑通。CP3 到 CP5 会逐步把中间环节
替换成意图识别、工具与 RAG、模板生成和出口守卫，并改由 LangGraph 状态图编排。
"""
from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass

from app.audit.trace import AuditStore, Trace
from app.common.pii import mask_pii
from app.identity.session import SessionState, SessionStore
from app.llm.gateway import LLMGateway, LLMRequest, LLMUnavailable

MAX_INPUT_CHARS = 2000
PROMPT_VERSION = "cp2-skeleton-v1"
SYSTEM_PROMPT = (
    "你是 Temu 英国站的客服助手（学习演示项目）。只回答商品、订单、售后、政策四类问题，用简体中文回答。"
    "当前处于工程骨架阶段，还没有接入订单和政策数据：不要编造任何订单状态、金额、日期或政策条款，"
    "遇到需要查询的问题，说明稍后会接入查询能力。"
)
FALLBACK_REPLY = "抱歉，系统暂时繁忙，我已为您转接人工客服，请稍候。"


@dataclass
class TurnResult:
    session_id: str
    trace_id: str
    reply: str
    action: str
    trust_level: str


class SkeletonPipeline:
    def __init__(self, conn: sqlite3.Connection, sessions: SessionStore, llm: LLMGateway, audit: AuditStore):
        self.conn, self.sessions, self.llm, self.audit = conn, sessions, llm, audit

    def handle(self, st: SessionState, text: str) -> TurnResult:
        tr = Trace(st.session_id, text)
        with tr.span("session.load", input={"session_id": st.session_id}) as sp:
            sp.output = st.public()

        with tr.span("input.check", input={"chars": len(text)}) as sp:
            clean = mask_pii(text.strip())[:MAX_INPUT_CHARS]
            sp.output = {"masked": clean != text.strip()}

        action = "answer"
        with tr.span("llm.generate", purpose="cp2.chat") as sp:
            messages = [{"role": "system", "content": SYSTEM_PROMPT}, *st.history,
                        {"role": "user", "content": clean}]
            try:
                resp = self.llm.complete(LLMRequest(messages=messages, alias="main", purpose="cp2.chat"))
                tr.record_llm("cp2.chat", resp)
                candidate = resp.text
                sp.output = {"model": resp.model, "attempts": resp.attempts, "fallback_used": resp.fallback_used,
                             "chars": len(candidate)}
            except LLMUnavailable as e:
                # 不允许 fail-open：模型全部不可用时走固定兜底话术并转人工
                sp.status, sp.error = "degraded", str(e)[:300]
                candidate, action = FALLBACK_REPLY, "handoff"
        tr.summary["candidate_answer"] = candidate

        with tr.span("guard.placeholder") as sp:
            final = mask_pii(candidate)
            tr.summary["guard_scores"] = {"g1": "CP5 实现", "g2": "CP5 实现", "pii_masked": final != candidate}
            sp.output = tr.summary["guard_scores"]

        tr.summary.update(final_answer=final, final_action=action)
        with tr.span("session.save"):
            st.remember("user", clean)
            st.remember("assistant", final)
            st.handoff = st.handoff or action == "handoff"
            self.sessions.save(st)
            msg_id = "ms_" + uuid.uuid4().hex[:12]
            with self.conn:
                self.conn.executemany(
                    "INSERT INTO message VALUES (?,?,?,?,?,?,?,?,?,datetime('now'))",
                    [("mu_" + uuid.uuid4().hex[:12], st.session_id, "user", clean, None, None, None, None,
                      tr.trace_id),
                     (msg_id, st.session_id, "assistant", final, None,
                      (tr.summary["llm_calls"] or [{}])[-1].get("model"), PROMPT_VERSION,
                      str(tr.summary["guard_scores"]), tr.trace_id)])
        self.audit.save(tr, message_id=msg_id)
        return TurnResult(st.session_id, tr.trace_id, final, action, st.trust_level)
