"""领域工具（L6 数据层）：只读、参数化查询、输出最小化。

每个工具只做一件事，入参用 pydantic 严格校验（extra="forbid"，模型无法传 user_id）。
user_id 只从 ToolContext 读取——它由服务端根据登录 token 注入，这是越权防护的根本（设计文档 3.3 节）。
输出不含完整手机号、完整地址、邮箱；收货信息只到城市和邮编前半段。
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from app.cognition.slots import ORDER_ID, PRODUCT_ALIASES


@dataclass
class ToolContext:
    """一次工具调用的上下文，全部由服务端填写，模型碰不到。"""
    user_id: str | None
    verified_orders: dict[str, float] = field(default_factory=dict)   # order_id -> 核验时间戳
    today: date = date(2026, 12, 15)
    session_id: str | None = None


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProductSearchArgs(_Args):
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=3, ge=1, le=5)


class ProductIdArgs(_Args):
    product_id: str = Field(pattern=r"^G\d{6}$")


class OrderListArgs(_Args):
    limit: int = Field(default=10, ge=1, le=20)


class OrderIdArgs(_Args):
    order_id: str = Field(pattern=ORDER_ID.pattern)


def _bigrams(s: str) -> set[str]:
    s = re.sub(r"\s+", "", s.lower())
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _stock(n: int) -> str:
    return "缺货" if n <= 0 else ("库存紧张" if n < 5 else "有货")


def _postcode_outward(pc: str | None) -> str | None:
    return pc.split()[0] + " ***" if pc else None


# ----------------------------------------------------------------------------- 商品（L1 即可调用）
def product_search(conn: sqlite3.Connection, ctx: ToolContext, a: ProductSearchArgs) -> dict:
    rows = conn.execute("SELECT product_id, title, category, price_gbp, stock, ship_from FROM products").fetchall()
    q = a.query
    alias_titles = {t for al, ts in PRODUCT_ALIASES.items() if al in q for t in ts}
    qb = _bigrams(q)
    scored = []
    for r in rows:
        if r["title"] in q:
            s = 3.0
        elif r["title"] in alias_titles:
            s = 2.0
        else:
            tb = _bigrams(r["title"])
            s = len(qb & tb) / max(len(tb), 1)
            if s < 0.34:
                continue
        scored.append((s, r))
    scored.sort(key=lambda x: -x[0])
    return {"query": q, "items": [{"product_id": r["product_id"], "title": r["title"], "category": r["category"],
                                   "price_gbp": r["price_gbp"], "stock_status": _stock(r["stock"]),
                                   "ship_from": r["ship_from"], "match_score": round(s, 2)}
                                  for s, r in scored[:a.limit]]}


def product_get_detail(conn: sqlite3.Connection, ctx: ToolContext, a: ProductIdArgs) -> dict:
    r = conn.execute("SELECT * FROM products WHERE product_id=?", (a.product_id,)).fetchone()
    if not r:
        return {"found": False}
    hist = json.loads(r["price_history_json"])
    return {"found": True, "product_id": r["product_id"], "title": r["title"], "category": r["category"],
            "price_gbp": r["price_gbp"], "vat_included": True, "specs": json.loads(r["specs_json"]),
            "description": r["description"], "stock_status": _stock(r["stock"]), "ship_from": r["ship_from"],
            "return_rule": r["return_rule"], "price_history": hist[-5:]}


# ----------------------------------------------------------------------------- 订单（L2 / L3）
def order_list(conn: sqlite3.Connection, ctx: ToolContext, a: OrderListArgs) -> dict:
    rows = conn.execute("SELECT order_id, created_at, status_text, total_gbp FROM orders WHERE user_id=? "
                        "ORDER BY created_at DESC LIMIT ?", (ctx.user_id, a.limit)).fetchall()
    items = {}
    for r in rows:
        items[r["order_id"]] = [x[0] for x in conn.execute(
            "SELECT title FROM order_items WHERE order_id=? ORDER BY line_no", (r["order_id"],))]
    return {"count": len(rows), "orders": [{"order_id": r["order_id"], "created_at": r["created_at"][:10],
                                            "status": r["status_text"], "total_gbp": r["total_gbp"],
                                            "items": items[r["order_id"]]} for r in rows]}


def order_get_detail(conn: sqlite3.Connection, ctx: ToolContext, a: OrderIdArgs) -> dict:
    r = conn.execute("SELECT * FROM orders WHERE order_id=?", (a.order_id,)).fetchone()
    items = conn.execute("SELECT title, category, spec, qty, unit_price_gbp, return_rule, product_id "
                         "FROM order_items WHERE order_id=? ORDER BY line_no", (a.order_id,)).fetchall()
    return {"order_id": r["order_id"], "created_at": r["created_at"], "status": r["status"],
            "status_text": r["status_text"], "shipping_method": r["shipping_method_text"],
            "shipping_fee_gbp": r["shipping_fee_gbp"], "total_gbp": r["total_gbp"], "vat_gbp": r["vat_gbp"],
            "payment_method": r["payment_method"], "est_delivery": [r["est_delivery_from"], r["est_delivery_to"]],
            "shipped_at": r["shipped_at"], "delivered_at": r["delivered_at"], "is_late": bool(r["is_late"]),
            "cancel_note": r["cancel_note"],
            "ship_to": {"city": r["ship_city"], "postcode": _postcode_outward(r["ship_postcode"])},
            "items": [dict(x) for x in items]}


def logistics_track(conn: sqlite3.Connection, ctx: ToolContext, a: OrderIdArgs) -> dict:
    r = conn.execute("SELECT * FROM logistics WHERE order_id=?", (a.order_id,)).fetchone()
    if not r:
        return {"order_id": a.order_id, "shipped": False, "events": []}
    ev = json.loads(r["events_json"])
    return {"order_id": a.order_id, "shipped": True, "carrier": r["carrier"], "tracking_no": r["tracking_no"],
            "latest": ev[-1] if ev else None, "events": ev}


def aftersale_list(conn: sqlite3.Connection, ctx: ToolContext, a: OrderIdArgs) -> dict:
    rows = conn.execute("SELECT * FROM aftersales WHERE order_id=? ORDER BY created_at", (a.order_id,)).fetchall()
    return {"order_id": a.order_id, "count": len(rows), "aftersales": [{
        "aftersale_id": r["aftersale_id"], "type": r["type_text"], "status": r["status_text"],
        "items": json.loads(r["items_json"]), "reason": r["reason"], "created_at": r["created_at"],
        "return_ship_by": r["return_ship_by"], "refund_gbp": r["refund_gbp"], "refund_method": r["refund_method"],
        "return_shipping_fee_deducted_gbp": r["return_shipping_fee_deducted_gbp"],
        "timeline": json.loads(r["timeline_json"])} for r in rows]}
