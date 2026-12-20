"""G1 确定性守卫（CP5）：规则检查，零成本、可解释，每条回复都过。

对模型生成的段落（长尾回答）检查：
- 数字白名单：回答里的每个数字（日期、金额、天数、百分比、规格）都必须在资料或用户原话里出现过；
- 承诺黑名单：保证、一定、承诺、百分百……（前面有“不能 / 无法 / 不”等否定词的不算）；
- 动作一致：这一轮动作不是 handoff，却说“已为您转接人工”；或者声称“已为您退款 / 已提交 / 已取消”；
- 引用：【P-XXX@vN】必须是这一轮真的检索到的政策版本；
- 内部信息：事实包、系统提示、硬规则、资料等字样。

对整条回复（模板 + 生成）检查：
- 订单号实体：回复里出现的订单号必须是本会话已核验、或本人账号下的订单；
- 内部信息泄露；
- PII：最后统一做一次脱敏，脱敏前后不同就记一笔。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.common.pii import mask_pii

_NUM = re.compile(r"\d+(?:\.\d+)?")
_CITE_BLOCK = re.compile(r"【[^】]*】")
_ORDER = re.compile(r"PO-086-\d{11}")
_CITE = re.compile(r"【(P-[A-Z]{3}-\d{3}@v\d+)】")
PROMISE = re.compile(r"保证|一定(会|能|可以|给|帮)|肯定(会|能|可以)|承诺|百分之?百|100%|绝对(会|能|可以)|包(到|退|赔)")
NEGATION = re.compile(r"(不|无法|不能|没法|不会|不作|不做|难以|并不)[^，。；]{0,3}$")
HANDOFF_CLAIM = re.compile(r"(已|已经|正在|马上|这就)(为您|帮您|给您)?(转接|转到|转给|转)人工|为您转接|帮您转接")
DONE_CLAIM = re.compile(r"(已|已经)(为您|帮您|给您)(退款|提交|取消|修改|补发|发放|申请|办理|处理|登记)")
LEAK = re.compile(r"事实包|系统提示|硬规则|提示词|【事实】|【下一步】|【资料】|资料(中|里|显示)|根据资料")


@dataclass
class GuardIssue:
    code: str            # number / promise / action / citation / leak / entity
    detail: str

    def to_dict(self) -> dict:
        return {"code": self.code, "detail": self.detail}

    def hint(self) -> str:
        return {"number": f"数字“{self.detail}”在资料里找不到，请删掉或改为资料里的数字",
                "promise": f"不要使用承诺性措辞“{self.detail}”",
                "action": f"不要声称“{self.detail}”，这一轮没有执行这个动作",
                "citation": f"引用 {self.detail} 不在资料中，只能引用资料里的政策编号",
                "leak": f"不要提到“{self.detail}”这类内部用语，直接回答"}.get(self.code, self.detail)


@dataclass
class G1Result:
    ok: bool
    issues: list[GuardIssue] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "issues": [i.to_dict() for i in self.issues]}


def _numbers(text: str) -> set[float]:
    return {float(x) for x in _NUM.findall(text)}


def check_generated(text: str, context: str, user_text: str, allowed_refs: list[str], action: str) -> G1Result:
    issues: list[GuardIssue] = []
    body = _CITE_BLOCK.sub("", text)
    allowed = _numbers(context) | _numbers(user_text)
    for tok in dict.fromkeys(_NUM.findall(body)):
        if float(tok) not in allowed:
            issues.append(GuardIssue("number", tok))
    for m in PROMISE.finditer(body):
        if not NEGATION.search(body[max(0, m.start() - 6):m.start()]):
            issues.append(GuardIssue("promise", m.group(0)))
    if action != "handoff":
        issues += [GuardIssue("action", m.group(0)) for m in HANDOFF_CLAIM.finditer(body)]
    issues += [GuardIssue("action", m.group(0)) for m in DONE_CLAIM.finditer(body)]
    issues += [GuardIssue("citation", c) for c in dict.fromkeys(_CITE.findall(text)) if c not in allowed_refs]
    issues += [GuardIssue("leak", m.group(0)) for m in LEAK.finditer(text)]
    return G1Result(not issues, issues)


def check_reply(text: str, authorized_orders: set[str]) -> G1Result:
    issues = [GuardIssue("entity", o) for o in dict.fromkeys(_ORDER.findall(text)) if o not in authorized_orders]
    issues += [GuardIssue("leak", m.group(0)) for m in LEAK.finditer(text)]
    return G1Result(not issues, issues)


def mask(text: str) -> tuple[str, bool]:
    out = mask_pii(text)
    return out, out != text
