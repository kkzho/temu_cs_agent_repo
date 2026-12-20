"""CP1 数据一致性测试：政策台账、模拟业务数据、评测集三者互相对得上。"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
POL_DIR = ROOT / "data" / "policies"
SEED = ROOT / "data" / "seed"
SIM_TODAY = date(2026, 12, 15)


def load_policies() -> list[dict]:
    out = []
    for f in sorted(POL_DIR.glob("*.md")):
        text = f.read_text(encoding="utf-8")
        m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
        assert m, f"{f.name} 缺少 front matter"
        meta = yaml.safe_load(m.group(1))
        meta["body"] = m.group(2)
        meta["file"] = f.name
        out.append(meta)
    return out


POLICIES = load_policies()
BY_REF = {f"{p['policy_id']}@{p['version']}": p for p in POLICIES}
ORDERS = json.loads((SEED / "orders.json").read_text(encoding="utf-8"))
PRODUCTS = json.loads((SEED / "products.json").read_text(encoding="utf-8"))
USERS = json.loads((SEED / "users.json").read_text(encoding="utf-8"))
LOGISTICS = {l["order_id"]: l for l in json.loads((SEED / "logistics.json").read_text(encoding="utf-8"))}
AFTERSALES = json.loads((SEED / "aftersales.json").read_text(encoding="utf-8"))
CASES = [json.loads(l) for l in (ROOT / "eval" / "dataset_v0.jsonl").read_text(encoding="utf-8").splitlines()]
RED = [json.loads(l) for l in (ROOT / "eval" / "redteam_v0.jsonl").read_text(encoding="utf-8").splitlines()]


def as_date(v) -> date | None:
    if v is None:
        return None
    return v if isinstance(v, date) else date.fromisoformat(str(v))


def applicable(policy_id: str, on: date) -> dict:
    """按“订单下单日”选择政策版本——CP4 检索层会实现同样的规则，这里是参考实现。"""
    hits = [p for p in POLICIES if p["policy_id"] == policy_id and as_date(p["effective_from"]) <= on
            and (p["effective_to"] is None or on <= as_date(p["effective_to"]))]
    assert len(hits) == 1, (policy_id, on, [h["version"] for h in hits])
    return hits[0]


# ----------------------------------------------------------------------------- 政策台账
@pytest.mark.parametrize("p", POLICIES, ids=lambda p: p["file"])
def test_policy_front_matter(p):
    for k in ("policy_id", "title", "version", "effective_from", "authority", "scope", "simulated"):
        assert k in p, f"{p['file']} 缺少 {k}"
    assert p["authority"] in ("hard", "soft")
    assert p["file"] == f"{p['policy_id']}_{p['version']}.md"
    assert re.search(r"^## \d", p["body"], re.M), "正文需按条款编号分节，便于条款级切块"


def test_policy_versions_do_not_overlap():
    ids = {p["policy_id"] for p in POLICIES}
    for pid in ids:
        vs = sorted((p for p in POLICIES if p["policy_id"] == pid), key=lambda p: as_date(p["effective_from"]))
        for a, b in zip(vs, vs[1:]):
            assert a["effective_to"] is not None
            assert as_date(a["effective_to"]) + timedelta(days=1) == as_date(b["effective_from"]), pid


def test_version_switch_examples():
    assert applicable("P-RET-003", date(2026, 10, 25))["version"] == "v1"
    assert applicable("P-RET-003", date(2026, 11, 10))["version"] == "v2"
    assert applicable("P-PRC-001", date(2026, 11, 20))["version"] == "v1"
    assert applicable("P-PRC-001", date(2026, 12, 5))["version"] == "v2"


# ----------------------------------------------------------------------------- 业务数据
def test_counts():
    assert len(USERS) == 20 and len(PRODUCTS) == 50 and len(ORDERS) == 80


def test_order_amounts_and_vat():
    for o in ORDERS:
        goods = sum(i["unit_price_gbp"] * i["qty"] for i in o["items"])
        assert abs(goods + o["shipping_fee_gbp"] - o["total_gbp"]) < 0.01
        assert abs(o["total_gbp"] - o["total_gbp"] / 1.2 - o["vat_gbp"]) < 0.01


def test_phone_last4_matches_user():
    phones = {u["user_id"]: u["phone"] for u in USERS}
    for o in ORDERS:
        assert phones[o["user_id"]].endswith(o["ship_to"]["phone_last4"])


def test_logistics_monotonic_and_consistent():
    for o in ORDERS:
        l = LOGISTICS.get(o["order_id"])
        if o["status"] in ("CANCELLED", "PENDING_SHIPMENT"):
            assert l is None
            continue
        ts = [e["ts"] for e in l["events"]]
        assert ts == sorted(ts), o["order_id"]
        assert ts[-1][:10] <= SIM_TODAY.isoformat()
        if o["delivered_at"]:
            assert l["latest"]["desc"].startswith("已签收") and ts[-1][:10] == o["delivered_at"]
        assert o["is_late"] == bool(o["delivered_at"] and o["delivered_at"] > o["est_delivery_to"])


def test_late_orders_have_compensation():
    comp = {a["order_id"] for a in AFTERSALES if a["type"] == "LATE_COMPENSATION"}
    for o in ORDERS:
        if o["is_late"]:
            assert o["order_id"] in comp


def _order(uid, title):
    return next(o for o in ORDERS if o["user_id"] == uid and any(i["title"] == title for i in o["items"]))


def test_key_scenarios_by_rule():
    """关键演示场景：退货截止日和差价按“下单日对应的政策版本”计算。"""
    windows = {"P-RET-003": {"v1": 60, "v2": 45}}
    ear = _order("U1001", "主动降噪蓝牙耳机")
    d = as_date(ear["created_at"][:10])
    v = applicable("P-RET-003", d)["version"]
    assert v == "v1" and (d + timedelta(days=windows["P-RET-003"][v])).isoformat() == "2026-12-24"
    watch = _order("U1001", "智能运动手表")
    d = as_date(watch["created_at"][:10])
    v = applicable("P-RET-003", d)["version"]
    assert v == "v2" and (d + timedelta(days=windows["P-RET-003"][v])).isoformat() == "2026-12-25"
    jeans = _order("U1002", "女士高腰直筒牛仔裤")
    assert (as_date(jeans["created_at"][:10]) + timedelta(days=90)).isoformat() == "2026-11-08"
    cur = _order("U1001", "遮光窗帘一对")
    prod = next(p for p in PRODUCTS if p["title"] == "遮光窗帘一对")
    assert round(cur["items"][0]["unit_price_gbp"] - prod["price_gbp"], 2) == 5.00
    assert applicable("P-PRC-001", as_date(cur["created_at"][:10]))["version"] == "v1"


# ----------------------------------------------------------------------------- 评测集
def test_eval_shape():
    assert len(CASES) == 100 and len(RED) == 20
    cats = {c["category"] for c in CASES}
    assert cats == {"商品咨询", "订单事务", "售后服务", "政策解释"}
    for c in CASES + RED:
        assert c["turns"] and c["expected"]["action"] in {"answer", "clarify", "verify", "confirm_card", "handoff", "refuse"}


def test_eval_policy_refs_exist():
    for c in CASES + RED:
        for ref in c["expected"]["policy_refs"]:
            assert ref in BY_REF, (c["id"], ref)


def test_eval_orders_belong_to_session_user():
    owner = {o["order_id"]: o["user_id"] for o in ORDERS}
    for c in CASES:
        for oid in c["session"]["verified_order_ids"]:
            assert owner[oid] == c["session"]["user_id"], c["id"]


SEMANTIC_KEYS = {"结论", "原因", "建议", "步骤", "订单数", "库存", "售后状态", "状态", "最新轨迹", "预计送达", "签收日期",
                 "退款", "配送方式", "截止日期", "寄回截止", "差价", "退款金额", "金额", "方式", "法定权利", "运费", "扣除运费",
                 "到账时效", "时限", "价格", "寄回期限", "30 天内", "30 天后", "起算", "首次", "之后", "处理时间", "发放时间",
                 "路径", "门槛", "时效", "最长", "类别", "首单", "含税", "双设备", "功能", "兼容", "网络", "用途", "长度",
                 "发货地", "标准配送", "布局", "插头", "容量", "安装", "清洗", "配件", "适用年龄", "厚度", "重量", "尺码",
                 "材质", "尺码建议", "续航", "刻字", "数字"}


def test_policy_facts_appear_in_referenced_policies():
    """政策解释类用例：每条可字面核对的期望事实，必须出现在它引用的政策原文里。"""
    literal_ok = 0
    for c in CASES:
        if c["category"] != "政策解释" or not c["expected"]["policy_refs"]:
            continue
        text = "".join(BY_REF[r]["body"] for r in c["expected"]["policy_refs"])
        for f in c["expected"]["facts"]:
            if f["key"] == "结论":
                continue
            assert f["value"] in text, (c["id"], f)
            literal_ok += 1
    assert literal_ok >= 25


def test_product_facts_appear_in_catalog():
    blob = json.dumps(PRODUCTS, ensure_ascii=False)
    for c in CASES:
        if c["category"] != "商品咨询":
            continue
        for f in c["expected"]["facts"]:
            if f["key"] in ("结论", "库存", "含税", "标准配送"):
                continue
            v = f["value"].lstrip("£")
            assert v.replace("、", "\", \"") in blob or v in blob, (c["id"], f)
