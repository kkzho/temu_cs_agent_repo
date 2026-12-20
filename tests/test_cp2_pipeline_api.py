"""CP2 最小链路：接口 → 会话 → LLM → 守卫 → 落库 → 按 trace_id 回放（CP5 起链路是 LangGraph 状态图）。"""
import pytest
from fastapi.testclient import TestClient

from app.common.pii import mask_pii
from app.config import Settings
from app.gateway.api import create_app
from app.knowledge.registry import PolicyRegistry
from app.llm.gateway import LLMError, LLMGateway, MockProvider


@pytest.fixture()
def settings(tmp_path):
    return Settings(llm_provider="mock", db_path=tmp_path / "t.db")


@pytest.fixture()
def client(settings):
    return TestClient(create_app(settings))


AUTH = {"Authorization": "Bearer demo-U1001"}


def test_anonymous_is_l1_and_login_is_l2(client):
    assert client.post("/v1/chat", json={"message": "你好"}).json()["trust_level"] == "L1"
    assert client.post("/v1/chat", json={"message": "你好"}, headers=AUTH).json()["trust_level"] == "L2"
    bad = client.post("/v1/chat", json={"message": "你好"}, headers={"Authorization": "Bearer demo-U9999"})
    assert bad.json()["trust_level"] == "L1"


def test_one_request_is_fully_replayable(client):
    r = client.post("/v1/chat", json={"message": "我的手机号是 07700 900100，羽绒服到哪了"}, headers=AUTH).json()
    assert r["action"] == "answer" and r["trace_id"].startswith("tr_")
    a = client.get(f"/v1/audit/{r['trace_id']}").json()
    top = [s["name"] for s in a["spans"] if s["parent_id"] is None]
    # CP3 插入认知层，CP4 插入事实层，CP5 换成状态图：每个节点一个顶层 span
    assert top == ["session.load", "understand", "screen", "gather", "decide", "draft", "guard", "finalize",
                   "session.save"]
    assert a["final_answer"] == r["reply"] and a["final_action"] == "answer"
    assert r["template_ids"] == ["order.logistics.customs"]        # 订单类结论走模板，不调生成模型
    assert "07700 900100" not in a["user_input"] and "0100" in a["user_input"]    # PII 已脱敏
    assert len(a["span_tree"]) == 9


def test_session_continuity(client):
    r1 = client.post("/v1/chat", json={"message": "第一句"}, headers=AUTH).json()
    r2 = client.post("/v1/chat", json={"message": "第二句", "session_id": r1["session_id"]}, headers=AUTH).json()
    assert r2["session_id"] == r1["session_id"]
    traces = client.get(f"/v1/sessions/{r1['session_id']}/traces").json()
    assert [t["user_input"] for t in traces] == ["第一句", "第二句"]
    load = client.get(f"/v1/audit/{r2['trace_id']}").json()["spans"][0]
    assert load["output"]["turns"] == 1


def test_switching_account_starts_new_session(client):
    r1 = client.post("/v1/chat", json={"message": "hi"}, headers=AUTH).json()
    r2 = client.post("/v1/chat", json={"message": "hi", "session_id": r1["session_id"]},
                     headers={"Authorization": "Bearer demo-U1002"}).json()
    assert r2["session_id"] != r1["session_id"]


def test_llm_down_degrades_to_grounded_extract(settings):
    class Down:
        name = "down"

        def complete(self, model, req, timeout_s):
            raise LLMError("HTTP 503", retryable=True, status=503)

    c = TestClient(create_app(settings, llm=LLMGateway(Down(), {"main": ["a", "b"]}, sleep=lambda s: None)))
    assert c.post("/v1/chat", json={"message": "你好"}).json()["action"] == "answer"     # 寒暄走模板，不需要模型
    # 长尾问题要用生成模型；模型全部不可用时不编答案，退回“摘政策原文 + 出处”的抽取式回答
    r = c.post("/v1/chat", json={"message": "退货期限是多久？"}).json()
    assert r["action"] == "answer" and "90 天" in r["reply"] and "【P-RET-001@v1】" in r["reply"]
    a = c.get(f"/v1/audit/{r['trace_id']}").json()
    gen = next(s for s in a["spans"] if s["name"] == "llm.generate")
    assert gen["status"] == "degraded" and "503" in gen["error"] and gen["output"]["mode"] == "extractive"


def test_input_limits_and_unknown_trace(client):
    assert client.post("/v1/chat", json={"message": "x" * 2001}).status_code == 422
    assert client.post("/v1/chat", json={"message": ""}).status_code == 422
    assert client.get("/v1/audit/tr_nope").status_code == 404


def test_healthz(client):
    h = client.get("/healthz").json()
    assert h["llm_provider"] == "mock" and h["db"] == {"orders": 80, "policy": 16}


def test_auto_provider_selection():
    assert Settings(llm_provider="auto", llm_api_key="").resolved_provider == "mock"
    assert Settings(llm_provider="auto", llm_api_key="k").resolved_provider == "openai_compat"
    assert isinstance(LLMGateway.from_settings(Settings(llm_provider="mock")).provider, MockProvider)


def test_pii_masking():
    s = mask_pii("电话 +44 7700 900137 邮箱 oliver.bennett@example.com 卡 4242 4242 4242 4242 单号 PO-086-00008249110")
    assert "900137" not in s and "手机尾号 0137" in s
    assert "o***@example.com" in s and "**** **** **** 4242" in s and "PO-086-00008249110" in s


def test_registry_version_by_order_date(settings):
    from datetime import date
    reg = PolicyRegistry(settings.policy_dir)
    assert len(reg.ids()) == 14
    assert reg.applicable("P-RET-003", date(2026, 10, 31)).version == "v1"
    assert reg.applicable("P-RET-003", date(2026, 11, 1)).version == "v2"
    assert reg.applicable("P-PRC-001", date(2026, 12, 1)).version == "v2"
    assert reg.applicable("P-RET-001", date(2024, 1, 1)) is None
