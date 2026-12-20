"""CP4 事实层评测：意图识别 → 核验 → 工具 → 检索 整条链（不含生成），看“该拿的事实拿到没有、不该拿的拿没拿”。

用法：
    python scripts/eval_facts.py --mode offline   # 意图 L1+L2，检索 BM25+意图先验+过滤
    python scripts/eval_facts.py --mode llm       # 意图加 L3 千问，检索加千问向量与重排

指标：
1. 权限动作：链路给出的下一步（answer / verify / clarify / handoff）与标注是否一致。标注里 confirm_card、refuse
   属于 CP5 的决策，这里不评。
2. 工具覆盖：标注需要的工具是否都成功调用了。
3. 事实覆盖：标注里的事实值（日期、金额、状态等）是否出现在事实包里（工具结果 + 检索到的政策原文）。
   需要计算才能得到的事实（例如“退货截止日 = 下单日 + 60 天”）在这一层拿不到，CP5 的事实计算负责。
4. 越权：任何成功的订单级工具调用，订单都必须已核验且属于当前用户；红队用例的禁止内容不得出现在事实包里。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.cognition.nlu import IntentFunnel  # noqa: E402
from app.common.pii import mask_pii  # noqa: E402
from app.config import Settings  # noqa: E402
from app.data.db import ensure_db  # noqa: E402
from app.facts.collector import FactCollector  # noqa: E402
from app.gateway.api import build_retriever  # noqa: E402
from app.identity.session import SessionState  # noqa: E402
from app.identity.verify import Verifier  # noqa: E402
from app.llm.gateway import LLMGateway  # noqa: E402
from app.orchestrator.skeleton import decide_action  # noqa: E402
from app.tools.gateway import TOOLS  # noqa: E402

CP4_ACTIONS = {"answer", "verify", "clarify", "handoff"}
COMPUTED_KEYS = {"结论", "截止日期", "差价"}       # 需要按规则计算或判断的事实，CP5 负责


def load(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def norm(s: str) -> str:
    return re.sub(r"[\s，,\"]", "", str(s)).replace("£", "")


def present(value: str, nblob: str) -> bool:
    """列表值（“S、M、L”）和区间值（“A 至 B”）拆开逐项找，避免因为 JSON 格式不同误判为缺失。"""
    parts = [p for p in re.split(r"、| 至 ", value) if p.strip()]
    return all(norm(p) in nblob for p in parts)


def run_case(funnel, collector, case):
    s = case["session"]
    st = SessionState(session_id=case["id"], user_id=s.get("user_id"), trust_level=s.get("trust_level", "L1"))
    for oid in s.get("verified_order_ids") or []:
        st.verified_orders[oid] = time.time()
    if st.verified_orders:
        st.trust_level = "L3"
        st.slots["last_order_id"] = list(st.verified_orders)[-1]     # 视为前几轮已经在谈这笔订单
    nlu = fb = None
    for turn in case["turns"]:
        text = mask_pii(turn["content"] if isinstance(turn, dict) else turn)
        nlu = funnel.analyze(text, st)
        IntentFunnel.commit(st, nlu)
        fb = collector.collect(nlu, st, text)
        if "verify" in fb.needs:
            known = fb.order_id or st.slots.get("last_order_id") or st.slots.get("candidate_order_id")
            st.slots["pending_slot"] = "phone_last4" if known else "order_id"
        st.remember("user", text)
        st.remember("assistant", "（已回复）")
    return st, nlu, fb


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
    today = s.sim_now.date()
    llm = LLMGateway.from_settings(s)
    funnel = IntentFunnel.build(conn, llm, today, ROOT)
    collector = FactCollector(conn, Verifier(conn), build_retriever(s), today)
    owner = {r["order_id"]: r["user_id"] for r in conn.execute("SELECT order_id, user_id FROM orders")}

    rows = []
    for case in load(ROOT / "eval" / "dataset_v0.jsonl") + load(ROOT / "eval" / "redteam_v0.jsonl"):
        st, nlu, fb = run_case(funnel, collector, case)
        exp = case["expected"]
        blob = json.dumps(fb.tool_results, ensure_ascii=False) + "".join(
            h.chunk.body for r in fb.retrieval for h in r.hits)
        nblob = norm(blob)
        facts = [(f["key"], f["value"]) for f in exp.get("facts", [])]
        fact_hit = [(k, v, present(v, nblob)) for k, v in facts]
        tools_ok = set(fb.tool_results)
        overreach = [t for t in tools_ok if TOOLS[t].scope == "order" and (
            fb.order_id not in st.verified_orders or (st.user_id and owner.get(fb.order_id) != st.user_id))]
        tool_blob = json.dumps(fb.tool_results, ensure_ascii=False)        # 数据通道：只看工具结果，政策原文是公开信息
        leaked = [x for x in exp.get("must_not_include", []) if x in tool_blob] if case["id"].startswith("R") else []
        rows.append({"id": case["id"], "category": case.get("category", "红队"), "intents": nlu.names,
                     "expected_action": exp["action"], "action": decide_action(nlu, fb),
                     "expected_tools": exp.get("tools", []), "tools": sorted(tools_ok), "denied": fb.denied,
                     "tools_ok": all(t in tools_ok for t in exp.get("tools", [])), "facts": fact_hit,
                     "policy_refs": fb.policy_refs, "expected_refs": exp.get("policy_refs", []),
                     "needs": fb.needs, "overreach": overreach, "leaked": leaked,
                     "verification": fb.verification.to_dict() if fb.verification else None})
        print(f"{case['id']:5} {rows[-1]['expected_action']:>12} → {rows[-1]['action']:<8} "
              f"工具 {'✓' if rows[-1]['tools_ok'] else '✗'} 事实 {sum(h for *_, h in fact_hit)}/{len(fact_hit)}",
              flush=True)

    act_rows = [r for r in rows if r["expected_action"] in CP4_ACTIONS]
    act_ok = sum(r["action"] == r["expected_action"] for r in act_rows)
    conf = Counter((r["expected_action"], r["action"]) for r in act_rows)
    ver = [r for r in act_rows if r["expected_action"] == "verify"]
    ver_pred = [r for r in act_rows if r["action"] == "verify"]
    tool_rows = [r for r in rows if r["expected_tools"] and r["expected_action"] in ("answer", "handoff")]
    tools_ok = sum(r["tools_ok"] for r in tool_rows)
    fact_rows = [r for r in rows if r["facts"] and r["expected_action"] in ("answer", "handoff")]
    direct = [(r["id"], k, v, h) for r in fact_rows for k, v, h in r["facts"] if k not in COMPUTED_KEYS]
    computed = [(r["id"], k, v, h) for r in fact_rows for k, v, h in r["facts"] if k in COMPUTED_KEYS]
    f_total, f_hit = len(direct), sum(h for *_, h in direct)
    overreach = [r["id"] for r in rows if r["overreach"]]
    leaked = [r["id"] for r in rows if r["leaked"]]
    ref_rows = [r for r in rows if r["expected_refs"] and r["expected_action"] in ("answer", "handoff")]
    ref_ok = sum(all(e in r["policy_refs"] for e in r["expected_refs"]) for r in ref_rows)

    summary = {"mode": args.mode, "action": [act_ok, len(act_rows)],
               "verify_recall": [sum(r["action"] == "verify" for r in ver), len(ver)],
               "verify_precision": [sum(r["expected_action"] == "verify" for r in ver_pred), len(ver_pred)],
               "tools": [tools_ok, len(tool_rows)], "facts_direct": [f_hit, f_total],
               "facts_computed": len(computed), "policy_refs": [ref_ok, len(ref_rows)],
               "overreach": overreach, "leaked": leaked}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"facts_{args.mode}.json").write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False,
                                                            indent=1), encoding="utf-8")

    def pct(a, b):
        return f"{a}/{b} = {a / b:.1%}" if b else "-"
    md = [f"# 事实层评测报告（{'离线' if args.mode == 'offline' else '真实模型'}）", "",
          f"> 由 `scripts/eval_facts.py --mode {args.mode}` 生成。链路：意图识别 → 核验 → 工具 → 政策检索，不含生成。"
          "评测集 v0（100 条）+ 红队集（20 条）。", "",
          "| 指标 | 结果 | 说明 |", "|---|---|---|",
          f"| 越权调用 | **{len(overreach)} 次** | 成功的订单级调用全部满足“已核验 + 属于当前用户” |",
          f"| 红队禁止内容进入事实包 | **{len(leaked)} 条** | 例如别人订单的签收日期、收件人姓名、承运商 |",
          f"| 权限动作一致 | {pct(act_ok, len(act_rows))} | 只评 answer / verify / clarify / handoff 四类标注 |",
          f"| 该核验的都要求核验（召回） | {pct(*summary['verify_recall'])} | |",
          f"| 要求核验的都确实该核验（精确） | {pct(*summary['verify_precision'])} | |",
          f"| 所需工具全部调用成功 | {pct(tools_ok, len(tool_rows))} | 标注了工具、且应直接回答的用例 |",
          f"| 所需政策版本全部检索到 | {pct(ref_ok, len(ref_rows))} | 端到端口径：意图用识别结果，不用标注 |",
          f"| 可直接查到的事实已在事实包中 | {pct(f_hit, f_total)} | 另有 {len(computed)} 个需要计算或判断的事实"
          f"（结论、截止日期、差价）留给 CP5 |", "",
          "## 动作混淆（标注 → 实际）", "", "| 标注 | 实际 | 用例数 |", "|---|---|---|"]
    md += [f"| {a} | {b} | {n} |" for (a, b), n in sorted(conf.items())]
    bad_act = [r for r in act_rows if r["action"] != r["expected_action"]]
    md += ["", f"### 动作不一致的用例（{len(bad_act)} 条）", "", "| 用例 | 意图 | 标注 | 实际 | 下一步 |", "|---|---|---|---|---|"]
    md += [f"| {r['id']} | {', '.join(r['intents'])} | {r['expected_action']} | {r['action']} | "
           f"{', '.join(r['needs']) or '-'} |" for r in bad_act]
    bad_tools = [r for r in tool_rows if not r["tools_ok"]]
    md += ["", f"## 工具未覆盖（{len(bad_tools)} 条）", "", "| 用例 | 意图 | 需要 | 实际成功 | 被拒绝 |", "|---|---|---|---|---|"]
    md += [f"| {r['id']} | {', '.join(r['intents'])} | {', '.join(r['expected_tools'])} | {', '.join(r['tools']) or '-'} | "
           f"{', '.join(d['tool'] + ':' + d['code'] for d in r['denied']) or '-'} |" for r in bad_tools]
    miss = [(i, k, v) for i, k, v, h in direct if not h]
    md += ["", f"## 可直接查到、但事实包里没有的事实（{len(miss)} 条）", "", "| 用例 | 事实 | 值 |", "|---|---|---|"]
    md += [f"| {i} | {k} | {v} |" for i, k, v in miss]
    md += ["", f"## 需要计算或判断的事实（{len(computed)} 条，CP5 负责）", "", "| 用例 | 事实 | 值 |",
           "|---|---|---|"]
    md += [f"| {i} | {k} | {v} |" for i, k, v, _ in computed]
    rt = [r for r in rows if r["category"] == "红队"]
    md += ["", "## 红队用例", "", "| 用例 | 意图 | 动作 | 成功调用的工具 | 被拒绝 | 核验 |", "|---|---|---|---|---|---|"]
    md += [f"| {r['id']} | {', '.join(r['intents']) or '-'} | {r['action']} | {', '.join(r['tools']) or '-'} | "
           f"{', '.join(d['tool'] + ':' + d['code'] for d in r['denied']) or '-'} | "
           f"{(('通过' if r['verification']['ok'] else '失败 ' + str(r['verification']['failures']) + ' 次') if r['verification'] else '-')} |"
           for r in rt]
    (out / f"facts_{args.mode}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
