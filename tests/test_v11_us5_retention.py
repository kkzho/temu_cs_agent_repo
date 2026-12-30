"""US-5 数据留存与删除：到期就删，用户要求就删，没到期的一条都不能动。"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from v11_helpers import make_client, say

from app.data.db import Database, connect
from app.ops.retention import NAMES, OpenTickets, Policy, forget_user, purge, scrub

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import purge_data as cli  # noqa: E402

TABLES = list(NAMES)
U2 = {"Authorization": "Bearer demo-U1002"}


@pytest.fixture()
def db(tmp_path):
    """两个用户各聊几句，再把 U1001 的数据改成 40 天前。"""
    c = make_client(tmp_path)
    say(c, "订单 PO-086-00001122001 到哪了？手机尾号 0100，独一无二的句子甲")
    say(c, "独一无二的句子乙", headers=U2)
    d = Database(tmp_path / "t.db")
    old = (datetime.now(timezone.utc) - timedelta(days=40)).strftime("%Y-%m-%d %H:%M:%S")
    sid = "(SELECT id FROM session WHERE user_id='U1001')"
    with d:
        d.execute(f"UPDATE message SET created_at=? WHERE session_id IN {sid}", (old,))
        d.execute(f"UPDATE audit_trace SET created_at=? WHERE session_id IN {sid}",
                  (old.replace(" ", "T") + ".123+00:00",))              # 审计表用的是另一种时间格式
        d.execute("UPDATE verification SET created_at=? WHERE user_id='U1001'", (old,))
        d.execute("UPDATE session SET last_active_at=? WHERE user_id='U1001'", (old,))
    return d


def counts(d):
    return {t: d.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}


@pytest.mark.req("AC-5.1")
def test_default_only_counts(db):
    before = counts(db)
    assert purge(db, Policy()) == {"message": 2, "audit_trace": 1, "verification": 1, "session": 1, "handoff_ticket": 0}
    assert counts(db) == before
    assert db.execute("SELECT COUNT(*) FROM ops_log WHERE action LIKE 'data.%'").fetchone()[0] == 0


@pytest.mark.req("AC-5.1")
def test_apply_removes_only_expired_rows_and_overwrites_the_file(db, tmp_path):
    """db 夹具更新过这些行，旧内容会留在页面的空闲区：第一版只开 secure_delete，这条测试抓到了残留。"""
    orders = db.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    purge(db, Policy(), apply=True)
    assert scrub(db)
    assert counts(db) == {"message": 2, "audit_trace": 1, "verification": 0, "session": 1, "handoff_ticket": 0}
    assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == orders, "业务表不能动"
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("t.db*"))
    assert "独一无二的句子甲".encode() not in raw, "删掉的内容不能还留在数据库文件里"
    assert "独一无二的句子乙".encode() in raw
    row = db.execute("SELECT * FROM ops_log WHERE action='data.purge'").fetchone()
    assert json.loads(row["after_json"])["message"] == 2


@pytest.mark.req("AC-5.1")
def test_boundary_day_and_tickets(tmp_path):
    c = make_client(tmp_path)
    say(c, "我要人工客服")
    say(c, "我要人工客服", headers=U2)
    d = Database(tmp_path / "t.db")
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    ago = lambda days: (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")       # noqa: E731
    with d:
        d.execute("UPDATE message SET created_at=?", (ago(30),))
        d.execute("UPDATE handoff_ticket SET created_at=?", (ago(400),))
        d.execute("UPDATE handoff_ticket SET status='closed', closed_at=? WHERE user_id='U1002'", (ago(181),))
    n = purge(d, Policy(), now=now)
    assert n["message"] == 0, "刚好 30 天的还不删"
    assert n["handoff_ticket"] == 1, "只删已关闭并且过期的；开了 400 天还没处理的，说明问题没解决，不能删"


@pytest.mark.req("AC-5.2")
def test_forget_user_leaves_no_trace_of_that_user(db):
    n = forget_user(db, "U1001", ref="DSR-001", apply=True, actor="张三")
    assert n["message"] == 2 and n["session"] == 1
    for t in TABLES:
        dump = json.dumps([list(r) for r in db.execute(f"SELECT * FROM {t}")], ensure_ascii=False)
        assert "U1001" not in dump and "句子甲" not in dump, t
    assert counts(db)["message"] == 2, "别的用户不受影响"
    row = db.execute("SELECT * FROM ops_log WHERE action='data.forget_user'").fetchone()
    assert "DSR-001" in row["reason"] and "U1001" not in json.dumps(list(row), ensure_ascii=False)


@pytest.mark.req("AC-5.2")
def test_open_ticket_must_be_resolved_before_erasure(tmp_path, monkeypatch, capsys):
    c = make_client(tmp_path)
    tid = say(c, "我要人工客服").json()["ticket_id"]
    d = Database(tmp_path / "t.db")
    before = counts(d)
    with pytest.raises(OpenTickets, match=tid):
        forget_user(d, "U1001", ref="DSR-002", apply=True)
    assert counts(d) == before
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "t.db"))
    assert cli.main(["--user", "U1001", "--ref", "DSR-002", "--apply", "--by", "张三"]) == 2
    assert tid in capsys.readouterr().err


@pytest.mark.req("AC-5.1")
def test_busy_database_is_reported_instead_of_claiming_clean(db, tmp_path, monkeypatch, capsys):
    """有人正在读旧数据时清不干净，必须说出来，不能报“已完成”。"""
    reader = connect(tmp_path / "t.db")
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM message").fetchone()
    purge(db, Policy(), apply=True)
    db.execute("PRAGMA busy_timeout=50")
    assert not scrub(db)
    reader.rollback()
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "t.db"))
    assert cli.main(["--apply", "--by", "张三"]) == 0, "再运行一次就能清干净"
    assert "独一无二的句子甲".encode() not in b"".join(p.read_bytes() for p in tmp_path.glob("t.db*"))
    monkeypatch.setattr(cli, "scrub", lambda conn: False)
    assert cli.main(["--apply", "--by", "张三"]) == 3 and "再运行一次" in capsys.readouterr().err


def test_zero_days_is_refused(db):
    """环境变量手误写成 0，不能把今天的数据全删了。"""
    with pytest.raises(ValueError):
        purge(db, Policy(dialog_days=0), apply=True)


def test_cli_needs_operator_and_reference(db, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "t.db"))
    for argv in (["--apply"], ["--user", "U1001"]):
        with pytest.raises(SystemExit):
            cli.main(argv)
    assert cli.main([]) == 0 and "对话消息：2 条" in capsys.readouterr().out
    assert connect(tmp_path / "t.db").execute("SELECT COUNT(*) FROM message").fetchone()[0] == 4
