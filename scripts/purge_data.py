"""清理到期数据，或者按用户删除。默认只统计，加 --apply 才真的删。

    python scripts/purge_data.py                                   # 看看有多少到期数据
    python scripts/purge_data.py --apply --by 定时任务               # 真的删，适合每天凌晨跑一次
    python scripts/purge_data.py --user U1001 --ref DSR-001         # 用户要求删除：先看数量
    python scripts/purge_data.py --user U1001 --ref DSR-001 --apply --by 张三

留存天数用环境变量 RETENTION_DIALOG_DAYS（默认 30）和 RETENTION_TICKET_DAYS（默认 180）调整。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.data.db import Database  # noqa: E402
from app.ops.retention import NAMES, OpenTickets, Policy, forget_user, purge, scrub  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="清理到期数据，或者按用户删除")
    ap.add_argument("--apply", action="store_true", help="真的删除。不加就只统计")
    ap.add_argument("--by", default="", help="操作人，真的删除时必填")
    ap.add_argument("--user", help="只删除这个用户的数据")
    ap.add_argument("--ref", help="删除请求的编号，和 --user 一起用")
    a = ap.parse_args(argv)
    if a.apply and not a.by:
        ap.error("真的删除时要写 --by 操作人")
    if a.user and not a.ref:
        ap.error("按用户删除时要写 --ref 请求编号，方便以后证明处理过")
    path = get_settings().db_path
    if not path.exists():
        print(f"没有找到数据库 {path}", file=sys.stderr)
        return 1
    conn = Database(path)
    try:
        if a.user:
            count = forget_user(conn, a.user, ref=a.ref, apply=a.apply, actor=a.by)
        else:
            policy = Policy(int(os.environ.get("RETENTION_DIALOG_DAYS", "30")),
                            int(os.environ.get("RETENTION_TICKET_DAYS", "180")))
            count = purge(conn, policy, apply=a.apply, actor=a.by)
            print(f"留存期：对话 {policy.dialog_days} 天，工单关闭后 {policy.ticket_days} 天")
    except OpenTickets as e:
        print(f"没有删除：这个用户还有未关闭的工单 {e}，请先处理完", file=sys.stderr)
        return 2
    print("已删除：" if a.apply else "只统计，没有删除（加 --apply 才会删）：")
    for t, n in count.items():
        print(f"  {NAMES[t]}：{n} 条")
    if a.apply and not scrub(conn):
        print("记录已经删除，但数据库正忙，文件里可能还有残留。等空闲时再运行一次同样的命令", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
