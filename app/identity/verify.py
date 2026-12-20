"""L3 强核验：订单号 + 收货手机后四位。

- 通过条件：订单存在、手机尾号一致、并且（未登录，或订单属于当前登录用户）。未登录的游客凭“订单号 + 尾号”
  也能核验自己的订单，这是常见做法；登录用户不能借此核验别人的订单。
- 失败时只说“订单号或手机尾号不匹配”，不区分“订单不存在”和“尾号错了”，避免被用来探测订单号（P-PRV-001）。
- 同一会话连续失败 3 次锁定并转人工，不允许无限试。
- 核验结果写进会话的 verified_orders（带时间戳，30 分钟有效），工具网关按它放行；每次尝试落库 verification 表。
"""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass

from app.cognition.slots import ORDER_ID

MAX_FAILURES = 3
FAIL_TEXT = "订单号或手机尾号不匹配"


@dataclass
class VerifyResult:
    ok: bool
    order_id: str
    reason: str               # passed / mismatch / locked / bad_input
    failures: int
    locked: bool

    def to_dict(self) -> dict:
        return {"ok": self.ok, "order_id": self.order_id, "reason": self.reason, "failures": self.failures,
                "locked": self.locked}


class Verifier:
    def __init__(self, conn: sqlite3.Connection, clock=time.time):
        self.conn, self._clock = conn, clock

    def verify(self, st, order_id: str, phone_last4: str) -> VerifyResult:
        if st.verify_failures >= MAX_FAILURES:
            return VerifyResult(False, order_id, "locked", st.verify_failures, True)
        if not ORDER_ID.fullmatch(order_id or "") or not (phone_last4 or "").isdigit() or len(phone_last4) != 4:
            return VerifyResult(False, order_id, "bad_input", st.verify_failures, False)
        row = self.conn.execute("SELECT user_id, phone_last4 FROM orders WHERE order_id=?", (order_id,)).fetchone()
        ok = bool(row) and row["phone_last4"] == phone_last4 and (st.user_id is None or row["user_id"] == st.user_id)
        if ok:
            st.verified_orders[order_id] = self._clock()
            st.verify_failures = 0
            st.trust_level = "L3"
        else:
            st.verify_failures += 1
        locked = st.verify_failures >= MAX_FAILURES
        if locked:
            st.handoff = True
        with self.conn:
            self.conn.execute(
                "INSERT INTO verification (session_id, user_id, order_id, method, result, attempts, created_at) "
                "VALUES (?,?,?,?,?,?,datetime('now'))",
                (st.session_id, st.user_id, order_id, "order_id+phone_last4", "passed" if ok else "failed",
                 st.verify_failures))
        return VerifyResult(ok, order_id, "passed" if ok else "mismatch", st.verify_failures, locked)

    @staticmethod
    def is_verified(st, order_id: str | None, ttl_s: int = 30 * 60, clock=time.time) -> bool:
        ts = st.verified_orders.get(order_id) if order_id else None
        return ts is not None and clock() - ts <= ttl_s
