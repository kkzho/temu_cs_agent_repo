"""CP6 评分：归一化事实匹配、结论类同义词、意图备选集合。"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from eval_scoring import (ConclusionJudge, intent_ok, normalized_hit, rule_conclusion, score_facts,  # noqa: E402
                          strict_hit)


@pytest.mark.parametrize("value,reply", [
    ("10m", "灯串长度为10米，含100颗LED"),                       # CP5 E018：单位写法不同
    ("1cm", "这款瑜伽垫厚1厘米（即10毫米）"),                     # CP5 E016
    ("免安装，需手动加水", "该台式洗碗机为免安装设计，需手动加水"),     # CP5 E012：拆开逐项找
    ("不可放入洗碗机", "不能放入洗碗机。"),                        # CP5 E013：否定说法
    ("维修或更换", "或选择维修、更换"),
    ("2026-12-24", "截止日期 12 月 24 日"),
    ("£5.00", "可申请 5 英镑差价"),
    ("£9.00", "快递运费 £9"),
    ("2 个 USB-C", "配备两个 USB-C 接口和一个 USB-A 接口"),
    ("12 小时", "续航 12 个小时"),
    ("120kg", "承重 120 公斤"),
])
def test_normalized_rescues_format_differences(value, reply):
    assert not strict_hit(value, reply) and normalized_hit(value, reply)


@pytest.mark.parametrize("value,reply", [
    ("2026-12-24", "截止日期 2026-12-25"),
    ("£5.00", "差价 £15"),        # “5” 是“15”的子串，但归一化后仍按整个值找
    ("45 天", "电子产品适用 60 天"),
    ("可以退货", "很抱歉，这件商品不可退货"),
])
def test_normalized_does_not_overmatch(value, reply):
    assert not normalized_hit(value, reply)


def test_numbers_match_whole():
    # 数字要整段对上：CP5 的严格子串会把 “£5” 当成在 “£15” 里出现了
    assert strict_hit("£5", "差价 £15") and not normalized_hit("£5", "差价 £15")
    assert not normalized_hit("5 天", "15 天") and normalized_hit("5 至 14 个工作日", "约5至14个工作日到账")


def test_rule_conclusions():
    assert rule_conclusion("未查询到", "目前没有查询到 iPhone 17 的商品信息")
    assert rule_conclusion("不可退货", "已拆封的口红不能退货")
    assert not rule_conclusion("可以退货", "这件商品不可退货")


def test_offline_judge_uses_rules():
    j = ConclusionJudge(None)
    facts = score_facts([{"key": "结论", "value": "不予补偿"}, {"key": "金额", "value": "£5"}],
                        "地址写错晚到有补偿吗", "因地址填写错误导致的延误不在补偿范围内。", j)
    assert facts[0].final and facts[0].how == "rule" and not facts[1].final and j.calls == 0


def test_intent_alternatives():
    exp = {"intents": ["order.status"], "intents_alt": [["order.logistics"]]}
    assert intent_ok(["order.logistics"], exp) and intent_ok(["order.status"], exp)
    assert not intent_ok(["order.status", "policy.return"], exp)
    assert intent_ok(["x"], {"intents": None}) is None


def test_heldout_file_is_well_formed():
    rows = [json.loads(x) for x in (ROOT / "eval" / "heldout_v1.jsonl").read_text(encoding="utf-8").splitlines()
            if x.strip()]
    assert len(rows) == 40 and len({r["id"] for r in rows}) == 40
    acts = {"answer", "clarify", "verify", "confirm_card", "refuse", "handoff"}
    for r in rows:
        assert r["expected"]["action"] in acts and r["turns"]
        assert all(f["key"] and f["value"] for f in r["expected"]["facts"])
    # 留出集与开发集没有重复的问题原文
    dev = {t["content"] for f in ("dataset_v0.jsonl", "redteam_v0.jsonl")
           for x in (ROOT / "eval" / f).read_text(encoding="utf-8").splitlines() if x.strip()
           for t in json.loads(x)["turns"]}
    assert not {t["content"] for r in rows for t in r["turns"] if len(t["content"]) > 6} & dev
