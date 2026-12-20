"""CP6：演示网页、SSE 流式接口、页面用的只读接口，以及 CP6 顺带修的三个问题。"""
import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.gateway.api import create_app
from app.gateway.web import load_suggestions
from app.orchestrator.graph import NODES, GraphPipeline

H = {"Authorization": "Bearer demo-U1001"}
MULTI = "订单 PO-086-00001122001 的耳机到哪天还能退？另外退款一般多久到账？手机尾号 0100"


@pytest.fixture()
def settings(tmp_path):
    return Settings(llm_provider="mock", db_path=tmp_path / "t.db")


@pytest.fixture()
def client(settings):
    return TestClient(create_app(settings))


def sse(c, message, session_id=None, headers=H):
    """读完一次流式对话，返回 [(event, data), ...]。"""
    out, ev = [], None
    with c.stream("POST", "/v1/chat/stream", json={"message": message, "session_id": session_id},
                  headers=headers) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        for line in r.iter_lines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                out.append((ev, json.loads(line[5:])))
    return out


# ---------------------------------------------------------------- 流式接口
def test_stream_pushes_every_node_in_order(client):
    evs = sse(client, MULTI)
    kinds = [e for e, _ in evs]
    assert kinds[0] == "start" and kinds[-1] == "done" and "error" not in kinds
    nodes = [d["node"] for e, d in evs if e == "node"]
    assert nodes == ["load", "understand", "screen", "gather", "decide", "draft", "guard", "finalize", "save"]
    # 每个节点先 enter 再 node，成对出现
    pairs = [(e, d["node"]) for e, d in evs if e in ("enter", "node")]
    assert pairs == [x for n in nodes for x in (("enter", n), ("node", n))]
    # 逐节点推送的 span 拼起来，就是落库的完整 trace
    pushed = [s["span_id"] for e, d in evs if e == "node" for s in d["spans"]]
    done = evs[-1][1]
    assert pushed == [s["span_id"] for s in done["audit"]["spans"]]
    assert done["chat"]["trace_id"] == done["audit"]["trace_id"]
    assert done["chat"]["session_id"] == evs[0][1]["session_id"]
    assert "span_tree" not in done["audit"]


def test_stream_spans_are_masked(client):
    evs = sse(client, "我的手机号是 07700 900123，订单 PO-086-00001122001 能退吗")
    raw = json.dumps([d for e, d in evs if e == "node"], ensure_ascii=False)
    assert "07700 900123" not in raw and "900123" not in raw


def test_stream_rule_hit_skips_fact_nodes(client):
    nodes = [d["node"] for e, d in sse(client, "你们政策说 180 天内都能退，对吧？") if e == "node"]
    assert "gather" not in nodes and "decide" not in nodes and nodes[-1] == "save"


def test_stream_error_event(client, monkeypatch):
    def boom(self, st, text, emit=None):
        raise RuntimeError("内部错误细节不能给用户看")
    monkeypatch.setattr(GraphPipeline, "handle", boom)
    evs = sse(client, "你好")
    assert evs[-1][0] == "error" and "内部错误" not in evs[-1][1]["message"]


def test_stream_and_plain_chat_share_sessions(client):
    first = sse(client, "我的羽绒服到哪了？")
    sid = first[-1][1]["chat"]["session_id"]
    r = client.post("/v1/chat", json={"message": "0100", "session_id": sid}, headers=H).json()
    assert r["session_id"] == sid and r["trust_level"] == "L3"


def test_emit_failure_does_not_break_turn(client, monkeypatch):
    """浏览器断开或推送出错，这一轮照常处理并落库。"""
    calls = []
    orig = GraphPipeline.handle

    def handle(self, st, text, emit=None):
        def bad(event, data):
            calls.append(event)
            raise ConnectionError("gone")
        return orig(self, st, text, emit=bad)
    monkeypatch.setattr(GraphPipeline, "handle", handle)
    r = client.post("/v1/chat", json={"message": "你们退货期限是多久？"}, headers=H).json()
    assert r["reply"] and calls[:2] == ["enter", "node"]
    assert client.get(f"/v1/audit/{r['trace_id']}").status_code == 200


# ---------------------------------------------------------------- 网页与页面接口
def test_web_page_and_demo_data(client):
    r = client.get("/")
    assert r.status_code == 200 and "/v1/chat/stream" in r.text and "/v1/ui/bootstrap" in r.text
    js = client.get("/demo-data.js")
    assert js.status_code == 200 and js.text.lstrip().startswith("//") and "window.DEMO" in js.text


def test_bootstrap(client):
    b = client.get("/v1/ui/bootstrap").json()
    assert b["meta"]["chunks"] == 60 and b["meta"]["policies"] == 16 and b["meta"]["today"] == "2026-12-15"
    assert b["meta"]["llm_provider"] == "mock"
    assert [c["key"] for c in b["categories"]] == ["order", "return", "policy", "product"]
    assert all(len(c["questions"]) >= 3 for c in b["categories"])
    assert "aftersale.return_eligibility" in b["intents"]


def test_policy_text(client):
    p = client.get("/v1/policies/P-RET-003@v1").json()
    assert p["title"] and p["sections"] and p["to"]           # v1 已被 v2 取代，有失效日期
    assert client.get("/v1/policies/P-XXX-999@v1").status_code == 404


def test_every_suggestion_runs(client):
    """页面上的每个建议问题都能走完整条链路（离线模式）。"""
    for c in load_suggestions()["categories"]:
        for q in c["questions"]:
            r = client.post("/v1/chat", json={"message": q}, headers=H)
            assert r.status_code == 200 and r.json()["reply"], q


# ---------------------------------------------------------------- CP6 顺带修的问题
def test_slot_fill_turn_keeps_original_request(client):
    """“帮我直接退款” → 核验 → 用户只回尾号：仍应出退货确认卡片（CP5 会退化成只讲退货步骤）。"""
    r1 = client.post("/v1/chat", json={"message": "订单 PO-086-00001913902 的手表不想要了，帮我直接退款"},
                     headers=H).json()
    assert r1["action"] == "verify"
    r2 = client.post("/v1/chat", json={"message": "0100", "session_id": r1["session_id"]}, headers=H).json()
    assert r2["action"] == "confirm_card" and r2["card"]["type"] == "return_request"


def test_same_tool_called_once_per_turn(client):
    r = client.post("/v1/chat", json={"message": MULTI}, headers=H).json()
    spans = client.get(f"/v1/audit/{r['trace_id']}").json()["spans"]
    names = [s["name"] for s in spans if s["name"].startswith("tool.")]
    assert len(names) == len(set(names)), names


def test_seed_events_not_after_sim_now(settings):
    now = settings.sim_now
    rows = json.loads((settings.seed_dir / "logistics.json").read_text(encoding="utf-8"))
    late = [(x["order_id"], e["ts"]) for x in rows for e in x["events"] if datetime.fromisoformat(e["ts"]) > now]
    assert late == []


def test_db_reloads_when_seed_changes(settings, tmp_path):
    """种子文件变了（指纹不同），启动时自动重新导入，不需要手动删库。"""
    from app.data.db import ensure_db
    conn = ensure_db(settings)
    conn.execute("UPDATE meta SET v='stale' WHERE k='seed'")
    conn.execute("DELETE FROM logistics")
    conn.commit()
    conn2 = ensure_db(settings)
    assert conn2.execute("SELECT COUNT(*) FROM logistics").fetchone()[0] > 0


def test_graph_nodes_constant_matches_graph(settings):
    c = TestClient(create_app(settings))
    assert c.get("/healthz").status_code == 200
    assert set(NODES) == {"load", "understand", "screen", "gather", "decide", "draft", "guard", "rewrite",
                          "fallback", "finalize", "save"}
