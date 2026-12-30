"""数据留存与删除（US-5）：到期就删，用户要求就删，删完留一条不含个人信息的记录。

- 默认只统计不删除。删数据没有后悔药，先看数字对不对；
- 未关闭的工单不删：问题还没解决。用户要求删除而工单还开着时，先处理工单；
- 删完要重写数据库文件（VACUUM）并清空 WAL。SQLite 的 DELETE 只是把空间标成可用，原文还留在文件里，
  用文本编辑器打开就能看到。以前更新过的行也会留下旧内容，所以只打开 secure_delete 不够；
- 业务表（订单、商品）不归这里管，那是业务系统的数据。

服务正在运行时也可以执行。内存里的会话最多再留 30 分钟（会话有效期），由 SessionStore 自动清理。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.ops.log import OpsLog
from app.ops.tickets import SCHEMA as TICKET_SCHEMA

NAMES = {"message": "对话消息", "audit_trace": "审计明细", "verification": "核验记录", "session": "会话",
         "handoff_ticket": "已关闭的工单"}


class OpenTickets(Exception):
    """这个用户还有没关闭的工单。"""


@dataclass(frozen=True)
class Policy:
    dialog_days: int = 30              # 对话、审计、核验、会话（PRD 第 13 节第 2 个问题，等需求方确认）
    ticket_days: int = 180             # 工单关闭之后


def _run(conn, plan: list[tuple[str, str, tuple]], apply: bool) -> dict[str, int]:
    count = {t: conn.execute(f"SELECT COUNT(*) FROM {t} WHERE {where}", args).fetchone()[0] for t, where, args in plan}
    if apply:
        with conn:                             # 一起成功或一起失败，不留下“删了一半”的用户
            for t, where, args in plan:
                conn.execute(f"DELETE FROM {t} WHERE {where}", args)
    return count


def scrub(conn) -> bool:
    """把删掉的内容从文件里真正清除。返回 False 表示数据库正忙，没清干净，要再运行一次。"""
    try:
        conn.execute("VACUUM")
        busy, *_ = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    except sqlite3.OperationalError:
        return False
    return not busy


def purge(conn, policy: Policy, *, apply: bool = False, actor: str = "定时任务",
          now: datetime | None = None) -> dict[str, int]:
    """删除超过留存期的数据。"""
    if policy.dialog_days < 1 or policy.ticket_days < 1:
        raise ValueError("留存天数至少是 1，防止手误把当天的数据全删掉")
    conn.executescript(TICKET_SCHEMA)
    now = now or datetime.now(timezone.utc)
    # 各表的时间格式不同（有的带 T 和毫秒），统一用 SQLite 的 datetime() 转换后再比较
    old, old_ticket = ((now - timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")
                       for d in (policy.dialog_days, policy.ticket_days))
    count = _run(conn, [
        ("message", "datetime(created_at) < ?", (old,)),
        ("audit_trace", "datetime(created_at) < ?", (old,)),
        ("verification", "datetime(created_at) < ?", (old,)),
        ("session", "datetime(last_active_at) < ?", (old,)),
        ("handoff_ticket", "status='closed' AND datetime(closed_at) < ?", (old_ticket,)),
    ], apply)
    if apply:
        OpsLog(conn).record("data.purge", actor, f"对话超过 {policy.dialog_days} 天，工单关闭超过 {policy.ticket_days} 天",
                            None, count)
    return count


def forget_user(conn, user_id: str, *, ref: str, apply: bool = False, actor: str = "-") -> dict[str, int]:
    """按用户删除全部对话数据。ref 是这次删除请求的编号；留痕只记编号和数量，不记用户是谁（AC-5.2）。

    也不记用户 ID 的哈希：用户编号是连号的，把所有编号都算一遍哈希就能反查出来，等于没有脱敏。
    """
    conn.executescript(TICKET_SCHEMA)
    opened = conn.execute("SELECT ticket_id FROM handoff_ticket WHERE user_id=? AND status='open'",
                          (user_id,)).fetchall()
    if opened:
        raise OpenTickets("、".join(r[0] for r in opened))
    mine = "session_id IN (SELECT id FROM session WHERE user_id=?)"
    count = _run(conn, [
        ("message", mine, (user_id,)),
        ("audit_trace", mine, (user_id,)),
        ("verification", "user_id=? OR " + mine, (user_id, user_id)),
        ("handoff_ticket", "user_id=?", (user_id,)),
        ("session", "user_id=?", (user_id,)),              # 放最后：上面几张表要靠它找到这个用户的会话
    ], apply)
    if apply:
        OpsLog(conn).record("data.forget_user", actor, f"删除请求 {ref}", None, count)
    return count
