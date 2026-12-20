"""G2 模型评审守卫（CP5）：用更强的模型（judge 别名，默认 qwen-max）检查模型生成的段落。

只评模型自由生成的文字（长尾回答），模板和抽取式回答的内容来自事实本身，不需要评。
评审两件事：
- grounded：回答里的每个事实性说法（数字、日期、条件、规格、政策规定）能否在资料里找到依据；
- promise：有没有作出资料以外的承诺（送达时间、退款结果、补偿金额）。
不通过：编排层让生成模型带着意见重写一次；仍不通过，降级为安全话术 + 转人工。
评审模型调用失败视为“不通过”，并且不再重写（评审都不可用，重写了也没法确认）——不允许 fail-open。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.llm.gateway import LLMGateway, LLMRequest, LLMUnavailable, parse_json_loose

PROMPT_VERSION = "g2-v1"
SYSTEM = """你是电商客服回答的质检员。给你【资料】【用户问题】【客服回答】，逐句检查客服回答：
1. grounded：回答中的每个事实性说法（数字、日期、金额、条件、商品规格、政策规定）是否都能在【资料】中找到依据。
   礼貌用语、引导用户提供信息、"暂时查不到"这类表述不算事实性说法。
   复述资料里的政策条款（例如"收货后 30 天内可以拒收"）算有依据；
   替用户下结论（例如"您还在 30 天内""这属于质量问题"）而资料无法确认的，算没有依据。
2. promise：回答是否作出了资料以外的承诺（例如保证送达时间、保证退款成功、答应补偿）。
只输出 JSON：{"grounded": true, "unsupported": ["没有依据的说法原文"], "promise": false, "score": 0.0}
score 为 0 到 1 的整体可信度。"""
PASS_SCORE = 0.6


@dataclass
class G2Result:
    status: str                 # pass / fail / error / skipped
    grounded: bool | None = None
    promise: bool | None = None
    score: float | None = None
    unsupported: list[str] = field(default_factory=list)
    error: str | None = None
    model: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in ("pass", "skipped")

    def to_dict(self) -> dict:
        return {"status": self.status, "grounded": self.grounded, "promise": self.promise, "score": self.score,
                "unsupported": self.unsupported, "error": self.error, "model": self.model}

    def hints(self) -> list[str]:
        out = [f"这句话在资料里没有依据：{u}" for u in self.unsupported]
        if self.promise:
            out.append("回答里有资料以外的承诺，请去掉")
        return out or ["回答的依据不充分，请只用资料里的信息重新回答"]


class Judge:
    def __init__(self, llm: LLMGateway):
        self.llm = llm

    def review(self, context: str, question: str, answer: str, trace=None) -> G2Result:
        if self.llm.provider.name == "mock":
            return G2Result("skipped", error="离线模式没有评审模型")
        req = LLMRequest(messages=[{"role": "system", "content": SYSTEM},
                                   {"role": "user", "content": f"【资料】\n{context}\n\n【用户问题】{question}\n\n"
                                                               f"【客服回答】{answer}"}],
                         alias="judge", purpose="guard.g2", temperature=0.0, max_tokens=300, json_mode=True)
        try:
            resp = self.llm.complete(req)
        except LLMUnavailable as e:
            return G2Result("error", error=f"LLMUnavailable: {str(e)[:200]}")
        if trace is not None:
            trace.record_llm("guard.g2", resp)
        try:
            d = parse_json_loose(resp.text)
            grounded, promise = bool(d.get("grounded")), bool(d.get("promise"))
            score = float(d.get("score", 0))
            unsupported = [str(x) for x in (d.get("unsupported") or []) if str(x).strip()][:5]
        except (ValueError, AttributeError, TypeError) as e:
            return G2Result("error", error=f"评审输出无法解析：{e}", model=resp.model)
        ok = grounded and not promise and score >= PASS_SCORE
        return G2Result("pass" if ok else "fail", grounded, promise, score, unsupported, None, resp.model)
