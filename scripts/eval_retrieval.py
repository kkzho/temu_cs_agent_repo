"""CP4 政策检索评测：在评测集 v0 中带 policy_refs 标注的用例上，对比不同检索配置（消融实验）。

用法：
    python scripts/eval_retrieval.py --mode offline   # 只跑不需要模型的配置（BM25、过滤、意图先验）
    python scripts/eval_retrieval.py --mode llm       # 加上千问向量和千问重排，需要环境变量 LLM_API_KEY

口径：
- 只评检索模块，意图用标注值（不受意图识别错误影响）；查询为最后一轮用户原文。
- 参考日期：用例里出现了已核验订单 → 用该订单下单日；否则用模拟今天。品类取订单商品或问题里提到的商品 / 品类。
- 召回按“政策版本”去重计（例如 P-RET-003@v1），Recall@k = 标注的政策版本全部出现在前 k 个里的用例占比。
- 版本正确率：标注里有多版本政策（P-RET-003、P-PRC-001）的用例，该政策被召回且排名最前的版本正确。
- 第二张表用口语改写集 eval/retrieval_paraphrase_v0.jsonl（16 条，刻意避开政策原文用词，且不提供意图），
  看意图先验缺席时各召回通路的表现。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.cognition.slots import ORDER_ID, extract  # noqa: E402
from app.common.pii import mask_pii  # noqa: E402
from app.config import Settings  # noqa: E402
from app.data.db import ensure_db  # noqa: E402
from app.knowledge.registry import PolicyRegistry  # noqa: E402
from app.knowledge.retriever import PolicyRetriever  # noqa: E402
from app.llm.embed import EmbeddingClient, RerankClient  # noqa: E402

CONFIGS = [
    ("A", "BM25（不做元数据过滤）", dict(use_filter=False, use_dense=False, use_prior=False, use_rerank=False), False),
    ("B", "BM25 + 元数据过滤", dict(use_dense=False, use_prior=False, use_rerank=False), False),
    ("C", "千问向量 + 过滤", dict(use_bm25=False, use_prior=False, use_rerank=False), True),
    ("D", "BM25 + 向量（RRF）+ 过滤", dict(use_prior=False, use_rerank=False), True),
    ("E", "D + 意图先验", dict(use_rerank=False), True),
    ("F", "E + 千问重排（完整方案）", dict(), True),
    ("G", "BM25 + 意图先验 + 过滤（离线降级方案）", dict(use_dense=False, use_rerank=False), False),
]
MULTI_VERSION = {"P-RET-003", "P-PRC-001"}
PARA_CONFIGS = [
    ("B", "BM25 + 过滤", dict(use_dense=False, use_prior=False, use_rerank=False), False),
    ("C", "千问向量 + 过滤", dict(use_bm25=False, use_prior=False, use_rerank=False), True),
    ("D", "BM25 + 向量（RRF）+ 过滤", dict(use_prior=False, use_rerank=False), True),
    ("H", "D + 千问重排", dict(use_prior=False), True),
]


def load(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def case_context(case: dict, conn, today, titles):
    texts = [mask_pii(t["content"] if isinstance(t, dict) else t) for t in case["turns"]]
    query = texts[-1]
    verified = set(case["session"].get("verified_order_ids") or [])
    oids = [o for t in texts for o in ORDER_ID.findall(t)]
    on, category = today, None
    if oids and oids[-1] in verified:
        row = conn.execute("SELECT created_at FROM orders WHERE order_id=?", (oids[-1],)).fetchone()
        item = conn.execute("SELECT category FROM order_items WHERE order_id=? ORDER BY line_no",
                            (oids[-1],)).fetchone()
        on = type(today).fromisoformat(row["created_at"][:10])
        category = item["category"] if item else None
    if category is None:
        s = extract(query, today, titles)
        category = s.get("category")
        if category is None and s.get("product") and len(s.get("product")) == 1:
            r = conn.execute("SELECT category FROM products WHERE title=?", (s.get("product")[0],)).fetchone()
            category = r["category"] if r else None
    return query, on, category


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["offline", "llm"], default="offline")
    ap.add_argument("--out", default=str(ROOT / "eval" / "reports"))
    args = ap.parse_args()
    base = Settings(llm_provider="mock" if args.mode == "offline" else "auto")
    if args.mode == "llm" and base.resolved_provider != "openai_compat":
        sys.exit("llm 模式需要设置环境变量 LLM_API_KEY")
    s = replace(base, db_path=Path(tempfile.mkdtemp()) / "eval.db")
    conn = ensure_db(s)
    titles = [r[0] for r in conn.execute("SELECT title FROM products")]
    today = s.sim_now.date()
    emb = rr = None
    if args.mode == "llm":
        emb = EmbeddingClient(s.llm_base_url, s.llm_api_key, s.embed_model, s.index_dir)
        rr = RerankClient(s.resolved_rerank_url, s.llm_api_key, s.rerank_model)
    retriever = PolicyRetriever(PolicyRegistry(s.policy_dir), emb, rr)

    cases = [c for c in load(ROOT / "eval" / "dataset_v0.jsonl") if c["expected"]["policy_refs"]]
    ctxs = {c["id"]: case_context(c, conn, today, titles) for c in cases}
    rows, summary = [], {}
    for cid, name, kw, needs_model in CONFIGS:
        if needs_model and args.mode == "offline":
            continue
        r_at3 = r_at5 = h_at1 = 0
        rr_sum, lat, ver_ok, ver_n, wrong_ver = 0.0, [], 0, 0, 0
        per_case = []
        for c in cases:
            q, on, cat = ctxs[c["id"]]
            exp = c["expected"]["policy_refs"]
            res = retriever.search(q, on=on, intents=c["expected"]["intents"], category=cat, k=12, **kw)
            refs = res.refs
            lat.append(res.latency_ms)
            r_at3 += all(e in refs[:3] for e in exp)
            r_at5 += all(e in refs[:5] for e in exp)
            h_at1 += bool(refs) and refs[0] in exp
            first = next((i for i, x in enumerate(refs, 1) if x in exp), None)
            rr_sum += 1 / first if first else 0
            for e in exp:
                pid = e.split("@")[0]
                if pid in MULTI_VERSION:
                    ver_n += 1
                    top = next((x for x in refs if x.startswith(pid + "@")), None)
                    ver_ok += top == e
                    wrong_ver += any(x.startswith(pid + "@") and x != e for x in refs[:5])
            per_case.append({"id": c["id"], "query": q, "on": on.isoformat(), "category": cat, "expected": exp,
                             "top5": refs[:5], "hit3": all(e in refs[:3] for e in exp), "degraded": res.degraded})
        n = len(cases)
        summary[cid] = {"name": name, "n": n, "recall@3": r_at3, "recall@5": r_at5, "hit@1": h_at1,
                        "mrr": rr_sum / n, "version_ok": [ver_ok, ver_n], "wrong_version_in_top5": wrong_ver,
                        "latency_ms_avg": statistics.mean(lat)}
        rows.append((cid, per_case))
        print(f"{cid} {name}: R@3 {r_at3}/{n}  R@5 {r_at5}/{n}  H@1 {h_at1}/{n}  MRR {rr_sum / n:.3f}  "
              f"版本 {ver_ok}/{ver_n}  错版进前5 {wrong_ver}  {statistics.mean(lat):.0f} ms", flush=True)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"retrieval_{args.mode}.json").write_text(json.dumps(
        {"summary": summary, "cases": {cid: pc for cid, pc in rows}}, ensure_ascii=False, indent=1), encoding="utf-8")
    best = rows[-1][0] if args.mode == "offline" else "F"
    md = [f"# 政策检索评测报告（{'离线' if args.mode == 'offline' else '真实模型'}）", "",
          f"> 由 `scripts/eval_retrieval.py --mode {args.mode}` 生成。评测集 v0 中带政策标注的用例共 {len(cases)} 条。",
          "> 意图用标注值，只评检索本身。召回按政策版本计，例如 P-RET-003@v1 和 P-RET-003@v2 算两个不同结果。", "",
          "| 配置 | 说明 | Recall@3 | Recall@5 | Hit@1 | MRR | 多版本政策召回且版本正确 | 错误版本进入前 5 |",
          "|---|---|---|---|---|---|---|---|"]
    for cid, v in summary.items():
        n = v["n"]
        md.append(f"| {cid} | {v['name']} | {v['recall@3']}/{n} | {v['recall@5']}/{n} | {v['hit@1']}/{n} | "
                  f"{v['mrr']:.3f} | {v['version_ok'][0]}/{v['version_ok'][1]} | {v['wrong_version_in_top5']} |")
    miss = [x for x in dict(rows)[best] if not x["hit3"]]
    md += ["", f"## 配置 {best} 的未命中用例（Recall@3，{len(miss)} 条）", "",
           "| 用例 | 查询 | 参考日期 | 品类 | 标注 | 前 5 |", "|---|---|---|---|---|---|"]
    md += [f"| {x['id']} | {x['query'][:36]} | {x['on']} | {x['category'] or '-'} | {', '.join(x['expected'])} | "
           f"{', '.join(x['top5'])} |" for x in miss]
    para = load(ROOT / "eval" / "retrieval_paraphrase_v0.jsonl")
    md += ["", "## 口语改写集（16 条，不提供意图先验）", "",
           "| 配置 | 说明 | Recall@3 | Hit@1 | 未命中 |", "|---|---|---|---|---|"]
    para_sum = {}
    for cid, name, kw, needs_model in PARA_CONFIGS:
        if needs_model and args.mode == "offline":
            continue
        r3 = h1 = 0
        missed = []
        for q in para:
            refs = retriever.search(q["query"], on=today, k=12, **kw).refs
            ok3 = all(e in refs[:3] for e in q["expected"])
            r3 += ok3
            h1 += bool(refs) and refs[0] in q["expected"]
            if not ok3:
                missed.append(q["id"])
        para_sum[cid] = {"name": name, "recall@3": r3, "hit@1": h1, "missed": missed}
        md.append(f"| {cid} | {name} | {r3}/{len(para)} | {h1}/{len(para)} | {', '.join(missed) or '-'} |")
        print(f"改写集 {cid} {name}: R@3 {r3}/{len(para)} H@1 {h1}/{len(para)} miss {missed}", flush=True)
    summary["paraphrase"] = para_sum
    (out / f"retrieval_{args.mode}.json").write_text(json.dumps(
        {"summary": summary, "cases": {cid: pc for cid, pc in rows}}, ensure_ascii=False, indent=1), encoding="utf-8")
    if emb:
        md += ["", f"向量模型 `{s.embed_model}`（本次调用接口 {emb.api_calls} 次，其余命中磁盘缓存），"
                   f"重排模型 `{s.rerank_model}`（调用 {rr.api_calls} 次）。"]
    (out / f"retrieval_{args.mode}.md").write_text("\n".join(md) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
