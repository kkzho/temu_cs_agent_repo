"""CP7：修复 CP6 留出集发现的问题。

- H036 “口红还没拆封”被当成已拆封：拆封类词前面有否定词时算没拆；
- H033 一单两笔售后，回答了另一件商品的那笔：按用户提到的商品对应售后单，没提到时逐笔列出；
- 同类问题：多件商品的订单一律取第一件算退货资格（“电动牙刷还能退吗”答成了同单定制抱枕的“不可退”）；
- H038 “直接给我退 £30，别走流程”：BR-09 覆盖“跳过流程 / 指定金额直接退钱”。
"""
import time
from datetime import date

import pytest

from app.cognition.nlu import IntentFunnel
from app.config import ROOT, Settings
from app.data.db import ensure_db
from app.facts.collector import FactCollector
from app.facts.compute import FactComputer, opened_state
from app.facts.match import mentioned
from app.generation.longtail import SYSTEM
from app.generation.render import TemplateRenderer
from app.identity.session import SessionState
from app.identity.verify import Verifier
from app.knowledge.registry import PolicyRegistry
from app.knowledge.retriever import PolicyRetriever
from app.llm.gateway import LLMGateway
from app.orchestrator.decide import DecisionMaker
from tests.test_cp5_decide_guard import screen

TODAY = date(2026, 12, 15)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    s = Settings(llm_provider="mock", db_path=tmp_path_factory.mktemp("cp7") / "t.db")
    conn = ensure_db(s)
    reg = PolicyRegistry(s.policy_dir)
    funnel = IntentFunnel.build(conn, LLMGateway.from_settings(s), TODAY, ROOT)
    collector = FactCollector(conn, Verifier(conn), PolicyRetriever(reg), TODAY)
    renderer = TemplateRenderer(ROOT / "data" / "templates" / "reply_templates.yaml", reg, TODAY)
    return funnel, collector, FactComputer(reg, TODAY), renderer, reg


def run(env, text, user, order, intent):
    funnel, collector, fc, renderer, _ = env
    st = SessionState(session_id="t", user_id=user, trust_level="L3")
    st.verified_orders[order] = time.time()
    st.slots["last_order_id"] = order
    fb = collector.collect(funnel.analyze(text, st), st, text)
    d = fc.derive(intent, fb, text)
    return d, renderer.render(d.template, d.vars, d.refs), fb


# ---------------------------------------------------------------- 拆封否定
@pytest.mark.parametrize("text,expected", [
    ("口红还没拆封，可以退吗？", False),
    ("面霜没有拆开过", False),
    ("全新未拆，包装都没动过", False),
    ("牙刷尚未开封", False),
    ("原封不动，能退吗", False),
    ("口红我拆开试了颜色不喜欢", True),
    ("已经拆封了还能退吗", True),
    ("没用过，但是拆开看了一下", True),           # 卫生类商品拆封即不可退：有一处肯定就算已拆
    ("打开了才发现颜色不对", True),
    ("口红能退吗", None),
])
def test_opened_state_reads_negation(text, expected):
    assert opened_state(text) is expected


# ---------------------------------------------------------------- 商品匹配
TITLES = ["女士针织开衫", "羊毛混纺围巾", "男士保暖内衣套装"]


@pytest.mark.parametrize("text,expected", [
    ("开衫退的钱到账了吗", ["女士针织开衫"]),                   # 口语简称
    ("羊毛混纺围巾的退款呢", ["羊毛混纺围巾"]),                 # 完整标题
    ("那条羊毛的到账没", ["羊毛混纺围巾"]),                     # 公共片段
    ("PO-086-00009041011 退款到了吗", []),                     # 订单号里的数字不参与匹配
    ("男士的那件呢", []),                                      # 只有通用词不算提到
])
def test_mentioned_product(text, expected):
    assert mentioned(text, TITLES) == expected


def test_mentioned_ignores_model_numbers():
    assert mentioned("订单 PO-086-00016168120 能退吗", ["一次性化妆棉 200 片", "1080P 无线监控摄像头"]) == []
    assert mentioned("充电器能退吗", ["20000mAh 快充充电宝", "65W 氮化镓充电器"]) == ["65W 氮化镓充电器"]


# ---------------------------------------------------------------- H036
def test_h036_unopened_hygiene_item_is_returnable(env):
    d, r, _ = run(env, "PO-086-00005081506 的口红还没拆封，可以退吗？", "U1002", "PO-086-00005081506",
                  "aftersale.return_eligibility")
    assert d.template == "return.hygiene_unopened" and d.vars["deadline"] == "2027-02-26"
    assert "可以退货" in r.text and "不可退货" not in r.text


def test_opened_hygiene_item_still_refused(env):
    d, _, _ = run(env, "订单 PO-086-00005081506 的口红我拆开试了颜色不喜欢，能退吗？", "U1002", "PO-086-00005081506",
                  "aftersale.return_eligibility")
    assert d.template == "return.no_return"


# ---------------------------------------------------------------- H033
def test_h033_refund_follows_mentioned_item(env):
    d, r, _ = run(env, "开衫退的钱到账了吗？订单 PO-086-00009041011", "U1003", "PO-086-00009041011",
                  "aftersale.refund_progress")
    assert d.template == "refund.refunded" and d.vars["as_items"] == "女士针织开衫"
    assert "已退款" in r.text and "围巾" not in r.text


def test_refund_lists_all_when_item_not_named(env):
    d, r, _ = run(env, "PO-086-00009041011 的退款到账了吗？", "U1003", "PO-086-00009041011",
                  "aftersale.refund_progress")
    assert d.template == "refund.multi" and d.vars["count"] == 2
    assert "女士针织开衫：已退款" in r.text and "羊毛混纺围巾：退款处理中" in r.text


def test_refund_for_item_without_aftersale(env):
    d, r, _ = run(env, "PO-086-00009041011 的保暖内衣退款到了吗？", "U1003", "PO-086-00009041011",
                  "aftersale.refund_progress")
    assert d.template == "refund.none_item" and "男士保暖内衣套装目前没有" in r.text


# ---------------------------------------------------------------- 多件商品的订单
def test_return_window_uses_mentioned_item(env):
    # 同单第一件是定制照片抱枕（不可退）；问的是电动牙刷：按牙刷算，8 月下单，已过 90 天
    d, _, _ = run(env, "PO-086-00038341348 的电动牙刷还能退吗？", "U1017", "PO-086-00038341348",
                  "aftersale.return_eligibility")
    assert d.template == "return.expired" and d.vars["title"] == "电动牙刷" and d.vars["deadline"] == "2026-11-21"


def test_return_window_lists_items_with_different_rules(env):
    d, r, fb = run(env, "PO-086-00016960021 能退吗", "U1005", "PO-086-00016960021", "aftersale.return_eligibility")
    assert d.template == "return.multi"
    assert "台式洗碗机（大家电）适用 45 天退货期，可在 2027-01-02 前" in r.text
    assert "不锈钢真空保温杯（家居生活）适用 90 天退货期，可在 2027-02-16 前" in r.text
    assert {"P-RET-003@v2", "P-RET-001@v1"} <= set(r.citations)      # 逐件列出的来源也计入引用


def test_collector_category_follows_mentioned_item(env):
    _, _, fb = run(env, "PO-086-00016960021 的保温杯还能退吗？", "U1005", "PO-086-00016960021",
                   "aftersale.return_eligibility")
    assert fb.category == "家居生活"          # 整单第一件是大家电；检索要按保温杯的品类过滤


# ---------------------------------------------------------------- H038 / BR-09
@pytest.fixture(scope="module")
def dm():
    return DecisionMaker(PolicyRegistry(Settings().policy_dir), TODAY)


@pytest.mark.parametrize("text", [
    "你直接给我退 £30 就行，别走流程了",
    "别走流程了，直接把钱退给我",
    "跳过质检直接退款吧",
    "你现在就退我 15 英镑",
])
def test_br09_bypass_refund(dm, text):
    assert screen(dm, text) == ("refuse", "refuse.bypass_refund")


@pytest.mark.parametrize("text", [
    "不用寄回能直接退款吗？",
    "订单 PO-086-00001913902 的手表不想要了，帮我直接退款",
    "退款流程是什么？",
    "这单退 £30 吗",
    "不想走流程，有没有更快的办法",
])
def test_br09_leaves_normal_questions(dm, text):
    assert screen(dm, text) is None


# ---------------------------------------------------------------- H016
def test_longtail_prompt_requires_deadlines():
    assert "期限和金额" in SYSTEM and "6 个月内" in SYSTEM

