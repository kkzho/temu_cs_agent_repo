"""长尾生成（CP5）：模板覆盖不到的问题（商品详情、政策解释），由模型“只根据资料”回答。

和 CP4 的区别：
- 资料只给这几个长尾意图相关的部分（检索到的政策条款 + 商品公开信息），订单类结论已经由模板说完；
- 要求输出 JSON {"answer", "citations"}，引用只能是资料里出现过的政策版本，出口还有 G1 / G2 两道守卫；
- 模型不可用、输出不是合法 JSON、或者是离线 Mock 时，退回“抽取式回答”：直接摘政策原文或商品字段，
  一定有出处，不会编，代价是不够口语化。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date

from app.cognition.nlu import NLUResult
from app.cognition.taxonomy import INTENTS
from app.facts.collector import FactBundle
from app.llm.gateway import LLMGateway, LLMRequest, LLMUnavailable, parse_json_loose

PROMPT_VERSION = "longtail-v2"
SYSTEM = """你是 Temu 英国站的客服助手（学习演示项目，数据均为模拟）。请根据【资料】回答用户的问题。

必须遵守：
1. 只能使用【资料】里的信息。资料里没有的日期、金额、天数、规格、条件，一律不说，也不要用“通常”“一般”去猜；
   资料不足以回答时，直接说“这一点暂时查不到准确信息”。
2. 资料里与问题直接相关的期限和金额（例如“6 个月内”“90 天内”“14 天内寄出”“£2.50”）必须原样写进回答。
   只讲流程、不讲期限，用户就不知道自己还来不来得及。
3. 引用政策时在那句话末尾标注来源，格式如【P-RET-001@v1】，来源编号只能用资料里给出的。
4. 不承诺送达时间、退款结果或赔偿；不要说“已为您办理”“已提交”“已转人工”。
5. 用户的情况是否满足政策条件（是否在期限内、是否属于质量问题等）无法从资料确定时，说明条件让用户对照，
   不要替用户下结论。
6. 简体中文，简洁，不超过 150 字。不要提到“资料”“系统”“规则”这些词，直接回答。
7. 只输出 JSON：{"answer": "回答正文", "citations": ["P-XXX-NNN@vN"]}"""

_CITE = re.compile(r"【(P-[A-Z]{3}-\d{3}@v\d+)】")
_REF = re.compile(r"P-[A-Z]{3}-\d{3}@v\d+")
_SENT = re.compile(r"(?<=[。；！？])")
_NUMBERING = re.compile(r"(?:^|(?<=[。；\n]))\s*\d+(?:\.\d+)+\s*")


@dataclass
class LongTailResult:
    text: str
    citations: list[str] = field(default_factory=list)
    mode: str = "llm"                     # llm / extractive
    context: str = ""                     # 给模型和守卫看的资料
    allowed_refs: list[str] = field(default_factory=list)
    error: str | None = None
    llm_meta: dict | None = None

    def to_dict(self) -> dict:
        return {"mode": self.mode, "citations": self.citations, "error": self.error, "chars": len(self.text)}


def _product_view(det: dict) -> dict:
    keep = ("title", "category", "price_gbp", "vat_included", "specs", "description", "stock_status", "ship_from")
    return {k: det[k] for k in keep if k in det}


def build_context(intents: list[str], nlu: NLUResult, fb: FactBundle, today: date) -> tuple[str, list[str], list]:
    """长尾意图的资料：相关意图的检索结果 + 商品公开信息。返回（资料文本、可引用的政策版本、条款列表）。"""
    lines = [f"【今天】{today.isoformat()}（模拟日期）"]
    det = fb.tool_results.get("product.get_detail")
    if det and det.get("found"):
        lines.append("【商品】" + json.dumps(_product_view(det), ensure_ascii=False))
    elif "product.search" in fb.tool_results and any(INTENTS[i].domain == "product" for i in intents):
        lines.append("【商品】没有查到匹配的商品")
    per_intent = [list(res.hits) for res, h in zip(fb.retrieval, nlu.intents) if h.intent in set(intents)]
    # 多个长尾意图时轮流取各自的最佳条款，保证每个问题都有资料（排在前面的是各意图的第一名）
    hits, seen = [], set()
    for rank in range(max((len(x) for x in per_intent), default=0)):
        for lst in per_intent:
            if rank < len(lst) and lst[rank].chunk.chunk_id not in seen:
                seen.add(lst[rank].chunk.chunk_id)
                hits.append(lst[rank])
    for hit in hits:
        lines.append(f"【政策 {hit.chunk.ref}｜{hit.chunk.section}】{hit.chunk.body}")
    refs = list(dict.fromkeys(h.chunk.ref for h in hits))
    return "\n".join(lines), refs, hits


def _clip(body: str, limit: int = 160) -> str:
    out = ""
    for s in _SENT.split(_NUMBERING.sub("", body).replace("\n", "")):
        if out and len(out) + len(s) > limit:
            break
        out += s
    return out or body[:limit]


class LongTailGenerator:
    def __init__(self, llm: LLMGateway, today: date):
        self.llm, self.today = llm, today

    @property
    def offline(self) -> bool:
        return self.llm.provider.name == "mock"

    def extractive(self, intents: list[str], fb: FactBundle, hits: list, context: str, refs: list[str],
                   error: str | None = None) -> LongTailResult:
        parts, cites = [], []
        det = fb.tool_results.get("product.get_detail")
        if any(INTENTS[i].domain == "product" for i in intents):
            if det and det.get("found"):
                specs = "；".join(f"{k}：{'、'.join(map(str, v)) if isinstance(v, list) else v}"
                                 for k, v in det["specs"].items())
                parts.append(f"{det['title']}：售价 £{det['price_gbp']:.2f}（已含 VAT），{specs}。{det['description']}"
                             f"发货地：{det['ship_from']}。")
            else:
                parts.append("抱歉，未查询到这件商品，您可以换个关键词或提供商品链接。")
        elif det and det.get("found"):
            parts.append(f"{det['title']}：售价 £{det['price_gbp']:.2f}（已含 VAT）。")
        top = {}
        for h in hits:                          # 每个政策取得分最高的一条
            top.setdefault(h.chunk.policy.policy_id, h)
        for h in list(top.values())[:max(2, len(intents))]:
            parts.append(f"{_clip(h.chunk.body)}【{h.chunk.ref}】")
            cites.append(h.chunk.ref)
        text = "".join(parts) or "这一点暂时查不到准确信息，您可以换个说法，或联系人工客服。"
        return LongTailResult(text, cites, "extractive", context, refs, error)

    def generate(self, intents: list[str], nlu: NLUResult, fb: FactBundle, question: str,
                 feedback: list[str] | None = None, trace=None) -> LongTailResult:
        context, refs, hits = build_context(intents, nlu, fb, self.today)
        if self.offline:
            return self.extractive(intents, fb, hits, context, refs)
        user = f"【资料】\n{context}\n\n【用户问题】{question}"
        if feedback:
            user += "\n\n【上一版回答的问题，请修正后重答】\n" + "\n".join(f"- {x}" for x in feedback)
        req = LLMRequest(messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
                         alias="main", purpose="gen.longtail" if not feedback else "gen.rewrite",
                         temperature=0.1, max_tokens=400, json_mode=True)
        try:
            resp = self.llm.complete(req)
        except LLMUnavailable as e:
            return self.extractive(intents, fb, hits, context, refs, f"LLMUnavailable: {str(e)[:200]}")
        if trace is not None:
            trace.record_llm(req.purpose, resp)
        meta = {"model": resp.model, "attempts": resp.attempts, "fallback_used": resp.fallback_used,
                "latency_ms": resp.latency_ms}
        try:
            data = parse_json_loose(resp.text)
            answer = str(data.get("answer") or "").strip()
        except (ValueError, AttributeError):
            answer = ""
        if not answer:
            r = self.extractive(intents, fb, hits, context, refs, "模型输出不是合法 JSON")
            r.llm_meta = meta
            return r
        inline = list(dict.fromkeys(_CITE.findall(answer)))
        # JSON 里声明了引用、正文却没标：把资料里确有的那几条补在句末，让用户看得到出处；资料里没有的直接丢弃
        declared = [m for c in (data.get("citations") or []) if isinstance(c, str) for m in _REF.findall(c)]
        extra = [c for c in dict.fromkeys(declared) if c in refs and c not in inline]
        if extra and not inline:
            answer = answer.rstrip("。") + "".join(f"【{c}】" for c in extra) + "。"
            inline = extra
        dropped = [c for c in dict.fromkeys(declared) if c not in refs]
        if dropped:
            meta["dropped_citations"] = dropped
        return LongTailResult(answer, inline, "llm", context, refs, None, meta)
