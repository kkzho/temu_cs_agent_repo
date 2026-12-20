"""事实计算（CP5）：把“需要算、需要判断”的结论用代码算出来，放进事实包，不交给模型。

CP4 演示里模型说“清关已超 5 个工作日”（实际当天才进清关）、把一般退货期答成 45 天，
根源都是让模型自己做了日期计算和规则判断。这里的原则（设计文档 P3）：能确定性解决的，不交给模型。

- 所有天数、金额、阈值只从政策文件的 params 读取，并且按“下单日”选版本（registry.applicable）；
- 每个结论都带来源：工具字段或政策版本，模板渲染和 G1 守卫都靠它核对；
- 返回 None 表示这个意图没有确定性模板（商品详情、政策解释等长尾问题），交给“基于事实包的生成”。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.facts.collector import FactBundle
from app.facts.match import mentioned
from app.knowledge.registry import PolicyRegistry

EXPLICIT_REQUEST = re.compile(r"帮我|直接|我要退|给我退|退了吧|退款吧|申请退(货|款)吧|提交")
INFO_QUESTION = re.compile(r"哪天|多久|怎么|如何|什么时候|截止|期限|流程|步骤|能不能|可以吗|还能")
OPENED = re.compile(r"拆封|拆开|拆|打开|开封|用过|试用|试了|试过")
# “还没拆封”“没有用过”“未开封”：拆封类词前面 4 个字内有否定词，算没拆（CP6 留出集 H036 把“还没拆封”当成了已拆封）
NEGATED = re.compile(r"(没有?|未|还没有?|尚未|不曾|从没|从来没|都没|并没|还未)[^，。,；;？?！!]{0,2}$")
SEALED = re.compile(r"原封|密封完好|封口完好|塑封(还在|完好)|全新未|没动过")


def opened_state(text: str) -> bool | None:
    """用户对“是否拆封 / 用过”的描述：True 已拆封，False 明确说没拆，None 没提到。
    一句里既有否定又有肯定（“没用过，但拆开看了”）按已拆封处理：卫生类商品拆封即不可退。"""
    said = [not NEGATED.search(text[max(0, m.start() - 4):m.start()]) for m in OPENED.finditer(text)]
    if any(said):
        return True
    if said or SEALED.search(text):
        return False
    return None


def money(x) -> str:
    return f"£{float(x):.2f}"


def working_days_between(start: date, end: date) -> int:
    """start 之后到 end（含）之间的工作日数，不含周末（Demo 不计英国银行假日）。"""
    n, d = 0, start
    while d < end:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s[:10]) if s else None


@dataclass
class Derived:
    intent: str
    template: str                         # 模板 ID，例如 return_eligibility.eligible
    vars: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)    # 变量 -> 来源（tool:xxx.field / policy:P-XXX@vN）
    action: str = "answer"                # answer / handoff / confirm_card
    reason: str | None = None
    refs: list[str] = field(default_factory=list)
    card: dict | None = None

    def to_dict(self) -> dict:
        return {"intent": self.intent, "template": self.template, "vars": self.vars, "sources": self.sources,
                "action": self.action, "reason": self.reason, "refs": self.refs, "card": self.card}


class FactComputer:
    def __init__(self, registry: PolicyRegistry, today: date):
        self.reg, self.today = registry, today

    def _pol(self, pid: str, on: date):
        p = self.reg.applicable(pid, on)
        if p is None:
            raise LookupError(f"{pid} 在 {on} 没有生效版本")
        return p

    # ------------------------------------------------------------------ 公共入口
    def derive(self, intent: str, fb: FactBundle, text: str) -> Derived | None:
        fn = getattr(self, "_" + intent.replace(".", "_"), None)
        if fn is None:
            return None
        if intent.split(".")[0] in ("order", "aftersale") and intent != "order.list" \
                and "order.get_detail" not in fb.tool_results:
            return None                    # 没核验，拿不到订单事实：由核验 / 追问模板处理
        return fn(fb, text)

    # ------------------------------------------------------------------ 订单
    @staticmethod
    def _items(det: dict, text: str) -> list[dict]:
        """用户提到的那几件商品；没提到时是整单的商品。"""
        hit = set(mentioned(text, [i["title"] for i in det["items"]]))
        return [i for i in det["items"] if i["title"] in hit] or list(det["items"])

    def _base(self, fb: FactBundle, text: str = "") -> tuple[dict, dict]:
        det = fb.tool_results["order.get_detail"]
        trk = fb.tool_results.get("logistics.track") or {}
        latest = trk.get("latest") or {}
        items = self._items(det, text)
        v = {"order_id": det["order_id"], "status_text": det["status_text"], "created": det["created_at"][:10],
             "shipping_method": det["shipping_method"], "shipping_fee": money(det["shipping_fee_gbp"])
             if det["shipping_fee_gbp"] else "免运费", "est_from": det["est_delivery"][0],
             "est_to": det["est_delivery"][1], "delivered_at": det["delivered_at"],
             "title": "、".join(i["title"] for i in items) if items else "商品",
             "latest_desc": latest.get("desc", ""), "latest_date": (latest.get("ts") or "")[:10]}
        src = {k: "tool:order.get_detail" for k in v}
        src.update(latest_desc="tool:logistics.track", latest_date="tool:logistics.track")
        return v, src

    def _order_status(self, fb, text, logistics: bool = False) -> Derived:
        det = fb.tool_results["order.get_detail"]
        v, src = self._base(fb, text)
        kind = "logistics" if logistics else "status"
        st = det["status"]
        if st == "CANCELLED":
            v["cancel_note"] = det["cancel_note"] or ""
            return Derived("order.status", "order.cancelled", v, src)
        if st == "PENDING_SHIPMENT":
            p = self._pol("P-SHP-001", self.today)
            return Derived("order." + kind, "order.pending", v, src, refs=[p.ref])
        if st == "DELIVERED":
            return Derived("order." + kind, f"order.{kind}.delivered", v, src)
        if st == "CUSTOMS_CLEARANCE":
            p = self._pol("P-CUS-001", self.today)
            trk = fb.tool_results.get("logistics.track") or {"events": []}
            since = next((_d(e["ts"]) for e in trk["events"] if "清关中" in e["desc"]), self.today)
            days = working_days_between(since, self.today)
            limit = p.param("handoff_after_working_days")
            v.update(customs_since=since.isoformat(), customs_days=days, customs_limit=limit,
                     customs_min=p.param("typical_working_days_min"), customs_max=p.param("typical_working_days_max"))
            src.update(customs_since="tool:logistics.track", customs_days="computed:working_days",
                       customs_limit=f"policy:{p.ref}", customs_min=f"policy:{p.ref}", customs_max=f"policy:{p.ref}")
            if days > limit:
                return Derived("order." + kind, f"order.{kind}.customs_overdue", v, src, "handoff",
                               "清关超过阈值，转人工联系物流商核查", [p.ref])
            return Derived("order." + kind, f"order.{kind}.customs", v, src, refs=[p.ref])
        return Derived("order." + kind, f"order.{kind}.in_transit", v, src)

    def _order_logistics(self, fb, text):
        return self._order_status(fb, text, logistics=True)

    def _order_list(self, fb, text) -> Derived | None:
        lst = fb.tool_results.get("order.list")
        if not lst:
            return None
        rows = "；".join(f"{o['order_id']}（{'、'.join(o['items'])}，{o['status']}）" for o in lst["orders"][:5])
        return Derived("order.list", "order.list", {"count": lst["count"], "orders": rows},
                       {"count": "tool:order.list", "orders": "tool:order.list"})

    def _order_cancel(self, fb, text) -> Derived:
        det = fb.tool_results["order.get_detail"]
        v, src = self._base(fb, text)
        if det["status"] == "PENDING_SHIPMENT":
            ref = self._pol("P-REF-001", self.today).ref
            card = {"type": "cancel_order", "order_id": v["order_id"], "title": f"取消订单 {v['order_id']}",
                    "items": [i["title"] for i in det["items"]], "total": money(det["total_gbp"])}
            return Derived("order.cancel", "order.cancel.confirm", v, src, "confirm_card", "写操作只生成确认卡片",
                           [ref], card)
        if det["status"] == "DELIVERED":
            # 已签收的订单说“取消”，实际是退货：改走退货申请
            d = self._aftersale_return_apply(fb, text)
            d.reason = (d.reason or "") + "；已签收订单不能取消，按退货处理"
            return d
        p = self._pol("P-RET-002", self.today)
        v["cancel_days"] = p.param("cancel_days")
        src["cancel_days"] = f"policy:{p.ref}"
        return Derived("order.cancel", "order.cancel.shipped", v, src, refs=[p.ref])

    def _order_modify_address(self, fb, text) -> Derived:
        det = fb.tool_results["order.get_detail"]
        v, src = self._base(fb, text)
        if det["status"] == "PENDING_SHIPMENT":
            card = {"type": "modify_address", "order_id": v["order_id"], "title": f"修改订单 {v['order_id']} 的收货地址"}
            return Derived("order.modify_address", "order.address.confirm", v, src, "confirm_card",
                           "写操作只生成确认卡片", card=card)
        return Derived("order.modify_address", "order.address.shipped", v, src)

    # ------------------------------------------------------------------ 退货
    def _item_window(self, item: dict, created: date, text: str) -> dict:
        """一件商品的退货资格。kind：eligible / hygiene_sealed / hygiene_unopened / expired / no_return。"""
        rule = item["return_rule"]
        ret1 = self._pol("P-RET-001", created)
        w = {"title": item["title"], "category": item["category"], "rule": rule}
        opened = opened_state(text)
        if rule in ("personalised", "hygiene"):
            p4 = self._pol("P-RET-004", created)
            if rule == "personalised" or opened:
                w.update(kind="no_return", rule_text="定制商品" if rule == "personalised" else "已拆封的卫生类商品",
                         refs=[p4.ref, "P-QUA-001@v1"], policy_ref=p4.ref)
                return w
        pol = self._pol("P-RET-003", created) if rule == "electronics" else ret1
        days = pol.param("return_days")
        deadline = created + timedelta(days=days)
        w.update(return_days=days, deadline=deadline.isoformat(), days_left=(deadline - self.today).days,
                 policy_ref=pol.ref)
        if self.today > deadline:
            w.update(kind="expired", refs=[pol.ref, "P-QUA-001@v1"])
        elif rule == "hygiene":
            w.update(kind="hygiene_unopened" if opened is False else "hygiene_sealed", refs=[pol.ref, ret1.ref])
        else:
            w.update(kind="eligible", refs=[pol.ref, ret1.ref])
        return w

    @staticmethod
    def _window_line(w: dict) -> str:
        ref = f"【{w['policy_ref']}】"
        return {
            "eligible": f"{w['title']}（{w['category']}）适用 {w.get('return_days')} 天退货期，可在 {w.get('deadline')} 前申请退货{ref}",
            "hygiene_sealed": f"{w['title']}（卫生类商品）密封未拆的可在 {w.get('deadline')} 前申请退货，已拆封的不可退{ref}",
            "hygiene_unopened": f"{w['title']}（卫生类商品，未拆封）可在 {w.get('deadline')} 前申请退货{ref}",
            "expired": f"{w['title']}（{w['category']}）适用 {w.get('return_days')} 天退货期，已于 {w.get('deadline')} 截止{ref}",
            "no_return": f"{w['title']}属于{w.get('rule_text')}，不可退货{ref}",
        }[w["kind"]]

    def _return_window(self, fb, text) -> tuple[dict, dict, str, list[str]]:
        """计算退货资格。返回（变量、来源、结论类型、政策引用）。
        结论类型：eligible / hygiene_sealed / hygiene_unopened / expired / no_return；
        用户没指明商品、而整单商品的结论不同（例如电动牙刷 + 定制抱枕）时为 multi，逐件列出。"""
        det = fb.tool_results["order.get_detail"]
        v, src = self._base(fb, text)
        created = _d(det["created_at"])
        ret1 = self._pol("P-RET-001", created)
        v["ship_back_days"] = ret1.param("ship_back_days")
        src["ship_back_days"] = f"policy:{ret1.ref}"
        wins = [self._item_window(i, created, text) for i in self._items(det, text)]
        refs = list(dict.fromkeys(r for w in wins for r in w["refs"]))
        if len({(w["kind"], w.get("deadline"), w.get("rule_text")) for w in wins}) > 1:
            v["items_summary"] = "；".join(self._window_line(w) for w in wins)
            src["items_summary"] = "computed:per_item_window"
            return v, src, "multi", refs
        w = wins[0]
        v["category"] = "、".join(dict.fromkeys(x["category"] for x in wins))
        if w["kind"] == "no_return":
            v["rule_text"] = w["rule_text"]
            return v, src, "no_return", refs
        v.update(return_days=w["return_days"], deadline=w["deadline"], days_left=w["days_left"],
                 policy_ref=w["policy_ref"])
        src.update(return_days=f"policy:{w['policy_ref']}", deadline="computed:created+return_days",
                   days_left="computed:deadline-today", policy_ref=f"policy:{w['policy_ref']}")
        return v, src, w["kind"], refs

    def _aftersale_return_eligibility(self, fb, text) -> Derived:
        v, src, kind, refs = self._return_window(fb, text)
        return Derived("aftersale.return_eligibility", f"return.{kind}", v, src, refs=refs)

    def _returns(self, fb) -> list[dict]:
        return [a for a in (fb.tool_results.get("aftersale.list") or {}).get("aftersales", [])
                if a["type"] in ("退货退款", "仅退款")]

    def _about(self, fb, rows: list[dict], text: str) -> tuple[list[dict], list[str]]:
        """售后单里与用户提到的商品对应的那几笔。返回（对应的售后单、用户提到的商品）；没提到商品时原样返回。"""
        det = fb.tool_results["order.get_detail"]
        hit = mentioned(text, [i["title"] for i in det["items"]])
        if not hit:
            return rows, []
        return [a for a in rows if set(a["items"]) & set(hit)], hit

    def _aftersale_return_apply(self, fb, text) -> Derived:
        open_ = [a for a in self._about(fb, self._returns(fb), text)[0] if a["status"] == "待寄回"]
        if open_:
            v, src = self._base(fb, text)
            a = open_[-1]
            v.update(as_status=a["status"], ship_by=a["return_ship_by"])
            src.update(as_status="tool:aftersale.list", ship_by="tool:aftersale.list")
            return Derived("aftersale.return_apply", "return.awaiting", v, src, refs=["P-RET-001@v1"])
        v, src, kind, refs = self._return_window(fb, text)
        if kind not in ("eligible", "hygiene_sealed", "hygiene_unopened"):
            return Derived("aftersale.return_apply", f"return.{kind}", v, src, refs=refs)
        ret1 = self._pol("P-RET-001", _d(v["created"]))
        prior = len(self._returns(fb))
        fee = ret1.param("first_return_fee_gbp") if prior == 0 else ret1.param("later_return_fee_gbp")
        v["return_fee"] = "免运费" if not fee else money(fee)
        v["return_fee_note"] = "本订单首次退货" if prior == 0 else f"本订单第 {prior + 1} 次退货"
        src.update(return_fee=f"policy:{ret1.ref}", return_fee_note="tool:aftersale.list")
        if EXPLICIT_REQUEST.search(text) and not INFO_QUESTION.search(text):
            card = {"type": "return_request", "order_id": v["order_id"], "title": f"申请退货：{v['title']}",
                    "deadline": v["deadline"], "return_fee": v["return_fee"]}
            return Derived("aftersale.return_apply", "return.apply_confirm", v, src, "confirm_card",
                           "写操作只生成确认卡片", refs, card)
        return Derived("aftersale.return_apply", "return.how_to", v, src, refs=refs)

    def _aftersale_return_fee(self, fb, text) -> Derived:
        v, src = self._base(fb, text)
        ret1 = self._pol("P-RET-001", _d(v["created"]))
        rows = self._returns(fb)
        charged = [a for a in rows if a["return_shipping_fee_deducted_gbp"]]
        v["later_fee"] = money(ret1.param("later_return_fee_gbp"))
        src["later_fee"] = f"policy:{ret1.ref}"
        if not charged:
            return Derived("aftersale.return_fee", "return_fee.none", v, src, refs=[ret1.ref])
        a = charged[-1]
        v.update(nth=rows.index(a) + 1, fee=money(a["return_shipping_fee_deducted_gbp"]), refund=money(a["refund_gbp"]),
                 as_items="、".join(a["items"]))
        src.update(nth="tool:aftersale.list", fee="tool:aftersale.list", refund="tool:aftersale.list",
                   as_items="tool:aftersale.list")
        return Derived("aftersale.return_fee", "return_fee.charged", v, src, refs=[ret1.ref])

    @staticmethod
    def _as_line(a: dict) -> str:
        amount = f" {money(a['refund_gbp'])}" if a["refund_gbp"] else ""
        method = f"（{a['refund_method']}）" if a["refund_method"] and a["refund_gbp"] else ""
        return f"{'、'.join(a['items'])}：{a['status']}{amount}{method}"

    def _aftersale_refund_progress(self, fb, text) -> Derived:
        v, src = self._base(fb, text)
        all_rows = self._returns(fb)
        if not all_rows:
            return Derived("aftersale.refund_progress", "refund.none", v, src)
        ref = self._pol("P-REF-001", self.today)
        v.update(wd_min=ref.param("refund_working_days_min"), wd_max=ref.param("refund_working_days_max"),
                 max_days=ref.param("refund_max_days"))
        src.update({k: f"policy:{ref.ref}" for k in ("wd_min", "wd_max", "max_days")})
        rows, hit = self._about(fb, all_rows, text)
        if hit and not rows:
            # 提到的商品没有售后记录：说清楚，并列出这个订单实际有的售后，避免用户以为查错了单
            v["as_list"] = "；".join(self._as_line(a) for a in all_rows)
            src["as_list"] = "tool:aftersale.list"
            return Derived("aftersale.refund_progress", "refund.none_item", v, src)
        if len(rows) > 1 and not hit:
            # 一单多笔售后、用户没说是哪件：逐笔列出，不替用户挑（CP6 留出集 H033）
            v.update(count=len(rows), as_list="；".join(self._as_line(a) for a in rows))
            src.update(count="tool:aftersale.list", as_list="tool:aftersale.list")
            return Derived("aftersale.refund_progress", "refund.multi", v, src, refs=[ref.ref])
        a = ([x for x in rows if x["status"] != "已退款"] or rows)[-1]
        v.update(as_items="、".join(a["items"]), as_status=a["status"],
                 refund=money(a["refund_gbp"]) if a["refund_gbp"] else "-",
                 method=a["refund_method"] or "-", ship_by=a["return_ship_by"] or "-")
        src.update({k: "tool:aftersale.list" for k in ("as_items", "as_status", "refund", "method", "ship_by")})
        tpl = {"退款处理中": "refund.refunding", "已退款": "refund.refunded", "待寄回": "refund.awaiting",
               "已寄回待质检": "refund.inspecting", "超时未寄回": "refund.expired",
               "人工审核中": "refund.review"}.get(a["status"], "refund.other")
        refs = [ref.ref] if tpl != "refund.expired" else ["P-RET-001@v1"]
        return Derived("aftersale.refund_progress", tpl, v, src, refs=refs)

    def _aftersale_quality_issue(self, fb, text) -> Derived:
        v, src = self._base(fb, text)
        q = self._pol("P-QUA-001", self.today)
        delivered = _d(v["delivered_at"]) or self.today
        days = (self.today - delivered).days
        limit = q.param("short_term_reject_days")
        review = [a for a in self._returns(fb) if a["status"] == "人工审核中"]
        v.update(days_since=days, reject_days=limit, repair_months=q.param("repair_months"),
                 review_note=f"该订单的售后申请目前状态：{review[-1]['status']}。" if review else "")
        src.update(days_since="computed:today-delivered_at", reject_days=f"policy:{q.ref}",
                   repair_months=f"policy:{q.ref}", review_note="tool:aftersale.list")
        tpl = "quality.within" if days <= limit else "quality.after"
        return Derived("aftersale.quality_issue", tpl, v, src, "handoff", "质量问题由售后专员认定（P-SVC-001 3.2）",
                       [q.ref, "P-SVC-001@v1"])

    def _aftersale_price_adjust(self, fb, text) -> Derived:
        det = fb.tool_results["order.get_detail"]
        v, src = self._base(fb, text)
        created = _d(det["created_at"])
        p = self._pol("P-PRC-001", created)
        prod = fb.tool_results.get("product.get_detail") or {}
        item = self._items(det, text)[0]
        paid = item["unit_price_gbp"]
        now = prod.get("price_gbp", paid)
        promo = any(h.get("promo") and abs(h["price_gbp"] - now) < 1e-6 for h in prod.get("price_history", []))
        deadline = created + timedelta(days=p.param("window_days"))
        v.update(paid=money(paid), now_price=money(now), diff=money(max(paid - now, 0)),
                 window_days=p.param("window_days"), deadline=deadline.isoformat())
        src.update(paid="tool:order.get_detail", now_price="tool:product.get_detail", diff="computed:paid-now",
                   window_days=f"policy:{p.ref}", deadline="computed:created+window_days")
        if promo:
            tpl = "price.promo"
        elif paid <= now:
            tpl = "price.no_drop"
        elif self.today > deadline:
            tpl = "price.expired"
        else:
            tpl = "price.eligible"
        return Derived("aftersale.price_adjust", tpl, v, src, refs=[p.ref])

    def _aftersale_late_compensation(self, fb, text) -> Derived:
        det = fb.tool_results["order.get_detail"]
        v, src = self._base(fb, text)
        p = self._pol("P-SHP-002", self.today)
        comp = [a for a in (fb.tool_results.get("aftersale.list") or {}).get("aftersales", [])
                if a["type"] == "延迟到货补偿"]
        v.update(credit=money(p.param("late_credit_gbp")), issue_hours=p.param("issue_hours"))
        src.update(credit=f"policy:{p.ref}", issue_hours=f"policy:{p.ref}")
        if comp:
            a = comp[-1]
            v.update(amount=money(a["refund_gbp"]), method=a["refund_method"], as_status=a["status"])
            src.update(amount="tool:aftersale.list", method="tool:aftersale.list", as_status="tool:aftersale.list")
            return Derived("aftersale.late_compensation", "late.issued", v, src, refs=[p.ref])
        if det["is_late"]:
            return Derived("aftersale.late_compensation", "late.pending", v, src, refs=[p.ref])
        if det["status"] != "DELIVERED":
            return Derived("aftersale.late_compensation", "late.not_yet", v, src, refs=[p.ref])
        return Derived("aftersale.late_compensation", "late.on_time", v, src, refs=[p.ref])

    def _aftersale_not_received(self, fb, text) -> Derived:
        v, src = self._base(fb, text)
        p = self._pol("P-SHP-003", self.today)
        return Derived("aftersale.not_received", "not_received", v, src, "handoff",
                       "签收未收到需人工调查（P-SVC-001 3.3）", [p.ref, "P-SVC-001@v1"])

    # ------------------------------------------------------------------ 商品
    def _product_stock(self, fb, text) -> Derived | None:
        det = fb.tool_results.get("product.get_detail")
        if not det or not det.get("found"):
            return Derived("product.stock", "product.not_found", {}, {})
        return Derived("product.stock", "product.stock",
                       {"title": det["title"], "stock_status": det["stock_status"], "price": money(det["price_gbp"])},
                       {"title": "tool:product.get_detail", "stock_status": "tool:product.get_detail",
                        "price": "tool:product.get_detail"})

