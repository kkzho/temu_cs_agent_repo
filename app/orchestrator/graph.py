"""主链路（CP5）：LangGraph 状态图。

CP4 是一条直线：识别 → 取事实 → 模型生成。CP5 换成状态图，原因是这一层开始有了“分支”和“回路”：
- 拒答 / 转人工的硬规则命中后，不查订单、不调模型，直接出固定话术（screen → draft）；
- 模型生成的段落没过守卫，带着意见重写一次（guard → rewrite → guard），仍不过就降级（guard → fallback）。

    load ─┬→ understand → screen ─┬─ gather → decide ─┐
          └───────────────────────┴───────────────────┴→ draft → guard ─┬→ finalize → save
                                                              ↑       ├→ rewrite ─┘(回到 guard)
                                                              └───────┴→ fallback → finalize

每个节点是一个顶层 span，节点里的工具调用、检索、模型调用是它的子 span，按 trace_id 可以完整回放。
v1.1 在入口加了灰度开关（load 节点）：AI 关闭或用户不在灰度组时，load → draft 直接转人工，后面的模型一个都不调用。

对外接口不变：handle(st, text) -> TurnResult。CP6 增加可选的 emit 回调：每个节点开始时推送 enter，
结束时推送 node（附带这个节点产生的 span，已脱敏），流式接口和演示网页靠它实时显示运行过程。
"""
from __future__ import annotations

import logging
import re
import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from app.audit.trace import AuditStore, Trace
from app.cognition.nlu import IntentFunnel, NLUResult
from app.cognition.slots import SlotResult
from app.common.pii import mask_obj, mask_pii
from app.config import ROOT, get_settings
from app.facts.collector import FactBundle, FactCollector
from app.facts.compute import Derived, FactComputer
from app.generation.longtail import LongTailGenerator, LongTailResult
from app.generation.render import RenderError, TemplateRenderer
from app.guard.g1 import G1Result, check_generated, check_reply, mask
from app.guard.g2 import G2Result, Judge
from app.identity.session import SessionState, SessionStore
from app.identity.verify import Verifier
from app.knowledge.registry import PolicyRegistry
from app.knowledge.retriever import PolicyRetriever
from app.llm.gateway import LLMGateway
from app.ops.rollout import Rollout, RolloutConfig
from app.ops.tickets import Ticket, TicketStore
from app.orchestrator.decide import Decision, DecisionMaker, Segment, handoff_by_ops

MAX_INPUT_CHARS = 2000
MAX_REWRITES = 1
GRAPH_VERSION = "graph-v2"
NODES = ("load", "understand", "screen", "gather", "decide", "draft", "guard", "rewrite", "fallback", "finalize",
         "save")
log = logging.getLogger(__name__)

Emit = Callable[[str, dict[str, Any]], None]
TEMPLATE_PATH = ROOT / "data" / "templates" / "reply_templates.yaml"


@dataclass
class TurnResult:
    session_id: str
    trace_id: str
    reply: str
    action: str
    trust_level: str
    intents: list[str]
    auth_required: str
    need_clarify: list[str]
    tools_called: list[str] = field(default_factory=list)
    policy_refs: list[str] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    template_ids: list[str] = field(default_factory=list)
    card: dict | None = None
    guard: dict | None = None
    dialog_state: str | None = None
    rule_id: str | None = None
    ticket_id: str | None = None
    ticket_due_at: str | None = None
    trace: Trace | None = field(default=None, repr=False)      # 给指标用，不返回给用户


@dataclass
class Draft:
    seg: Segment
    text: str
    mode: str                          # template / llm / extractive / fallback
    citations: list[str] = field(default_factory=list)
    lt: LongTailResult | None = None
    g1: G1Result | None = None
    g2: G2Result | None = None

    @property
    def failed(self) -> bool:
        return (self.g1 is not None and not self.g1.ok) or (self.g2 is not None and not self.g2.ok)

    def to_dict(self) -> dict:
        return {"template": self.seg.template, "intent": self.seg.intent, "mode": self.mode, "text": self.text,
                "citations": self.citations, "g1": self.g1.to_dict() if self.g1 else None,
                "g2": self.g2.to_dict() if self.g2 else None, "longtail": self.lt.to_dict() if self.lt else None}


class TurnState(TypedDict, total=False):
    st: SessionState
    raw: str
    clean: str
    rollout: RolloutConfig | None
    trace: Trace
    nlu: NLUResult
    fb: FactBundle | None
    derived: dict
    decision: Decision
    drafts: list[Draft]
    reply_check: G1Result
    rewrites: int
    route: str
    fallback_reason: str | None
    final: str
    action: str
    card: dict | None
    ticket: Ticket | None
    pii_masked: bool
    emit: Emit | None


HANDOFF_CLAIM = "已为您转接人工客服"


def drop_handoff_claim(text: str) -> str:
    """去掉“我已为您转接人工客服……”这一句，其余内容（比如订单状态、适用政策）保留。"""
    lines = ["".join(x for x in re.split(r"(?<=。)", line) if HANDOFF_CLAIM not in x) for line in text.split("\n")]
    return "\n".join(x for x in lines if x.strip())


class GraphPipeline:
    def __init__(self, conn: sqlite3.Connection, sessions: SessionStore, llm: LLMGateway, audit: AuditStore,
                 funnel: IntentFunnel | None = None, facts: FactCollector | None = None,
                 registry: PolicyRegistry | None = None, rollout: Rollout | None = None,
                 tickets: TicketStore | None = None):
        self.conn, self.sessions, self.llm, self.audit = conn, sessions, llm, audit
        s = get_settings()
        self.today = s.sim_now.date()
        self.reg = registry or PolicyRegistry(s.policy_dir)
        self.funnel = funnel or IntentFunnel.build(conn, llm, self.today, ROOT)
        self.facts = facts or FactCollector(conn, Verifier(conn), PolicyRetriever(self.reg), self.today)
        self.computer = FactComputer(self.reg, self.today)
        self.decider = DecisionMaker(self.reg, self.today)
        self.renderer = TemplateRenderer(TEMPLATE_PATH, self.reg, self.today)
        self.generator = LongTailGenerator(llm, self.today)
        self.judge = Judge(llm)
        self.rollout = rollout                   # 不传就没有开关，全部放行（离线评测这样用）
        self.tickets = tickets                   # 不传就不建工单
        self.graph = self._build()

    # ------------------------------------------------------------------ 图
    def _build(self):
        g = StateGraph(TurnState)
        for name in NODES:
            g.add_node(name, self._observed(name, getattr(self, "n_" + name)))
        g.add_edge(START, "load")
        g.add_conditional_edges("load", lambda s: s["route"], {"understand": "understand", "draft": "draft"})
        g.add_edge("understand", "screen")
        g.add_conditional_edges("screen", lambda s: s["route"], {"gather": "gather", "draft": "draft"})
        g.add_edge("gather", "decide")
        g.add_edge("decide", "draft")
        g.add_conditional_edges("draft", lambda s: s["route"], {"guard": "guard", "fallback": "fallback"})
        g.add_conditional_edges("guard", lambda s: s["route"],
                                {"finalize": "finalize", "rewrite": "rewrite", "fallback": "fallback"})
        g.add_edge("rewrite", "guard")
        g.add_edge("fallback", "finalize")
        g.add_edge("finalize", "save")
        g.add_edge("save", END)
        return g.compile()

    @staticmethod
    def _observed(name: str, fn):
        """包一层：节点开始推送 enter，结束推送 node（附这个节点新增的 span）。
        推送失败（比如浏览器断开）只记日志，不影响这一轮的处理。"""
        def send(emit: Emit | None, event: str, data: dict) -> None:
            if emit is None:
                return
            try:
                emit(event, data)
            except Exception:                     # noqa: BLE001
                log.warning("emit %s failed", event, exc_info=True)

        def node(s: TurnState) -> dict:
            emit, tr = s.get("emit"), s["trace"]
            first = len(tr.spans)
            send(emit, "enter", {"node": name})
            out = fn(s)
            if emit is not None:
                send(emit, "node", {"node": name, "spans": mask_obj([sp.to_dict() for sp in tr.spans[first:]])})
            return out

        node.__name__ = f"n_{name}"
        return node

    def mermaid(self) -> str:
        return self.graph.get_graph().draw_mermaid()

    def handle(self, st: SessionState, text: str, emit: Emit | None = None) -> TurnResult:
        s = self.graph.invoke({"st": st, "raw": text, "trace": Trace(st.session_id, text), "rewrites": 0,
                               "fb": None, "derived": {}, "fallback_reason": None, "emit": emit})
        st, tr, nlu, fb, dec = s["st"], s["trace"], s["nlu"], s["fb"], s["decision"]
        drafts, ticket = s["drafts"], s.get("ticket")
        cites = list(dict.fromkeys(c for d in drafts for c in d.citations))
        return TurnResult(st.session_id, tr.trace_id, s["final"], s["action"], st.trust_level, nlu.names,
                          nlu.auth_required, nlu.need_clarify, sorted(fb.tool_results) if fb else [],
                          fb.policy_refs if fb else [], cites,
                          [d.seg.template for d in drafts if d.seg.template], s.get("card"),
                          tr.summary["guard_scores"], st.slots.get("dialog_state"), dec.rule_id,
                          ticket.ticket_id if ticket else None, ticket.due_at if ticket else None, tr)

    # ------------------------------------------------------------------ 节点
    def n_load(self, s: TurnState) -> dict:
        st, tr = s["st"], s["trace"]
        cfg = dec = None
        with tr.span("session.load", input={"session_id": st.session_id}) as sp:
            sp.output = st.public()
            if self.rollout is not None:
                with tr.span("ops.rollout") as g:
                    cfg = self.rollout.current()         # 整轮用同一份配置，中途改开关不会前后矛盾
                    block = self.rollout.entry(cfg, st.user_id or st.session_id)
                    dec = handoff_by_ops(block.template, block.rule_id, block.reason) if block else None
                    g.output = {"ai_enabled": cfg.ai_enabled, "traffic_percent": cfg.traffic_percent,
                                "llm_enabled": cfg.llm_enabled, "handoff_intents": list(cfg.handoff_intents),
                                **(dec.to_dict() if dec else {"hit": False})}
        if dec is None:
            return {"route": "understand", "rollout": cfg}
        # 不识别意图：模型供应商出故障时，关掉总开关就不能再有任何一次模型调用
        clean = self._clean(s["raw"])
        nlu = NLUResult(intents=[], slots=SlotResult(), path=[f"skipped:{dec.rule_id}"], query=clean)
        return {"route": "draft", "rollout": cfg, "clean": clean, "nlu": nlu, "decision": dec}

    @staticmethod
    def _clean(text: str) -> str:
        return mask_pii(text.strip())[:MAX_INPUT_CHARS]

    def n_understand(self, s: TurnState) -> dict:
        st, tr, text = s["st"], s["trace"], s["raw"]
        with tr.span("understand"):
            with tr.span("input.check", input={"chars": len(text)}) as sp:
                clean = self._clean(text)
                sp.output = {"masked": clean != text.strip()}
            with tr.span("cognition.intent", input={"text": clean}) as sp:
                nlu: NLUResult = self.funnel.analyze(clean, st)
                sp.output = nlu.to_dict()
                sp.attrs.update(layer=nlu.layer, llm_used=nlu.llm_used)
                tr.summary["intents"] = [h.to_dict() for h in nlu.intents]
                if nlu.llm_meta:
                    tr.summary["llm_calls"].append({"purpose": "nlu.intent", "provider": self.llm.provider.name,
                                                    **nlu.llm_meta})
                IntentFunnel.commit(st, nlu)
        return {"clean": clean, "nlu": nlu}

    def n_screen(self, s: TurnState) -> dict:
        tr = s["trace"]
        with tr.span("screen", input={"intents": s["nlu"].names}) as sp:
            dec = self.decider.screen(s["nlu"], s["st"], s["clean"])
            if dec is None and (cfg := s.get("rollout")) is not None:
                if block := Rollout.intents(cfg, s["nlu"].names):
                    dec = handoff_by_ops(block.template, block.rule_id, block.reason)
            sp.output = dec.to_dict() if dec else {"hit": False}
        if dec is None:
            return {"route": "gather"}
        return {"route": "draft", "decision": dec}

    def n_gather(self, s: TurnState) -> dict:
        st, tr, nlu, clean = s["st"], s["trace"], s["nlu"], s["clean"]
        derived: dict[str, Derived | None] = {}
        with tr.span("gather") as sp:
            fb = self.facts.collect(nlu, st, clean, trace=tr)
            if "verify" in fb.needs:
                known = fb.order_id or st.slots.get("last_order_id") or st.slots.get("candidate_order_id")
                st.slots["pending_slot"] = "phone_last4" if known else "order_id"
            with tr.span("facts.compute", input={"intents": nlu.names}) as sc:
                errors = {}
                for intent in nlu.names:
                    try:
                        derived[intent] = self.computer.derive(intent, fb, self._basis(nlu, clean))
                    except Exception as e:       # 计算出错不能“猜”，整轮降级
                        derived[intent] = None
                        errors[intent] = f"{type(e).__name__}: {e}"
                sc.output = {i: (d.to_dict() if d else None) for i, d in derived.items()}
                if errors:
                    sc.status, sc.error = "error", str(errors)[:300]
            sp.output = fb.to_dict()
        return {"fb": fb, "derived": derived, "fallback_reason": "事实计算出错" if errors else None}

    def n_decide(self, s: TurnState) -> dict:
        tr = s["trace"]
        with tr.span("decide") as sp:
            if s.get("fallback_reason"):
                dec = Decision("handoff", [Segment("template", "-", "handoff", "fallback.safe")], "BR-00 降级",
                               s["fallback_reason"])
            else:
                dec = self.decider.decide(s["nlu"], s["fb"], s["st"], self._basis(s["nlu"], s["clean"]), s["derived"])
            sp.output = dec.to_dict()
        return {"decision": dec}

    @staticmethod
    def _basis(nlu: NLUResult, clean: str) -> str:
        """事实计算和决策看哪句话。补槽轮（用户只回了手机尾号或订单号）要看上一轮的原问题：
        “手表不想要了，帮我直接退款” → 核验 → 用户回“0100”，这时仍应出退货确认卡片，而不是只讲退货步骤。"""
        return nlu.query if nlu.layer == "context" and nlu.query else clean

    def _question(self, nlu: NLUResult, seg: Segment, clean: str) -> str:
        """交给生成模型的问题：整句都是长尾问题就给整句（避免“多少钱？几天到？”只答一半）；
        和模板段落混在一起时，只给长尾意图对应的子句，订单部分已经由模板回答。"""
        if set(nlu.names) <= set(seg.intents):
            return nlu.query or clean
        clauses = [h.clause for h in nlu.intents if h.intent in seg.intents and h.clause]
        return "；".join(dict.fromkeys(clauses)) or nlu.query or clean

    def n_draft(self, s: TurnState) -> dict:
        tr, dec, nlu, fb = s["trace"], s["decision"], s["nlu"], s["fb"]
        drafts: list[Draft] = []
        with tr.span("draft", input={"segments": len(dec.segments)}) as sp:
            for seg in dec.segments:
                if seg.kind == "template":
                    try:
                        r = self.renderer.render(seg.template, seg.vars, seg.refs)
                    except RenderError as e:
                        sp.status, sp.error = "error", str(e)
                        return {"route": "fallback", "fallback_reason": f"模板渲染失败：{e}", "drafts": drafts}
                    drafts.append(Draft(seg, r.text, "template", r.citations))
                    continue
                q = self._question(nlu, seg, s["clean"])
                with tr.span("llm.generate", input={"intents": seg.intents, "question": q},
                             purpose="gen.longtail") as g:
                    lt = self.generator.generate(seg.intents, nlu, fb or FactBundle(), q, trace=tr)
                    g.output = {**lt.to_dict(), "context_chars": len(lt.context)}
                    if lt.error:
                        g.status, g.error = "degraded", lt.error
                drafts.append(Draft(seg, lt.text, lt.mode, lt.citations, lt))
            sp.output = {"templates": [d.seg.template for d in drafts if d.seg.template],
                         "modes": [d.mode for d in drafts], "template_version": self.renderer.version}
        tr.summary["candidate_answer"] = "\n".join(d.text for d in drafts)
        return {"drafts": drafts, "route": "guard"}

    def _authorized(self, st: SessionState, fb: FactBundle | None) -> set[str]:
        ok = {o for o in st.verified_orders if Verifier.is_verified(st, o)}
        if fb is not None:
            ok |= {o["order_id"] for o in (fb.tool_results.get("order.list") or {}).get("orders", [])}
            if st.user_id:
                ok |= set(fb.candidate_orders)
        return ok

    def n_guard(self, s: TurnState) -> dict:
        tr, dec, drafts = s["trace"], s["decision"], s["drafts"]
        route, reason = "finalize", None
        with tr.span("guard", input={"rewrites": s["rewrites"]}) as sp:
            for d in drafts:
                if d.mode != "llm":
                    continue
                with tr.span("guard.g1", input={"intent": d.seg.intent}) as g:
                    d.g1 = check_generated(d.text, d.lt.context, s["clean"], d.lt.allowed_refs, dec.action)
                    g.output = d.g1.to_dict()
                    if not d.g1.ok:
                        g.status = "fail"
                if d.g1.ok:
                    with tr.span("guard.g2", input={"intent": d.seg.intent}) as g:
                        d.g2 = self.judge.review(d.lt.context, self._question(s["nlu"], d.seg, s["clean"]), d.text,
                                                 trace=tr)
                        g.output = d.g2.to_dict()
                        if d.g2.status in ("fail", "error"):
                            g.status = d.g2.status
            with tr.span("guard.reply") as g:
                rc = check_reply("\n".join(d.text for d in drafts), self._authorized(s["st"], s["fb"]))
                g.output = rc.to_dict()
            failed = [d for d in drafts if d.failed]
            if not rc.ok:
                route, reason = "fallback", "整条回复未通过 G1（实体或内部信息）"
            elif any(d.g2 is not None and d.g2.status == "error" for d in failed):
                route, reason = "fallback", "G2 评审不可用，按不通过处理"
            elif failed:
                route = "rewrite" if s["rewrites"] < MAX_REWRITES else "fallback"
                reason = None if route == "rewrite" else "重写后仍未通过守卫"
            sp.output = {"route": route, "reason": reason, "failed": len(failed)}
        g1 = [d.g1.to_dict() for d in drafts if d.g1]
        g2 = [d.g2.to_dict() for d in drafts if d.g2]
        runs = (tr.summary["guard_scores"] or {}).get("runs", []) + [{"g1": g1, "g2": g2}]     # 重写前后每次都留底
        tr.summary["guard_scores"] = {"g1": g1, "g2": g2, "reply": rc.to_dict(), "rewrites": s["rewrites"],
                                      "fallback": reason, "runs": runs}
        return {"route": route, "reply_check": rc, "fallback_reason": reason}

    def n_rewrite(self, s: TurnState) -> dict:
        tr, nlu, fb = s["trace"], s["nlu"], s["fb"]
        new = []
        with tr.span("rewrite") as sp:
            for d in s["drafts"]:
                if not (d.mode == "llm" and d.failed):
                    new.append(d)
                    continue
                hints = [i.hint() for i in (d.g1.issues if d.g1 else [])] + (d.g2.hints() if d.g2 and not d.g2.ok
                                                                             else [])
                q = self._question(nlu, d.seg, s["clean"])
                with tr.span("llm.generate", input={"intents": d.seg.intents, "feedback": hints},
                             purpose="gen.rewrite") as g:
                    lt = self.generator.generate(d.seg.intents, nlu, fb or FactBundle(), q, feedback=hints, trace=tr)
                    g.output = lt.to_dict()
                new.append(Draft(d.seg, lt.text, lt.mode, lt.citations, lt))
            sp.output = {"rewritten": sum(1 for d in s["drafts"] if d.mode == "llm" and d.failed)}
        return {"drafts": new, "rewrites": s["rewrites"] + 1}

    def n_fallback(self, s: TurnState) -> dict:
        tr = s["trace"]
        with tr.span("fallback", input={"reason": s.get("fallback_reason")}) as sp:
            r = self.renderer.render("fallback.safe")
            seg = Segment("template", "-", "handoff", "fallback.safe")
            sp.output = {"template": "fallback.safe"}
        return {"drafts": [Draft(seg, r.text, "fallback", r.citations)],
                "decision": Decision("handoff", [seg], "BR-00 降级", s.get("fallback_reason"))}

    def n_finalize(self, s: TurnState) -> dict:
        st, tr, dec = s["st"], s["trace"], s["decision"]
        with tr.span("finalize") as sp:
            final, masked = mask("\n".join(d.text for d in s["drafts"]))
            action, card = dec.action, None
            if action == "confirm_card" and dec.card:
                card = {**dec.card, "card_id": "card_" + uuid.uuid4().hex[:10], "status": "pending"}
                cards = st.slots.setdefault("cards", {})
                cards[card["card_id"]] = card
                for k in list(cards)[:-5]:          # 只保留最近 5 张
                    cards.pop(k)
            if s["fb"] is None or action == "handoff":
                st.slots["pending_slot"] = None        # 规则直接拒答 / 转人工：下一轮不再等尾号或订单号
            st.slots["dialog_state"] = dec.dialog_state
            ticket = None
            if action == "handoff" and self.tickets is not None:
                ticket = self._open_ticket(s, final)
                if ticket is None:
                    kept = drop_handoff_claim(final)
                    final = (kept + "\n" if kept else "") + self.renderer.render("ops.handoff_failed").text
            st.handoff = st.handoff or (action == "handoff" and (ticket is not None or self.tickets is None))
            sp.output = {"action": action, "dialog_state": dec.dialog_state, "pii_masked": masked,
                         "card": card, "rule_id": dec.rule_id, "reason": dec.reason,
                         "ticket_id": ticket.ticket_id if ticket else None}
        gs = tr.summary["guard_scores"] or {}
        tr.summary["guard_scores"] = {**gs, "pii_masked": masked}
        tr.summary.update(final_answer=final, final_action=action)
        return {"final": final, "action": action, "card": card, "ticket": ticket, "pii_masked": masked}

    def _open_ticket(self, s: TurnState, answered: str) -> Ticket | None:
        """先建单，再说“已转接”。返回 None 表示没建成，调用方要把那句话换掉（AC-2.4）。"""
        st, tr, dec, nlu = s["st"], s["trace"], s["decision"], s["nlu"]
        orders = [{"order_id": o, "verified": True} for o in sorted(st.verified_orders) if Verifier.is_verified(st, o)]
        asked = nlu.slots.get("order_id") or st.slots.get("last_order_id")
        if asked and all(o["order_id"] != asked for o in orders):
            orders.append({"order_id": asked, "verified": False})        # 提到了但没核验：坐席要先核验再处理
        reason = "：".join(x for x in (dec.rule_id, dec.reason) if x) or dec.segments[0].template or "未说明"
        with tr.span("ops.ticket") as sp:
            try:
                t = self.tickets.open(st, reason=reason, question=s["clean"], trace_id=tr.trace_id, intents=nlu.names,
                                      orders=orders, answered=answered)
            except Exception as e:               # noqa: BLE001  建单失败不能让整轮报错，但必须如实告诉用户
                sp.status, sp.error = "error", type(e).__name__
                log.exception("建工单失败 session=%s trace=%s", st.session_id, tr.trace_id)
                return None
            sp.output = {"ticket_id": t.ticket_id, "priority": t.priority, "due_at": t.due_at}
        return t

    def n_save(self, s: TurnState) -> dict:
        st, tr = s["st"], s["trace"]
        with tr.span("session.save"):
            st.remember("user", s["clean"])
            st.remember("assistant", s["final"])
            self.sessions.save(st)
            msg_id = "ms_" + uuid.uuid4().hex[:12]
            with self.conn:
                self.conn.executemany(
                    "INSERT INTO message VALUES (?,?,?,?,?,?,?,?,?,datetime('now'))",
                    [("mu_" + uuid.uuid4().hex[:12], st.session_id, "user", s["clean"], None, None, None, None,
                      tr.trace_id),
                     (msg_id, st.session_id, "assistant", s["final"], None,
                      (tr.summary["llm_calls"] or [{}])[-1].get("model"),
                      f"{GRAPH_VERSION}+{self.renderer.version}", str(tr.summary["guard_scores"]), tr.trace_id)])
        self.audit.save(tr, message_id=msg_id)
        return {}
