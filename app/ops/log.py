"""运维留痕：谁、什么时候、为什么，把什么从什么改成了什么（AC-1.5、AC-5.2）。只增不改，不放用户信息。"""
from __future__ import annotations

import json

SCHEMA = """
CREATE TABLE IF NOT EXISTS ops_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, action TEXT NOT NULL, actor TEXT, reason TEXT,
  before_json TEXT, after_json TEXT);
"""


class OpsLog:
    def __init__(self, conn):
        self.conn = conn
        conn.executescript(SCHEMA)

    def record(self, action: str, actor: str, reason: str, before: dict | None = None,
               after: dict | None = None) -> None:
        j = lambda d: None if d is None else json.dumps(d, ensure_ascii=False)       # noqa: E731
        with self.conn:
            self.conn.execute(
                "INSERT INTO ops_log (created_at, action, actor, reason, before_json, after_json) "
                "VALUES (datetime('now'),?,?,?,?,?)", (action, actor, reason, j(before), j(after)))

    def last(self, action: str) -> dict | None:
        rows = self.recent(1, action)
        return rows[0] if rows else None

    def recent(self, limit: int = 20, action: str | None = None) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM ops_log WHERE (? IS NULL OR action=?) ORDER BY id DESC LIMIT ?",
            (action, action, limit)).fetchall()
        return [{"created_at": r["created_at"], "action": r["action"], "actor": r["actor"], "reason": r["reason"],
                 "before": json.loads(r["before_json"]) if r["before_json"] else None,
                 "after": json.loads(r["after_json"]) if r["after_json"] else None} for r in rows]
