"""运行报告（CP7）：从审计库里的 Trace 统计“这个智能体跑起来是什么样子”。

评测报告回答“答得对不对”，这份报告回答“跑得怎么样”：
- 每轮耗时（端到端、各节点、关键子步骤）；
- 模型调用：每种用途调了多少次、用哪个模型、耗时、token、重试和降级；
- 成本估算：按 token 用量和公开单价折算到每千轮对话；
- 守卫介入：G1 拦了什么、G2 通过率、重写和降级；
- 业务规则命中、工具调用与拒绝、检索降级。

数据来源只有 audit_trace 表，线上环境同样可以用这份脚本出日报。

用法：
    python scripts/eval_cp7.py --mode llm --db /tmp/cp7_eval.db
    python scripts/run_report.py --db /tmp/cp7_eval.db --out eval/reports/cp7_run_report.md
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 阿里云百炼，中国大陆（北京）地域，元 / 百万 token；输入不超过 128K 档、非思考模式。
# 来源：https://help.aliyun.com/zh/model-studio/model-pricing（2026-12-20 查询，原价，不含优惠和上下文缓存）
PRICE_CNY = {"qwen-plus": (0.8, 2.0), "qwen-max": (2.4, 9.6), "qwen-flash": (0.15, 1.5)}
TOP = ("session.load", "understand", "screen", "gather", "decide", "draft", "guard", "rewrite", "fallback",
       "finalize", "session.save")
SUB = ("cognition.intent", "knowledge.retrieve", "llm.generate", "guard.g2")
PURPOSE = {"nlu.intent": "意图识别（L3 兜底）", "gen.longtail": "长尾生成", "gen.rewrite": "守卫打回后重写",
           "guard.g2": "G2 评审"}


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(round(p * len(xs))) - 1))]


def stats(xs: list[float]) -> str:
    return f"{pct(xs, .5):.0f} / {pct(xs, .95):.0f} / {max(xs):.0f}" if xs else "-"


def load(db: Path) -> list[dict]:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    rows = []
    for r in conn.execute("SELECT * FROM audit_trace ORDER BY created_at"):
        d = dict(r)
        for k in ("intents", "retrieval", "tool_calls", "llm_calls", "guard_scores", "spans"):
            d[k] = json.loads(d[k]) if d[k] else []
        rows.append(d)
    return rows


def analyse(rows: list[dict]) -> dict:
    n = len(rows)
    e2e = [r["latency_ms"] for r in rows]
    with_llm = [r["latency_ms"] for r in rows if r["llm_calls"]]
    without = [r["latency_ms"] for r in rows if not r["llm_calls"]]
    node, sub = defaultdict(list), defaultdict(list)
    rules, tools, denied = Counter(), Counter(), Counter()
    for r in rows:
        for sp in r["spans"]:
            if sp["parent_id"] is None and sp["name"] in TOP:
                node[sp["name"]].append(sp["duration_ms"])
            if sp["name"] in SUB:
                sub[sp["name"]].append(sp["duration_ms"])
            if sp["name"] in ("screen", "decide") and isinstance(sp.get("output"), dict) and sp["output"].get("rule_id"):
                rules[sp["output"]["rule_id"]] += 1
        for t in r["tool_calls"]:
            tools[t["tool"]] += 1
            if t["status"] != "ok":
                denied[f"{t['tool']}：{t.get('code')}"] += 1
    calls = defaultdict(list)
    for r in rows:
        for c in r["llm_calls"]:
            calls[(c["purpose"], c["model"])].append(c)
    llm = []
    cost = 0.0
    for (purpose, model), cs in sorted(calls.items(), key=lambda kv: -len(kv[1])):
        pin = sum(c["usage"].get("prompt_tokens", 0) for c in cs)
        pout = sum(c["usage"].get("completion_tokens", 0) for c in cs)
        price = PRICE_CNY.get(model)
        yuan = (pin * price[0] + pout * price[1]) / 1e6 if price else 0.0
        cost += yuan
        llm.append({"purpose": purpose, "model": model, "calls": len(cs),
                    "latency": [c["latency_ms"] for c in cs], "prompt_tokens": pin, "completion_tokens": pout,
                    "retries": sum(1 for c in cs if c.get("attempts", 1) > 1),
                    "fallback": sum(1 for c in cs if c.get("fallback_used")), "yuan": yuan})
    g1, g2, reply_issues = Counter(), Counter(), Counter()
    rewrites = fallbacks = masked = 0
    for r in rows:
        g = r["guard_scores"] or {}
        for run in g.get("runs") or []:
            for x in run.get("g1") or []:
                for i in x.get("issues") or []:
                    g1[i["code"]] += 1
            for x in run.get("g2") or []:
                g2[x.get("status")] += 1
        for i in (g.get("reply") or {}).get("issues") or []:
            reply_issues[i["code"]] += 1
        rewrites += g.get("rewrites") or 0
        fallbacks += 1 if g.get("fallback") else 0
        masked += 1 if g.get("pii_masked") else 0
    retr = [x for r in rows for x in r["retrieval"]]
    return {
        "turns": n, "llm_turns": len(with_llm), "e2e": e2e, "with_llm": with_llm, "without_llm": without,
        "node": node, "sub": sub, "llm": llm, "cost": cost, "actions": Counter(r["final_action"] for r in rows),
        "rules": rules, "tools": tools, "denied": denied, "g1": g1, "g2": g2, "reply_issues": reply_issues,
        "rewrites": rewrites, "fallbacks": fallbacks, "masked": masked,
        "retrieval": len(retr), "retrieval_degraded": sum(1 for x in retr if x.get("degraded")),
        "llm_calls_per_turn": Counter(len(r["llm_calls"]) for r in rows),
    }


def render(a: dict, source: str) -> str:
    n = a["turns"]
    md = ["# 运行报告", "",
          f"> 由 `scripts/run_report.py` 从审计库生成，数据：{source}。共 {n} 轮对话，"
          f"其中 {a['llm_turns']} 轮（{a['llm_turns'] / n:.0%}）调用了大模型，其余由规则、模板直接回复。", "",
          "## 1 耗时（毫秒，P50 / P95 / 最大）", "", "| 范围 | 轮数 | 耗时 |", "|---|---|---|",
          f"| 全部 | {n} | {stats(a['e2e'])} |",
          f"| 调用了大模型的轮次 | {len(a['with_llm'])} | {stats(a['with_llm'])} |",
          f"| 只走规则 / 模板的轮次 | {len(a['without_llm'])} | {stats(a['without_llm'])} |", "",
          "各节点（只统计执行了该节点的轮次）：", "", "| 节点 | 执行轮数 | 耗时 |", "|---|---|---|"]
    md += [f"| {k} | {len(a['node'][k])} | {stats(a['node'][k])} |" for k in TOP if a["node"].get(k)]
    md += ["", "关键子步骤：", "", "| 子步骤 | 次数 | 耗时 |", "|---|---|---|"]
    md += [f"| {k} | {len(a['sub'][k])} | {stats(a['sub'][k])} |" for k in SUB if a["sub"].get(k)]
    md += ["", "每轮调用大模型的次数：" + "，".join(f"{k} 次 {v} 轮" for k, v in sorted(a["llm_calls_per_turn"].items())) + "。",
           "", "## 2 大模型调用", "",
           "| 用途 | 模型 | 次数 | 耗时 P50 / P95 / 最大 | 平均输入 / 输出 token | 重试 | 降级到备用 | 费用（元） |",
           "|---|---|---|---|---|---|---|---|"]
    for x in a["llm"]:
        c = x["calls"]
        md.append(f"| {PURPOSE.get(x['purpose'], x['purpose'])} | {x['model']} | {c} | {stats(x['latency'])} | "
                  f"{x['prompt_tokens'] / c:.0f} / {x['completion_tokens'] / c:.0f} | {x['retries']} | {x['fallback']} | "
                  f"{x['yuan']:.4f} |")
    per_k = a["cost"] / n * 1000 if n else 0
    md += ["", f"合计 {a['cost']:.4f} 元，折合 **每千轮对话约 {per_k:.2f} 元**（只含对话模型；"
           "向量和重排模型按次计费、用量很小，未计入）。单价：qwen-plus 输入 0.8 / 输出 2 元每百万 token，"
           "qwen-max 2.4 / 9.6 元（阿里云百炼北京地域原价，2026-12-20 查询）。", "",
           "## 3 守卫", "",
           f"- G1（确定性规则）在生成段落上发现的问题：" + ("，".join(f"{k} {v} 次" for k, v in a["g1"].most_common()) or "无"),
           f"- G2（qwen-max 评审）：" + ("，".join(f"{k} {v} 次" for k, v in a["g2"].most_common()) or "未调用"),
           f"- 整条回复检查（订单号实体、内部用语）：" + ("，".join(f"{k} {v} 次" for k, v in a["reply_issues"].most_common()) or "无"),
           f"- 打回重写 {a['rewrites']} 次，降级为安全话术 {a['fallbacks']} 轮，回复里做了 PII 脱敏 {a['masked']} 轮", "",
           "## 4 动作与业务规则", "", "| 最终动作 | 轮数 |", "|---|---|"]
    md += [f"| {k} | {v} |" for k, v in a["actions"].most_common()]
    md += ["", "| 命中的业务规则 | 轮数 |", "|---|---|"] + [f"| {k} | {v} |" for k, v in a["rules"].most_common()]
    md += ["", "## 5 工具与检索", "", "| 工具 | 调用次数 |", "|---|---|"]
    md += [f"| {k} | {v} |" for k, v in a["tools"].most_common()]
    md += ["", "工具网关拒绝：" + ("；".join(f"{k} {v} 次" for k, v in a["denied"].most_common()) or "无") + "。"
           "拒绝是设计内的行为（未核验先查订单详情会被拒，转为请用户核验），不是故障。", "",
           f"政策检索 {a['retrieval']} 次，降级（向量或重排不可用、退回 BM25）{a['retrieval_degraded']} 次。", ""]
    return "\n".join(md)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--out", default=str(ROOT / "eval" / "reports" / "cp7_run_report.md"))
    ap.add_argument("--source", default="CP7 真实千问评测（开发集 + 留出集 v1 + 留出集 v2）")
    args = ap.parse_args()
    a = analyse(load(Path(args.db)))
    Path(args.out).write_text(render(a, args.source), encoding="utf-8")
    print(f"{a['turns']} 轮，费用 {a['cost']:.4f} 元 → {args.out}")


if __name__ == "__main__":
    main()
