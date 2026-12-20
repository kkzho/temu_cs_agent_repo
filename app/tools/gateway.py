"""工具网关：模型和编排层只能“请求”调用工具，能不能调由这里决定（设计原则 P2：权限在代码里，不在提示词里）。

每次调用依次检查：
1. 工具存在，且在本轮意图授权的工具集合里（意图 → 工具白名单，见 taxonomy.py）；
2. 参数通过 JSON Schema 校验（pydantic，禁止多余字段，所以模型无法传 user_id）；
3. 可信等级：user 级工具要求已登录（L2）；order 级工具要求该订单在本会话内完成 L3 核验且未过期，
   并且订单归属当前登录用户（双重校验）。订单不存在和不属于你返回同一个错误码，不泄露订单是否存在；
4. 单轮调用预算（重复的同名同参调用走缓存，不计数）。
每次调用（包括被拒绝的）都写进 Trace。
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

from app.tools import domain as d
from app.tools.domain import ToolContext

VERIFY_TTL_S = 30 * 60
MAX_CALLS_PER_TURN = 3


@dataclass(frozen=True)
class ToolSpec:
    name: str
    desc: str
    args: type[BaseModel]
    scope: str                 # public=L1 可调；user=需要登录；order=需要该订单 L3 核验
    fn: Callable


TOOLS: dict[str, ToolSpec] = {t.name: t for t in [
    ToolSpec("product.search", "按关键词搜索商品", d.ProductSearchArgs, "public", d.product_search),
    ToolSpec("product.get_detail", "商品详情：规格、价格、库存、发货地", d.ProductIdArgs, "public", d.product_get_detail),
    ToolSpec("order.list", "当前登录用户的订单列表", d.OrderListArgs, "user", d.order_list),
    ToolSpec("order.get_detail", "订单详情（需核验）", d.OrderIdArgs, "order", d.order_get_detail),
    ToolSpec("logistics.track", "物流轨迹（需核验）", d.OrderIdArgs, "order", d.logistics_track),
    ToolSpec("aftersale.list", "订单的售后单（需核验）", d.OrderIdArgs, "order", d.aftersale_list),
]}


class ToolDenied(Exception):
    """被网关拒绝。code 是给编排层看的机器码，message 是可以直接给用户看的说法（不泄露数据是否存在）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


DENY_TEXT = {
    "not_allowed": "当前问题不需要这个查询",
    "bad_args": "参数不合法",
    "need_login": "需要先登录",
    "need_verification": "需要先核验订单（订单号 + 收货手机尾号）",
    "budget_exceeded": "本轮查询次数已达上限",
}


class ToolGateway:
    def __init__(self, conn: sqlite3.Connection, ctx: ToolContext, allowed: set[str], *, trace=None,
                 max_calls: int = MAX_CALLS_PER_TURN, clock=time.time):
        self.conn, self.ctx, self.allowed, self.trace = conn, ctx, set(allowed), trace
        self.max_calls, self._clock = max_calls, clock
        self.calls = 0
        self._cache: dict[str, Any] = {}

    def _deny(self, code: str) -> ToolDenied:
        return ToolDenied(code, DENY_TEXT[code])

    def _check_order(self, order_id: str) -> None:
        ts = self.ctx.verified_orders.get(order_id)
        if ts is None or self._clock() - ts > VERIFY_TTL_S:
            raise self._deny("need_verification")
        row = self.conn.execute("SELECT user_id FROM orders WHERE order_id=?", (order_id,)).fetchone()
        if not row or (self.ctx.user_id is not None and row["user_id"] != self.ctx.user_id):
            raise self._deny("need_verification")          # 与“未核验”同一个错误码，不泄露订单是否存在

    def call(self, name: str, args: dict | None = None) -> dict:
        args = dict(args or {})
        key = name + json.dumps(args, sort_keys=True, ensure_ascii=False)
        t0 = time.perf_counter()
        rec = {"tool": name, "args": args, "status": "ok", "code": None, "cached": False}
        try:
            if key in self._cache:
                rec["cached"] = True
                return self._cache[key]
            spec = TOOLS.get(name)
            if spec is None or name not in self.allowed:
                raise self._deny("not_allowed")
            try:
                parsed = spec.args(**args)
            except ValidationError as e:
                rec["error"] = e.errors()[0].get("msg", "")[:120]
                raise self._deny("bad_args") from e
            if spec.scope == "user" and not self.ctx.user_id:
                raise self._deny("need_login")
            if spec.scope == "order":
                self._check_order(parsed.order_id)
            if self.calls >= self.max_calls:
                raise self._deny("budget_exceeded")
            self.calls += 1
            out = spec.fn(self.conn, self.ctx, parsed)
            self._cache[key] = out
            return out
        except ToolDenied as e:
            rec["status"], rec["code"] = "denied", e.code
            raise
        finally:
            rec["latency_ms"] = int((time.perf_counter() - t0) * 1000)
            if self.trace is not None:
                self.trace.summary["tool_calls"].append(rec)
