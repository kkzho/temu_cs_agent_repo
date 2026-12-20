"""政策台账（Policy Registry）：读取 data/policies/*.md，按“下单日”选择适用版本。

规则（设计文档 3.4 节“时间对齐”）：判断适用版本的基准是订单下单日期，不是咨询当天。
没有订单时（纯政策咨询）以“今天”为基准，回答现行版本。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

import yaml

_FRONT = re.compile(r"^---\n(.*?)\n---\n(.*)$", re.S)


@dataclass(frozen=True)
class Policy:
    policy_id: str
    version: str
    title: str
    effective_from: date
    effective_to: date | None
    authority: str
    scope: dict
    references: tuple
    body: str
    path: str
    params: dict = None              # 机器可读参数（天数、金额、阈值），事实计算只从这里取数

    def param(self, key: str):
        if not self.params or key not in self.params:
            raise KeyError(f"{self.ref} 缺少参数 {key}")
        return self.params[key]

    @property
    def ref(self) -> str:
        return f"{self.policy_id}@{self.version}"

    def active_on(self, d: date) -> bool:
        return self.effective_from <= d and (self.effective_to is None or d <= self.effective_to)


def _d(v) -> date | None:
    if v is None:
        return None
    return v if isinstance(v, date) else date.fromisoformat(str(v))


@lru_cache(maxsize=4)
def load_policies(policy_dir: str) -> tuple[Policy, ...]:
    out = []
    for f in sorted(Path(policy_dir).glob("*.md")):
        m = _FRONT.match(f.read_text(encoding="utf-8"))
        if not m:
            raise ValueError(f"{f.name} 缺少 front matter")
        meta = yaml.safe_load(m.group(1))
        out.append(Policy(policy_id=meta["policy_id"], version=meta["version"], title=meta["title"],
                          effective_from=_d(meta["effective_from"]), effective_to=_d(meta.get("effective_to")),
                          authority=meta["authority"], scope=meta.get("scope") or {},
                          references=tuple(meta.get("references") or []), body=m.group(2), path=str(f),
                          params=meta.get("params") or {}))
    return tuple(out)


class PolicyRegistry:
    def __init__(self, policy_dir: Path):
        self.policies = load_policies(str(policy_dir))
        self.by_ref = {p.ref: p for p in self.policies}

    def applicable(self, policy_id: str, on: date) -> Policy | None:
        hits = [p for p in self.policies if p.policy_id == policy_id and p.active_on(on)]
        if len(hits) > 1:
            raise ValueError(f"{policy_id} 在 {on} 有多个生效版本：{[h.version for h in hits]}")
        return hits[0] if hits else None

    def ids(self) -> list[str]:
        return sorted({p.policy_id for p in self.policies})
