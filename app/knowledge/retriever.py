"""政策检索（RAG 的 R）：元数据过滤 → 多路召回 → RRF 融合 → 重排。

    政策文件 ──按条款切块──► 约 60 个 chunk（每块带 policy_id、版本、生效期、适用品类）
                                    │
     查询 + 参考日期 + 品类 + 意图 ──► ① 元数据过滤：只保留参考日期当天生效的版本、品类匹配的条款
                                    │
                    ┌───────────────┼────────────────┐
                    ▼               ▼                ▼
              ② BM25 关键词    ③ 千问向量语义    ④ 意图先验（意图声明的政策域）
                    └───────────────┼────────────────┘
                                    ▼
                       ⑤ RRF 融合（按名次融合，不用对齐分数尺度）
                                    ▼
                       ⑥ 千问重排模型精排前 12 个 → 取前 k 个

为什么要过滤而不是让模型自己挑版本：P-RET-003 v1（60 天）和 v2（45 天）文字几乎一样，
向量和关键词都分不出来；选哪个版本只取决于下单日期，这是确定性规则，不该交给相似度。
参考日期：问具体订单时用下单日，问一般规则时用“今天”（registry.py 同样口径）。
"""
from __future__ import annotations

import math
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from app.cognition.taxonomy import INTENTS
from app.knowledge.registry import Policy, PolicyRegistry
from app.llm.gateway import LLMUnavailable

RRF_K = 60
RERANK_TOP_N = 12
_SECTION = re.compile(r"^## +(.+)$", re.M)
_CJK = re.compile(r"[\u4e00-\u9fff]+")
_ASCII = re.compile(r"[a-z0-9£.%]+")
_STOP = set("的了吗呢吧啊是在我你他她它们和与及或就都也还要会能可以这那哪什么怎么多少几个一下有没")


# ----------------------------------------------------------------------------- 切块
@dataclass(frozen=True)
class Chunk:
    chunk_id: str             # 例如 P-RET-003@v2#2
    policy: Policy
    section: str
    body: str

    @property
    def ref(self) -> str:
        return self.policy.ref

    @property
    def text(self) -> str:
        return f"{self.policy.title}（{self.policy.policy_id}）{self.section}\n{self.body}"

    def to_dict(self, chars: int = 400) -> dict:
        return {"chunk_id": self.chunk_id, "ref": self.ref, "title": self.policy.title, "section": self.section,
                "authority": self.policy.authority, "effective_from": self.policy.effective_from.isoformat(),
                "effective_to": self.policy.effective_to.isoformat() if self.policy.effective_to else None,
                "text": self.body[:chars]}


def chunk_policies(policies) -> list[Chunk]:
    out = []
    for p in policies:
        parts = _SECTION.split(p.body)
        for i in range(1, len(parts), 2):
            head, body = parts[i].strip(), parts[i + 1].strip()
            num = head.split()[0]
            out.append(Chunk(f"{p.ref}#{num}", p, head, body))
    return out


# ----------------------------------------------------------------------------- BM25
def tokenize(text: str) -> list[str]:
    """中文用单字 + 相邻二字（不依赖分词库），英文数字按词。"""
    t = text.lower()
    toks = _ASCII.findall(t)
    for run in _CJK.findall(t):
        toks += [c for c in run if c not in _STOP]
        toks += [run[i:i + 2] for i in range(len(run) - 1)]
    return toks


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tf = [Counter(d) for d in docs]
        self.len = [len(d) for d in docs]
        self.avg = sum(self.len) / max(len(docs), 1)
        df = Counter(t for d in docs for t in set(d))
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, q: list[str]) -> list[float]:
        out = []
        for tf, ln in zip(self.tf, self.len):
            s = 0.0
            for t in q:
                f = tf.get(t)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * ln / self.avg))
            out.append(s)
        return out


# ----------------------------------------------------------------------------- 检索器
@dataclass
class Hit:
    chunk: Chunk
    score: float
    ranks: dict = field(default_factory=dict)       # 各路召回里的名次，便于回放“为什么是它”
    rerank_score: float | None = None

    def to_dict(self) -> dict:
        return {**self.chunk.to_dict(), "score": round(self.score, 4), "ranks": self.ranks,
                "rerank_score": None if self.rerank_score is None else round(self.rerank_score, 4)}


@dataclass
class RetrievalResult:
    hits: list[Hit]
    on: date
    filtered_out: int
    stages: dict
    degraded: list[str]
    latency_ms: int

    @property
    def refs(self) -> list[str]:
        return list(dict.fromkeys(h.chunk.ref for h in self.hits))

    def to_dict(self) -> dict:
        return {"on": self.on.isoformat(), "refs": self.refs, "hits": [h.to_dict() for h in self.hits],
                "filtered_out": self.filtered_out, "stages": self.stages, "degraded": self.degraded,
                "latency_ms": self.latency_ms}


def intent_policy_prefixes(intents) -> list[str]:
    return [p for i in intents if i in INTENTS for p in INTENTS[i].policies]


class PolicyRetriever:
    def __init__(self, registry: PolicyRegistry, embedder=None, reranker=None):
        self.registry = registry
        self.chunks = chunk_policies(registry.policies)
        self.bm25 = BM25([tokenize(c.text) for c in self.chunks])
        self.embedder, self.reranker = embedder, reranker
        self._mat: np.ndarray | None = None
        self._mat_lock = threading.Lock()

    def _chunk_matrix(self) -> np.ndarray:
        if self._mat is None:
            with self._mat_lock:                 # 刚启动时多个请求同时进来，条款向量只算一次
                if self._mat is None:
                    m = np.array(self.embedder.embed_docs([c.text for c in self.chunks]), dtype=np.float32)
                    self._mat = m / np.linalg.norm(m, axis=1, keepdims=True)
        return self._mat

    def _eligible(self, c: Chunk, on: date, category: str | None) -> bool:
        p = c.policy
        if not p.active_on(on):
            return False
        cats = (p.scope or {}).get("category")
        return not (category and cats and "*" not in cats and category not in cats)

    def search(self, query: str, *, on: date, intents=(), category: str | None = None, k: int = 4,
               use_filter: bool = True, use_bm25: bool = True, use_dense: bool = True, use_prior: bool = True,
               use_rerank: bool = True) -> RetrievalResult:
        t0 = time.perf_counter()
        idx = [i for i, c in enumerate(self.chunks) if not use_filter or self._eligible(c, on, category)]
        degraded, ranked_lists, stages = [], {}, {}

        bm = self.bm25.scores(tokenize(query))
        if use_bm25:
            ranked_lists["bm25"] = [i for i in sorted(idx, key=lambda i: -bm[i]) if bm[i] > 0]
        if use_dense:
            if self.embedder is None:
                degraded.append("dense:未配置向量模型")
            else:
                try:
                    q = np.array(self.embedder.embed([query])[0], dtype=np.float32)
                    sim = self._chunk_matrix() @ (q / np.linalg.norm(q))
                    ranked_lists["dense"] = sorted(idx, key=lambda i: -sim[i])
                except LLMUnavailable as e:
                    degraded.append(f"dense:{str(e)[:80]}")
        if use_prior:
            prefixes = intent_policy_prefixes(intents)
            if prefixes:
                ranked_lists["prior"] = sorted(
                    [i for i in idx if any(self.chunks[i].policy.policy_id.startswith(p) for p in prefixes)],
                    key=lambda i: -bm[i])

        fused: dict[int, float] = {}
        ranks: dict[int, dict] = {}
        for name, lst in ranked_lists.items():
            stages[name] = [self.chunks[i].chunk_id for i in lst[:5]]
            for r, i in enumerate(lst, 1):
                fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + r)
                ranks.setdefault(i, {})[name] = r
        order = sorted(fused, key=lambda i: -fused[i])
        hits = [Hit(self.chunks[i], fused[i], ranks[i]) for i in order[:RERANK_TOP_N]]

        if use_rerank and hits:
            if self.reranker is None:
                degraded.append("rerank:未配置重排模型")
            else:
                try:
                    scores = self.reranker.rerank(query, [h.chunk.text for h in hits])
                    for h, s in zip(hits, scores):
                        h.rerank_score = s
                    hits.sort(key=lambda h: -h.rerank_score)
                    stages["rerank"] = [h.chunk.chunk_id for h in hits[:5]]
                except LLMUnavailable as e:
                    degraded.append(f"rerank:{str(e)[:80]}")
        return RetrievalResult(hits[:k], on, len(self.chunks) - len(idx), stages, degraded,
                               int((time.perf_counter() - t0) * 1000))
