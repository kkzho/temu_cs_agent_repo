"""模板渲染（CP5）：把“模板 ID + 变量”渲染成回复文本。

- 模板来自 data/templates/reply_templates.yaml（版本号写进 Trace，改话术不用改代码）；
- 金额、日期、天数、单号、状态只能通过 {变量} 注入，变量由事实计算给出；
- 政策来源写成 【{ref:P-RET-001}】 或 【{ref:policy_ref}】，渲染时换成实际命中的版本（如 P-RET-003@v2）。
  没有在事实计算里出现的政策，按“今天”生效的版本填，保证引用一定能在政策库里找到；
- 变量缺失直接抛 RenderError，由编排层降级为安全话术 + 转人工，不输出半截回答。
"""
from __future__ import annotations

import re
import string
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

from app.knowledge.registry import PolicyRegistry


class RenderError(Exception):
    pass


@dataclass
class Rendered:
    template_id: str
    text: str
    citations: list[str] = field(default_factory=list)


class _RefResolver:
    """模板里的 {ref:P-XXX-NNN}：string.Formatter 会把冒号后面当作格式说明，交给 __format__ 解析。"""

    def __init__(self, refs: list[str], vars_: dict, registry: PolicyRegistry | None, today: date | None):
        self.refs, self.vars, self.reg, self.today = refs, vars_, registry, today
        self.used: list[str] = []

    def __format__(self, spec: str) -> str:
        if spec == "policy_ref":
            if "policy_ref" not in self.vars:
                raise RenderError("缺少变量 policy_ref")
            ref = self.vars["policy_ref"]
        else:
            ref = next((r for r in self.refs if r.split("@")[0] == spec), None)
            if ref is None and self.reg is not None and self.today is not None:
                p = self.reg.applicable(spec, self.today)
                ref = p.ref if p else None
            if ref is None:
                raise RenderError(f"政策 {spec} 没有可引用的版本")
        if ref not in self.used:
            self.used.append(ref)
        return ref


class _Formatter(string.Formatter):
    def get_value(self, key, args, kwargs):
        if key not in kwargs or kwargs[key] is None:
            raise RenderError(f"缺少变量 {key}")
        return kwargs[key]


_FMT = _Formatter()
_DUP_PUNCT = re.compile(r"([。；，])\1+")
_CITE = re.compile(r"【(P-[A-Z]{3}-\d{3}@v\d+)】")


class TemplateRenderer:
    def __init__(self, path: Path, registry: PolicyRegistry | None = None, today: date | None = None):
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        self.version: str = data["version"]
        self.templates: dict[str, str] = data["templates"]
        self.reg, self.today = registry, today

    def __contains__(self, tid: str) -> bool:
        return tid in self.templates

    def variables(self, tid: str) -> set[str]:
        """模板里引用的变量名（单测用来检查每个模板都能被事实计算填满）。"""
        return {f for _, f, _, _ in _FMT.parse(self.templates[tid]) if f and f != "ref"}

    def render(self, tid: str, vars_: dict | None = None, refs: list[str] | None = None) -> Rendered:
        if tid not in self.templates:
            raise RenderError(f"模板不存在：{tid}")
        vars_ = dict(vars_ or {})
        resolver = _RefResolver(refs or [], vars_, self.reg, self.today)
        try:
            text = _FMT.format(self.templates[tid], **{**vars_, "ref": resolver})
        except (KeyError, IndexError, ValueError) as e:
            raise RenderError(f"模板 {tid} 渲染失败：{e}") from e
        text = _DUP_PUNCT.sub(r"\1", text.replace("。。", "。"))
        # 逐件列出的变量（return.multi 的 items_summary）自带每件商品的政策来源，也计入引用
        cites = list(dict.fromkeys(resolver.used + _CITE.findall(text)))
        return Rendered(tid, text, cites)
