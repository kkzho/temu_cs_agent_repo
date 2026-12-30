"""US-2 转人工工单：说了“已转接”就一定有工单，不重复、不漏信息、不泄露隐私。"""
import json
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from v11_helpers import LONGTAIL, U1, FakeLLM, make_client, parallel, say

from app.config import ROOT, Settings
from app.data.db import connect, ensure_db
from app.identity.session import SessionState
from app.ops.tickets import TicketStore
from app.orchestrator.graph import HANDOFF_CLAIM, drop_handoff_claim

TOKEN = "test-ops-token"
OPS = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def client(tmp_path):
    return make_client(tmp_path, ops_token=TOKEN)


def tickets(client, status="open"):
    return client.get(f"/v1/ops/tickets?status={status}", headers=OPS).json()


# ------------------------------------------------------------------ 内容
@pytest.mark.req("AC-2.1")
def test_ticket_has_what_the_agent_needs_and_no_personal_data(client):
    sid = say(client, "订单 PO-086-00001122001 到哪了？手机尾号 0100").json()["session_id"]
    r = say(client, "我要投诉！打我电话 07700 900137 或者发邮件 oliver.b@example.com", sid).json()
    assert r["action"] == "handoff" and r["ticket_id"]
    [t] = tickets(client)
    assert t["ticket_id"] == r["ticket_id"] and t["trace_id"] == r["trace_id"]
    assert "我要投诉" in t["question"] and "service.complaint" in t["intents"] and "BR-05" in t["reason"]
    assert {"order_id": "PO-086-00001122001", "verified": True} in t["orders"]
    assert len(t["dialog"]) == 2 and "到哪了" in t["dialog"][0]["user"]
    assert "签收日期" in t["dialog"][0]["ai"] and "到哪了" not in t["dialog"][0]["ai"], "系统答复过什么也要带上"
    raw = json.dumps(t, ensure_ascii=False)
    assert "900137" not in raw and "oliver.b@" not in raw


@pytest.mark.req("AC-2.1")
def test_ticket_keeps_only_the_last_few_rounds(client):
    sid = None
    for q in ("你好", "谢谢", "蓝牙耳机防水吗", "一般多少天内可以退货？", "我要人工客服"):
        sid = say(client, q, sid).json()["session_id"]
    [t] = tickets(client)
    assert [x["user"] for x in t["dialog"]] == ["谢谢", "蓝牙耳机防水吗", "一般多少天内可以退货？", "我要人工客服"]
    assert all(x["ai"] and x["ai"] != x["user"] for x in t["dialog"])


@pytest.mark.req("AC-2.1")
def test_unverified_order_is_marked_so_the_agent_checks_first(client):
    """用户报了别人的订单号然后要人工：工单里必须写明没核验过，坐席不能直接照办。"""
    say(client, "订单 PO-086-00018543823 有问题，我要人工客服")
    [t] = tickets(client)
    assert t["orders"] == [{"order_id": "PO-086-00018543823", "verified": False}]


BROKEN = "PO-086-00001122001 收到的耳机是坏的，右耳没声音，手机尾号 0100"
HANDOFFS = {
    "要求人工": ["我要人工客服"],
    "投诉": ["我要投诉你们"],
    "法律纠纷": ["我要起诉你们，等着收律师函"],
    "前序承诺": ["上次客服答应给我补偿的，怎么还没到"],
    "企业发票": ["能开公司抬头的 VAT 发票吗，带 VAT 号"],
    "质量问题": [BROKEN],
    "核验锁定": ["订单 PO-086-00001122001 到哪了？手机尾号 1111", "2222", "3333"],
}


@pytest.mark.req("AC-2.1")
@pytest.mark.parametrize("texts", HANDOFFS.values(), ids=HANDOFFS.keys())
def test_every_kind_of_handoff_creates_a_ticket(client, texts):
    sid = None
    for x in texts:
        r = say(client, x, sid).json()
        sid = r["session_id"]
    assert r["action"] == "handoff" and HANDOFF_CLAIM in r["reply"], r
    assert [t["ticket_id"] for t in tickets(client)] == [r["ticket_id"]]


@pytest.mark.req("AC-2.1")
def test_guard_fallback_and_verify_form_also_create_tickets(tmp_path):
    c = make_client(tmp_path, FakeLLM(), ops_token=TOKEN)
    r = say(c, "退款一般多久到账？").json()                    # 假模型答非所问，过不了守卫，最后降级转人工
    assert r["rule_id"].startswith("BR-00") and r["ticket_id"]
    sid = say(c, "你好").json()["session_id"]
    body = {"session_id": sid, "order_id": "PO-086-00001122001", "phone_last4": "9999"}
    out = [c.post("/v1/session/verify", json=body, headers=U1).json() for _ in range(4)]
    assert [x["ticket_id"] is not None for x in out] == [False, False, True, True]
    assert out[2]["ticket_id"] == out[3]["ticket_id"] and len(tickets(c)) == 2


# ------------------------------------------------------------------ 不重复
@pytest.mark.req("AC-2.2")
def test_repeated_handoff_updates_the_same_ticket(client):
    a = say(client, "我要人工客服").json()
    b = say(client, "人工呢？我要转人工", a["session_id"]).json()
    assert a["ticket_id"] == b["ticket_id"] and len(tickets(client)) == 1
    assert "人工呢" in tickets(client)[0]["question"], "工单里要是最新的问题"
    assert client.post(f"/v1/ops/tickets/{a['ticket_id']}/close", json={"by": "坐席甲"}, headers=OPS).status_code == 200
    c = say(client, "我要人工客服", a["session_id"]).json()
    assert c["ticket_id"] != a["ticket_id"], "上一张关闭后，再转人工是新的一张"
    assert len(tickets(client)) == 1 and len(tickets(client, "closed")) == 1


@pytest.mark.req("AC-2.2")
def test_simultaneous_handoffs_never_create_two(tmp_path):
    """绕过会话锁直接并发写库：就算以后部署成多个实例，数据库也能保证只有一张。"""
    db = ensure_db(Settings(llm_provider="mock", db_path=tmp_path / "t.db"))
    store, st = TicketStore(db), SessionState("se_1", "U1001")
    ids = parallel([lambda: store.open(st, reason="BR-14 要求人工", question="人工").ticket_id] * 8)
    assert len(set(ids)) == 1 and len(store.list()) == 1


# ------------------------------------------------------------------ 优先级和时限
@pytest.mark.req("AC-2.3")
@pytest.mark.parametrize("rule,priority,hours", [
    ("BR-01 核验锁定", "high", 2), ("BR-03 法律纠纷", "high", 2), ("BR-05 投诉", "high", 2),
    ("BR-14 要求人工", "normal", 24), ("OPS-01 总开关关闭", "normal", 24)])
def test_priority_and_deadline(tmp_path, rule, priority, hours):
    now = datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc)
    store = TicketStore(ensure_db(Settings(llm_provider="mock", db_path=tmp_path / "t.db")), clock=lambda: now)
    t = store.open(SessionState("se_1", None), reason=rule, question="x")
    assert t.priority == priority and t.due_at == (now + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.req("AC-2.3")
def test_priority_only_goes_up_and_deadline_only_moves_earlier(tmp_path):
    now = [datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc)]
    store = TicketStore(ensure_db(Settings(llm_provider="mock", db_path=tmp_path / "t.db")), clock=lambda: now[0])
    st = SessionState("se_1", None)
    store.open(st, reason="BR-14 要求人工", question="1")
    now[0] += timedelta(hours=1)
    up = store.open(st, reason="BR-05 投诉", question="2")
    assert (up.priority, up.due_at) == ("high", "2026-12-30T12:00:00Z")
    now[0] += timedelta(hours=1)
    same = store.open(st, reason="BR-14 要求人工", question="3")
    assert (same.priority, same.due_at) == ("high", "2026-12-30T12:00:00Z"), "用户多说一句话，不能把截止时间往后推"
    assert store.counts() == {"high": 1, "normal": 0, "overdue": 0}
    now[0] += timedelta(hours=3)
    assert store.counts()["overdue"] == 1 and store.list()[0]["overdue"] is True


# ------------------------------------------------------------------ 建单失败
@pytest.mark.req("AC-2.4")
def test_when_the_ticket_fails_we_do_not_claim_a_handoff(tmp_path, monkeypatch):
    c = make_client(tmp_path, ops_token=TOKEN)

    def boom(*a, **kw):
        raise OSError("工单系统连不上")

    monkeypatch.setattr(TicketStore, "open", boom)
    r = say(c, "我要人工客服").json()
    assert r["reply"] == "转接人工客服暂时失败，请稍后重试。" and r["ticket_id"] is None
    r = say(c, BROKEN).json()
    assert HANDOFF_CLAIM not in r["reply"] and "暂时失败" in r["reply"]
    assert "PO-086-00001122001" in r["reply"], "已经查到的信息要保留"
    status = connect(tmp_path / "t.db").execute("SELECT status FROM session WHERE id=?", (r["session_id"],)).fetchone()
    assert status[0] == "active", "没转成功，会话状态不能标成已转人工"
    v = [c.post("/v1/session/verify", json={"session_id": r["session_id"], "order_id": "PO-086-00001122001",
                                            "phone_last4": "9999"}, headers=U1).json() for _ in range(3)][-1]
    assert v["locked"] and "已为您转接" not in v["message"]


@pytest.mark.req("AC-2.4")
def test_every_handoff_template_can_be_corrected():
    """“已转接”必须单独成句。新加模板时写在半句话里，这个用例会失败。"""
    data = yaml.safe_load((ROOT / "data/templates/reply_templates.yaml").read_text(encoding="utf-8"))["templates"]
    hit = {k: v for k, v in data.items() if "转接人工" in v and k != "ops.handoff_failed"}
    assert len(hit) >= 12
    for k, v in hit.items():
        assert HANDOFF_CLAIM in v, f"{k} 没有用统一的说法，建单失败时换不掉"
        rest = drop_handoff_claim(v)
        assert "转接" not in rest and (not rest or rest.endswith("。") or rest.endswith("}")), (k, rest)


# ------------------------------------------------------------------ 权限
@pytest.mark.req("AC-2.5")
def test_ops_endpoints_need_the_token(client, tmp_path):
    say(client, "我要人工客服")
    paths = [("get", "/v1/ops/tickets"), ("get", "/v1/ops/rollout"), ("post", "/v1/ops/tickets/HT-1/close")]
    for method, url in paths:
        for headers in ({}, {"Authorization": "Bearer wrong"}, U1):
            assert getattr(client, method)(url, headers=headers).status_code == 401
    assert client.get("/v1/ops/tickets", headers=OPS).status_code == 200
    closed = make_client(tmp_path / "b")                           # 没设置令牌：整组接口关闭，而不是谁都能看
    for method, url in paths:
        assert getattr(closed, method)(url, headers={"Authorization": "Bearer "}).status_code == 404


def test_closing_twice_or_unknown_ticket_is_404(client):
    tid = say(client, "我要人工客服").json()["ticket_id"]
    body = {"by": "坐席甲", "note": "已回电 07700 900137，处理完毕"}
    assert client.post(f"/v1/ops/tickets/{tid}/close", json=body, headers=OPS).status_code == 200
    assert client.post(f"/v1/ops/tickets/{tid}/close", json=body, headers=OPS).status_code == 404
    [t] = tickets(client, "closed")
    assert t["closed_by"] == "坐席甲" and "900137" not in t["close_note"]


def test_normal_answers_do_not_create_tickets(client):
    for q in ("你好", LONGTAIL, "你们比 Amazon 便宜多少？"):
        assert say(client, q).json()["ticket_id"] is None
    assert tickets(client) == []
