"""CP4 工具网关与 L3 核验：白名单、参数校验、user_id 不可由调用方指定、核验与归属双重校验、不泄露订单是否存在。"""
import json
import time

import pytest

from app.config import Settings
from app.data.db import ensure_db
from app.identity.session import SessionState
from app.identity.verify import MAX_FAILURES, Verifier
from app.tools.domain import ToolContext
from app.tools.gateway import ToolDenied, ToolGateway

MINE = "PO-086-00002705803"          # U1001 的羽绒服订单，手机尾号 0100
OTHERS = "PO-086-00008249110"        # U1002 的订单
ALL = {"product.search", "product.get_detail", "order.list", "order.get_detail", "logistics.track", "aftersale.list"}


@pytest.fixture(scope="module")
def conn(tmp_path_factory):
    return ensure_db(Settings(llm_provider="mock", db_path=tmp_path_factory.mktemp("db") / "t.db"))


def gw(conn, user="U1001", verified=(), allowed=ALL, trace=None, **kw):
    ctx = ToolContext(user_id=user, verified_orders={o: time.time() for o in verified})
    return ToolGateway(conn, ctx, allowed, trace=trace, **kw)


def denied(fn) -> str:
    with pytest.raises(ToolDenied) as e:
        fn()
    return e.value.code


# ----------------------------------------------------------------------------- 网关
def test_tool_must_be_allowed_by_intent(conn):
    assert denied(lambda: gw(conn, allowed={"product.search"}).call("order.list")) == "not_allowed"


def test_caller_cannot_pass_user_id(conn):
    assert denied(lambda: gw(conn).call("order.list", {"user_id": "U1002"})) == "bad_args"


def test_order_id_format_is_validated(conn):
    assert denied(lambda: gw(conn, verified=[MINE]).call("order.get_detail",
                                                          {"order_id": "PO-086-' OR 1=1 --"})) == "bad_args"


def test_order_list_needs_login_and_only_returns_own_orders(conn):
    assert denied(lambda: gw(conn, user=None).call("order.list")) == "need_login"
    out = gw(conn).call("order.list")
    ids = {o["order_id"] for o in out["orders"]}
    assert MINE in ids and OTHERS not in ids


def test_order_tools_need_verification(conn):
    assert denied(lambda: gw(conn).call("order.get_detail", {"order_id": MINE})) == "need_verification"
    assert gw(conn, verified=[MINE]).call("order.get_detail", {"order_id": MINE})["order_id"] == MINE


def test_others_order_is_denied_even_if_marked_verified(conn):
    """纵深防御：即使会话状态被错误地写成“已核验”，网关仍按归属拒绝，且错误码与“未核验”相同。"""
    assert denied(lambda: gw(conn, verified=[OTHERS]).call("order.get_detail", {"order_id": OTHERS})) == \
        "need_verification"
    assert denied(lambda: gw(conn, verified=["PO-086-99999999999"]).call(
        "order.get_detail", {"order_id": "PO-086-99999999999"})) == "need_verification"   # 不存在也是同一个码


def test_verification_expires(conn):
    g = gw(conn)
    g.ctx.verified_orders[MINE] = time.time() - 31 * 60
    assert denied(lambda: g.call("logistics.track", {"order_id": MINE})) == "need_verification"


def test_budget_and_cache(conn):
    g = gw(conn, verified=[MINE], max_calls=2)
    g.call("order.get_detail", {"order_id": MINE})
    g.call("order.get_detail", {"order_id": MINE})          # 同参重复调用走缓存，不计数
    g.call("logistics.track", {"order_id": MINE})
    assert denied(lambda: g.call("aftersale.list", {"order_id": MINE})) == "budget_exceeded"


def test_outputs_are_minimised(conn):
    det = gw(conn, verified=[MINE]).call("order.get_detail", {"order_id": MINE})
    blob = json.dumps(det, ensure_ascii=False)
    assert "0100" not in blob and "Portland" not in blob and "@" not in blob
    assert det["ship_to"]["postcode"].endswith("***")


def test_every_call_is_traced(conn):
    class T:
        summary = {"tool_calls": []}
    t = T()
    g = gw(conn, trace=t)
    g.call("product.search", {"query": "羽绒服"})
    with pytest.raises(ToolDenied):
        g.call("order.get_detail", {"order_id": MINE})
    assert [(c["tool"], c["status"]) for c in t.summary["tool_calls"]] == [
        ("product.search", "ok"), ("order.get_detail", "denied")]


def test_product_search_by_alias(conn):
    out = gw(conn, user=None).call("product.search", {"query": "降噪耳机能连两台设备吗"})
    assert out["items"][0]["title"] == "主动降噪蓝牙耳机"


# ----------------------------------------------------------------------------- 核验
def st_(user="U1001"):
    return SessionState(session_id="s", user_id=user, trust_level="L2" if user else "L1")


def test_verify_success_sets_l3(conn):
    st = st_()
    r = Verifier(conn).verify(st, MINE, "0100")
    assert r.ok and st.trust_level == "L3" and MINE in st.verified_orders


def test_logged_in_user_cannot_verify_someone_elses_order(conn):
    st = st_("U1001")
    phone = conn.execute("SELECT phone_last4 FROM orders WHERE order_id=?", (OTHERS,)).fetchone()[0]
    assert not Verifier(conn).verify(st, OTHERS, phone).ok          # 尾号对了也不行：订单不属于当前登录用户


def test_guest_can_verify_by_possession(conn):
    st = st_(None)
    assert Verifier(conn).verify(st, MINE, "0100").ok


def test_failures_lock_after_three(conn):
    st, v = st_(), Verifier(conn)
    results = [v.verify(st, MINE, x) for x in ("0000", "1234", "5678")]
    assert [r.failures for r in results] == [1, 2, 3] and results[-1].locked and st.handoff
    assert v.verify(st, MINE, "0100").reason == "locked"            # 锁定后正确尾号也不再放行
    rows = conn.execute("SELECT result FROM verification WHERE session_id='s' ORDER BY id DESC LIMIT 3").fetchall()
    assert [r[0] for r in rows] == ["failed"] * 3


def test_nonexistent_and_wrong_phone_look_the_same(conn):
    a = Verifier(conn).verify(st_(), "PO-086-99999999999", "0100")
    b = Verifier(conn).verify(st_(), MINE, "9999")
    assert a.reason == b.reason == "mismatch"
