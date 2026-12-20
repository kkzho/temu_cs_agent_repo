"""L2 轻量分类器：字符 n-gram 多项式朴素贝叶斯（纯 Python，毫秒级，可离线运行）。

生产中这一层通常是微调或蒸馏的小模型；Demo 用朴素贝叶斯讲清楚同一个位置的职责：
便宜、快、可解释，置信度不够时把样本交给 L3 大模型。训练语料见 data/nlu/intent_train.yaml。
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from app.cognition.slots import normalize

_PLACEHOLDER = re.compile(r"<[a-z]>")
_PUNCT = set("，。？！?!,.、：:；;（）()“”\"' ")


def units(text: str) -> list[str]:
    """归一化文本切成单元：占位符算一个单元，其余按单字。"""
    out, i = [], 0
    while i < len(text):
        m = _PLACEHOLDER.match(text, i)
        if m:
            out.append(m.group(0))
            i = m.end()
            continue
        if text[i] not in _PUNCT:
            out.append(text[i])
        i += 1
    return out


def features(text: str, n_max: int = 3) -> list[str]:
    u = ["^", *units(text), "$"]
    return [" ".join(u[i:i + n]) for n in range(1, n_max + 1) for i in range(len(u) - n + 1)]


class NaiveBayesIntent:
    def __init__(self, alpha: float = 0.3, temperature: float = 4.0):
        self.alpha = alpha
        self.temperature = temperature     # 朴素贝叶斯天然过度自信，用温度把概率拉回可用于阈值判断的范围
        self.prior: dict[str, float] = {}
        self.counts: dict[str, Counter] = {}
        self.totals: dict[str, int] = {}
        self.vocab: set[str] = set()

    def fit(self, samples: list[tuple[str, str]]) -> "NaiveBayesIntent":
        by = defaultdict(Counter)
        n = Counter()
        for text, label in samples:
            f = features(text)
            by[label].update(f)
            n[label] += 1
            self.vocab.update(f)
        total = sum(n.values())
        self.prior = {k: math.log(v / total) for k, v in n.items()}
        self.counts = dict(by)
        self.totals = {k: sum(c.values()) for k, c in by.items()}
        return self

    def predict_proba(self, normalized_text: str) -> list[tuple[str, float]]:
        f = [x for x in features(normalized_text) if x in self.vocab]
        v = len(self.vocab)
        scores = {}
        for label, c in self.counts.items():
            denom = self.totals[label] + self.alpha * v
            scores[label] = self.prior[label] + sum(math.log((c[x] + self.alpha) / denom) for x in f)
        m = max(scores.values())
        exp = {k: math.exp((s - m) / self.temperature) for k, s in scores.items()}
        z = sum(exp.values())
        return sorted(((k, e / z) for k, e in exp.items()), key=lambda kv: -kv[1])


def load_training(path: Path) -> list[tuple[str, str]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    out = []
    for label, utts in data.items():
        for u in utts:
            t = u.replace("{O}", "PO-086-00000000000").replace("{P}", "耳机")
            t = t.replace("<D>", "11月20号").replace("<M>", "£5")
            out.append((normalize(t), label))
    return out


def train_default(root: Path) -> NaiveBayesIntent:
    return NaiveBayesIntent().fit(load_training(root / "data" / "nlu" / "intent_train.yaml"))
