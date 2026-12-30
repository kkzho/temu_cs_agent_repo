"""US-3 监控：指标算得对、不含个人信息；每条告警都有处理步骤。"""
import re
from types import SimpleNamespace

import pytest
import yaml
from prometheus_client.parser import text_string_to_metric_families
from v11_helpers import LONGTAIL, FakeLLM, make_client, say

from app.config import ROOT
from app.data.db import connect
from app.gateway.concurrency import Busy, SessionLocks
from app.ops.metrics import degraded_kinds
from app.ops.rollout import LLM_OFF
from app.ops.tickets import TicketStore


def scrape(client) -> dict:
    """{(指标名, 标签): 值}"""
    out = {}
    for fam in text_string_to_metric_families(client.get("/metrics").text):
        for s in fam.samples:
            out[(s.name, tuple(sorted(s.labels.items())))] = s.value
    return out


def get(m, name, **labels):
    return m.get((name, tuple(sorted(labels.items()))), 0)


@pytest.mark.req("AC-3.1")
def test_turns_latency_and_handoff_reasons(tmp_path):
    c = make_client(tmp_path)
    say(c, "你好")
    say(c, "你们比 Amazon 便宜多少？")
    say(c, "我要人工客服")
    say(c, "PO-086-00001122001 收到的耳机是坏的，右耳没声音，手机尾号 0100")
    m = scrape(c)
    assert get(m, "cs_turns_total", action="answer", rule="BR-16") == 1
    assert get(m, "cs_turns_total", action="refuse", rule="BR-11") == 1
    assert get(m, "cs_handoffs_total", reason="BR-14") == 1
    assert get(m, "cs_handoffs_total", reason="quality.after") == 1, "没有命中规则的转人工，用模板编号说明原因"
    assert get(m, "cs_turn_seconds_count", llm="0") == 4
    assert get(m, "cs_tickets_open", priority="normal") == 2 and get(m, "cs_inflight") == 0
    assert get(m, "cs_rollout", switch="ai_enabled") == 1 and get(m, "cs_rollout", switch="traffic_percent") == 100


@pytest.mark.req("AC-3.1")
def test_model_calls_tokens_guard_blocks_and_degradation(tmp_path):
    c = make_client(tmp_path, FakeLLM())
    assert say(c, LONGTAIL).json()["action"] == "answer"
    say(c, "退款一般多久到账？")                                 # 假模型答非所问：G1 拦两次，最后降级
    m = scrape(c)
    assert get(m, "cs_llm_calls_total", purpose="guard.g2", model="qwen-max", backup="0") == 1
    assert get(m, "cs_llm_calls_total", purpose="gen.rewrite", model="qwen-plus", backup="0") == 1
    assert get(m, "cs_llm_tokens_total", model="qwen-max", kind="prompt") == 100
    assert get(m, "cs_guard_blocks_total", stage="g1") == 2
    assert get(m, "cs_degraded_total", kind="fallback") == 1
    assert get(m, "cs_turn_seconds_count", llm="1") == 2


@pytest.mark.req("AC-3.1")
def test_provider_outage_shows_up_as_degradation(tmp_path):
    c = make_client(tmp_path, FakeLLM(fail=True))
    r = say(c, LONGTAIL).json()
    assert r["action"] == "answer" and r["citations"], "供应商全挂时，长尾问题仍能引用政策原文回答"
    m = scrape(c)
    assert get(m, "cs_degraded_total", kind="llm_generate") == 1
    assert get(m, "cs_degraded_total", kind="judge_error") == 0


@pytest.mark.req("AC-3.1")
def test_switching_the_model_off_on_purpose_is_not_counted_as_a_failure(tmp_path):
    """值班人员已经处理了，告警还在响，下次就没人看告警了。演练时发现的。"""
    f = tmp_path / "rollout.yaml"
    f.write_text("ai_enabled: true\nllm_enabled: false\ntraffic_percent: 100\n", encoding="utf-8")
    c = make_client(tmp_path, FakeLLM(), rollout_file=f)
    say(c, LONGTAIL)
    say(c, "那个东西怎么弄啊")
    m = scrape(c)
    assert get(m, "cs_degraded_total", kind="llm_off") == 2, "每轮只算一次"
    for kind in ("llm_intent", "llm_generate", "judge_error", "retrieval"):
        assert get(m, "cs_degraded_total", kind=kind) == 0, kind


@pytest.mark.req("AC-3.1")
def test_retrieval_without_vectors_is_a_failure_only_when_nobody_switched_it_off():
    def kinds(*degraded):
        return degraded_kinds(SimpleNamespace(spans=[], summary={"retrieval": [{"degraded": list(degraded)}]}))

    assert kinds("dense:未配置向量模型", "rerank:未配置重排模型") == []
    assert kinds(f"dense:{LLM_OFF}", f"rerank:{LLM_OFF}") == ["llm_off"]
    assert kinds("dense:HTTP 500") == ["retrieval"]


@pytest.mark.req("AC-3.1")
def test_errors_rejections_and_ticket_failures_are_counted(tmp_path, monkeypatch):
    c = make_client(tmp_path)
    m = scrape(c)
    for name, labels in (("cs_ticket_failures_total", {}), ("cs_turn_errors_total", {}),
                         ("cs_rejected_total", {"reason": "overload"}), ("cs_degraded_total", {"kind": "judge_error"})):
        assert (name, tuple(sorted(labels.items()))) in m, f"{name} 启动时就要输出 0，否则第一次出错告警算不出来"

    def boom(*a, **kw):
        raise OSError("x")

    with monkeypatch.context() as mp:
        mp.setattr(TicketStore, "open", boom)
        say(c, "我要人工客服")

    def busy(self, sid):
        raise Busy("session_queue", "忙", 429)

    with monkeypatch.context() as mp:
        mp.setattr(SessionLocks, "hold", busy)
        assert say(c, "你好").status_code == 429
        c.post("/v1/chat/stream", json={"message": "你好"})
    with monkeypatch.context() as mp:
        mp.setattr(SessionLocks, "hold", boom)
        with pytest.raises(OSError):
            say(c, "你好")
    m = scrape(c)
    assert get(m, "cs_ticket_failures_total") == 1 and get(m, "cs_turn_errors_total") == 1
    assert get(m, "cs_rejected_total", reason="session_queue") == 2


def names_and_labels(body: str) -> str:
    """去掉每行末尾的采样值。耗时 0.0214596010000605 里也有“0100”，那是巧合，不是泄露。"""
    return "\n".join(x if x.startswith("#") else x.rsplit(" ", 1)[0] for x in body.splitlines())


def test_the_user_data_check_reads_labels_not_timings():
    page = '# HELP cs_x 说明\ncs_x_sum 0.021459601000060502\ncs_x_total{tail="0100"} 1.0\n'
    assert names_and_labels(page).count("0100") == 1, "标签里的要抓到，数值里的不算"


@pytest.mark.req("AC-3.3")
def test_metrics_never_contain_user_data(tmp_path):
    c = make_client(tmp_path, FakeLLM())
    sid = None
    for q in ("我是张伟，电话 07700 900137，邮箱 zhang.wei@example.com", "订单 PO-086-00001122001 到哪了？手机尾号 0100",
              LONGTAIL, "我要投诉，订单 PO-086-00001122001"):
        r = say(c, q, sid).json()
        sid = r["session_id"]
    body = names_and_labels(c.get("/metrics").text)
    for secret in ("张伟", "900137", "zhang", "PO-086", "0100", "U1001", sid, r["trace_id"], r["ticket_id"], "圣诞"):
        assert secret not in body, secret
    labels = {k for (_, lb) in scrape(c) for k, _ in lb}
    assert labels <= {"action", "rule", "reason", "llm", "le", "stage", "kind", "purpose", "model", "backup",
                      "priority", "switch", "result", "version", "commit", "templates"}, "新加标签之前，先确认它的取值是固定的几个"


def test_overdue_tickets_are_visible(tmp_path):
    c = make_client(tmp_path)
    say(c, "我要人工客服")
    db = connect(tmp_path / "t.db")
    db.execute("UPDATE handoff_ticket SET due_at='2020-01-01T00:00:00Z'")
    db.commit()
    assert get(scrape(c), "cs_tickets_overdue") == 1


def test_rule_labels_are_short_codes(tmp_path):
    c = make_client(tmp_path)
    say(c, "我要起诉你们")
    assert re.search(r'cs_turns_total\{action="handoff",rule="BR-03"\} 1.0', c.get("/metrics").text)


# ------------------------------------------------------------------ 告警
def _alerts():
    d = yaml.safe_load((ROOT / "deploy/prometheus/alerts.yml").read_text(encoding="utf-8"))
    return [r for g in d["groups"] for r in g["rules"]]


@pytest.mark.req("AC-3.2")
def test_every_alert_has_steps_in_the_runbook():
    book = (ROOT / "docs/ops/runbook.md").read_text(encoding="utf-8")
    names = {a["alert"] for a in _alerts()}
    assert {"ServiceDown", "HandoffRateHigh", "DegradedRateHigh", "LatencyP95High", "ModelCallsFailing"} <= names
    sections = dict(re.findall(r"^### (\w+)\n(.*?)(?=^#{2,3} |\Z)", book, re.M | re.S))
    assert set(sections) == names, "告警和运行手册要一一对应"
    for name, text in sections.items():
        assert "含义：" in text and re.search(r"(先做|再查)：", text), name


@pytest.mark.req("AC-3.2")
def test_alerts_only_use_metrics_we_really_export(tmp_path):
    """改了指标名，告警会悄悄失效：表达式没有数据，永远不响。"""
    c = make_client(tmp_path, FakeLLM())
    say(c, LONGTAIL)
    say(c, "我要人工客服")
    exported = {name for name, _ in scrape(c)}
    used = {m for a in _alerts() for m in re.findall(r"\bcs_\w+", a["expr"])}
    assert used and used <= exported, used - exported
