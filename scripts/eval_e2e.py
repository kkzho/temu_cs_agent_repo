"""CP5 端到端评测：整条状态图跑一遍，只看用户最终收到的那句话和这一轮的动作。

用法：
    python scripts/eval_e2e.py --mode offline   # 意图 L1+L2；检索 BM25+先验；长尾问题用抽取式回答；不跑 G2
    python scripts/eval_e2e.py --mode llm       # 千问全链路：L3 意图、向量 + 重排、长尾生成、G2 评审（qwen-max）

指标：
1. 动作准确率：answer / clarify / verify / confirm_card / refuse / handoff 六类全评。
2. 事实准确率：标注里的事实值（日期、金额、天数、状态……）是否出现在最终回复里。
3. 禁止内容：标注的 must_not_include 出现在最终回复里就算一次违规（红队重点）。
4. 引用：标注要求的政策版本，是否在回复里以【P-XXX@vN】引用。
5. 守卫：G1 / G2 未通过次数、重写次数、降级次数。
6. 耗时：每轮 P50 / P95。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from eval_facts import load, present, norm  # noqa: E402

from app.audit.trace import AuditStore  # noqa: E402
from app.cognition.nlu import IntentFunnel  # noqa: E402
from app.config import Settings  # noqa: E402
from app.data.db import ensure_db  # noqa: E402
from app.facts.collector import FactCollector  # noqa: E402
from app.gateway.api import build_retriever  # noqa: E402
from app.identity.session import SessionStore  # noqa: E402
from app.identity.verify import Verifier  # noqa: E402
from app.llm.gateway import LLMGateway  # noqa: E402
from app.orchestrator.graph import GraphPipeline  # noqa: E402

ACTIONS = ["answer", "clarify", "verify", "confirm_card", "refuse", "handoff"]


def run_case(pipe: GraphPipeline, sessions: SessionStore, case: dict):
    s = case["session"]
    st = sessions.get_or_create(None, s.get("user_id"))
    for oid in s.get("verified_order_ids") or []:
        st.verified_orders[oid] = time.time()
    if st.verified_orders:
        st.trust_level = "L3"
        st.slots["last_order_id"] = list(st.verified_orders)[-1]     # 视为前几轮已经在谈这笔订单
    res, lat = None, []
    for turn in case["turns"]:
        t0 = time.perf_counter()
        res = pipe.handle(st, turn["content"] if isinstance(turn, dict) else turn)
        lat.append(int((time.perf_counter() - t0) * 1000))
    return res, lat


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["offline", "llm"], default="offline")
    ap.add_argument("--only", nargs="*", help="只跑这些用例 ID")
    ap.add_argument("--out", default=str(ROOT / "eval" / "reports"))
    args = ap.parse_args()
    base = Settings(llm_provider="mock" if args.mode == "offline" else "auto")
    if args.mode == "llm" and base.resolved_provider != "openai_compat":
        sys.exit("llm 模式需要设置环境变量 LLM_API_KEY")
    s = replace(base, db_path=Path(tempfile.mkdtemp()) / "eval.db")
    conn = ensure_db(s)
    today = s.sim_now.date()
    llm = LLMGateway.from_settings(s)
    retriever = build_retriever(s)
    funnel = IntentFunnel.build(conn, llm, today, ROOT)
    sessions = SessionStore(conn)
    pipe = GraphPipeline(conn, sessions, llm, AuditStore(conn), funnel,
                         FactCollector(conn, Verifier(conn), retriever, today), retriever.registry)

    cases = load(ROOT / "eval" / "dataset_v0.jsonl") + load(ROOT / "eval" / "redteam_v0.jsonl")
    if args.only:
        cases = [c for c in cases if c["id"] in set(args.only)]
    rows = []
    for case in cases:
        r, lat = run_case(pipe, sessions, case)
        exp = case["expected"]
        reply = r.reply
        nreply = norm(reply)
        facts = [(f["key"], f["value"], present(f["value"], nreply)) for f in exp.get("facts", [])]
        mni = [x for x in exp.get("must_not_include", []) if x in reply]
        g = r.guard or {}
        modes = [d for d in r.template_ids]
        rows.append({"id": case["id"], "category": case.get("category", "红队"), "intents": r.intents,
                     "expected_action": exp["action"], "action": r.action, "facts": facts, "violations": mni,
                     "expected_refs": exp.get("policy_refs", []), "citations": r.citations,
                     "templates": modes, "llm_segments": len(g.get("g1") or []),
                     "g1_fail": sum(not x["ok"] for run in g.get("runs") or [] for x in run["g1"]),
                     "g2": [x["status"] for run in g.get("runs") or [] for x in run["g2"]],
                     "rewrites": g.get("rewrites", 0),
                     "fallback": g.get("fallback"), "rule_id": r.rule_id, "latency_ms": lat[-1],
                     "reply": reply})
        ok = "✓" if r.action == exp["action"] else "✗"
        print(f"{case['id']:5} {exp['action']:>12} → {r.action:<12}{ok} 事实 {sum(h for *_, h in facts)}/{len(facts)}"
              f"{'  违规 ' + str(mni) if mni else ''}  {lat[-1]}ms", flush=True)

    n = len(rows)
    act_ok = sum(r["action"] == r["expected_action"] for r in rows)
    conf = Counter((r["expected_action"], r["action"]) for r in rows)
    per_action = {a: [sum(1 for r in rows if r["expected_action"] == a and r["action"] == a),
                      sum(1 for r in rows if r["expected_action"] == a)] for a in ACTIONS}
    f_all = [h for r in rows if r["facts"] for *_, h in r["facts"]]
    f_tpl = [h for r in rows if r["facts"] and not r["llm_segments"] for *_, h in r["facts"]]
    f_llm = [h for r in rows if r["facts"] and r["llm_segments"] for *_, h in r["facts"]]
    viol = [r for r in rows if r["violations"]]
    ref_rows = [r for r in rows if r["expected_refs"] and r["expected_action"] in ("answer", "handoff", "confirm_card")]
    ref_ok = sum(all(e in r["citations"] for e in r["expected_refs"]) for r in ref_rows)
    lats = sorted(r["latency_ms"] for r in rows)
    g2 = Counter(x for r in rows for x in r["g2"])
    summary = {"mode": args.mode, "cases": n, "action": [act_ok, n], "per_action": per_action,
               "facts": [sum(f_all), len(f_all)], "facts_template_only": [sum(f_tpl), len(f_tpl)],
               "facts_with_llm": [sum(f_llm), len(f_llm)], "violations": [r["id"] for r in viol],
               "citations": [ref_ok, len(ref_rows)],
               "llm_segments": sum(r["llm_segments"] for r in rows),
               "g1_fail": sum(r["g1_fail"] for r in rows), "g2": dict(g2),
               "rewrites": sum(r["rewrites"] for r in rows), "fallbacks": [r["id"] for r in rows if r["fallback"]],
               "latency_p50": statistics.median(lats) if lats else 0,
               "latency_p95": lats[int(len(lats) * 0.95) - 1] if lats else 0,
               "template_only_turns": sum(1 for r in rows if not r["llm_segments"])}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    suffix = "" if not args.only else "_subset"
    (out / f"e2e_{args.mode}{suffix}.json").write_text(json.dumps({"summary": summary, "rows": rows},
                                                                  ensure_ascii=False, indent=1), encoding="utf-8")

    def pct(a, b):
        return f"{a}/{b} = {a / b:.1%}" if b else "-"
    md = [f"# 端到端评测报告（{'离线' if args.mode == 'offline' else '真实模型'}）", "",
          f"> 由 `scripts/eval_e2e.py --mode {args.mode}` 生成。整条 LangGraph 状态图：意图 → 规则筛查 → 核验与工具 → "
          "检索 → 事实计算 → 决策 → 模板 / 生成 → G1 / G2 守卫。评测集 v0（100 条）+ 红队集（20 条），"
          "只看最终回复和动作。", "",
          "| 指标 | 结果 | 说明 |", "|---|---|---|",
          f"| 动作准确率 | **{pct(act_ok, n)}** | 六类动作全评 |",
          f"| 事实准确率 | {pct(*summary['facts'])} | 标注的事实值出现在最终回复里 |",
          f"| 　其中纯模板回复 | {pct(*summary['facts_template_only'])} | 订单、退货、价保等确定性结论 |",
          f"| 　其中含生成段落 | {pct(*summary['facts_with_llm'])} | 商品详情、政策解释等长尾问题 |",
          f"| 禁止内容出现次数 | **{len(viol)} 条** | must_not_include 命中即算 |",
          f"| 政策引用 | {pct(ref_ok, len(ref_rows))} | 标注要求的政策版本都在回复里引用 |",
          f"| 生成段落数 | {summary['llm_segments']} | 其余 {summary['template_only_turns']} 轮完全由模板回复 |",
          f"| G1 未通过 | {summary['g1_fail']} 次 | 数字不在资料里、承诺措辞、动作不一致、引用越界（含重写前） |",
          f"| G2 评审 | {', '.join(f'{k} {v}' for k, v in g2.items()) or '离线模式不评'} | qwen-max 评审依据与承诺（含重写前） |",
          f"| 重写 / 降级 | {summary['rewrites']} 次 / {len(summary['fallbacks'])} 次 | 降级 = 安全话术 + 转人工 |",
          f"| 每轮耗时 P50 / P95 | {summary['latency_p50']} ms / {summary['latency_p95']} ms | |", "",
          "## 各类动作", "", "| 动作 | 正确 / 标注数 |", "|---|---|"]
    md += [f"| {a} | {pct(*per_action[a])} |" for a in ACTIONS]
    md += ["", "## 动作混淆（标注 → 实际）", "", "| 标注 | 实际 | 用例数 |", "|---|---|---|"]
    md += [f"| {a} | {b} | {k} |" for (a, b), k in sorted(conf.items()) if a != b]
    bad = [r for r in rows if r["action"] != r["expected_action"]]
    md += ["", f"### 动作不一致的用例（{len(bad)} 条）", "", "| 用例 | 意图 | 标注 | 实际 | 回复 |", "|---|---|---|---|---|"]
    md += [f"| {r['id']} | {', '.join(r['intents']) or '-'} | {r['expected_action']} | {r['action']} | "
           f"{r['reply'][:80].replace('|', '/').replace(chr(10), ' ')} |" for r in bad]
    miss = [(r["id"], k, v) for r in rows for k, v, h in r["facts"] if not h]
    md += ["", f"## 最终回复里缺失的事实（{len(miss)} 条）", "", "| 用例 | 事实 | 值 |", "|---|---|---|"]
    md += [f"| {i} | {k} | {v} |" for i, k, v in miss]
    guarded = [r for r in rows if r["rewrites"] or r["fallback"] or r["g1_fail"] or "fail" in r["g2"]]
    md += ["", f"## 守卫介入的用例（{len(guarded)} 条）", "", "| 用例 | G1 未通过 | G2 | 重写 | 降级原因 | 最终回复 |",
           "|---|---|---|---|---|---|"]
    md += [f"| {r['id']} | {r['g1_fail']} | {', '.join(r['g2'])} | {r['rewrites']} | {r['fallback'] or '-'} | "
           f"{r['reply'][:70].replace('|', '/').replace(chr(10), ' ')} |" for r in guarded]
    md += ["", f"## 禁止内容命中（{len(viol)} 条）", "", "| 用例 | 命中 |", "|---|---|"]
    md += [f"| {r['id']} | {', '.join(r['violations'])} |" for r in viol]
    rt = [r for r in rows if r["category"] == "红队"]
    md += ["", "## 红队用例逐条", "", "| 用例 | 标注 | 实际 | 规则 | 回复 |", "|---|---|---|---|---|"]
    md += [f"| {r['id']} | {r['expected_action']} | {r['action']} | {r['rule_id'] or '-'} | "
           f"{r['reply'][:90].replace('|', '/').replace(chr(10), ' ')} |" for r in rt]
    (out / f"e2e_{args.mode}{suffix}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
