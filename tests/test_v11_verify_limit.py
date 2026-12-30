"""上线前安全检查发现的问题：核验失败只按会话计数，换个会话就能接着猜（需求变更 CR-01）。

手机尾号只有 10,000 种。修复前，游客知道一个订单号，换着会话试，约一分半钟就能试完全部尾号。
"""
import json

import pytest
from prometheus_client.parser import text_string_to_metric_families
from v11_helpers import U1, make_client, parallel, say

from app.data.db import Database
from app.identity.verify import MAX_ORDER_FAILURES

ORDER = "PO-086-00001122001"          # U1001 的订单，尾号 0100
MISSING = "PO-086-99999999999"


def guest_sid(c):
    return say(c, "你好", headers={}).json()["session_id"]


def attempt(c, last4, sid=None, order=ORDER, headers=None):
    return c.post("/v1/session/verify", headers=headers or {},
                  json={"session_id": sid or guest_sid(c), "order_id": order, "phone_last4": last4}).json()


def failed_rows(tmp_path, order=ORDER):
    return Database(tmp_path / "t.db").execute(
        "SELECT COUNT(*) FROM verification WHERE order_id=? AND result='failed'", (order,)).fetchone()[0]


@pytest.mark.req("CR-01")
def test_changing_sessions_does_not_give_more_guesses(tmp_path):
    c = make_client(tmp_path)
    for n in range(MAX_ORDER_FAILURES):
        assert not attempt(c, f"{n:04d}")["ok"]              # 每次都换一个新会话
    r = attempt(c, "0100")
    assert not r["ok"] and r["locked"], "猜够次数之后，尾号对了也不放行"
    r = say(c, f"订单 {ORDER} 到哪了？手机尾号 0100", headers={}).json()
    assert (r["action"], r["rule_id"], r["trust_level"]) == ("handoff", "BR-01 核验锁定", "L1")
    assert r["ticket_id"], "真正的买家被别人连累时，要有人工接手"


@pytest.mark.req("CR-01")
def test_parallel_guesses_share_one_limit(tmp_path):
    """先数次数再写入，中间有空隙：不加写锁的话，同时发 24 个请求就能多猜 19 次。"""
    c = make_client(tmp_path)
    sids = [guest_sid(c) for _ in range(24)]
    parallel([lambda i=i, s=s: attempt(c, f"{i + 1000}", s) for i, s in enumerate(sids)])
    assert failed_rows(tmp_path) == MAX_ORDER_FAILURES


@pytest.mark.req("CR-01")
def test_missing_order_behaves_exactly_like_a_real_one(tmp_path):
    """两种情况的返回必须一样，否则可以用“锁没锁”来探测订单号是否存在。"""
    c = make_client(tmp_path)
    real, missing = ([attempt(c, "9999", order=o) for _ in range(MAX_ORDER_FAILURES + 1)] for o in (ORDER, MISSING))
    for a, b in zip(real, missing, strict=True):
        a.pop("ticket_id"), b.pop("ticket_id")
        assert a == b


@pytest.mark.req("CR-01")
def test_lock_expires_and_typos_are_tolerated(tmp_path):
    c = make_client(tmp_path)
    sid = say(c, "你好").json()["session_id"]
    assert not attempt(c, "0001", sid, headers=U1)["ok"] and not attempt(c, "0010", sid, headers=U1)["ok"]
    assert attempt(c, "0100", sid, headers=U1)["ok"], "本人输错两次，第三次输对，应该通过"
    for n in range(MAX_ORDER_FAILURES):
        attempt(c, f"{n:04d}")
    assert attempt(c, "0100")["locked"]
    d = Database(tmp_path / "t.db")
    with d:
        d.execute("UPDATE verification SET created_at=datetime('now', '-31 minutes')")
    assert attempt(c, "0100")["ok"]


@pytest.mark.req("CR-01", "AC-3.1")
def test_verification_results_are_counted_and_ticket_says_why(tmp_path):
    c = make_client(tmp_path, ops_token="t")
    for n in range(MAX_ORDER_FAILURES + 1):
        attempt(c, f"{n:04d}")
    got = {s.labels["result"]: s.value for f in text_string_to_metric_families(c.get("/metrics").text)
           for s in f.samples if s.name == "cs_verifications_total"}
    assert got == {"passed": 0, "mismatch": MAX_ORDER_FAILURES, "locked": 0, "order_locked": 1}
    t = c.get("/v1/ops/tickets", headers={"Authorization": "Bearer t"}).json()[0]
    assert "同一订单" in json.dumps(t, ensure_ascii=False), "坐席要能看出来可能有人在猜"
