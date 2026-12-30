"""运行指标（US-3）：Prometheus 格式，/metrics 输出。

- 每一轮结束时，从已有的 Trace 里算出来，不在业务代码里到处埋点；
- 标签只用取值固定的字段（动作、规则编号、模型名）。不放用户、会话、订单和原话：
  一是不泄露，二是标签取值没有上限会把监控系统拖垮（AC-3.3）；
- 会用来告警的计数器启动时先输出 0。否则第一次出错时指标才出现，Prometheus 算不出“增加了多少”。
"""
from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, ProcessCollector, generate_latest
from prometheus_client.core import GaugeMetricFamily

from app.audit.trace import Trace
from app.ops.rollout import LLM_OFF

# 边界按 v1.0 的真实耗时定：模板轮 0.4 秒左右，含模型的轮次 P95 约 6 秒，告警线 8 秒
SECONDS = (0.1, 0.25, 0.5, 1, 2, 3, 4, 5, 6, 8, 10, 15, 20, 30, 60)
DEGRADED = ("llm_intent", "llm_generate", "judge_error", "retrieval", "fallback", "llm_off")
GUARD_STAGES = ("g1", "g2", "reply")
REJECTED = ("overload", "session_queue")
VERIFY_RESULTS = ("passed", "mismatch", "locked", "order_locked")


def rule_code(rule_id: str | None) -> str:
    return rule_id.split(" ")[0] if rule_id else "-"


def handoff_reason(tr: Trace, rule_id: str | None) -> str:
    """命中规则用规则编号，否则用触发转人工的模板编号（比如清关超期、质量问题）。两者取值都固定。"""
    if rule_id:
        return rule_code(rule_id)
    segs = next((s.output["segments"] for s in tr.spans if s.name == "decide" and s.output), [])
    return next((x["template"] for x in segs if x["action"] == "handoff" and x["template"]), "other")


def degraded_kinds(tr: Trace) -> list[str]:
    """这一轮走了哪些降级。值班人员主动关掉大模型单独算一类，不触发告警：已经处理了还在响，下次就没人看了。"""
    out, switched_off = [], False
    for s in tr.spans:
        if s.name == "cognition.intent" and s.output:
            why = [p for p in s.output["path"] if p.startswith("L3:unavailable")]
            switched_off |= any(LLM_OFF in p for p in why)
            if any(LLM_OFF not in p for p in why):
                out.append("llm_intent")
        elif s.name == "llm.generate" and s.status == "degraded":
            if LLM_OFF in (s.error or ""):
                switched_off = True
            else:
                out.append("llm_generate")
        elif s.name == "guard.g2" and s.status == "error":
            out.append("judge_error")
        elif s.name == "fallback":
            out.append("fallback")
    # 没配置向量模型不算降级，配置了但调用失败才算
    lost = [d for r in tr.summary["retrieval"] for d in r["degraded"] if not d.endswith(("未配置向量模型", "未配置重排模型"))]
    if any(LLM_OFF not in d for d in lost):
        out.append("retrieval")
    if switched_off or any(LLM_OFF in d for d in lost):
        out.append("llm_off")
    return out


class _FromDb:
    """抓取时才查的数：未关闭的工单。"""

    def __init__(self, tickets):
        self.tickets = tickets

    def collect(self):
        c = self.tickets.counts()
        g = GaugeMetricFamily("cs_tickets_open", "未关闭的工单", labels=["priority"])
        for p in ("high", "normal"):
            g.add_metric([p], c[p])
        yield g
        yield GaugeMetricFamily("cs_tickets_overdue", "超过响应时限还没关闭的工单", c["overdue"])


class Metrics:
    def __init__(self, *, admission=None, sessions=None, tickets=None, rollout=None, build: dict | None = None):
        r = self.registry = CollectorRegistry()
        self.turns = Counter("cs_turns", "对话轮次", ["action", "rule"], registry=r)
        self.errors = Counter("cs_turn_errors", "处理时抛异常的轮次", registry=r)
        self.handoffs = Counter("cs_handoffs", "转人工，按原因", ["reason"], registry=r)
        self.seconds = Histogram("cs_turn_seconds", "用户等待的时间，含排队", ["llm"], buckets=SECONDS, registry=r)
        self.guard = Counter("cs_guard_blocks", "守卫拦下的次数", ["stage"], registry=r)
        self.degraded = Counter("cs_degraded", "降级次数", ["kind"], registry=r)
        self.llm_calls = Counter("cs_llm_calls", "成功的模型调用", ["purpose", "model", "backup"], registry=r)
        self.llm_tokens = Counter("cs_llm_tokens", "模型用量", ["model", "kind"], registry=r)
        self.ticket_failures = Counter("cs_ticket_failures", "建工单失败", registry=r)
        self.rejected = Counter("cs_rejected", "因为繁忙被拒绝的请求", ["reason"], registry=r)
        self.verifications = Counter("cs_verifications", "订单核验结果，大量失败可能是有人在猜", ["result"], registry=r)
        for c, values in ((self.guard, GUARD_STAGES), (self.degraded, DEGRADED), (self.rejected, REJECTED),
                          (self.verifications, VERIFY_RESULTS)):
            for v in values:
                c.labels(v)
        ProcessCollector(registry=r)
        if admission is not None:
            Gauge("cs_inflight", "正在处理的轮次", registry=r).set_function(lambda: admission.inflight)
            Gauge("cs_inflight_limit", "并发上限", registry=r).set(admission.limit)
        if sessions is not None:
            Gauge("cs_sessions_in_memory", "内存里的会话数", registry=r).set_function(lambda: len(sessions))
        if tickets is not None:
            r.register(_FromDb(tickets))
        if rollout is not None:
            g = Gauge("cs_rollout", "灰度开关当前的值", ["switch"], registry=r)
            for k in ("ai_enabled", "llm_enabled", "traffic_percent"):
                g.labels(k).set_function(lambda k=k: float(getattr(rollout.current(), k)))
            Gauge("cs_rollout_error", "1 表示最近一次改的配置没有生效", registry=r).set_function(
                lambda: float(rollout.error is not None))
        if build:
            Gauge("cs_build_info", "版本信息，值固定是 1", list(build), registry=r).labels(**build).set(1)

    def turn(self, tr: Trace, action: str, rule_id: str | None, seconds: float) -> None:
        self.turns.labels(action, rule_code(rule_id)).inc()
        self.seconds.labels("1" if tr.summary["llm_calls"] else "0").observe(seconds)
        if action == "handoff":
            self.handoffs.labels(handoff_reason(tr, rule_id)).inc()
        for run in (tr.summary["guard_scores"] or {}).get("runs", []):
            if any(not x["ok"] for x in run["g1"]):
                self.guard.labels("g1").inc()
            if any(x["status"] == "fail" for x in run["g2"]):
                self.guard.labels("g2").inc()
        if not ((tr.summary["guard_scores"] or {}).get("reply") or {"ok": True})["ok"]:
            self.guard.labels("reply").inc()
        for kind in degraded_kinds(tr):
            self.degraded.labels(kind).inc()
        for c in tr.summary["llm_calls"]:
            self.llm_calls.labels(c["purpose"], c["model"], "1" if c.get("fallback_used") else "0").inc()
            for kind in ("prompt_tokens", "completion_tokens"):
                self.llm_tokens.labels(c["model"], kind.split("_")[0]).inc((c.get("usage") or {}).get(kind, 0))
        if any(s.name == "ops.ticket" and s.status == "error" for s in tr.spans):
            self.ticket_failures.inc()

    def render(self) -> bytes:
        return generate_latest(self.registry)
