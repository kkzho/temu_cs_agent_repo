"""身份与会话（L2 层）：登录态校验 + 会话短期记忆。

- 可信等级 L1/L2/L3 见 docs/intent-taxonomy.md。L3 强核验在 CP4 接入订单工具时实现，这里先预留字段。
- 会话状态是“结构化状态优先于文本”：是否已核验看 verified_orders 字段，不让模型从对话里猜。
- Demo 用内存存储 + TTL，接口与 Redis 版保持一致，便于替换。
- 过期会话每分钟清理一次（v1.1）。v1.0 只在读到时判断过期，不再回来的会话会一直留在内存里。
"""
from __future__ import annotations

import sqlite3
import time
import uuid
from dataclasses import dataclass, field

SESSION_TTL_S = 30 * 60
SWEEP_EVERY_S = 60
HISTORY_TURNS = 10
DEMO_TOKEN_PREFIX = "demo-"  # 演示用登录 token：demo-U1001 代表用户 U1001 已登录


@dataclass
class SessionState:
    session_id: str
    user_id: str | None
    trust_level: str = "L1"
    verified_orders: dict[str, float] = field(default_factory=dict)   # order_id -> 核验时间戳
    verify_failures: int = 0
    history: list[dict[str, str]] = field(default_factory=list)       # 最近 N 轮原文
    slots: dict = field(default_factory=dict)
    active_intents: list[str] = field(default_factory=list)
    handoff: bool = False
    last_active: float = field(default_factory=time.time)

    def remember(self, role: str, content: str) -> None:
        self.history.append({"role": role, "content": content})
        self.history[:] = self.history[-HISTORY_TURNS * 2:]

    def public(self) -> dict:
        return {"session_id": self.session_id, "user_id": self.user_id, "trust_level": self.trust_level,
                "verified_orders": sorted(self.verified_orders), "turns": len(self.history) // 2,
                "handoff": self.handoff}


def resolve_user(authorization: str | None, conn: sqlite3.Connection, accept_demo: bool = True) -> str | None:
    """校验登录 token（演示版）。真实试点要在这里对接公司的统一登录，校验签名与过期时间。

    演示令牌就是用户编号，谁都能猜到，所以试点模式默认不认（accept_demo=False），一律按游客处理。
    """
    if not authorization or not accept_demo:
        return None
    token = authorization.removeprefix("Bearer ").strip()
    if not token.startswith(DEMO_TOKEN_PREFIX):
        return None
    uid = token[len(DEMO_TOKEN_PREFIX):]
    row = conn.execute("SELECT user_id FROM users WHERE user_id=?", (uid,)).fetchone()
    return row["user_id"] if row else None


class SessionStore:
    def __init__(self, conn: sqlite3.Connection, ttl_s: int = SESSION_TTL_S, clock=time.time):
        self.conn = conn
        self.ttl_s = ttl_s
        self._clock = clock
        self._mem: dict[str, SessionState] = {}
        self._swept_at = clock()

    def __len__(self) -> int:
        return len(self._mem)

    def sweep(self) -> int:
        """清掉过期会话，返回清了几个。对话原文也在里面，留着既占内存，也不符合数据最小化（AC-5.3）。"""
        now = self._swept_at = self._clock()
        dead = [k for k, st in list(self._mem.items()) if now - st.last_active > self.ttl_s]
        for k in dead:
            self._mem.pop(k, None)
        return len(dead)

    def get_or_create(self, session_id: str | None, user_id: str | None, channel: str = "web") -> SessionState:
        now = self._clock()
        if now - self._swept_at >= SWEEP_EVERY_S:      # 顺路清理，不用另开一个定时线程
            self.sweep()
        st = self._mem.get(session_id) if session_id else None
        if st and (now - st.last_active > self.ttl_s or st.user_id != user_id):
            st = None   # 过期或换了账号：丢弃短期记忆，重新开会话
        if not st:
            st = SessionState(session_id="se_" + uuid.uuid4().hex[:12], user_id=user_id,
                              trust_level="L2" if user_id else "L1", last_active=now)
            self._mem[st.session_id] = st
            with self.conn:
                self.conn.execute("INSERT INTO session VALUES (?,?,?,?,datetime('now'),datetime('now'),?,?)",
                                  (st.session_id, user_id, channel, st.trust_level, "active", None))
        st.last_active = now
        return st

    def get(self, session_id: str) -> SessionState | None:
        """只读取未过期的会话，不新建。"""
        st = self._mem.get(session_id)
        if st and self._clock() - st.last_active <= self.ttl_s:
            return st
        return None

    def save(self, st: SessionState) -> None:
        with self.conn:
            self.conn.execute("UPDATE session SET trust_level=?, last_active_at=datetime('now'), status=? WHERE id=?",
                              (st.trust_level, "handoff" if st.handoff else "active", st.session_id))
