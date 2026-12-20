"""CP6 统一评分：事实匹配从“严格子串”升级为“归一化后再比”，结论类事实按语义判分。

CP5 的事实匹配是严格子串：回复写“10米”、标注写“10m”就算缺失。CP6 分三层：

1. strict      与 CP5 相同，保留用来对比；
2. normalized  两边先做同样的归一化再比：日期（2026-12-24 = 12 月 24 日）、金额（£5.00 = 5 英镑）、
               单位（10米 = 10m、1厘米 = 1cm）、小数字（两个 = 2 个）、否定说法（不能 / 无法 = 不可）；
               值里有“、，；或 至”时拆开逐项找；
3. semantic    “结论”类事实（可以退货、不予补偿……）字面很难对上，真实模型模式下交给评审模型判断
               回复是否表达了这个结论；离线模式用同义词表近似。

最终事实准确率 = 非结论类按 normalized，结论类按 semantic。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.llm.gateway import LLMGateway, LLMRequest, LLMUnavailable, parse_json_loose

CN_NUM = {"一": "1", "两": "2", "二": "2", "三": "3", "四": "4", "五": "5", "六": "6", "七": "7", "八": "8",
          "九": "9", "十": "10"}
MEASURE = "个只件天次套支片颗周"
UNITS = [("厘米", "cm"), ("毫米", "mm"), ("公斤|千克", "kg"), ("毫升", "ml"), ("个?小时", "h"), ("米", "m"),
         ("升", "l"), ("克", "g")]
NEG = re.compile(r"不能|不可以|无法|不支持")
SPLIT = re.compile(r"、|，|；|或| 至 ")
CONCLUSION_KEYS = {"结论"}

# 离线模式的结论同义词（真实模型模式用评审模型判断，不用这张表）
CONCLUSION_SYNONYMS = {
    "可以退货": ["可以退货", "可以退", "可退货", "在退货期内", "可以申请退货", "能退"],
    "不可退货": ["不可退"],
    "已超过退货期限": ["已超过", "已过", "超出退货期", "已过期"],
    "可以申请": ["可以申请", "可申请"],
    "已发放": ["已发放", "已经发放", "已到账"],
    "可以": ["可以", "支持"],
    "不予补偿": ["不予补偿", "不补偿", "不提供补偿", "没有补偿", "不可获得补偿", "不在补偿范围"],
    "不适用": ["不适用", "不参与"],
    "无需另行缴纳": ["无需", "不需要", "不用"],
    "不会": ["不会"],
    "未查询到": ["未查询到", "没有查询到", "没有找到", "暂无", "没有查到", "未找到"],
    "不含存储卡，需要另购": ["不含", "不附送", "不送", "另购", "另行购买", "单独购买"],
}

JUDGE_SYSTEM = """你是电商客服评测员。给你【用户问题】【期望结论】【客服回复】，判断客服回复是否明确表达了期望结论的意思。
换一种说法、同义改写都算表达了；给出相反结论、回避不答、或者只说"需要人工确认"都不算。
只输出 JSON：{"match": true, "reason": "一句话理由"}"""


def canon(s: str) -> str:
    s = str(s).lower()
    s = re.sub(r"[\s，,\"“”。：:]", "", s).replace("£", "").replace("gbp", "")
    s = re.sub(r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})日?", lambda m: f"{int(m[2])}月{int(m[3])}日", s)
    s = re.sub(r"(\d+(?:\.\d+)?)英镑", r"\1", s)
    s = re.sub(r"(\d+)\.0+(?!\d)", r"\1", s)
    s = re.sub(rf"(?<![\d一二三四五六七八九十两])([一两二三四五六七八九十])(?=[{MEASURE}])", lambda m: CN_NUM[m[1]], s)
    for pat, rep in UNITS:
        s = re.sub(rf"(\d)(?:{pat})", rf"\1{rep}", s)
    s = NEG.sub("不可", s)
    return s


def strict_hit(value: str, reply: str) -> bool:
    """CP5 的做法（scripts/eval_facts.py）：去空白和 £ 后按子串找，“、”和“ 至 ”拆开逐项找。"""
    norm = lambda x: re.sub(r"[\s，,\"]", "", str(x)).replace("£", "")  # noqa: E731
    parts = [p for p in re.split(r"、| 至 ", value) if p.strip()]
    nb = norm(reply)
    return all(norm(p) in nb for p in parts)


def _find(part: str, text: str) -> bool:
    """子串查找，但数字要整段对上：“5” 不能匹配 “15” 或 “5.5”。"""
    pat = re.escape(part)
    if part[:1].isdigit():
        pat = r"(?<![\d.])" + pat
    if part[-1:].isdigit():
        pat += r"(?!\.?\d)"
    return re.search(pat, text) is not None


def normalized_hit(value: str, reply: str) -> bool:
    parts = [p for p in SPLIT.split(value) if p.strip()]
    cr = canon(reply)
    return all(_find(canon(p), cr) for p in parts)


def rule_conclusion(value: str, reply: str) -> bool:
    """同义词任一出现即算表达了结论；肯定说法前面紧跟“不 / 未 / 没”时不算（“不可退货”里的“可退货”）。"""
    cr = canon(reply)
    for x in CONCLUSION_SYNONYMS.get(value, [value]):
        cx = canon(x)
        for m in re.finditer(re.escape(cx), cr):
            if cx[:1] in "不未没无" or m.start() == 0 or cr[m.start() - 1] not in "不未没无":
                return True
    return False


@dataclass
class FactScore:
    key: str
    value: str
    strict: bool
    normalized: bool
    final: bool
    how: str                 # strict / normalized / judge / rule / miss
    reason: str = ""

    def to_list(self) -> list:
        return [self.key, self.value, self.strict, self.normalized, self.final, self.how, self.reason]


class ConclusionJudge:
    """结论类事实的语义判分。真实模型模式用 judge 别名（qwen-max）；它也是 G2 守卫用的模型，
    报告里要说明“同一家模型既当守卫又当裁判”可能偏宽，所以离线同义词结果也一并给出。"""

    def __init__(self, llm: LLMGateway | None):
        self.llm = llm if llm is not None and llm.provider.name != "mock" else None
        self.calls = 0

    def __call__(self, question: str, value: str, reply: str) -> tuple[bool, str, str]:
        if self.llm is None:
            return rule_conclusion(value, reply), "rule", ""
        req = LLMRequest(messages=[{"role": "system", "content": JUDGE_SYSTEM},
                                   {"role": "user", "content": f"【用户问题】{question}\n【期望结论】{value}\n"
                                                               f"【客服回复】{reply}"}],
                         alias="judge", purpose="eval.judge", temperature=0.0, max_tokens=120, json_mode=True)
        try:
            self.calls += 1
            d = parse_json_loose(self.llm.complete(req).text)
            return bool(d.get("match")), "judge", str(d.get("reason", ""))[:80]
        except (LLMUnavailable, ValueError, AttributeError, TypeError) as e:
            return rule_conclusion(value, reply), "rule", f"评审不可用，改用同义词表：{type(e).__name__}"


def score_facts(facts: list[dict], question: str, reply: str, judge: ConclusionJudge) -> list[FactScore]:
    out = []
    for f in facts:
        k, v = f["key"], f["value"]
        st, nz = strict_hit(v, reply), normalized_hit(v, reply)
        if k in CONCLUSION_KEYS:
            if st or nz:
                out.append(FactScore(k, v, st, nz, True, "strict" if st else "normalized"))
            else:
                ok, how, why = judge(question, v, reply)
                out.append(FactScore(k, v, st, nz, ok, how if ok else "miss", why))
        else:
            out.append(FactScore(k, v, st, nz, nz, "strict" if st else "normalized" if nz else "miss"))
    return out


def intent_ok(pred: list[str], exp: dict) -> bool | None:
    """意图集合完全一致才算对；标注里给了可接受的备选集合（intents_alt）时，命中任意一个也算对。"""
    if exp.get("intents") is None:
        return None
    want = [set(exp["intents"])] + [set(x) for x in exp.get("intents_alt") or []]
    return set(pred) in want
