"""事实层编排（CP4）：核验 → 按意图调用授权工具 → 按意图检索政策，产出一个“事实包”。

这里只负责“拿事实”，不负责“说话”。CP5 会把事实包交给模板和守卫；CP4 先把它作为上下文交给生成模型。

权限只在一个地方判断：工具网关。本模块不预先判断“能不能查”，而是照常发起调用，
网关拒绝时把拒绝码翻译成下一步需要用户做什么（登录、核验、补订单号）。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import date

from app.cognition.nlu import NLUResult
from app.cognition.taxonomy import INTENTS
from app.facts.match import mentioned
from app.identity.verify import Verifier, VerifyResult
from app.knowledge.retriever import PolicyRetriever, RetrievalResult
from app.tools.domain import ToolContext
from app.tools.gateway import TOOLS, ToolDenied, ToolGateway

ORDER_TOOLS = [n for n, t in TOOLS.items() if t.scope == "order"]


class _NoSpan:
    def __init__(self):
        self.output, self.attrs, self.status, self.error = None, {}, "ok", None


def _span(trace, name: str, **kw):
    return trace.span(name, **kw) if trace is not None else nullcontext(_NoSpan())


@dataclass
class FactBundle:
    tool_results: dict[str, dict] = field(default_factory=dict)     # "order.get_detail" -> 结果
    denied: list[dict] = field(default_factory=list)
    retrieval: list[RetrievalResult] = field(default_factory=list)
    verification: VerifyResult | None = None
    needs: list[str] = field(default_factory=list)                   # login / verify / order_id / handoff
    order_id: str | None = None
    ref_date: date | None = None
    category: str | None = None
    candidate_orders: list[str] = field(default_factory=list)
    calls: dict[str, dict | None] = field(default_factory=dict, repr=False)   # 本轮已调用过的“工具 + 参数”

    @property
    def policy_refs(self) -> list[str]:
        return list(dict.fromkeys(r for rr in self.retrieval for r in rr.refs))

    def need(self, x: str) -> None:
        if x not in self.needs:
            self.needs.append(x)

    def to_dict(self) -> dict:
        return {"order_id": self.order_id, "ref_date": self.ref_date.isoformat() if self.ref_date else None,
                "category": self.category, "needs": self.needs, "candidate_orders": self.candidate_orders,
                "verification": self.verification.to_dict() if self.verification else None,
                "tools": sorted(self.tool_results), "denied": self.denied, "policy_refs": self.policy_refs}


class FactCollector:
    def __init__(self, conn: sqlite3.Connection, verifier: Verifier, retriever: PolicyRetriever, today: date):
        self.conn, self.verifier, self.retriever, self.today = conn, verifier, retriever, today

    # ------------------------------------------------------------------ 核验
    def _verify(self, nlu: NLUResult, st, fb: FactBundle, trace) -> None:
        phone = nlu.slots.get("phone_last4")
        oid = nlu.slots.get("order_id") or st.slots.get("last_order_id") or st.slots.get("candidate_order_id")
        if phone and oid and not Verifier.is_verified(st, oid):
            with _span(trace, "identity.verify", input={"order_id": oid, "phone_last4": "****"}) as sp:
                fb.verification = self.verifier.verify(st, oid, phone)
                sp.output = fb.verification.to_dict()
            if fb.verification.locked:
                fb.need("handoff")

    # ------------------------------------------------------------------ 工具
    def _call(self, gw: ToolGateway, fb: FactBundle, name: str, **args) -> dict | None:
        # 一句话里有多个意图时，同一个工具 + 同样参数只调一次（例如“耳机到哪天还能退？退款多久到账？”
        # 两个意图都要订单详情）。CP5 靠网关缓存避免重复计数，但 trace 里仍会出现两次调用，这里直接复用。
        sig = name + json.dumps(args, sort_keys=True, ensure_ascii=False)
        if sig in fb.calls:
            return fb.calls[sig]
        fb.calls[sig] = None
        try:
            with _span(gw.trace, f"tool.{name}", input=args) as sp:
                try:
                    out = gw.call(name, args)
                except ToolDenied as e:
                    sp.status, sp.output = "denied", {"code": e.code}
                    raise
                sp.output = {"keys": sorted(out)[:12]}
            fb.tool_results[name] = out
            fb.calls[sig] = out
            return out
        except ToolDenied as e:
            fb.denied.append({"tool": name, "code": e.code})
            if e.code == "need_verification":
                fb.need("verify")
            elif e.code == "need_login":
                fb.need("login")
            return None

    def _products(self, gw, fb, nlu: NLUResult, text: str) -> None:
        titles = nlu.slots.get("product") or []
        res = self._call(gw, fb, "product.search", query=titles[0] if len(titles) == 1 else text)
        items = (res or {}).get("items") or []
        if items:
            det = self._call(gw, fb, "product.get_detail", product_id=items[0]["product_id"])
            if det and det.get("found"):
                fb.category = fb.category or det["category"]

    def _orders(self, gw, fb, nlu: NLUResult, st, intent: str, trace=None, text: str = "") -> None:
        oid = fb.order_id
        if not oid:
            if "order_by_product" in nlu.slots.flags and st.user_id:
                self._find_by_product(gw, fb, nlu, st)
                if fb.order_id and fb.verification is None:
                    self._verify(nlu, st, fb, trace)        # 同一句里给了手机尾号：定位到订单后立即核验
                    if "handoff" in fb.needs:
                        return
            if not fb.order_id:
                # 登录用户：先问是哪一笔（附上最近的订单供选择）；游客：请提供订单号 + 手机尾号
                if st.user_id and "invalid_order_id" in nlu.slots.flags:
                    fb.need("order_id")                 # 订单号像注入攻击：只请用户重新提供，不顺带列订单
                elif st.user_id:
                    self._offer_orders(gw, fb)
                else:
                    fb.need("verify")
                return
            oid = fb.order_id
        for tool in INTENTS[intent].tools:
            if TOOLS[tool].scope == "order":
                self._call(gw, fb, tool, order_id=oid)
        det = fb.tool_results.get("order.get_detail")
        if det and det["items"]:
            fb.ref_date = date.fromisoformat(det["created_at"][:10])
            # 多件商品的订单：按用户提到的那件取品类（决定检索哪个品类的退货条款）和商品详情（价格调整要现价）
            hit = set(mentioned(nlu.query or text, [i["title"] for i in det["items"]]))
            item = next((i for i in det["items"] if i["title"] in hit), det["items"][0])
            fb.category = item["category"]
            if intent == "aftersale.price_adjust":
                self._call(gw, fb, "product.get_detail", product_id=item["product_id"])

    def _offer_orders(self, gw, fb) -> None:
        """登录用户没说是哪一笔：查本人最近的订单列在追问里，用户回一个订单号就行。"""
        fb.need("order_id")
        if "order.list" not in fb.tool_results:
            gw.allowed.add("order.list")
            self._call(gw, fb, "order.list", limit=5)

    def _find_by_product(self, gw, fb, nlu, st) -> None:
        """登录用户没给订单号但说了商品：在本人订单里按商品找，唯一命中就作为待核验订单。"""
        res = self._call(gw, fb, "order.list", limit=20) or {}
        want = set(nlu.slots.get("product") or [])
        hits = [o["order_id"] for o in res.get("orders", []) if want & set(o["items"])]
        fb.candidate_orders = hits
        if len(hits) == 1:
            fb.order_id = hits[0]
            st.slots["candidate_order_id"] = hits[0]
            st.slots["last_order_id"] = hits[0]         # 下一轮只回尾号时，核验的是这一笔，而不是更早提到的订单

    # ------------------------------------------------------------------ 主入口
    def collect(self, nlu: NLUResult, st, text: str, trace=None) -> FactBundle:
        fb = FactBundle(ref_date=self.today, category=nlu.slots.get("category"))
        self._verify(nlu, st, fb, trace)
        if "handoff" in fb.needs:
            return fb
        fb.order_id = nlu.slots.get("order_id")
        if fb.order_id is None and fb.verification and fb.verification.ok:
            fb.order_id = fb.verification.order_id

        allowed = {t for i in nlu.names for t in INTENTS[i].tools}
        if "order_by_product" in nlu.slots.flags:
            allowed.add("order.list")               # 只用于在本人订单里按商品定位订单
        if any(i.startswith("aftersale.price_adjust") for i in nlu.names):
            allowed.add("product.get_detail")
        ctx = ToolContext(user_id=st.user_id, verified_orders=st.verified_orders, today=self.today,
                          session_id=st.session_id)
        gw = ToolGateway(self.conn, ctx, allowed, trace=trace)

        for intent in nlu.names:
            d = INTENTS[intent]
            if d.domain == "product":
                self._products(gw, fb, nlu, text)
            elif intent == "order.list":
                self._call(gw, fb, "order.list")
            elif d.domain in ("order", "aftersale") and ("order_id" in d.slots or fb.order_id):
                self._orders(gw, fb, nlu, st, intent, trace, text)
            elif intent == "aftersale.return_apply" and st.user_id:
                self._offer_orders(gw, fb)              # 登录用户说“我要退货”：先问退哪一笔
        # 实体补全：没有具体订单、提到了商品、但意图不是商品类（如“围巾的价格含 VAT 吗”），也带上商品的公开信息
        if nlu.slots.get("product") and not fb.order_id and "product.search" not in fb.tool_results \
                and not any(INTENTS[i].domain == "product" for i in nlu.names):
            gw.allowed |= {"product.search", "product.get_detail"}
            self._products(gw, fb, nlu, text)

        # 政策检索：每个声明了政策域的意图各检索一次，查询用该意图所在的子句
        for h in nlu.intents:
            d = INTENTS[h.intent]
            if not d.policies:
                continue
            case = d.domain in ("order", "aftersale") and "order.get_detail" in fb.tool_results
            on = fb.ref_date if case else self.today
            q = h.clause or nlu.query or text
            with _span(trace, "knowledge.retrieve", input={"query": q, "on": on.isoformat(), "intent": h.intent,
                                                          "category": fb.category}) as sp:
                res = self.retriever.search(q, on=on, intents=[h.intent], category=fb.category, k=3)
                sp.output = res.to_dict()
                if res.degraded:
                    sp.status = "degraded"
            fb.retrieval.append(res)
            if trace is not None:
                trace.summary["retrieval"].append({"intent": h.intent, **res.to_dict()})
        return fb
