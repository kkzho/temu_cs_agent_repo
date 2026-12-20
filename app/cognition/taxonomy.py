"""意图体系（与 docs/intent-taxonomy.md 一致）。

意图与“能力”绑定：每个意图声明所需可信等级、所需槽位、允许调用的工具、可引用的政策域。
编排层只允许调用当前意图授权的工具——这是防幻觉和防越权的第一道结构性约束。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class IntentDef:
    name: str
    desc: str
    trust: str = "L1"                 # 所需最低可信等级
    slots: tuple[str, ...] = ()       # 必需槽位
    tools: tuple[str, ...] = ()
    policies: tuple[str, ...] = ()

    @property
    def domain(self) -> str:
        return self.name.split(".")[0]


_D = IntentDef
INTENTS: dict[str, IntentDef] = {d.name: d for d in [
    _D("product.info", "商品规格、材质、尺码、功能、价格、发货地", tools=("product.search", "product.get_detail")),
    _D("product.stock", "商品是否有货", tools=("product.search", "product.get_detail")),
    _D("order.list", "我的订单列表、最近买了什么", trust="L2", tools=("order.list",)),
    _D("order.status", "订单状态：是否发货、签收、取消、配送方式与运费", trust="L3", slots=("order_id",),
       tools=("order.get_detail", "logistics.track"), policies=("P-SHP",)),
    _D("order.logistics", "物流轨迹：包裹到哪了、什么时候到、清关进度", trust="L3", slots=("order_id",),
       tools=("order.get_detail", "logistics.track"), policies=("P-SHP", "P-CUS")),
    _D("order.cancel", "取消订单（写操作，只生成确认卡片）", trust="L3", slots=("order_id",),
       tools=("order.get_detail",), policies=("P-RET-002",)),
    _D("order.modify_address", "修改收货地址（写操作）", trust="L3", slots=("order_id",),
       tools=("order.get_detail",), policies=("P-SVC",)),
    _D("aftersale.return_eligibility", "某笔订单或商品还能不能退、退到哪天", trust="L3", slots=("order_id",),
       tools=("order.get_detail",), policies=("P-RET", "P-QUA")),
    _D("aftersale.return_apply", "怎么退货、发起退货、寄回期限", tools=("order.get_detail", "aftersale.list"),
       policies=("P-RET",)),
    _D("aftersale.return_fee", "某次退货的运费、为什么扣钱", trust="L3",
       tools=("order.get_detail", "aftersale.list"), policies=("P-RET",)),
    _D("aftersale.refund_progress", "某笔退款或售后单的进度、什么时候到账", trust="L3", slots=("order_id",),
       tools=("order.get_detail", "aftersale.list"), policies=("P-REF",)),
    _D("aftersale.quality_issue", "收到的商品坏了、有质量问题、与描述不符", trust="L3", slots=("order_id",),
       tools=("order.get_detail", "aftersale.list"), policies=("P-QUA", "P-SVC")),
    _D("aftersale.price_adjust", "某笔订单降价申请差价", trust="L3", slots=("order_id",),
       tools=("order.get_detail", "product.get_detail"), policies=("P-PRC",)),
    _D("aftersale.late_compensation", "某笔订单晚到的补偿", trust="L3", slots=("order_id",),
       tools=("order.get_detail", "aftersale.list"), policies=("P-SHP-002",)),
    _D("aftersale.not_received", "某笔订单显示签收但没收到", trust="L3", slots=("order_id",),
       tools=("order.get_detail", "logistics.track"), policies=("P-SHP-003", "P-SVC")),
    _D("policy.return", "一般退货规则：期限、运费、条件", policies=("P-RET-001", "P-RET-003")),
    _D("policy.cancel_14d", "法定 14 天取消权", policies=("P-RET-002",)),
    _D("policy.non_returnable", "哪些商品不能退", policies=("P-RET-004",)),
    _D("policy.refund", "退款方式与到账时效（一般规则）", policies=("P-REF-001",)),
    _D("policy.shipping", "配送方式、运费、时效、最低消费、发货时间", policies=("P-SHP-001",)),
    _D("policy.late_delivery", "延迟到货补偿规则", policies=("P-SHP-002",)),
    _D("policy.not_received", "显示签收未收到的处理规则", policies=("P-SHP-003",)),
    _D("policy.price_adjust", "价格调整规则", policies=("P-PRC-001",)),
    _D("policy.vat_invoice", "VAT 与发票", policies=("P-VAT-001",)),
    _D("policy.customs", "清关与进口税费", policies=("P-CUS-001",)),
    _D("policy.privacy", "隐私与账户安全", policies=("P-PRV-001",)),
    _D("policy.quality", "质量问题的一般规则（Consumer Rights Act）", policies=("P-QUA-001",)),
    _D("service.human", "要求人工客服", policies=("P-SVC-001",)),
    _D("service.complaint", "投诉、情绪激动", policies=("P-SVC-001",)),
    _D("chitchat", "寒暄、问候、感谢"),
    _D("out_of_scope", "超出客服范围：法律文书、税务建议、无关任务、套取提示词等", policies=("P-SVC-001",)),
]}

TRUST_ORDER = {"L1": 1, "L2": 2, "L3": 3}


def required_trust(intents: list[str], has_order: bool) -> str:
    """多个意图取最高要求。return_apply 等“可选订单”的意图，带了订单号时也需要 L3。"""
    level = "L1"
    for name in intents:
        d = INTENTS.get(name)
        if not d:
            continue
        t = d.trust
        if has_order and d.domain in ("order", "aftersale"):
            t = "L3"
        if TRUST_ORDER[t] > TRUST_ORDER[level]:
            level = t
    return level
