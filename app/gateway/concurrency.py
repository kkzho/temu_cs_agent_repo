"""接入层的并发控制（US-4）：不同会话并行，同一会话先来后到，总量有上限。

v1.0 用一把全局锁包住整轮对话，16 个人同时聊天时每人要等 52 秒。这里换成两道限制：
- SessionLocks：锁的粒度是会话。同一个会话必须按顺序处理（上一轮可能正在等手机尾号），不同会话互不等待；
- Admission：同时处理的轮次有上限，满了立刻回“繁忙”，不排队。排队会让所有人都变慢，最后一起超时。

两者都只在单个进程内有效。要跑多个实例时，会话状态和锁一起换成 Redis，见 ADR-0007。
"""
from __future__ import annotations

import threading
from collections import deque
from contextlib import contextmanager

BUSY_TEXT = "当前咨询人数较多，请稍后再试"
SESSION_BUSY_TEXT = "上一条消息还在处理，请等回复后再发"
MAX_WAITING_PER_SESSION = 3


class Busy(Exception):
    """处理不过来。reason 只取固定的几个值，可以直接当指标标签。"""

    def __init__(self, reason: str, message: str, status: int):
        super().__init__(message)
        self.reason, self.message, self.status = reason, message, status


class Admission:
    """在途请求计数。enter 和 leave 分开，是因为流式接口在一个线程里进、在另一个线程里出。"""

    def __init__(self, limit: int):
        if limit < 1:
            raise ValueError("并发上限至少是 1")
        self.limit = limit
        self.inflight = 0
        self._lock = threading.Lock()

    def enter(self) -> None:
        with self._lock:
            if self.inflight >= self.limit:
                raise Busy("overload", BUSY_TEXT, 503)
            self.inflight += 1

    def leave(self) -> None:
        with self._lock:
            self.inflight -= 1


class SessionLocks:
    """每个会话一条等候队列，队首正在处理。

    不直接用 threading.Lock：它不保证先来后到，用户连发两句时可能先处理后一句。
    队列空了就删掉，所以内存只和“正在处理的会话数”有关，和历史会话数无关。
    """

    def __init__(self, max_waiting: int = MAX_WAITING_PER_SESSION):
        self.max_waiting = max_waiting
        self._guard = threading.Lock()
        self._queues: dict[str, deque[threading.Event]] = {}

    def __len__(self) -> int:
        return len(self._queues)

    @contextmanager
    def hold(self, session_id: str):
        me = threading.Event()
        with self._guard:
            q = self._queues.setdefault(session_id, deque())
            if len(q) > self.max_waiting:              # 一个会话连发几十条，不能把处理线程占满
                raise Busy("session_queue", SESSION_BUSY_TEXT, 429)
            q.append(me)
            if len(q) == 1:
                me.set()
        me.wait()
        try:
            yield
        finally:
            with self._guard:
                q.popleft()
                if q:
                    q[0].set()
                else:
                    del self._queues[session_id]
