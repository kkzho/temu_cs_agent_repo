"""全链路 Trace：一次用户请求 = 一个 trace，内部每一步 = 一个 span。

“先有观测再有效果”：从 CP2 开始，每个环节（会话装载、意图识别、检索、工具、生成、守卫）
都以 span 的形式记录输入、输出、耗时和状态，落库后可按 trace_id 完整回放决策链。
写入前统一做 PII 脱敏（P-PRV-001）。
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.common.pii import mask_obj


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class Span:
    span_id: str
    name: str
    parent_id: str | None
    started_at: str
    input: Any = None
    output: Any = None
    status: str = "ok"
    error: str | None = None
    duration_ms: int = 0
    attrs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"span_id": self.span_id, "name": self.name, "parent_id": self.parent_id,
                "started_at": self.started_at, "duration_ms": self.duration_ms, "status": self.status,
                "error": self.error, "input": self.input, "output": self.output, "attrs": self.attrs}


class Trace:
    def __init__(self, session_id: str, user_input: str):
        self.trace_id = "tr_" + uuid.uuid4().hex[:16]
        self.session_id = session_id
        self.user_input = user_input
        self.created_at = _now_iso()
        self.spans: list[Span] = []
        self._stack: list[str] = []
        self._t0 = time.perf_counter()
        # 结构化摘要：回放页面和评测脚本直接读这些字段，不用翻 span
        self.summary: dict[str, Any] = {"intents": [], "retrieval": [], "tool_calls": [], "llm_calls": [],
                                        "candidate_answer": None, "guard_scores": None,
                                        "final_answer": None, "final_action": None}

    @contextmanager
    def span(self, name: str, input: Any = None, **attrs):
        sp = Span(span_id=f"sp_{len(self.spans) + 1:02d}", name=name,
                  parent_id=self._stack[-1] if self._stack else None, started_at=_now_iso(), input=input,
                  attrs=attrs)
        self.spans.append(sp)
        self._stack.append(sp.span_id)
        t0 = time.perf_counter()
        try:
            yield sp
        except Exception as e:
            sp.status, sp.error = "error", f"{type(e).__name__}: {e}"
            raise
        finally:
            sp.duration_ms = int((time.perf_counter() - t0) * 1000)
            self._stack.pop()

    def record_llm(self, purpose: str, resp) -> None:
        self.summary["llm_calls"].append({"purpose": purpose, "model": resp.model, "provider": resp.provider,
                                          "latency_ms": resp.latency_ms, "attempts": resp.attempts,
                                          "fallback_used": resp.fallback_used, "usage": resp.usage})

    @property
    def latency_ms(self) -> int:
        return int((time.perf_counter() - self._t0) * 1000)

    def to_dict(self) -> dict:
        return mask_obj({"trace_id": self.trace_id, "session_id": self.session_id, "created_at": self.created_at,
                         "user_input": self.user_input, "latency_ms": self.latency_ms, **self.summary,
                         "spans": [s.to_dict() for s in self.spans]})


class AuditStore:
    _COLS = ("intents", "retrieval", "tool_calls", "llm_calls", "guard_scores")

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def save(self, tr: Trace, message_id: str | None = None) -> None:
        d = tr.to_dict()
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO audit_trace VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (d["trace_id"], d["session_id"], message_id, d["created_at"], d["user_input"],
                 json.dumps(d["intents"], ensure_ascii=False), json.dumps(d["retrieval"], ensure_ascii=False),
                 json.dumps(d["tool_calls"], ensure_ascii=False), json.dumps(d["llm_calls"], ensure_ascii=False),
                 d["candidate_answer"], json.dumps(d["guard_scores"], ensure_ascii=False), d["final_answer"],
                 d["final_action"], d["latency_ms"], json.dumps(d["spans"], ensure_ascii=False)))

    def get(self, trace_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM audit_trace WHERE trace_id=?", (trace_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        for k in (*self._COLS, "spans"):
            d[k] = json.loads(d[k]) if d[k] else None
        d["span_tree"] = _tree(d["spans"] or [])
        return d

    def list_by_session(self, session_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT trace_id, created_at, user_input, final_action, latency_ms FROM audit_trace "
            "WHERE session_id=? ORDER BY created_at", (session_id,)).fetchall()
        return [dict(r) for r in rows]


def _tree(spans: list[dict]) -> list[dict]:
    """把扁平的 span 列表还原成父子树，便于回放页面逐层展开。"""
    nodes = {s["span_id"]: {**s, "children": []} for s in spans}
    roots = []
    for s in spans:
        (nodes[s["parent_id"]]["children"] if s["parent_id"] in nodes else roots).append(nodes[s["span_id"]])
    return roots
