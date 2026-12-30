"""US-6 打包、试点模式和回滚。

镜像本身由 CI 真的构建并启动一次（scripts/ci/smoke.py），这里测不依赖 Docker 的部分。
"""
import json
import re

import pytest
import yaml
from v11_helpers import LONGTAIL, U1, FakeLLM, make_client, say

from app.config import ROOT, Settings
from app.data.db import Database
from app.version import __version__

OPS = {"Authorization": "Bearer ops-secret"}
INTERNAL = [("get", "/metrics"), ("get", "/v1/audit/tr_x"), ("get", "/v1/sessions/s/traces"),
            ("post", "/v1/nlu"), ("post", "/v1/retrieve")]
BODY = {"/v1/nlu": {"message": "退款多久到账"}, "/v1/retrieve": {"query": "退款多久到账"}}


def pilot(tmp_path, llm=None, **kw):
    return make_client(tmp_path, llm or FakeLLM(), app_mode="pilot", ops_token="ops-secret", **kw)


def call(c, method, path, headers=None):
    return getattr(c, method)(path, headers=headers, **({"json": BODY[path]} if path in BODY else {}))


# ------------------------------------------------------------------ 健康检查
@pytest.mark.req("AC-6.2")
def test_healthz_tells_exactly_which_build_is_running(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_SHA", "abc1234")
    d = make_client(tmp_path).get("/healthz").json()
    assert (d["version"], d["commit"]) == (__version__, "abc1234")
    assert d["assets"] == {"templates": "tpl-v3", "graph": "graph-v2",
                           "prompts": {"nlu": "nlu-v2", "longtail": "longtail-v2", "g2": "g2-v1"}}


@pytest.mark.req("AC-6.2")
def test_readyz_fails_when_business_data_is_unreadable(tmp_path):
    """进程活着不等于能干活。数据库读不了时，要让负载均衡先别把用户发过来。"""
    c = make_client(tmp_path)
    assert c.get("/readyz").status_code == 200
    d = Database(tmp_path / "t.db")
    with d:
        d.execute("ALTER TABLE orders RENAME TO orders_gone")
    r = c.get("/readyz")
    assert r.status_code == 503 and r.json()["checks"]["database"] is False
    assert "orders" not in r.text, "不对外透露表名和报错细节"


# ------------------------------------------------------------------ 试点模式
@pytest.mark.req("AC-6.4")
@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/demo-data.js"])
def test_pilot_has_no_api_docs(tmp_path, path):
    assert pilot(tmp_path).get(path, headers=OPS).status_code == 404


@pytest.mark.req("AC-6.4")
@pytest.mark.parametrize("method,path", INTERNAL)
def test_pilot_internal_endpoints_need_the_ops_token(tmp_path, method, path):
    c = pilot(tmp_path)
    assert call(c, method, path).status_code == 401
    assert call(c, method, path, U1).status_code == 401, "普通用户的登录不算"
    assert call(c, method, path, OPS).status_code in (200, 404)      # 404 是这条 trace 不存在，说明已经过了令牌


@pytest.mark.req("AC-6.4")
def test_pilot_without_ops_token_closes_internal_endpoints(tmp_path):
    """忘了配令牌，结果应该是谁都进不去，而不是谁都能进。"""
    c = make_client(tmp_path, app_mode="pilot")
    assert all(call(c, m, p).status_code == 404 for m, p in INTERNAL)


@pytest.mark.req("AC-6.4")
def test_pilot_replies_do_not_reveal_how_decisions_are_made(tmp_path):
    c = pilot(tmp_path, demo_login=True)
    d = say(c, "你们的商品是假的，我要起诉你们").json()
    assert d["action"] == "handoff" and d["ticket_id"] and d["reply"]
    assert not any(d[k] for k in ("intents", "tools_called", "policy_refs", "template_ids", "guard", "rule_id",
                                  "dialog_state")), d
    demo = say(make_client(tmp_path / "demo"), "你们的商品是假的，我要起诉你们").json()
    assert set(d) == set(demo) and demo["rule_id"], "字段还在，只是内容为空：前端不用写两套"


@pytest.mark.req("AC-6.4")
def test_pilot_stream_only_reports_progress(tmp_path):
    c = pilot(tmp_path)
    with c.stream("POST", "/v1/chat/stream", json={"message": LONGTAIL}) as r:
        text = "".join(r.iter_text())
    events = [(m[1], json.loads(m[2])) for m in re.finditer(r"event: (\w+)\ndata: (.*)\n\n", text)]
    names = [n for n, _ in events]
    assert names[0] == "start" and names[-1] == "done" and "enter" in names
    assert all(set(d) == {"node"} for n, d in events if n in ("enter", "node")), "只说到哪一步了，不带内部数据"
    assert set(events[-1][1]) == {"chat"} and events[-1][1]["chat"]["rule_id"] is None


@pytest.mark.req("AC-6.4")
def test_pilot_ignores_demo_accounts_unless_explicitly_enabled(tmp_path):
    """演示令牌谁都能猜到。试点环境里默认不认，避免有人用 demo-U1001 看到别人的订单。"""
    assert say(pilot(tmp_path / "a"), "你好").json()["trust_level"] == "L1", "按游客处理"
    assert say(pilot(tmp_path / "b", demo_login=True), "你好").json()["trust_level"] == "L2"
    b = pilot(tmp_path / "c").get("/v1/ui/bootstrap").json()
    assert 'src="demo-data.js"' not in pilot(tmp_path / "d").get("/").text
    assert b["mode"] == "pilot" and [u["token"] for u in b["users"]] == [None]
    assert b["verify_hint"] is None and "PO-" not in json.dumps(b), "页面上不能提示演示尾号和演示订单号"


@pytest.mark.req("AC-6.4")
def test_mistyped_mode_refuses_to_start(monkeypatch):
    """写成 production 时不能悄悄按 demo 启动，那样等于全部开放。"""
    monkeypatch.setenv("APP_MODE", "production")
    with pytest.raises(ValueError, match="APP_MODE"):
        Settings()


# ------------------------------------------------------------------ 回滚
# v1.0.0 的表结构。v1.0 写库用的是 INSERT INTO 表 VALUES (...)，不写列名，
# 所以旧表多一列、少一列，或者换个顺序，退回 v1.0 之后都会写不进去。
V10_COLUMNS = {
    "users": "user_id name name_en email phone address_json is_demo",
    "products": "product_id title category price_gbp specs_json description stock ship_from return_rule "
                "price_history_json",
    "orders": "order_id user_id created_at status status_text shipping_method shipping_method_text shipping_fee_gbp "
              "total_gbp vat_gbp payment_method est_delivery_from est_delivery_to shipped_at delivered_at is_late "
              "cancel_note phone_last4 ship_city ship_postcode",
    "order_items": "order_id line_no product_id title category spec qty unit_price_gbp return_rule",
    "logistics": "order_id carrier tracking_no events_json",
    "aftersales": "aftersale_id order_id user_id type type_text status status_text items_json reason created_at "
                  "return_ship_by refund_gbp refund_method return_shipping_fee_deducted_gbp timeline_json",
    "policy": "id version title effective_from effective_to scope_json authority status",
    "session": "id user_id channel trust_level started_at last_active_at status handoff_reason",
    "message": "id session_id role content template_id model prompt_version guard_result audit_ref created_at",
    "audit_trace": "trace_id session_id message_id created_at user_input intents retrieval tool_calls llm_calls "
                   "candidate_answer guard_scores final_answer final_action latency_ms spans",
    "verification": "id session_id user_id order_id method result attempts created_at",
    "meta": "k v",
}


@pytest.mark.req("AC-6.3")
def test_old_tables_are_unchanged_so_v10_can_use_the_database(tmp_path):
    say(make_client(tmp_path), "我要人工客服")
    d = Database(tmp_path / "t.db")
    for table, cols in V10_COLUMNS.items():
        assert [r["name"] for r in d.execute(f"PRAGMA table_info({table})")] == cols.split(), table


# ------------------------------------------------------------------ 打包
@pytest.mark.req("AC-6.1")
def test_image_runs_as_ordinary_user_and_copies_by_allowlist():
    df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^USER 10001", df, re.M) and "requirements.lock" in df
    assert not re.search(r"^(ARG|ENV) .*(KEY|TOKEN)", df, re.M), "密钥只在启动时传入，不能进镜像层"
    assert not re.search(r"^COPY \. ", df, re.M), "scripts/build_image.sh 走标准输入，.dockerignore 不起作用"
    rules = [x for x in (ROOT / ".dockerignore").read_text(encoding="utf-8").split("\n") if x and x[0] != "#"]
    assert rules[0] == "*", "先全部排除，再逐个放行：新增的敏感文件默认进不了镜像"
    assert not any("env" in x or x.endswith((".db", "index")) for x in rules if x[0] == "!")


def test_version_is_written_the_same_everywhere():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    assert compose["services"]["app"]["image"] == f"temu-cs-agent:${{VERSION:-{__version__}}}"
    assert f"{__version__}" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


@pytest.mark.req("AC-6.1")
def test_compose_only_listens_locally_and_requires_the_token():
    app = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]["app"]
    assert all(p.startswith("127.0.0.1:") for p in app["ports"]), "没有 HTTPS 和统一登录之前，不能对外网开放"
    assert "?" in app["environment"]["OPS_TOKEN"], "没设置令牌就不启动"
    assert app["read_only"] and app["cap_drop"] == ["ALL"]
