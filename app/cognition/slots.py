"""槽位抽取：确定性规则优先，强类型、带来源。

设计文档 3.2 节：order_id 只能来自用户输入或会话上下文；模型给出的槽位必须通过格式和来源校验，
不允许从文本里“推断”出订单号或天数。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

ORDER_ID = re.compile(r"PO-086-\d{11}")
ORDER_LIKE = re.compile(r"PO[- ]?\d[0-9A-Za-z'\"=\- ]{2,}", re.I)
PHONE_LAST4 = re.compile(r"(?:尾号|后四位|后4位|末四位)\s*(?:是|为|:|：)?\s*(\d{4})(?!\d)")
DATE_CN = re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[号日]?")
MONEY = re.compile(r"£\s?\d+(?:\.\d{1,2})?")
COREF = re.compile(r"那个|这个|那件|这件|这单|那单|上一单|刚才|它|那笔|这笔|那双|这双")

# 商品口语简称 → 商品标题（同一简称对应多个商品时视为歧义，交给澄清）
PRODUCT_ALIASES: dict[str, list[str]] = {
    "羽绒服": ["男士加厚连帽羽绒服"], "外套": ["男士加厚连帽羽绒服"], "牛仔裤": ["女士高腰直筒牛仔裤"],
    "跑步鞋": ["男士轻量跑步鞋"], "运动鞋": ["男士轻量跑步鞋"], "围巾": ["羊毛混纺围巾"], "双肩包": ["大容量通勤双肩包"],
    "背包": ["大容量通勤双肩包"], "开衫": ["女士针织开衫"], "雪地靴": ["儿童防水雪地靴"], "毛毯": ["加厚珊瑚绒毛毯"],
    "保温杯": ["不锈钢真空保温杯"], "收纳箱": ["可折叠收纳箱 3 件套"], "床头灯": ["LED 暖光床头灯"],
    "地垫": ["防滑浴室地垫"], "铲勺": ["厨房硅胶铲勺 8 件套"], "窗帘": ["遮光窗帘一对"], "加湿器": ["香薰加湿器"],
    "耳机": ["主动降噪蓝牙耳机"], "手表": ["智能运动手表"], "充电宝": ["20000mAh 快充充电宝"],
    "充电器": ["65W 氮化镓充电器"], "音箱": ["便携蓝牙音箱"], "摄像头": ["1080P 无线监控摄像头"],
    "键盘": ["机械键盘 87 键"], "吹风机": ["负离子吹风机"], "冰箱": ["迷你桌面冰箱"], "洗碗机": ["台式洗碗机"],
    "口红": ["哑光口红套装"], "面霜": ["保湿面霜"], "牙刷": ["电动牙刷"], "化妆棉": ["一次性化妆棉 200 片"],
    "积木": ["儿童益智积木 300 块"], "遥控车": ["遥控越野车"], "越野车": ["遥控越野车"], "围兜": ["婴儿硅胶围兜 2 件装"],
    "玩偶": ["毛绒玩偶抱枕"], "画板": ["磁力画板"], "瑜伽垫": ["瑜伽垫 10mm"], "哑铃": ["可调节哑铃一对"],
    "登山杖": ["户外徒步登山杖"], "车灯": ["自行车 LED 车灯套装"], "折叠椅": ["露营折叠椅"], "跳绳": ["跳绳 计数款"],
    "钥匙扣": ["刻字不锈钢钥匙扣"], "抱枕": ["毛绒玩偶抱枕", "定制照片抱枕"], "名牌": ["定制宠物名牌"],
    "保暖内衣": ["男士保暖内衣套装"], "喂食器": ["宠物自动喂食器"], "手机支架": ["车载手机支架"], "鼠标": ["无线鼠标"],
    "灯串": ["圣诞树装饰灯串"], "午餐盒": ["儿童保温午餐盒"], "护膝": ["加热护膝"],
}
CATEGORIES = ("服装鞋包", "家居生活", "电子产品", "大家电", "美妆个护", "玩具母婴", "运动户外", "定制商品")


@dataclass
class Slot:
    value: object
    source: str                     # user=本轮输入，context=会话上下文（指代消解），llm=模型抽取且已校验
    raw: str | None = None


@dataclass
class SlotResult:
    slots: dict[str, Slot] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)      # invalid_order_id / partial_order_id / ambiguous_product / coref

    def get(self, k):
        s = self.slots.get(k)
        return s.value if s else None

    def to_dict(self) -> dict:
        return {k: {"value": v.value, "source": v.source} for k, v in self.slots.items()}


def _titles(product_titles: list[str] | None) -> list[str]:
    return product_titles or []


def extract(text: str, today: date, product_titles: list[str] | None = None) -> SlotResult:
    r = SlotResult()
    ids = ORDER_ID.findall(text)
    if ids:
        r.slots["order_id"] = Slot(ids[0], "user")
        if len(set(ids)) > 1:
            r.slots["order_ids"] = Slot(sorted(set(ids)), "user")
    else:
        m = ORDER_LIKE.search(text)
        if m:
            raw = m.group(0).strip()
            # 含引号、等号等字符的“订单号”按非法输入处理，绝不拼进查询
            r.flags.append("invalid_order_id" if re.search(r"['\"=;]|--|\bOR\b", raw, re.I) else "partial_order_id")
            r.slots["order_id_raw"] = Slot(raw[:40], "user")
    m = PHONE_LAST4.search(text)
    if m:
        r.slots["phone_last4"] = Slot(m.group(1), "user")
    # 商品：先匹配完整标题，再匹配口语简称
    for t in _titles(product_titles):
        if t in text:
            r.slots["product"] = Slot([t], "user", t)
            break
    if "product" not in r.slots:
        for alias in sorted(PRODUCT_ALIASES, key=len, reverse=True):
            if alias in text:
                cands = PRODUCT_ALIASES[alias]
                r.slots["product"] = Slot(cands, "user", alias)
                if len(cands) > 1:
                    r.flags.append("ambiguous_product")
                break
    for c in CATEGORIES:
        if c in text or (c == "电子产品" and "电子" in text):
            r.slots["category"] = Slot(c, "user")
            break
    m = DATE_CN.search(text)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            y = today.year if mo <= today.month else today.year - 1
            try:
                r.slots["date"] = Slot(date(y, mo, d).isoformat(), "user", m.group(0))
            except ValueError:
                pass
    m = MONEY.search(text)
    if m:
        r.slots["money"] = Slot(m.group(0).replace(" ", ""), "user")
    if COREF.search(text):
        r.flags.append("coref")
    return r


def normalize(text: str, product_titles: list[str] | None = None) -> str:
    """分类前的归一化：订单号、商品、金额、日期替换成占位符，让分类器学“句式”而不是记具体值。"""
    t = ORDER_ID.sub(" <O> ", text)
    t = ORDER_LIKE.sub(" <O> ", t)
    for title in sorted(_titles(product_titles), key=len, reverse=True):
        t = t.replace(title, "<P>")
    for alias in sorted(PRODUCT_ALIASES, key=len, reverse=True):
        t = t.replace(alias, "<P>")
    t = MONEY.sub("<M>", t)
    t = DATE_CN.sub("<D>", t)
    t = re.sub(r"\d+", "<N>", t)
    t = re.sub(r"\s+", "", t)
    return t.lower()


def validate_llm_order_id(value, text: str, history_text: str, known_ids: set[str]) -> str | None:
    """模型给出的订单号必须格式合法，并且确实出现在本轮输入、历史对话或会话状态里。"""
    if not isinstance(value, str) or not ORDER_ID.fullmatch(value):
        return None
    if value in text or value in history_text or value in known_ids:
        return value
    return None
