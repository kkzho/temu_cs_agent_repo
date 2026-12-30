"""灰度开关（US-1）：给谁用、哪些问题交给 AI、要不要调大模型，由一个配置文件决定，改完几秒内生效。

为什么不用环境变量：改环境变量要重启，重启会丢掉内存里的会话，出事时没人敢按。
为什么不用配置中心：只有一个实例时用不上。要跑多个实例时，把 _read 换成从 Nacos / Apollo 取即可（ADR-0008）。

三级开关，影响面从大到小：
- ai_enabled、traffic_percent：在状态图入口判断，早于任何模型调用。模型供应商出故障时，关掉它就真的不再调用；
- handoff_intents：识别出意图之后判断，只把答错的那一类问题切回人工；
- llm_enabled：在模型网关里判断。模板类问题照常回答，长尾问题退回到引用政策原文。
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import asdict, dataclass, fields
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Callable

import yaml

from app.cognition.taxonomy import INTENTS

log = logging.getLogger(__name__)
LLM_OFF = "大模型开关已关闭"      # 会写进 Trace，指标靠它区分“人关的”和“坏了”
SALT = "pilot-v1"            # 换一次盐，就重新分一次组。一次试点期间不要改


class RolloutError(ValueError):
    """配置不合法。message 会显示给值班的人，要说清楚哪一项错了、应该怎么写。"""


@dataclass(frozen=True)
class RolloutConfig:
    ai_enabled: bool = True
    llm_enabled: bool = True
    traffic_percent: int = 100
    handoff_intents: tuple[str, ...] = ()
    updated_by: str = "默认配置"
    reason: str = ""

    def to_dict(self) -> dict:
        return {**asdict(self), "handoff_intents": list(self.handoff_intents)}

    @property
    def switches(self) -> tuple:
        """真正影响行为的部分。只改了操作人和原因，不算改开关。"""
        return self.ai_enabled, self.llm_enabled, self.traffic_percent, self.handoff_intents


def parse(text: str) -> RolloutConfig:
    """严格校验。写错一个字母就当没写，是最危险的：以为关掉了，其实没关。"""
    try:
        d = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise RolloutError(f"不是合法的 YAML：{str(e)[:120]}") from e
    if not isinstance(d, dict):
        raise RolloutError("内容为空，或者不是“键: 值”的格式")
    unknown = set(d) - {f.name for f in fields(RolloutConfig)}
    if unknown:
        raise RolloutError(f"不认识的配置项：{'、'.join(sorted(map(str, unknown)))}")
    for k in ("ai_enabled", "llm_enabled"):
        if not isinstance(d.get(k), bool):
            raise RolloutError(f"{k} 只能是 true 或 false，现在是 {d.get(k)!r}")
    p = d.get("traffic_percent")
    if isinstance(p, bool) or not isinstance(p, int) or not 0 <= p <= 100:
        raise RolloutError(f"traffic_percent 只能是 0 到 100 的整数，现在是 {p!r}")
    pats = d.get("handoff_intents") or []
    if not isinstance(pats, list) or not all(isinstance(x, str) for x in pats):
        raise RolloutError("handoff_intents 要写成列表，例如 [aftersale.*, order.cancel]")
    for x in pats:
        if not any(fnmatchcase(i, x) for i in INTENTS):
            raise RolloutError(f"handoff_intents 里的 {x} 匹配不到任何意图，检查是否拼错")
    # 没写操作人和原因也让它生效：出事时先止血，留痕里会显示“未填写”，事后再补
    who, why = (str(d.get(k) or "").strip() or "未填写" for k in ("updated_by", "reason"))
    return RolloutConfig(d["ai_enabled"], d["llm_enabled"], p, tuple(pats), who, why)


def dump(c: RolloutConfig) -> str:
    """写回文件时保留说明文字，方便直接手改。"""
    q = lambda s: yaml.safe_dump(s, allow_unicode=True, default_style='"').strip()      # noqa: E731
    pats = "[" + ", ".join(q(x) for x in c.handoff_intents) + "]"
    return f"""# 灰度开关。保存后几秒内生效，不用重启服务。
# 建议用命令改，会自动写上操作人和原因：
#   python scripts/rollout.py off --by 张三 --reason "退货天数答错，先切人工"
# 出了事故先看 docs/ops/runbook.md。
ai_enabled: {str(c.ai_enabled).lower()}          # 总开关。false：所有新消息直接转人工，不调用任何模型
llm_enabled: {str(c.llm_enabled).lower()}         # 大模型开关。false：模板类问题照常回答，长尾问题直接引用政策原文
traffic_percent: {c.traffic_percent}      # 放量比例，0 到 100。同一个用户始终在同一组
handoff_intents: {pats}       # 直接转人工的意图，支持通配，例如 [aftersale.*, order.cancel]
updated_by: {q(c.updated_by)}
reason: {q(c.reason)}
"""


def bucket(key: str) -> int:
    """把用户稳定地分到 0 到 99。比例调大时，原来在组里的人不会掉出去。"""
    return int(hashlib.sha256(f"{SALT}:{key}".encode()).hexdigest()[:8], 16) % 100


@dataclass(frozen=True)
class Block:
    """不交给 AI 的原因。rule_id 会进决策链和指标。"""
    rule_id: str
    template: str
    reason: str


class Rollout:
    """读配置、判断放不放行。每秒最多看一次文件，所以改动在 1 到 2 秒内生效。"""

    def __init__(self, path: Path | None = None, *, clock=time.monotonic, check_every_s: float = 1.0,
                 on_change: Callable[[RolloutConfig, RolloutConfig], None] | None = None,
                 on_error: Callable[[str], None] | None = None):
        self.path, self._clock, self.check_every_s = Path(path) if path else None, clock, check_every_s
        self.on_change, self.on_error = on_change, on_error
        self.error: str | None = None            # 最近一次加载失败的原因；恢复正常后清空
        self._lock = threading.Lock()
        self._checked = clock()
        self._sig: tuple | None = None
        if self.path is None:
            self._cfg = RolloutConfig()
        else:
            self._sig = self._signature()
            self._cfg = self._read()             # 启动时就写错了：直接抛出，拒绝启动

    def _signature(self) -> tuple | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size, st.st_ino

    def _read(self) -> RolloutConfig:
        try:
            return parse(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as e:
            raise RolloutError(f"读不到配置文件：{type(e).__name__}") from e

    def current(self) -> RolloutConfig:
        if self.path is None or self._clock() - self._checked < self.check_every_s:
            return self._cfg
        before = after = self._cfg
        error = None
        with self._lock:
            if self._clock() - self._checked < self.check_every_s:       # 别的线程刚看过
                return self._cfg
            self._checked = self._clock()
            sig = self._signature()
            if sig == self._sig:
                return self._cfg
            self._sig, before = sig, self._cfg
            try:
                after, self.error = self._read(), None
                self._cfg = after
            except RolloutError as e:
                after, self.error = before, str(e)      # 运行中改错了：继续用上一份有效配置（AC-1.4）
                error = self.error
        if error:
            log.error("灰度配置没有生效，继续使用上一份：%s", error)
            self._notify(self.on_error, error)
        elif after.switches != before.switches:
            log.warning("灰度配置已更新：%s（操作人 %s，原因 %s）", after.switches, after.updated_by, after.reason)
            self._notify(self.on_change, before, after)
        return after

    @staticmethod
    def _notify(fn, *args) -> None:
        """留痕失败不能影响开关生效，更不能影响正在处理的对话。"""
        if fn is None:
            return
        try:
            fn(*args)
        except Exception:                        # noqa: BLE001
            log.exception("灰度配置留痕失败")

    # ------------------------------------------------------------------ 判断
    @staticmethod
    def entry(cfg: RolloutConfig, key: str) -> Block | None:
        """入口判断。返回 None 表示放行。key 用用户 ID，游客用会话 ID。"""
        if not cfg.ai_enabled:
            return Block("OPS-01 总开关关闭", "ops.ai_off", f"AI 已关闭（{cfg.reason}）")
        if bucket(key) >= cfg.traffic_percent:
            return Block("OPS-02 未进入灰度", "ops.ai_off", f"当前放量 {cfg.traffic_percent}%，这个用户不在灰度组")
        return None

    @staticmethod
    def intents(cfg: RolloutConfig, names: list[str]) -> Block | None:
        """意图判断。一句话里有一个意图被切回人工，整句就交给人工，不拆开回答。"""
        for n in names:
            if any(fnmatchcase(n, p) for p in cfg.handoff_intents):
                return Block("OPS-03 意图切回人工", "ops.intent_off", f"{n} 已切回人工（{cfg.reason}）")
        return None

    def llm_blocked(self) -> str | None:
        """挂在模型网关上：返回原因就不再调用模型。"""
        return None if self.current().llm_enabled else LLM_OFF
