"""一轮对话的总时限（CR-02）。

单次调用有 20 秒超时，但一轮最多要调 5 次模型，还有检索。供应商挂了反而好办：很快报错、熔断、降级。
难办的是没挂、只是变慢：每次都不超时，加起来用户等了 47 秒（2026-12-30 故障演练实测，供应商变慢 10 倍）。
所以还要限制总时间。时间用完以后，剩下的模型调用直接按“模型不可用”处理，走已有的降级路径。

时限放在上下文变量里，不用给每个函数加参数；每轮、每个线程各有一份，互不影响。
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar

MIN_CALL_S = 1.0                  # 剩下不到 1 秒就不调了：大概率等不到结果，白花钱
SPENT = "本轮对话的时限已用完"
_deadline: ContextVar[float | None] = ContextVar("turn_deadline", default=None)


@contextmanager
def turn_budget(seconds: float):
    token = _deadline.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _deadline.reset(token)


def cap(timeout_s: float) -> float | None:
    """这次调用最多能等多久。返回 None 表示时间已经用完，不要再调用。"""
    end = _deadline.get()
    if end is None:
        return timeout_s
    left = end - time.monotonic()
    return min(timeout_s, left) if left >= MIN_CALL_S else None
