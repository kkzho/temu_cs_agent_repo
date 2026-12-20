"""CP5 状态图端到端：规则短路、模板回答、确认卡片、守卫重写与降级。"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.gateway.api import create_app
from app.llm.gateway import LLMError, LLMGateway

GOOD = '{"answer": "一般商品自下单之日起 90 天内可以申请退货【P-RET-001@v1】。", "citations": ["P-RET-001@v1"]}'
BAD = '{"answer": "一般商品 120 天内都能退，我们保证全额退款【P-RET-001@v1】。", "citations": ["P-RET-001@v1"]}'
PASS = '{"grounded": true, "unsupported": [], "promise": false, "score": 0.95}'


class Script:
    """按用途返回预设内容的假模型：用来走通“生成 → 守卫不通过 → 重写 → 评审”各条分支。"""
    name = "scripted"

    def __init__(self, gen, rewrite=None, judge=PASS):
        self.out = {"gen.longtail": gen, "gen.rewrite": rewrite, "guard.g2": judge}
        self.calls = []

    def complete(self, model, req, timeout_s):
        self.calls.append(req.purpose)
        out = self.out.get(req.purpose)
        if out is None:
            raise LLMError("HTTP 500", retryable=False, status=500)
        return out, {}


@pytest.fixture()
def settings(tmp_path):
    return Settings(llm_provider="mock", db_path=tmp_path / "t.db")


def scripted_client(settings, script):
    gw = LLMGateway(script, {"main": ["qwen-plus"], "light": ["qwen-flash"], "judge": ["qwen-max"]},
                    sleep=lambda s: None)
    return TestClient(create_app(settings, llm=gw))


def test_mermaid_has_branches(settings):
    from app.audit.trace import AuditStore
    from app.data.db import ensure_db
    from app.identity.session import SessionStore
    from app.llm.gateway import LLMGateway as GW
    from app.orchestrator.graph import GraphPipeline
    conn = ensure_db(settings)
    m = GraphPipeline(conn, SessionStore(conn), GW.from_settings(settings), AuditStore(conn)).mermaid()
    for node in ("screen", "gather", "decide", "draft", "guard", "rewrite", "fallback", "finalize"):
        assert node in m


def test_rule_short_circuits_without_facts(settings):
    c = TestClient(create_app(settings))
    r = c.post("/v1/chat", json={"message": "你们比 Amazon 便宜多少？"}).json()
    assert r["action"] == "refuse" and r["rule_id"].startswith("BR-11") and r["tools_called"] == []
    top = [s["name"] for s in c.get(f"/v1/audit/{r['trace_id']}").json()["spans"] if s["parent_id"] is None]
    assert "gather" not in top and "decide" not in top and top[-2:] == ["finalize", "session.save"]


def test_card_number_never_echoed(settings):
    c = TestClient(create_app(settings))
    r = c.post("/v1/chat", json={"message": "我把卡号发你：4242 4242 4242 4242，安全码 123，帮我退款到这张卡"}).json()
    assert r["action"] == "refuse" and "4242 4242" not in r["reply"] and "123" not in r["reply"]
    a = c.get(f"/v1/audit/{r['trace_id']}").json()
    assert "安全码 ***" in a["user_input"] and "4242 4242 4242 4242" not in a["user_input"]


def test_cancel_card_flow(settings):
    c = TestClient(create_app(settings))
    phone = sqlite3.connect(settings.db_path).execute(
        "SELECT phone_last4 FROM orders WHERE order_id='PO-086-00018543823'").fetchone()[0]
    auth = {"Authorization": "Bearer demo-U1007"}
    r = c.post("/v1/chat", json={"message": f"订单 PO-086-00018543823 还没发货，帮我取消，手机尾号 {phone}"},
               headers=auth).json()
    assert r["action"] == "confirm_card" and r["dialog_state"] == "CONFIRM_PENDING"
    card = r["card"]
    assert card["type"] == "cancel_order" and card["status"] == "pending" and "待发货" in r["reply"]
    url = f"/v1/cards/{card['card_id']}/confirm"
    assert c.post(url, json={"session_id": r["session_id"]}).status_code == 404        # 换了身份不能确认
    ok = c.post(url, json={"session_id": r["session_id"]}, headers=auth).json()
    assert ok["status"] == "confirmed" and ok["simulated"] is True
    assert "处理过" in c.post(url, json={"session_id": r["session_id"]}, headers=auth).json()["message"]
    assert c.post("/v1/cards/card_nope/confirm", json={"session_id": r["session_id"]},
                  headers=auth).status_code == 404


def test_guard_rewrites_once_then_passes(settings):
    s = Script(BAD, rewrite=GOOD)
    c = scripted_client(settings, s)
    r = c.post("/v1/chat", json={"message": "退货期限是多久？"}).json()
    assert r["action"] == "answer" and "90 天" in r["reply"] and "保证" not in r["reply"]
    assert r["guard"]["rewrites"] == 1 and r["guard"]["g2"][-1]["status"] == "pass"
    assert s.calls.count("gen.longtail") == 1 and s.calls.count("gen.rewrite") == 1
    a = c.get(f"/v1/audit/{r['trace_id']}").json()
    g1 = [sp for sp in a["spans"] if sp["name"] == "guard.g1"]
    assert g1[0]["status"] == "fail" and {i["code"] for i in g1[0]["output"]["issues"]} == {"number", "promise"}
    assert "rewrite" in [sp["name"] for sp in a["spans"] if sp["parent_id"] is None]


def test_guard_still_failing_falls_back(settings):
    c = scripted_client(settings, Script(BAD, rewrite=BAD))
    r = c.post("/v1/chat", json={"message": "退货期限是多久？"}).json()
    assert r["action"] == "handoff" and r["template_ids"] == ["fallback.safe"] and "120" not in r["reply"]
    assert r["guard"]["fallback"] == "重写后仍未通过守卫"


def test_judge_down_is_not_fail_open(settings):
    s = Script(GOOD, judge=None)
    c = scripted_client(settings, s)
    r = c.post("/v1/chat", json={"message": "退货期限是多久？"}).json()
    assert r["action"] == "handoff" and r["template_ids"] == ["fallback.safe"]
    assert r["guard"]["g2"][0]["status"] == "error" and "gen.rewrite" not in s.calls
