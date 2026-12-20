"""向量与重排客户端（百炼 OpenAI 兼容接口）。

- 向量：POST {base}/embeddings，一次最多 10 条；结果按“模型 + 文本”哈希缓存到磁盘，政策库只在第一次运行时向量化。
- 重排：POST .../compatible-api/v1/reranks，返回每个候选的相关性分数。
- 失败（超时、5xx、网络策略拒绝）重试一次后抛 LLMUnavailable，由检索层降级为纯 BM25，不影响主流程。
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

import httpx

from app.llm.gateway import LLMUnavailable

BATCH = 10


def _post(client: httpx.Client, url: str, key: str, body: dict, timeout_s: float, retries: int = 1) -> dict:
    errors = []
    for i in range(retries + 1):
        try:
            r = client.post(url, json=body, timeout=timeout_s, headers={"Authorization": f"Bearer {key}"})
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
                 timeout_s: float = 20.0, client: httpx.Client | None = None):
        self.url = base_url.rstrip("/") + "/embeddings"
        self.key, self.model, self.timeout_s = api_key, model, timeout_s
        self.client = client or httpx.Client()
        self.cache_path = (cache_dir / f"emb_{model}.json") if cache_dir else None
        self._lock = threading.Lock()
        self.cache: dict[str, list[float]] = {}
        if self.cache_path and self.cache_path.exists():
            try:
                self.cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except ValueError:
                self.cache = {}            # 缓存损坏就当没有，重新向量化即可
        self.api_calls = 0

    @staticmethod
    def _h(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8")).hexdigest()

    def embed(self, texts: list[str]) -> list[list[float]]:
        todo = [t for t in dict.fromkeys(texts) if self._h(t) not in self.cache]
        for i in range(0, len(todo), BATCH):
            batch = todo[i:i + BATCH]
            data = _post(self.client, self.url, self.key, {"model": self.model, "input": batch}, self.timeout_s)
            self.api_calls += 1
            for item in data["data"]:
                self.cache[self._h(batch[item["index"]])] = item["embedding"]
        if todo and self.cache_path:
            with self._lock:                 # 先写临时文件再原子替换，避免并发读到半个文件
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.cache_path.with_suffix(f".{os.getpid()}.tmp")
                tmp.write_text(json.dumps(self.cache), encoding="utf-8")
                os.replace(tmp, self.cache_path)
        return [self.cache[self._h(t)] for t in texts]


class RerankClient:
    def __init__(self, url: str, api_key: str, model: str, timeout_s: float = 20.0,
                 client: httpx.Client | None = None):
        self.url, self.key, self.model, self.timeout_s = url, api_key, model, timeout_s
        self.client = client or httpx.Client()
        self.api_calls = 0

    def rerank(self, query: str, docs: list[str]) -> list[float]:
        """返回与 docs 一一对应的相关性分数。"""
        data = _post(self.client, self.url, self.key, {"model": self.model, "query": query, "documents": docs},
                     self.timeout_s)
        self.api_calls += 1
        results = data.get("results") or data.get("output", {}).get("results", [])
        scores = [0.0] * len(docs)
        for r in results:
            scores[r["index"]] = float(r["relevance_score"])
        return scores
