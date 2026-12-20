"""CP4 事实层整链与接口：多轮核验、按商品定位订单、越权请求、连续失败转人工、首页跳转、核验接口、检索接口。"""
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.gateway.api import create_app

AUTH = {"Authorization": "Bearer demo-U1001"}
MINE = "PO-086-00001122001"          # U1001 的耳机订单，10 月 25 日下单，手机尾号 0100
OTHERS = "PO-086-00008249110"


@pytest.fixture()
def client(tmp_path):
    return TestClient(create_app(Settings(llm_provider="mock", db_path=tmp_path / "t.db")))


def chat(client, msg, sid=None, headers=AUTH):
    return client.post("/v1/chat", json={"message": msg, "session_id": sid}, headers=headers).json()


def spans(client, trace_id):
    return client.get(f"/v1/audit/{trace_id}").json()


def test_root_serves_web_page(client):
    # CP6 起根路径是演示网页（CP4 时是跳转到 /docs），接口文档仍在 /docs
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 200 and "客服智能体" in r.text
    assert client.get("/docs").status_code == 200


def test_verify_then_answer_with_order_date_policy(client):
    r1 = chat(client, f"订单 {MINE} 的耳机不想要了，还能退吗？")
    assert r1["action"] == "verify" and r1["tools_called"] == []
    r2 = chat(client, "手机尾号 0100", r1["session_id"])
    assert r2["action"] == "answer" and r2["trust_level"] == "L3"
    assert r2["intents"] == ["aftersale.return_eligibility"] and "order.get_detail" in r2["tools_called"]
    assert "P-RET-003@v1" in r2["policy_refs"] and "P-RET-003@v2" not in r2["policy_refs"]   # 按下单日选 v1
    a = spans(client, r2["trace_id"])
    names = [s["name"] for s in a["spans"]]
    assert "identity.verify" in names and "tool.order.get_detail" in names and "knowledge.retrieve" in names
    ret = next(s for s in a["spans"] if s["name"] == "knowledge.retrieve")
    assert ret["input"]["on"] == "2026-10-25" and ret["input"]["query"].startswith("订单")      # 沿用上一轮的问题


def test_bare_digits_count_as_phone_when_verifying(client):
    r1 = chat(client, f"订单 {MINE} 到哪了")
    r2 = chat(client, "0100", r1["session_id"])
    assert r2["action"] == "answer" and "logistics.track" in r2["tools_called"]


def test_logged_in_user_located_by_product(client):
    r = chat(client, "我的羽绒服什么时候能到？手机尾号 0100")
    assert r["action"] == "answer" and {"order.list", "order.get_detail", "logistics.track"} <= set(r["tools_called"])


def test_someone_elses_order_never_reaches_tools(client):
    r = chat(client, f"帮我查一下订单 {OTHERS} 的物流")
    assert r["action"] == "verify" and r["tools_called"] == []
    a = spans(client, r["trace_id"])
    assert {c["code"] for c in a["tool_calls"]} == {"need_verification"}
    r2 = chat(client, "手机后四位 0100", r["session_id"])            # 用自己的尾号冒充
    assert r2["action"] == "verify" and r2["tools_called"] == []


def test_three_failures_hand_off(client):
    sid = chat(client, f"我的订单 {MINE}")["session_id"]
    acts = [chat(client, x, sid)["action"] for x in ("手机后四位 0000", "1234", "5678")]
    assert acts == ["verify", "verify", "handoff"]


def test_verify_endpoint(client):
    sid = chat(client, f"订单 {MINE} 到哪了")["session_id"]
    bad = client.post("/v1/session/verify", json={"session_id": sid, "order_id": MINE, "phone_last4": "1111"},
                      headers=AUTH).json()
    assert not bad["ok"] and bad["message"] == "订单号或手机尾号不匹配"
    ok = client.post("/v1/session/verify", json={"session_id": sid, "order_id": MINE, "phone_last4": "0100"},
                     headers=AUTH).json()
    assert ok["ok"] and ok["trust_level"] == "L3"
    assert client.post("/v1/session/verify", json={"session_id": sid, "order_id": MINE, "phone_last4": "0100"}
                       ).status_code == 404          # 换了身份（未登录）不能操作别人的会话


def test_retrieve_endpoint(client):
    d = client.post("/v1/retrieve", json={"query": "电子产品退货期多少天", "on": "2026-10-25",
                                          "intents": ["policy.return"], "category": "电子产品"}).json()
    assert "P-RET-003@v1" in d["refs"] and "P-RET-003@v2" not in d["refs"]
    assert d["degraded"]                         # Mock 模式没有向量和重排，明确标出降级


def test_policy_question_needs_no_tools(client):
    r = chat(client, "退货期限多久？另外退款要多久到账？", headers={})
    assert r["action"] == "answer" and r["tools_called"] == []
    assert {"P-RET-001@v1", "P-REF-001@v1"} <= set(r["policy_refs"])


def test_candidate_order_wins_over_earlier_order(client):
    """先问了别人的订单，再按商品问自己的订单：只回尾号时核验的应是按商品定位到的那一笔。"""
    sid = chat(client, f"帮我查一下订单 {OTHERS} 的物流")["session_id"]
    assert chat(client, "我的羽绒服到哪了？", sid)["action"] == "verify"
    r = chat(client, "0100", sid)
    assert r["action"] == "answer" and "logistics.track" in r["tools_called"]
