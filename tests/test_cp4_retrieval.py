"""CP4 政策检索：切块、BM25、生效日期与品类过滤、意图先验、RRF、向量与重排的降级。"""
from datetime import date

import pytest

from app.config import Settings
from app.knowledge.registry import PolicyRegistry
from app.knowledge.retriever import BM25, PolicyRetriever, chunk_policies, tokenize
from app.llm.gateway import LLMUnavailable

REG = PolicyRegistry(Settings().policy_dir)
TODAY = date(2026, 12, 15)


@pytest.fixture(scope="module")
def r():
    return PolicyRetriever(REG)


def test_chunks_carry_policy_version_and_section():
    chunks = chunk_policies(REG.policies)
    assert len(chunks) == 60
    c = next(c for c in chunks if c.chunk_id == "P-RET-003@v2#2")
    assert "45 天" in c.body and c.section.startswith("2")


def test_tokenize_mixes_chars_bigrams_and_ascii():
    t = tokenize("退货运费 £2.50")
    assert "运费" in t and "£2.50" in t and "退" in t


def test_bm25_prefers_matching_doc():
    bm = BM25([tokenize("快递配送 £9.00 4 至 9 个工作日"), tokenize("退货运费 £2.50")])
    s = bm.scores(tokenize("快递多少钱"))
    assert s[0] > s[1]


@pytest.mark.parametrize("on,expected,wrong", [
    (date(2026, 10, 25), "P-RET-003@v1", "P-RET-003@v2"),     # 10 月下单：60 天版本
    (date(2026, 11, 20), "P-RET-003@v2", "P-RET-003@v1"),     # 11 月下单：45 天版本
])
def test_version_is_chosen_by_reference_date(r, on, expected, wrong):
    res = r.search("电子产品还能退吗", on=on, intents=["aftersale.return_eligibility"], category="电子产品", k=12,
                   use_dense=False, use_rerank=False)
    assert expected in res.refs and wrong not in res.refs


def test_without_filter_both_versions_compete(r):
    res = r.search("电子产品还能退吗", on=TODAY, k=12, use_filter=False, use_dense=False, use_rerank=False)
    assert {"P-RET-003@v1", "P-RET-003@v2"} <= set(res.refs)


def test_category_scope_filter(r):
    res = r.search("牛仔裤还能退吗", on=TODAY, intents=["aftersale.return_eligibility"], category="服装鞋包", k=12,
                   use_dense=False, use_rerank=False)
    assert not any(x.startswith("P-RET-003") for x in res.refs)      # 电子产品专属条款被过滤掉


def test_intent_prior_brings_declared_policy_up(r):
    kw = dict(on=TODAY, k=12, use_dense=False, use_rerank=False)
    without = r.search("东西坏了怎么办", **kw).refs
    with_prior = r.search("东西坏了怎么办", intents=["policy.quality"], **kw).refs
    assert "P-QUA-001@v1" not in without[:3] and "P-QUA-001@v1" in with_prior[:2]    # 口语“坏了”和条款用词对不上


class FakeEmbed:
    def __init__(self, fail=False):
        self.fail = fail

    def embed(self, texts):
        if self.fail:
            raise LLMUnavailable(["embeddings: HTTP 503"])
        return [[1.0 if "退" in t else 0.0, 1.0 if "运" in t else 0.0, 0.1] for t in texts]

    embed_docs = embed


class FakeRerank:
    def rerank(self, query, docs):
        return [1.0 if "P-SHP-001" in d else 0.0 for d in docs]


def test_dense_and_rerank_are_fused_and_traced():
    r = PolicyRetriever(REG, FakeEmbed(), FakeRerank())
    res = r.search("运费多少", on=TODAY, intents=["policy.shipping"], k=3)
    assert set(res.stages) == {"bm25", "dense", "prior", "rerank"}
    assert res.hits[0].chunk.ref == "P-SHP-001@v1" and res.hits[0].rerank_score == 1.0
    assert {"bm25", "prior"} <= set(res.hits[0].ranks)


def test_dense_failure_degrades_to_bm25():
    r = PolicyRetriever(REG, FakeEmbed(fail=True), None)
    res = r.search("退款多久到账", on=TODAY, intents=["policy.refund"], k=3)
    assert res.refs[0] == "P-REF-001@v1"
    assert any(d.startswith("dense:") for d in res.degraded) and any(d.startswith("rerank:") for d in res.degraded)
