"""向量与重排客户端（百炼 OpenAI 兼容接口）。

- 向量：POST {base}/embeddings，一次最多 10 条。缓存分两层（v1.1 起）：
  政策条款的向量存磁盘，只在第一次运行时计算；用户问题的向量只放内存，最多 1,000 条。
  问题的向量能反推出大致内容，算个人数据，不落盘（AC-5.4）。v1.0 每来一个新问题就重写整个缓存文件，越用越慢。
- 重排：POST .../compatible-api/v1/reranks，返回每个候选的相关性分数。
- 失败（超时、5xx、网络策略拒绝）重试一次后抛 LLMUnavailable，由检索层降级为纯 BM25，不影响主流程。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Callable

import httpx

from app.llm.budget import SPENT, cap
from app.llm.gateway import LLMUnavailable

BATCH = 10
QUERY_CACHE_MAX = 1000
Gate = Callable[[], str | None]          # 返回原因就不调用。和 LLMGateway 用同一道闸门，关大模型时向量和重排一起停


def _post(client: httpx.Client, url: str, key: str, body: dict, timeout_s: float, retries: int = 1,
          gate: Gate | None = None) -> dict:
    if gate is not None and (why := gate()):
        raise LLMUnavailable([why])
    errors = []
    for i in range(retries + 1):
        wait_s = cap(timeout_s)                  # 和对话模型共用这一轮的时限
        if wait_s is None:
            errors.append(SPENT)
            break
        try:
            r = client.post(url, json=body, timeout=wait_s, headers={"Authorization": f"Bearer {key}"})
            if r.status_code == 200:
                return r.json()
            errors.append(f"HTTP {r.status_code}")
            if r.status_code in (400, 401, 403, 404):
                break
        except httpx.HTTPError as e:
            errors.append(type(e).__name__)
        if i < retries:
            time.sleep(0.5 * (2 ** i))
    raise LLMUnavailable([f"{url.rsplit('/', 1)[-1]}: {'; '.join(errors)}"])


class EmbeddingClient:
    def __init__(self, base_url: str, api_key: str, model: str, cache_dir: Path | None = None,
                 timeout_s: float = 20.0, client: httpx.Client | None = None, max_queries: int = QUERY_CACHE_MAX):
        self.url = base_url.rstrip("/") + "/embeddings"
        self.key, self.model, self.timeout_s = api_key, model, timeout_s
        self.client = client or httpx.Client()
        self.gate: Gate | None = None
        self.cache_path = (cache_dir / f"emb_{model}.json") if cache_dir else None
        self.max_queries = max_queries
        self._lock = threading.Lock()            # 保护两份缓存；调接口时不持锁，否则又变成全局排队
        self._docs: dict[str, list[float]] = {}
        self._queries: OrderedDict[str, list[float]] = OrderedDict()
        if self.cache_path and self.cache_path.exists():
            try:
                self._docs = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except ValueError:
                self._docs = {}            # 缓存损坏就当没有，重新向量化即可
        self.api_calls = 0

    @staticmethod
    def _h(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8")).hexdigest()

    def _fetch(self, texts: list[str]) -> dict[str, list[float]]:
        out = {}
        for i in range(0, len(texts), BATCH):
            batch = texts[i:i + BATCH]
            data = _post(self.client, self.url, self.key, {"model": self.model, "input": batch}, self.timeout_s,
                         gate=self.gate)
            self.api_calls += 1
            for item in data["data"]:
                out[self._h(batch[item["index"]])] = item["embedding"]
        return out

    def embed(self, texts: list[str]) -> list[list[float]]:
        """用户问题：只缓存在内存里，满了淘汰最久没用的。"""
        keys = [self._h(t) for t in texts]
        with self._lock:
            hit = {k: self._queries.get(k) or self._docs.get(k) for k in keys}
        new = self._fetch([t for t in dict.fromkeys(texts) if hit[self._h(t)] is None])
        with self._lock:
            for k in keys:
                self._queries[k] = hit[k] or new[k]
                self._queries.move_to_end(k)
            while len(self._queries) > self.max_queries:
                self._queries.popitem(last=False)
        return [hit[k] or new[k] for k in keys]

    def embed_docs(self, texts: list[str]) -> list[list[float]]:
        """政策条款：存磁盘。每次都让文件只剩当前这批条款，v1.0 留在里面的用户问题向量会一起清掉。"""
        keys = [self._h(t) for t in texts]
        with self._lock:
            have = {k: self._docs[k] for k in keys if k in self._docs}
            stale = len(self._docs) != len(set(keys)) or len(have) != len(set(keys))
        have.update(self._fetch([t for t in dict.fromkeys(texts) if self._h(t) not in have]))
        with self._lock:
            self._docs = have
            if stale and self.cache_path:        # 先写临时文件再原子替换，避免别的进程读到半个文件
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.cache_path.with_suffix(f".{os.getpid()}.tmp")
                tmp.write_text(json.dumps(have), encoding="utf-8")
                os.replace(tmp, self.cache_path)
        return [have[k] for k in keys]


class RerankClient:
    def __init__(self, url: str, api_key: str, model: str, timeout_s: float = 20.0,
                 client: httpx.Client | None = None):
        self.url, self.key, self.model, self.timeout_s = url, api_key, model, timeout_s
        self.client = client or httpx.Client()
        self.gate: Gate | None = None
        self.api_calls = 0

    def rerank(self, query: str, docs: list[str]) -> list[float]:
        """返回与 docs 一一对应的相关性分数。"""
        data = _post(self.client, self.url, self.key, {"model": self.model, "query": query, "documents": docs},
                     self.timeout_s, gate=self.gate)
        self.api_calls += 1
        results = data.get("results") or data.get("output", {}).get("results", [])
        scores = [0.0] * len(docs)
        for r in results:
            scores[r["index"]] = float(r["relevance_score"])
        return scores
