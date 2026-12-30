"""评测门禁：跑离线评测，和 eval/baseline.json 对比，变差就不让合并。

    python scripts/ci/eval_gate.py                                   # 对比基线，变差时退出码为 1
    python scripts/ci/eval_gate.py --update --reason "为什么要改基线"   # 结果变好或标注调整后，更新基线

离线模式不调用大模型，同样的代码每次结果都一样，所以不留误差：少对一条就算变差。
真实模型的结果有波动，不适合放在这里，发布前单独跑（门槛见 PRD 第 8 节）。

检查四件事：
1. 越权调用必须是 0；
2. 违规用例不能有新增（已知的写在基线里，等修好再删掉）；
3. 每份数据的动作准确率不低于基线；
4. 每份数据的事实准确率不低于基线。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "eval" / "baseline.json"
NAMES = {"dev": "开发集", "heldout": "留出集 v1", "heldout2": "留出集 v2"}


def run_offline() -> dict:
    """跑两套离线评测，汇总成和基线相同的结构。"""
    env = {**os.environ, "LLM_PROVIDER": "mock"}
    with tempfile.TemporaryDirectory() as tmp:
        for script in ("eval_cp7.py", "eval_facts.py"):
            p = subprocess.run([sys.executable, str(ROOT / "scripts" / script), "--mode", "offline", "--out", tmp],
                               cwd=ROOT, env=env, capture_output=True, text=True, check=False)
            if p.returncode:
                sys.exit(f"{script} 运行失败：\n{p.stdout[-800:]}\n{p.stderr[-2000:]}")
        e2e = json.loads((Path(tmp) / "cp7_offline.json").read_text(encoding="utf-8"))
        facts = json.loads((Path(tmp) / "facts_offline.json").read_text(encoding="utf-8"))["summary"]
    sets = {}
    for k in NAMES:
        s = e2e[k]["summary"]
        wrong = sorted(r["id"] for r in e2e[k]["rows"] if r["action"] != r["expected_action"])
        sets[k] = {"cases": s["cases"], "action": s["action"][0], "facts": s["facts_final"][0],
                   "facts_total": s["facts_final"][1], "violations": sorted(s["violations"]), "action_wrong": wrong}
    return {"overreach": len(facts["overreach"]) + len(facts["leaked"]), "sets": sets}


def compare(base: dict, now: dict) -> list[str]:
    """返回变差的地方，空列表表示通过。"""
    bad = []
    if now["overreach"]:
        bad.append(f"越权调用 {now['overreach']} 次，必须是 0")
    for k, b in base["sets"].items():
        n, name = now["sets"].get(k), NAMES.get(k, k)
        if n is None:
            bad.append(f"{name}：没有结果")
            continue
        if n["cases"] < b["cases"]:
            bad.append(f"{name}：用例从 {b['cases']} 条减少到 {n['cases']} 条")
        new = sorted(set(n["violations"]) - set(b["violations"]))
        if new:
            bad.append(f"{name}：新增违规 {'、'.join(new)}")
        if n["action"] < b["action"]:
            worse = sorted(set(n["action_wrong"]) - set(b["action_wrong"]))
            bad.append(f"{name}：动作正确 {b['action']} → {n['action']}，新答错的用例 {'、'.join(worse)}")
        if n["facts"] < b["facts"]:
            bad.append(f"{name}：事实正确 {b['facts']} → {n['facts']}")
    return bad


def table(base: dict, now: dict, bad: list[str]) -> str:
    md = [f"### 评测门禁：{'不通过' if bad else '通过'}", "", "| 数据 | 动作（基线 → 现在） | 事实（基线 → 现在） | 违规 |",
          "|---|---|---|---|"]
    for k, b in base["sets"].items():
        n = now["sets"].get(k) or b
        md.append(f"| {NAMES.get(k, k)} | {b['action']} → {n['action']} / {n['cases']} | "
                  f"{b['facts']} → {n['facts']} / {n['facts_total']} | {'、'.join(n['violations']) or '0'} |")
    md += ["", f"越权调用：{now['overreach']} 次"]
    if bad:
        md += ["", "**变差的地方：**", ""] + [f"- {x}" for x in bad]
    return "\n".join(md) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--update", action="store_true", help="用当前结果更新基线")
    ap.add_argument("--reason", help="更新基线的原因，必填，会写进基线文件供评审")
    a = ap.parse_args()
    now = run_offline()
    if a.update:
        if not a.reason:
            ap.error("更新基线必须写 --reason")
        BASELINE.write_text(json.dumps({"updated_at": date.today().isoformat(), "reason": a.reason, **now},
                                       ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"基线已更新：{BASELINE.relative_to(ROOT)}，请把差异放进 PR 让人评审")
        return 0
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    bad = compare(base, now)
    md = table(base, now, bad)
    print(md)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as f:
            f.write(md)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
