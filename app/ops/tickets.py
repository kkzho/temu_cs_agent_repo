"""转人工工单（US-2）：说了“已转接”，就一定有一张工单，人工打开就能接着处理。

- 在本轮内同步创建。建成了才告诉用户“已转接”，话和事实一致；建不成就如实说（AC-2.4）。
- 同一个会话最多一张未关闭的工单，由数据库的部分唯一索引保证，不靠“先查再插”：
  两个请求同时来时，先查再插会建出两张（AC-2.2、ADR-0009）。
- 摘要由代码从会话状态拼出来，不调用模型：不会编造，不增加延迟，模型出故障时也能建单。
- 对接真实工单系统时，把 ticket_id 当作幂等键传过去。对方超时但其实已经建好时，重试不会多建一张。
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.common.pii import mask_obj, mask_pii

SCHEMA = """
CREATE TABLE IF NOT EXISTS handoff_ticket (
  ticket_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, user_id TEXT, trace_id TEXT, status TEXT NOT NULL,
  priority TEXT NOT NULL, reason TEXT, question TEXT, intents TEXT, orders TEXT, dialog TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, due_at TEXT NOT NULL,
  closed_at TEXT, closed_by TEXT, close_note TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ticket_one_open ON handoff_ticket(session_id) WHERE status='open';
CREATE INDEX IF NOT EXISTS idx_ticket_due ON handoff_ticket(status, due_at);
"""
HIGH_RULES = ("BR-01", "BR-03", "BR-05")         # 核验锁定、法律纠纷、投诉
DIALOG_TURNS = 3
_JSON = ("intents", "orders", "dialog")


@dataclass
class Ticket:
    ticket_id: str
    priority: str
    due_at: str


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TicketStore:
    def __init__(self, conn, sla_high_h: float = 2, sla_normal_h: float = 24,
                 clock=lambda: datetime.now(timezone.utc)):
        self.conn, self._clock = conn, clock
        self.sla = {"high": timedelta(hours=sla_high_h), "normal": timedelta(hours=sla_normal_h)}
        conn.executescript(SCHEMA)

    def open(self, st, *, reason: str, question: str, trace_id: str | None = None, intents: list[str] = (),
             orders: list[dict] = (), answered: str = "") -> Ticket:
        """新建或更新工单。同一会话再次转人工时：补充最新的问题和对话，优先级只升不降，截止时间只提前不推后。"""
        now = self._clock()
        priority = "high" if reason.startswith(HIGH_RULES) else "normal"
        past = st.history[-2 * DIALOG_TURNS:]                # 用户、AI 交替，两条一轮
        dialog = [{"user": u["content"], "ai": a["content"]} for u, a in zip(past[::2], past[1::2])]
        dialog.append({"user": question, "ai": answered})
        row = (f"HT-{uuid.uuid4().hex[:10].upper()}", st.session_id, st.user_id, trace_id, priority,
               mask_pii(reason), mask_pii(question), json.dumps(list(intents), ensure_ascii=False),
               json.dumps(list(orders), ensure_ascii=False), json.dumps(mask_obj(dialog), ensure_ascii=False),
               _iso(now), _iso(now), _iso(now + self.sla[priority]))
        with self.conn:
            r = self.conn.execute(
                """INSERT INTO handoff_ticket (ticket_id, session_id, user_id, trace_id, status, priority, reason,
                     question, intents, orders, dialog, created_at, updated_at, due_at)
                   VALUES (?,?,?,?,'open',?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(session_id) WHERE status='open' DO UPDATE SET
                     trace_id=excluded.trace_id, reason=excluded.reason, question=excluded.question,
                     intents=excluded.intents, orders=excluded.orders, dialog=excluded.dialog,
                     updated_at=excluded.updated_at, due_at=min(due_at, excluded.due_at),
                     priority=CASE WHEN 'high' IN (priority, excluded.priority) THEN 'high' ELSE 'normal' END
                   RETURNING ticket_id, priority, due_at""", row).fetchone()
        return Ticket(r["ticket_id"], r["priority"], r["due_at"])

    def list(self, status: str = "open", limit: int = 50) -> list[dict]:
        """最急的排最前面。"""
        rows = self.conn.execute("SELECT * FROM handoff_ticket WHERE status=? ORDER BY due_at LIMIT ?",
                                 (status, limit)).fetchall()
        now = _iso(self._clock())
        return [{**dict(r), **{k: json.loads(r[k]) for k in _JSON},
                 "overdue": r["status"] == "open" and r["due_at"] < now} for r in rows]

    def close(self, ticket_id: str, by: str, note: str = "") -> bool:
        """返回 False 表示没有这张工单，或者已经关过了。"""
        with self.conn:
            n = self.conn.execute(
                "UPDATE handoff_ticket SET status='closed', closed_at=?, closed_by=?, close_note=? "
                "WHERE ticket_id=? AND status='open'",
                (_iso(self._clock()), by, mask_pii(note), ticket_id)).rowcount
        return n == 1

    def counts(self) -> dict[str, int]:
        """未关闭的工单数，给监控用。"""
        r = self.conn.execute("SELECT COALESCE(SUM(priority='high'),0) AS high, COALESCE(SUM(priority='normal'),0) "
                              "AS normal, COALESCE(SUM(due_at<?),0) AS overdue FROM handoff_ticket "
                              "WHERE status='open'", (_iso(self._clock()),)).fetchone()
        return dict(r)
