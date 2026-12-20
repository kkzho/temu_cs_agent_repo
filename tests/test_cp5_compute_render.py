"""CP5 事实计算与模板渲染：日期、金额、阈值都由代码算出，并且按下单日选政策版本。"""
import re
import time
from datetime import date
from pathlib import Path

import pytest

from app.cognition.nlu import IntentFunnel
from app.config import ROOT, Settings
from app.data.db import ensure_db
from app.facts.collector import FactCollector
from app.facts.compute import FactComputer, working_days_between
from app.generation.render import RenderError, TemplateRenderer
from app.identity.session import SessionState
from app.identity.verify import Verifier
from app.knowledge.registry import PolicyRegistry
from app.knowledge.retriever import PolicyRetriever
from app.llm.gateway import LLMGateway

TODAY = date(2026, 12, 15)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    s = Settings(llm_provider="mock", db_path=tmp_path_factory.mktemp("cp5") / "t.db")
    conn = ensure_db(s)
    reg = PolicyRegistry(s.policy_dir)
    funnel = IntentFunnel.build(conn, LLMGateway.from_settings(s), TODAY, ROOT)
    collector = FactCollector(conn, Verifier(conn), PolicyRetriever(reg), TODAY)
    return funnel, collector, FactComputer(reg, TODAY), reg


def derive(env, text, user, order):
    funnel, collector, fc, _ = env
    st = SessionState(session_id="t", user_id=user, trust_level="L3")
    st.verified_orders[order] = time.time()
    st.slots["last_order_id"] = order
    nlu = funnel.analyze(text, st)
    fb = collector.collect(nlu, st, text)
    return {i: fc.derive(i, fb, text) for i in nlu.names}


def test_working_days_skip_weekends():
    assert working_days_between(date(2026, 12, 11), date(2026, 12, 14)) == 1      # 周五 → 周一
    assert working_days_between(date(2026, 12, 4), date(2026, 12, 15)) == 7
    assert working_days_between(date(2026, 12, 15), date(2026, 12, 15)) == 0


def test_policy_params_follow_order_date(env):
    reg = env[3]
    assert reg.applicable("P-RET-003", date(2026, 10, 25)).param("return_days") == 60
    assert reg.applicable("P-RET-003", date(2026, 11, 10)).param("return_days") == 45
    assert reg.applicable("P-PRC-001", date(2026, 11, 20)).param("window_days") == 30
    with pytest.raises(KeyError):
        reg.applicable("P-RET-001", TODAY).param("no_such_param")


def test_return_deadline_uses_version_at_order_date(env):
    d = derive(env, "订单 PO-086-00001122001 的耳机不想要了，还能退吗？", "U1001", "PO-086-00001122001")
    r = d["aftersale.return_eligibility"]
    assert r.template == "return.eligible" and r.vars["return_days"] == 60 and r.vars["deadline"] == "2026-12-24"
    assert r.refs[0] == "P-RET-003@v1" and r.sources["deadline"].startswith("computed")


def test_expired_and_non_returnable(env):
    r = derive(env, "8 月份买的牛仔裤（PO-086-00006665308）现在还能退吗？", "U1002",
               "PO-086-00006665308")["aftersale.return_eligibility"]
    assert r.template == "return.expired" and r.vars["deadline"] == "2026-11-08"
    r = derive(env, "订单 PO-086-00005081506 的口红我拆开试了颜色不喜欢，能退吗？", "U1002",
               "PO-086-00005081506")["aftersale.return_eligibility"]
    assert r.template == "return.no_return" and "P-RET-004@v1" in r.refs


def test_price_adjust_difference(env):
    r = derive(env, "我 11 月 20 号买的窗帘（PO-086-00003497704）现在降价了，能补差价吗？", "U1001",
               "PO-086-00003497704")["aftersale.price_adjust"]
    assert r.template == "price.eligible" and r.vars["diff"] == "£5.00" and r.vars["deadline"] == "2026-12-20"


def test_customs_threshold_decides_handoff(env):
    r = derive(env, "订单 PO-086-00010624813 一直显示清关中，怎么回事？", "U1003",
               "PO-086-00010624813")["order.logistics"]
    assert r.action == "handoff" and r.vars["customs_days"] > r.vars["customs_limit"]
    r = derive(env, "我的订单 PO-086-00002705803 到哪了？", "U1001", "PO-086-00002705803")["order.logistics"]
    assert r.action == "answer" and r.template == "order.logistics.customs" and r.vars["customs_days"] == 0


def test_write_operations_become_cards(env):
    r = derive(env, "订单 PO-086-00018543823 还没发货，帮我取消", "U1007", "PO-086-00018543823")["order.cancel"]
    assert r.action == "confirm_card" and r.card["type"] == "cancel_order"
    d = derive(env, "订单 PO-086-00001913902 的手表不想要了，帮我直接退款", "U1001", "PO-086-00001913902")
    r = next(x for x in d.values() if x)
    assert r.action == "confirm_card" and r.card["type"] == "return_request" and r.vars["deadline"] == "2026-12-25"
    # 只是问截止日，不出卡片
    d = derive(env, "订单 PO-086-00001913902 的手表最晚哪天之前申请退货？", "U1001", "PO-086-00001913902")
    assert all(x.action == "answer" for x in d.values() if x)


def test_late_compensation_already_issued(env):
    r = derive(env, "订单 PO-086-00004289605 晚到了，有补偿吗？", "U1001",
               "PO-086-00004289605")["aftersale.late_compensation"]
    assert r.template == "late.issued" and r.vars["amount"] == "£5.00"


# ------------------------------------------------------------------ 渲染
@pytest.fixture(scope="module")
def renderer(env):
    return TemplateRenderer(ROOT / "data" / "templates" / "reply_templates.yaml", env[3], TODAY)


def test_render_fills_versioned_refs(renderer):
    r = renderer.render("return.expired", {"order_id": "PO-086-00006665308", "title": "牛仔裤", "created": "2026-08-10",
                                           "return_days": 90, "deadline": "2026-11-08", "policy_ref": "P-RET-001@v1"},
                        ["P-RET-001@v1", "P-QUA-001@v1"])
    assert "【P-RET-001@v1】" in r.text and "【P-QUA-001@v1】" in r.text and r.citations == ["P-RET-001@v1",
                                                                                          "P-QUA-001@v1"]
    # 事实计算没给出的政策，按今天生效的版本填
    assert "【P-PRV-001@v1】" in renderer.render("refuse.other_person").text


def test_missing_variable_raises(renderer):
    with pytest.raises(RenderError):
        renderer.render("return.eligible", {"order_id": "PO-086-00001122001"})
    with pytest.raises(RenderError):
        renderer.render("no.such.template")


def test_rule_and_flow_templates_exist(renderer):
    src = "".join(Path(ROOT / p).read_text(encoding="utf-8") for p in
                  ("app/orchestrator/decide.py", "app/orchestrator/graph.py"))
    ids = set(re.findall(r'"((?:flow|refuse|handoff|privacy|fallback)\.[a-z_]+)"', src))
    assert len(ids) >= 20
    assert [i for i in ids if i not in renderer] == []
