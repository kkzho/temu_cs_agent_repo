"""v1.0.1 回归：多个账号同时访问，谁也不能看到别人的身份和订单。

背景：v1.0 全进程共用一条 SQLite 连接，233 项测试和全部评测都是一个用户接一个用户跑的，没有暴露问题；
16 个账号并发时出现了“A 登录、查到 B 的订单”。这里的三个用例放到 v1.0 的代码上跑：
第 1、3 个每次都失败；第 2 个取决于线程时机，跑 3 次失败 2 次。
"""
import re
import threading

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.data.db import connect, ensure_db
from app.gateway.api import create_app
from app.identity.session import resolve_user


def _parallel(fn, args_list):
    errors = []

    def go(a):
        try:
            fn(a)
        except Exception as e:                    # noqa: BLE001
            errors.append(repr(e))

    ts = [threading.Thread(target=go, args=(a,)) for a in args_list]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return errors


def test_login_lookup_never_returns_another_user(tmp_path):
    conn = ensure_db(Settings(llm_provider="mock", db_path=tmp_path / "t.db"))
    wrong = []

    def go(uid):
        for _ in range(300):
            got = resolve_user(f"Bearer demo-{uid}", conn)
            if got != uid:
                wrong.append((uid, got))

    errors = _parallel(go, [f"U10{i:02d}" for i in range(1, 9)])
    assert not errors and not wrong, (errors[:3], wrong[:3])


def test_concurrent_accounts_only_see_their_own_orders(tmp_path):
    settings = Settings(llm_provider="mock", db_path=tmp_path / "t.db")
    client = TestClient(create_app(settings))
    own: dict[str, set[str]] = {}
    for oid, uid in connect(settings.db_path).execute("SELECT order_id, user_id FROM orders"):
        own.setdefault(uid, set()).add(oid)
    bad = []

    def go(uid):
        for _ in range(8):
            r = client.post("/v1/chat", json={"message": "查一下我的订单"},
                            headers={"Authorization": f"Bearer demo-{uid}"})
            ids = set(re.findall(r"PO-086-\d{11}", r.json()["reply"])) if r.status_code == 200 else set()
            if not ids or not ids <= own[uid]:
                bad.append((uid, r.status_code, r.text[:80]))

    errors = _parallel(go, sorted(own)[:8])
    assert not errors and not bad, (errors[:3], bad[:3])


def test_a_connection_refuses_to_be_used_from_another_thread(tmp_path):
    import sqlite3
    conn = connect(tmp_path / "t.db")
    out = []

    def go(_):
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
        out.append(True)

    assert not _parallel(go, [None]) and out == [True]
