"""CP7 评测：CP6 的同一套评分，多一份留出集 v2，并可重复跑几遍看波动。

用法：
    python scripts/eval_cp7.py --mode offline                     # 几秒
    python scripts/eval_cp7.py --mode llm                         # 千问全链路，三份数据各跑一遍（约 12 分钟）
    python scripts/eval_cp7.py --mode llm --sets heldout2 --repeat 3   # 只跑 v2，重复 3 遍看结果稳不稳

数据：
- dev       eval/dataset_v0.jsonl + eval/redteam_v0.jsonl（120）：CP3 到 CP6 调参时都看过；
- heldout   eval/heldout_v1.jsonl（40）：CP6 写的留出集。CP7 按它发现的问题修了代码，所以它也不再是“没见过的”；
- heldout2  eval/heldout_v2.jsonl（48）：CP7 修完以后才生成（scripts/gen_heldout_v2.py），标注由脚本从原始数据算出，
            问题由 qwen-max 改写成口语。生成之后没有再改过代码、规则或提示词，用来估计修复后的真实水平。

报告写到 eval/reports/cp7_{mode}.md 和 .json；--repeat 大于 1 时另写每一遍的结果和逐条是否稳定。
加 --db 保留评测库，每一轮的 Trace 都在里面，scripts/run_report.py 据此统计耗时、调用量和成本。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import eval_cp6 as base  # noqa: E402
from eval_facts import load  # noqa: E402
from eval_scoring import ConclusionJudge  # noqa: E402

base.SETS["heldout2"] = ["heldout_v2.jsonl"]
base.SET_NAME.update({"heldout": "留出集 v1（40，已按它修过）", "heldout2": "留出集 v2（48，修复后新写）"})


def report(mode: str, results: dict, judge_calls: int, runs: list[dict] | None = None) -> str:
    md = base.report(mode, results, judge_calls)
    md = md.replace("# CP6 评测报告", "# CP7 评测报告", 1).replace("scripts/eval_cp6.py", "scripts/eval_cp7.py", 1)
    if runs and len(runs) > 1:
        md += "\n## 重复运行的波动\n\n同样的数据、同样的代码，真实模型跑了多遍：\n\n"
        md += "| 数据 | 指标 | " + " | ".join(f"第 {i + 1} 遍" for i in range(len(runs))) + " |\n"
        md += "|---|---|" + "---|" * len(runs) + "\n"
        for name in runs[0]:
            for key, label in (("action", "动作"), ("facts_final", "事实（最终）"), ("intent", "意图")):
                md += f"| {base.SET_NAME[name]} | {label} | " + " | ".join(
                    f"{r[name]['summary'][key][0]}/{r[name]['summary'][key][1]}" for r in runs) + " |\n"
        for name in runs[0]:
            unstable = []
            for i, row in enumerate(runs[0][name]["rows"]):
                outs = [(r[name]["rows"][i]["action"], sum(f[4] for f in r[name]["rows"][i]["facts"])) for r in runs]
                if len(set(outs)) > 1:
                    unstable.append(f"{row['id']}（" + "、".join(f"{a}/{n}" for a, n in outs) + "）")
            md += f"\n{base.SET_NAME[name]}：动作或事实数在各遍之间不一致的用例 {len(unstable)} 条" + \
                  (("：" + "；".join(unstable)) if unstable else "") + "\n"
    return md


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["offline", "llm"], default="offline")
    ap.add_argument("--sets", nargs="*", choices=list(base.SETS), default=list(base.SETS))
    ap.add_argument("--only", nargs="*", help="只跑这些用例 ID（结果写到 *_subset）")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--out", default=str(ROOT / "eval" / "reports"))
    ap.add_argument("--db", help="评测用的 SQLite 路径（默认临时目录）。保留下来可以用 scripts/run_report.py 出运行报告")
    args = ap.parse_args()
    pipe, sessions, llm = base.build(args.mode, Path(args.db) if args.db else None)
    judge = ConclusionJudge(llm)
    runs = []
    for k in range(args.repeat):
        results = {}
        for name in args.sets:
            cases = [c for f in base.SETS[name] for c in load(ROOT / "eval" / f)]
            if args.only:
                cases = [c for c in cases if c["id"] in set(args.only)]
            if not cases:
                continue
            print(f"== 第 {k + 1} 遍 {base.SET_NAME[name]}：{len(cases)} 条", flush=True)
            rows = base.evaluate(cases, pipe, sessions, judge)
            results[name] = {"summary": base.summarize(rows), "rows": rows}
        runs.append(results)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    partial = args.only or set(args.sets) != set(base.SETS)
    stem = f"cp7_{args.mode}" + ("_subset" if partial else "") + (f"_x{args.repeat}" if args.repeat > 1 else "")
    payload = {"mode": args.mode, "judge_calls": judge.calls, **runs[0]}
    if args.repeat > 1:
        payload["runs"] = runs
    (out / f"{stem}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / f"{stem}.md").write_text(report(args.mode, runs[0], judge.calls, runs), encoding="utf-8")
    print(json.dumps({k: v["summary"] for k, v in runs[0].items()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
