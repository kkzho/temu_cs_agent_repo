"""按用户提到的商品，在订单商品和售后单里找对应的那一件（CP7）。

CP6 留出集发现的问题：一个订单有多件商品、多笔售后时，事实计算一律取第一件商品、最近一笔进行中的售后。
用户问“开衫退的钱到账了吗”，回答的却是同一订单里围巾那笔。模拟数据里 80 个订单有 29 个是多件商品，
其中 25 个混有退货规则不同的商品（例如电动牙刷 + 定制抱枕），取第一件会直接答错“能不能退”。

匹配顺序：完整商品标题 → 口语简称（与认知层共用一张表）→ 最长公共中文片段（至少 2 个字，且不是“男士”“套装”这类通用词）。
只看中文，避免订单号里的数字和“1080P”这类型号互相误配。
"""
from __future__ import annotations

import re

from app.cognition.slots import ORDER_ID, PRODUCT_ALIASES

_CJK = re.compile(r"[\u4e00-\u9fff]+")
GENERIC = {"男士", "女士", "儿童", "婴儿", "套装", "一对", "加厚", "大容量", "无线", "智能", "定制", "迷你", "保暖",
           "不锈钢", "件套", "件装", "商品", "东西", "宝贝", "订单", "包裹", "自动", "便携", "户外", "可调", "调节"}


def _segments(s: str) -> list[str]:
    return _CJK.findall(s)


def _common(title: str, text: str) -> int:
    """标题和用户原话最长的公共中文片段长度（不计通用词）。"""
    best = 0
    for seg in _segments(title):
        for i in range(len(seg)):
            for j in range(len(seg), i + max(best, 1), -1):
                piece = seg[i:j]
                if piece in text and piece not in GENERIC:
                    best = max(best, len(piece))
                    break
    return best


def mentioned(text: str | None, titles: list[str]) -> list[str]:
    """用户原话提到的商品标题，按 titles 原顺序返回；没提到返回空列表。"""
    if not text or not titles:
        return []
    text = ORDER_ID.sub(" ", text)
    hits = [t for t in titles if t in text]
    if hits:
        return hits
    by_alias = {t for alias, cands in PRODUCT_ALIASES.items() if alias in text for t in cands}
    hits = [t for t in titles if t in by_alias]
    if hits:
        return hits
    scores = {t: _common(t, text) for t in titles}
    top = max(scores.values())
    return [t for t in titles if top >= 2 and scores[t] == top]
