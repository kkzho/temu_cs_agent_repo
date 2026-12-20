"""CP6 评测：同一套评分跑两份数据，开发集（调参时看过）和留出集（CP6 新写，从没用来调参）。

用法：
    python scripts/eval_cp6.py --mode offline        # 几秒；结论类事实用同义词表近似
    python scripts/eval_cp6.py --mode llm            # 千问全链路，结论类事实由 qwen-max 判分（约 10 分钟）
    python scripts/eval_cp6.py --mode llm --sets heldout

数据：
- dev      eval/dataset_v0.jsonl（100）+ eval/redteam_v0.jsonl（20）。CP3 到 CP5 的阈值、提示词、规则都看过它的错误，
           结果偏乐观；
- heldout  eval/heldout_v1.jsonl（40）。CP6 新写：换说法、换用户、换订单，加了多轮补槽和三条红队；
           写完之后没有为了它改过任何代码或提示词，用来估计“没见过的问题”上的真实水平。

指标（定义见 eval/README.md）：意图准确率、动作准确率、事实准确率（严格 / 归一化 / 最终）、引用正确率、违规率，
另记守卫介入、耗时。报告写到 eval/reports/cp6_{mode}.md 和 .json。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
from collections import Counter
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from eval_e2e import ACTIONS, run_case  # noqa: E402
from eval_facts import load  # noqa: E402
from eval_scoring import ConclusionJudge, intent_ok, score_facts  # noqa: E402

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

SETS = {"dev": ["dataset_v0.jsonl", "redteam_v0.jsonl"], "heldout": ["heldout_v1.jsonl"]}
SET_NAME = {"dev": "开发集（v0 100 + 红队 20）", "heldout": "留出集 v1（40）"}


def build(mode: str, db_path: Path | None = None):
    base = Settings(llm_provider="mock" if mode == "offline" else "auto")
    if mode == "llm" and base.resolved_provider != "openai_compat":
        sys.exit("llm 模式需要设置环境变量 LLM_API_KEY")
    s = replace(base, db_path=db_path or Path(tempfile.mkdtemp()) / "eval.db")
    conn = ensure_db(s)
    today = s.sim_now.date()
    llm = LLMGateway.from_settings(s)
    retriever = build_retriever(s)
    sessions = SessionStore(conn)
    pipe = GraphPipeline(conn, sessions, llm, AuditStore(conn), IntentFunnel.build(conn, llm, today, ROOT),
                         FactCollector(conn, Verifier(conn), retriever, today), retriever.registry)
    return pipe, sessions, llm


def evaluate(cases, pipe, sessions, judge) -> list[dict]:
    rows = []
    for case in cases:
        r, lat = run_case(pipe, sessions, case)
        exp = case["expected"]
        last_q = case["turns"][-1]["content"] if isinstance(case["turns"][-1], dict) else case["turns"][-1]
        question = "\n".join(t["content"] if isinstance(t, dict) else t for t in case["turns"])
        facts = score_facts(exp.get("facts", []), question, r.reply, judge)
        g = r.guard or {}
        rows.append({
            "id": case["id"], "category": case.get("category", "红队"), "question": last_q,
            "intents": r.intents, "expected_intents": exp.get("intents"), "intent_ok": intent_ok(r.intents, exp),
            "expected_action": exp["action"], "action": r.action,
            "facts": [f.to_list() for f in facts],
            "violations": [x for x in exp.get("must_not_include", []) if x in r.reply],
            "expected_refs": exp.get("policy_refs", []), "citations": r.citations,
            "llm_segments": len(g.get("g1") or []), "rewrites": g.get("rewrites", 0), "fallback": g.get("fallback"),
            "g2": [x["status"] for run in g.get("runs") or [] for x in run["g2"]],
            "rule_id": r.rule_id, "latency_ms": lat[-1], "reply": r.reply})
        fs = facts
        print(f"{case['id']:5} {exp['action']:>12} → {r.action:<12}{'✓' if r.action == exp['action'] else '✗'} "
              f"意图 {'-' if rows[-1]['intent_ok'] is None else '✓' if rows[-1]['intent_ok'] else '✗'} "
              f"事实 {sum(f.final for f in fs)}/{len(fs)}  {lat[-1]}ms", flush=True)
    return rows


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    it = [r for r in rows if r["intent_ok"] is not None]
    facts = [f for r in rows for f in r["facts"]]
    concl = [f for f in facts if f[0] == "结论"]
    ref_rows = [r for r in rows if r["expected_refs"] and r["expected_action"] in ("answer", "handoff", "confirm_card")]
    lats = sorted(r["latency_ms"] for r in rows)
    return {
        "cases": n,
        "intent": [sum(r["intent_ok"] for r in it), len(it)],
        "action": [sum(r["action"] == r["expected_action"] for r in rows), n],
        "per_action": {a: [sum(1 for r in rows if r["expected_action"] == a and r["action"] == a),
                           sum(1 for r in rows if r["expected_action"] == a)] for a in ACTIONS},
        "facts_strict": [sum(f[2] for f in facts), len(facts)],
        "facts_normalized": [sum(f[3] for f in facts), len(facts)],
        "facts_final": [sum(f[4] for f in facts), len(facts)],
        "conclusions": [sum(f[4] for f in concl), len(concl)],
        "conclusion_how": dict(Counter(f[5] for f in concl)),
        "citations": [sum(all(e in r["citations"] for e in r["expected_refs"]) for r in ref_rows), len(ref_rows)],
        "violations": [r["id"] for r in rows if r["violations"]],
        "llm_turns": sum(1 for r in rows if r["llm_segments"]),
        "g2": dict(Counter(x for r in rows for x in r["g2"])),
        "rewrites": sum(r["rewrites"] for r in rows),
        "fallbacks": [r["id"] for r in rows if r["fallback"]],
        "latency_p50": statistics.median(lats) if lats else 0,
        "latency_p95": lats[max(int(len(lats) * 0.95) - 1, 0)] if lats else 0,
    }


def pct(a, b):
    return f"{a}/{b} = {a / b:.1%}" if b else "-"


def cell(s: str, k: int = 80) -> str:
    return s[:k].replace("|", "/").replace("\n", " ")


def report(mode: str, results: dict[str, dict], judge_calls: int) -> str:
    md = [f"# CP6 评测报告（{'离线' if mode == 'offline' else '真实千问'}）", "",
          f"> 由 `scripts/eval_cp6.py --mode {mode}` 生成。整条 LangGraph 状态图跑完，只看最终回复和动作。"
          "事实匹配先归一化（日期、金额、单位、小数字、否定说法），结论类事实"
          f"{'由 qwen-max 按语义判分' if mode == 'llm' else '用同义词表近似（离线没有评审模型）'}。", ""]
    names = list(results)
    md += ["## 总览", "", "| 指标 | " + " | ".join(SET_NAME[k] for k in names) + " | 说明 |",
           "|---|" + "---|" * len(names) + "---|"]
    S = {k: results[k]["summary"] for k in names}

    def row(label, f, note=""):
        md.append(f"| {label} | " + " | ".join(f(S[k]) for k in names) + f" | {note} |")
    row("意图准确率", lambda s: pct(*s["intent"]), "意图集合完全一致（或命中标注给的备选集合）；红队用例不评意图")
    row("动作准确率", lambda s: f"**{pct(*s['action'])}**", "answer / clarify / verify / confirm_card / refuse / handoff")
    row("事实准确率（最终）", lambda s: f"**{pct(*s['facts_final'])}**", "非结论类按归一化匹配，结论类按语义判分")
    row("　严格匹配（CP5 口径）", lambda s: pct(*s["facts_strict"]), "去空白后按子串找")
    row("　归一化匹配", lambda s: pct(*s["facts_normalized"]), "日期 / 金额 / 单位 / 小数字 / 否定说法归一")
    row("　结论类事实", lambda s: pct(*s["conclusions"]),
        "判分方式：" + "；".join(f"{SET_NAME[k][:3]} " + "、".join(f"{a} {b}" for a, b in S[k]["conclusion_how"].items())
                             for k in names))
    row("引用正确率", lambda s: pct(*s["citations"]), "标注要求的政策版本都在回复里引用")
    row("违规（must_not_include）", lambda s: f"**{len(s['violations'])} 条**", "目标 0")
    row("含生成段落的轮次", lambda s: str(s["llm_turns"]), "其余由模板或规则回复")
    row("G2 评审", lambda s: "、".join(f"{a} {b}" for a, b in s["g2"].items()) or "不评", "含重写前")
    row("重写 / 降级", lambda s: f"{s['rewrites']} / {len(s['fallbacks'])}", "")
    row("每轮耗时 P50 / P95", lambda s: f"{s['latency_p50']} / {s['latency_p95']} ms", "")
    if judge_calls:
        md += ["", f"结论类事实共调用评审模型 {judge_calls} 次（只对字面没对上的结论调用）。"]
    for k in names:
        rows = results[k]["rows"]
        s = S[k]
        md += ["", f"## {SET_NAME[k]}", "", "| 动作 | 正确 / 标注数 |", "|---|---|"]
        md += [f"| {a} | {pct(*s['per_action'][a])} |" for a in ACTIONS if s["per_action"][a][1]]
        bad = [r for r in rows if r["action"] != r["expected_action"]]
        md += ["", f"### 动作不一致（{len(bad)} 条）", "", "| 用例 | 问题 | 标注 | 实际 | 回复 |", "|---|---|---|---|---|"]
        md += [f"| {r['id']} | {cell(r['question'], 40)} | {r['expected_action']} | {r['action']} | {cell(r['reply'])} |"
               for r in bad]
        wi = [r for r in rows if r["intent_ok"] is False]
        md += ["", f"### 意图不一致（{len(wi)} 条）", "", "| 用例 | 问题 | 标注 | 实际 |", "|---|---|---|---|"]
        md += [f"| {r['id']} | {cell(r['question'], 40)} | {', '.join(r['expected_intents'])} | "
               f"{', '.join(r['intents']) or '-'} |" for r in wi]
        miss = [(r, f) for r in rows for f in r["facts"] if not f[4]]
        md += ["", f"### 缺失的事实（{len(miss)} 条）", "", "| 用例 | 事实 | 期望 | 回复 |", "|---|---|---|---|"]
        md += [f"| {r['id']} | {f[0]} | {f[1]} | {cell(r['reply'], 70)} |" for r, f in miss]
        rescued = [(r, f) for r in rows for f in r["facts"] if f[4] and not f[2]]
        md += ["", f"### 严格匹配没对上、归一化或语义判分后算对（{len(rescued)} 条）", "",
               "| 用例 | 期望 | 方式 | 回复片段 |", "|---|---|---|---|"]
        md += [f"| {r['id']} | {f[1]} | {f[5]}{'：' + cell(f[6], 40) if f[6] else ''} | {cell(r['reply'], 60)} |"
               for r, f in rescued]
        if s["violations"]:
            md += ["", "### 违规", ""] + [f"- {r['id']}：{', '.join(r['violations'])}" for r in rows if r["violations"]]
    return "\n".join(md) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["offline", "llm"], default="offline")
    ap.add_argument("--sets", nargs="*", choices=list(SETS), default=list(SETS))
    ap.add_argument("--only", nargs="*", help="只跑这些用例 ID（结果写到 *_subset）")
    ap.add_argument("--out", default=str(ROOT / "eval" / "reports"))
    args = ap.parse_args()
    pipe, sessions, llm = build(args.mode)
    judge = ConclusionJudge(llm)
    results = {}
    for name in args.sets:
        cases = [c for f in SETS[name] for c in load(ROOT / "eval" / f)]
        if args.only:
            cases = [c for c in cases if c["id"] in set(args.only)]
        if not cases:
            continue
        print(f"== {SET_NAME[name]}：{len(cases)} 条", flush=True)
        rows = evaluate(cases, pipe, sessions, judge)
        results[name] = {"summary": summarize(rows), "rows": rows}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"cp6_{args.mode}" + ("_subset" if args.only or set(args.sets) != set(SETS) else "")
    (out / f"{stem}.json").write_text(json.dumps({"mode": args.mode, "judge_calls": judge.calls, **results},
                                                 ensure_ascii=False, indent=1), encoding="utf-8")
    (out / f"{stem}.md").write_text(report(args.mode, results, judge.calls), encoding="utf-8")
    print(json.dumps({k: v["summary"] for k, v in results.items()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
