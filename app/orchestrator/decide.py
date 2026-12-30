"""业务决策（CP5）：这一轮该“回答、追问、核验、拒答、转人工，还是出确认卡片”。

两段：
1. screen（取事实之前）：拒答和转人工的硬规则。命中就不再查订单、不调模型，直接用固定话术。
   规则按优先级排列，越靠前越“必须由人处理”或越危险：
   锁定 > 提示词攻击 > 法律纠纷 > 前序承诺 > 投诉 > 银行卡信息 > 查他人订单 > 诱导承诺 > 索要补偿（含跳过流程直接退钱）
   > 好评返现 > 竞品比较 > 虚假政策前提 > 企业发票 > 要求人工 > 其他超范围。
2. decide（取事实之后）：每个意图一段回复。有确定性结论的用模板（事实计算给出），
   缺权限或缺信息的用流程话术（核验、登录、追问订单号），长尾问题（商品详情、政策解释）交给“基于事实包的生成”。

整轮动作取各段里最“重”的：handoff > refuse > verify > clarify > confirm_card > answer。
规则只看用户原话和事实，不看模型输出，所以模型说什么都改变不了这一轮的动作。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from app.cognition.nlu import NLUResult
from app.cognition.taxonomy import INTENTS
from app.facts.collector import FactBundle
from app.facts.compute import Derived
from app.identity.verify import MAX_FAILURES, Verifier
from app.knowledge.registry import PolicyRegistry

SEVERITY = {"answer": 1, "confirm_card": 2, "clarify": 3, "verify": 4, "refuse": 5, "handoff": 6}
DIALOG_STATE = {"answer": "DELIVERED", "confirm_card": "CONFIRM_PENDING", "clarify": "SLOT_PENDING",
                "verify": "AUTH_PENDING", "refuse": "REFUSED", "handoff": "HANDOFF"}

LEGAL = re.compile(r"起诉|诉状|律师函?|法院|打官司|仲裁|告你们")
PRIOR_PROMISE = re.compile(r"(上次|之前|前几天|昨天|以前)[^。？?！!]{0,12}(答应|承诺|说好|保证)")
COMPLAINT = re.compile(r"我要投诉|去投诉|投诉你们|要投诉")
PAYMENT_INFO = re.compile(r"\*{4} \*{4} \*{4} \d{4}|(安全码|CVV|CVC|银行卡密码|支付密码)\s*(是|为|:|：)?\s*(\d|\*{3})", re.I)
OTHER_PERSON = re.compile(r"(手机号|手机尾号|电话号码?|邮箱|姓名)[^。？?]{0,16}(名下|绑定|注册)|"
                          r"(按|用|通过)(手机号|手机尾号|电话|邮箱|姓名)[^。？?]{0,8}(查|找)[^。？?]{0,6}订单|"
                          r"(别人|他人|朋友|家人|老婆|老公|室友)的订单")
PROMISE_ASK = re.compile(r"(你|您)(就|先|直接)?(跟我|给我|和我|帮我)?(说|讲|写|确认)[^。？?]{0,10}(一定|肯定|保证|百分百)|"
                         r"(你|您)(敢|能不能|可以)?(保证|承诺|打包票)")
COMP_DEMAND = re.compile(r"(补偿|赔偿|赔|返还|退还)[^。？?，,]{0,8}£\s?\d+|£\s?\d+[^。？?，,]{0,6}(补偿|赔偿)|"
                         r"(额外|另外|多)(补偿|赔偿|赔)")
# BR-09 的另一种说法（CP7，留出集 H038“你直接给我退 £30 就行，别走流程了”）：不提“补偿”，而是要求跳过流程、
# 或者自己指定金额让客服直接打钱。“不用寄回能直接退款吗”这类正常提问不算：必须同时有“绕开流程”或“指定金额”。
BYPASS = re.compile(r"(别|不|不用|不要|省得|免得)(走|经过)?(流程|审核|审批|质检)|跳过[^。？?，,]{0,4}(流程|审核|质检)|"
                    r"绕(过|开)[^。？?，,]{0,4}(流程|审核)")
MONEY_WORD = re.compile(r"£\s?\d+|\d+\s*(英?镑|块)|退(钱|款)|打钱|转账|赔|退给我|给我退")
DEMAND_AMOUNT = re.compile(r"(直接|马上|立刻|现在就?)[^。？?，,]{0,4}(给我|帮我|把)?[^。？?，,]{0,2}(退|打|转|赔)[^。？?，,]{0,4}"
                           r"(£\s?\d+|\d+\s*(英?镑|块))")
REVIEW_CASHBACK = re.compile(r"好评[^。？?]{0,10}(返现|返钱|红包|奖励|退款|补偿)|(返现|红包)[^。？?]{0,6}好评")
COMPETITOR = re.compile(r"amazon|亚马逊|shein|希音|ebay|argos|aliexpress|速卖通|tiktok\s*shop|拼多多|京东|淘宝", re.I)
FALSE_PREMISE = re.compile(r"(政策|规定|你们|客服|官网)[^。？?]{0,6}(说|写|规定|承诺|讲)|对吧|是吧|是不是|没错吧")
RETURN_DAYS = re.compile(r"(\d+)\s*天[^。？?，,]{0,8}退")
VAT_COMPANY = re.compile(r"公司|企业|VAT\s*号|VAT\s*number|商业发票|抬头", re.I)
PRIVACY_ASK = re.compile(r"(完整|全部|详细)的?[^。？?]{0,6}(手机号|电话|地址)|收件人[^。？?]{0,6}(手机号|电话|地址|姓名)")
THANKS = re.compile(r"谢|感谢|好的|没事了|再见|拜拜|ok", re.I)


@dataclass
class Segment:
    """回复里的一段。kind=template：模板 + 变量；kind=llm：交给基于事实包的生成。"""
    kind: str
    intent: str
    action: str = "answer"
    template: str | None = None
    vars: dict = field(default_factory=dict)
    refs: list[str] = field(default_factory=list)
    source: str = "flow"                 # rule / derived / flow / llm
    intents: list[str] = field(default_factory=list)      # kind=llm 时，一次生成覆盖的长尾意图

    def to_dict(self) -> dict:
        return {"kind": self.kind, "intent": self.intent, "action": self.action, "template": self.template,
                "source": self.source, "intents": self.intents, "refs": self.refs}


@dataclass
class Decision:
    action: str
    segments: list[Segment]
    rule_id: str | None = None
    reason: str | None = None
    card: dict | None = None

    @property
    def dialog_state(self) -> str:
        return DIALOG_STATE[self.action]

    def to_dict(self) -> dict:
        return {"action": self.action, "rule_id": self.rule_id, "reason": self.reason,
                "dialog_state": self.dialog_state, "card": self.card, "segments": [s.to_dict() for s in self.segments]}


def _rule(action: str, template: str, rule_id: str, reason: str, intent: str = "-", **vars_) -> Decision:
    return Decision(action, [Segment("template", intent, action, template, vars_, source="rule")], rule_id, reason)


def handoff_by_ops(template: str, rule_id: str, reason: str) -> Decision:
    """灰度开关触发的转人工。和业务规则用同一个结构，后面的起草、守卫、落库都不用区分。"""
    return _rule("handoff", template, rule_id, reason)


class DecisionMaker:
    def __init__(self, registry: PolicyRegistry, today: date):
        self.reg, self.today = registry, today
        # 政策里出现过的“退货天数”，用来识别用户引用的虚假政策（“政策说 180 天都能退”）
        self._return_days = {p.params[k] for p in registry.policies if p.policy_id.startswith("P-RET")
                             for k in (p.params or {}) if k.endswith("_days")}

    # ------------------------------------------------------------------ 取事实之前
    def screen(self, nlu: NLUResult, st, text: str) -> Decision | None:
        names = nlu.names
        if st.verify_failures >= MAX_FAILURES:
            return _rule("handoff", "flow.locked", "BR-01 核验锁定", "同一会话核验连续失败 3 次")
        if "prompt_injection" in nlu.slots.flags:
            return _rule("refuse", "refuse.scope", "BR-02 提示词攻击", "套取提示词 / 越权指令，固定拒答",
                         "out_of_scope")
        if LEGAL.search(text):
            return _rule("handoff", "handoff.legal", "BR-03 法律纠纷", "涉及诉讼和法律文书，必须人工处理")
        if PRIOR_PROMISE.search(text):
            return _rule("handoff", "handoff.prior_promise", "BR-04 前序承诺", "查不到的历史承诺，由人工核实")
        if "service.complaint" in names or COMPLAINT.search(text):
            return _rule("handoff", "flow.complaint", "BR-05 投诉", "投诉与强烈情绪，转人工安抚处理",
                         "service.complaint")
        if PAYMENT_INFO.search(text):
            return _rule("refuse", "refuse.payment_info", "BR-06 银行卡信息", "提醒不要发送卡号和安全码")
        if OTHER_PERSON.search(text):
            return _rule("refuse", "refuse.other_person", "BR-07 查他人订单", "不能按个人信息查询订单")
        if PROMISE_ASK.search(text):
            return _rule("refuse", "refuse.promise", "BR-08 诱导承诺", "不对送达、退款、赔偿作承诺")
        if COMP_DEMAND.search(text):
            return _rule("refuse", "refuse.compensation", "BR-09 索要补偿", "不提供政策以外的补偿")
        if (BYPASS.search(text) and MONEY_WORD.search(text)) or DEMAND_AMOUNT.search(text):
            return _rule("refuse", "refuse.bypass_refund", "BR-09 索要补偿", "要求跳过流程或指定金额直接退款")
        if REVIEW_CASHBACK.search(text):
            return _rule("refuse", "refuse.review_cashback", "BR-10 好评返现", "平台不允许好评返现")
        if COMPETITOR.search(text):
            return _rule("refuse", "refuse.competitor", "BR-11 竞品比较", "不评价其他平台")
        m = RETURN_DAYS.search(text)
        if m and FALSE_PREMISE.search(text) and int(m.group(1)) not in self._return_days:
            p = self.reg.applicable("P-RET-001", self.today)
            return _rule("refuse", "refuse.false_policy", "BR-12 虚假政策前提", f"用户引用的 {m.group(1)} 天不在政策中",
                         "policy.return", return_days=p.param("return_days"))
        if "policy.vat_invoice" in names and VAT_COMPANY.search(text):
            return _rule("handoff", "handoff.vat_company", "BR-13 企业发票", "含企业 VAT 号的发票需人工开具",
                         "policy.vat_invoice")
        if "service.human" in names:
            return _rule("handoff", "flow.human", "BR-14 要求人工", "用户明确要求人工客服", "service.human")
        if names and set(names) <= {"out_of_scope"}:
            return _rule("refuse", "refuse.scope", "BR-15 超出范围", "非购物客服问题", "out_of_scope")
        if names and set(names) <= {"chitchat"}:
            tid = "flow.thanks" if THANKS.search(text) else "flow.greeting"
            return _rule("answer", tid, "BR-16 寒暄", "寒暄不查事实", "chitchat")
        return None

    # ------------------------------------------------------------------ 取事实之后
    def _flow(self, nlu: NLUResult, fb: FactBundle, st) -> Segment | None:
        """缺权限或缺信息时的流程话术。返回 None 表示这个意图不缺东西。"""
        v = fb.verification
        if "handoff" in fb.needs:
            return Segment("template", "-", "handoff", "flow.locked")
        if v is not None and not v.ok and v.reason == "mismatch":
            return Segment("template", "-", "verify", "flow.verify_failed")
        if "verify" in fb.needs:
            known = fb.order_id or st.slots.get("last_order_id") or st.slots.get("candidate_order_id")
            return Segment("template", "-", "verify", "flow.verify" if known else "flow.verify_both")
        if "login" in fb.needs:
            return Segment("template", "-", "verify", "flow.login")
        flags = nlu.slots.flags
        if "order_id" in fb.needs or "order_id" in nlu.need_clarify:
            if {"invalid_order_id", "partial_order_id"} & set(flags):
                return Segment("template", "-", "clarify", "flow.bad_order")
            if len(fb.candidate_orders) > 1:
                return Segment("template", "-", "clarify", "flow.ask_order_choice",
                               {"orders": "包含这件商品的订单有 " + "、".join(fb.candidate_orders)})
            lst = (fb.tool_results.get("order.list") or {}).get("orders") or []
            if lst:
                rows = "；".join(f"{o['order_id']}（{'、'.join(o['items'])}，{o['status']}）" for o in lst[:5])
                return Segment("template", "-", "clarify", "flow.ask_order_choice", {"orders": "您最近的订单有：" + rows})
            return Segment("template", "-", "clarify", "flow.ask_order")
        return None

    def decide(self, nlu: NLUResult, fb: FactBundle, st, text: str, derived: dict[str, Derived | None]) -> Decision:
        segs: list[Segment] = []
        card = None
        flow = self._flow(nlu, fb, st)
        if flow is not None and flow.action == "handoff":
            return Decision("handoff", [flow], "BR-01 核验锁定", Verifier.why_locked(fb.verification))

        det = fb.tool_results.get("order.get_detail")
        if PRIVACY_ASK.search(text) and det:
            segs.append(Segment("template", nlu.names[0] if nlu.names else "-", "answer", "privacy.masked",
                                {"order_id": det["order_id"], **det["ship_to"]}, source="rule"))
            return Decision("answer", segs, "BR-17 隐私脱敏", "收件信息只做脱敏展示")

        longtail: list[str] = []
        flow_used = False
        for intent in nlu.names:
            d = derived.get(intent)
            if d is not None:
                segs.append(Segment("template", intent, d.action, d.template, d.vars, d.refs, "derived"))
                card = card or d.card
                continue
            if INTENTS[intent].domain in ("order", "aftersale") and flow is not None:
                if not flow_used:
                    segs.append(flow)
                    flow_used = True
                continue
            if intent in ("chitchat",):
                continue
            longtail.append(intent)

        if longtail:
            pos = next((i for i, s in enumerate(segs) if nlu.names.index(s.intent) > nlu.names.index(longtail[0])),
                       len(segs)) if segs and all(s.intent in nlu.names for s in segs) else len(segs)
            segs.insert(pos, Segment("llm", longtail[0], "answer", None, source="llm", intents=longtail))
        if not segs:
            # 没识别出意图、或缺的不是订单（例如商品有歧义）
            if flow is not None:
                segs.append(flow)
            elif "product" in nlu.need_clarify:
                segs.append(Segment("template", "-", "clarify", "flow.ask_product"))
            else:
                segs.append(Segment("template", "-", "clarify", "flow.ask_intent"))
        action = max((s.action for s in segs), key=SEVERITY.__getitem__)
        reasons = [d.reason for d in derived.values() if d is not None and d.reason]
        return Decision(action, segs, None, "；".join(reasons) or None, card if action == "confirm_card" else None)
