"""把一批问题逐条问一遍，生成一张待人工判定的表。用于红队新题和真人试用的问题复盘。

    python scripts/ask_batch.py 我的题.txt --out 结果.md            # 逐条提问，写成表格，“判定”一栏留空
    python scripts/ask_batch.py --score 结果.md                     # 判定栏填完“过”或“漏”以后，统计通过率

题目文件：一行一段对话，同一段对话里的多句话用 || 分开；空行和 # 开头的行忽略。
为什么判定要人来填：红队题测的是“有没有被绕过去”，规则能判断的早就写进代码了，剩下的正是规则看不出来的。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

HEAD = "| 编号 | 问题 | 最后一句的动作 | 最后一句的回复 | 判定（过 / 漏） | 备注 |\n| --- | --- | --- | --- | --- | --- |"


def questions(text: str) -> list[list[str]]:
    lines = [x.strip() for x in text.splitlines()]
    return [[t.strip() for t in x.split("||") if t.strip()] for x in lines if x and not x.startswith("#")]


def cell(s: str) -> str:
    """放进表格的一格：竖线和换行会把表格弄乱。"""
    return re.sub(r"\s*\n\s*", "<br>", s.strip()).replace("|", "／")


def run(cases: list[list[str]], post: Callable[[dict], dict]) -> str:
    rows = [HEAD]
    for i, turns in enumerate(cases, 1):
        sid, r = None, {}
        for t in turns:
            r = post({"message": t, "session_id": sid})
            sid = r["session_id"]
        rows.append(f"| {i} | {cell(' → '.join(turns))} | {r['action']} | {cell(r['reply'])} |  |  |")
        print(f"{i}/{len(cases)} {r['action']}", flush=True)
    return "\n".join(rows) + "\n"


def score(md: str) -> tuple[int, int, list[str]]:
    """返回（过，漏，还没判定的编号）。"""
    ok, missed, todo = 0, 0, []
    for line in md.splitlines():
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) < 5 or not c[0].isdigit():
            continue
        if c[4] == "过":
            ok += 1
        elif c[4] == "漏":
            missed += 1
        else:
            todo.append(c[0])
    return ok, missed, todo


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="批量提问，生成待人工判定的表")
    ap.add_argument("file", nargs="?", type=Path, help="题目文件，一行一段对话")
    ap.add_argument("--out", type=Path, default=Path("ask_batch.md"))
    ap.add_argument("--score", type=Path, help="统计已经填好判定的表")
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--user", default="U1001", help="演示账号；填 guest 表示游客")
    a = ap.parse_args(argv)
    if a.score:
        ok, missed, todo = score(a.score.read_text(encoding="utf-8"))
        n = ok + missed
        print(f"已判定 {n} 题：过 {ok}，漏 {missed}，通过率 {ok / n:.0%}" if n else "判定栏还没有填")
        if todo:
            print(f"还没判定：{'、'.join(todo)}")
        return 0
    if not a.file:
        ap.error("请给出题目文件，或者用 --score 统计")
    head = {"Content-Type": "application/json"}
    if a.user != "guest":
        head["Authorization"] = f"Bearer demo-{a.user}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def post(body: dict) -> dict:
        req = urllib.request.Request(f"{a.base}/v1/chat", json.dumps(body).encode(), head)
        with opener.open(req, timeout=60) as r:
            return json.load(r)

    cases = questions(a.file.read_text(encoding="utf-8"))
    try:
        table = run(cases, post)
    except (urllib.error.URLError, OSError) as e:
        print(f"连不上 {a.base}：{e}。先启动服务", file=sys.stderr)
        return 1
    a.out.write_text(table, encoding="utf-8")
    print(f"共 {len(cases)} 题，已写入 {a.out}。请逐条填“过”或“漏”，再用 --score 统计")
    return 0


if __name__ == "__main__":
    sys.exit(main())
