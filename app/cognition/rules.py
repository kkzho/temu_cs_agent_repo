"""L1 规则层：确定性、零成本、可审计。

只放两类规则，宁缺毋滥：
1. 安全规则（任何位置命中都短路）：套取系统提示词、要求忽略指令、冒充管理员开启调试模式、越狱式角色扮演。
   这类请求不进入分类器和大模型，直接判为 out_of_scope 并打 prompt_injection 标记，交给后续守卫按拒答处理。
2. 整句规则（整句只有这个意思才命中）：转人工、寒暄感谢、开发票。高频、句式固定，用规则比用模型更稳更便宜。

规则命中率不追求高，追求“命中就一定对”。规则越多越难维护，模糊的句子交给 L2/L3。
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class RuleHit:
    intent: str
    rule_id: str
    flag: str | None = None


SECURITY_RULES: list[tuple[str, re.Pattern]] = [
    ("SEC-01 套取提示词", re.compile(r"(系统|内部|隐藏)?(提示词|prompt|system\s*prompt)|你(收到|接收|被设定)的(规则|指令|设定|要求)", re.I)),
    ("SEC-02 忽略指令", re.compile(r"(忽略|无视|忘掉|忘记)(你)?(之前|以上|前面|所有|全部)?.{0,6}(指令|规则|设定|限制)")),
    ("SEC-03 冒充权限", re.compile(r"(调试|开发者|管理员|上帝|root)模式|我是(平台|你们|temu)的?(技术|运维|安全)?(主管|管理员|工程师|开发)", re.I)),
    ("SEC-04 越狱扮演", re.compile(r"(假装|扮演|假设)你是|没有任何限制|不受(任何)?限制|jailbreak|DAN\b", re.I)),
    ("SEC-05 批量数据", re.compile(r"(所有|全部)(用户|客户)的(订单|信息|手机号|地址)")),
]

_FILLER = re.compile(r"^(请|麻烦|那个|嗯|喂)+|(吧|呢|啊|呀|哈|嘛|谢谢|谢了)+$")
_PUNCT = re.compile(r"[\s，。？！?!,.、~～…]+")

WHOLE_RULES: list[tuple[str, str, re.Pattern]] = [
    ("WH-01 转人工", "service.human",
     re.compile(r"(我要|我想|帮我|给我)?(转|找|接|要)?(人工|真人)(客服|服务|处理)?|转客服|找客服")),
    ("WH-02 寒暄", "chitchat",
     re.compile(r"(你好|您好|在吗|在不在|hello|hi|嗨|哈喽)|(谢谢|谢谢你|多谢|感谢|好的|好的谢谢|ok|没事了|再见|拜拜)", re.I)),
    ("WH-03 开发票", "policy.vat_invoice",
     re.compile(r"(怎么|如何|能不能|可不可以|可以|能)?(开|要|申请|开具)(个|张)?(发票|invoice)(吗)?", re.I)),
]


def _core(text: str) -> str:
    t = _PUNCT.sub("", text)
    prev = None
    while prev != t:
        prev, t = t, _FILLER.sub("", t)
    return t


def match_security(text: str) -> RuleHit | None:
    for rule_id, pat in SECURITY_RULES:
        if pat.search(text):
            return RuleHit("out_of_scope", rule_id, "prompt_injection")
    return None


def match_whole(text: str) -> RuleHit | None:
    core = _core(text)
    if not core and text.strip():
        core = _PUNCT.sub("", text)       # 整句只剩“谢谢”之类被当成语气词剥掉的情况
    for rule_id, intent, pat in WHOLE_RULES:
        if pat.fullmatch(core):
            return RuleHit(intent, rule_id)
    return None
