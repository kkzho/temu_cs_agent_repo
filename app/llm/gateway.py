"""LLM Gateway：业务代码不直连厂商 SDK，统一经过这里。

职责（对应设计文档 2.3 节）：
1. 模型别名：业务只说“main / judge / light”，具体模型名由配置决定，可随时切换供应商。
2. 超时与重试：可重试错误（超时、429、5xx、连接失败）指数退避重试；不可重试错误（400、401）直接失败。
3. 降级链：主模型连续失败后切到备用模型；全部失败抛出 LLMUnavailable，由上层走兜底话术或转人工。
4. 熔断：某个模型短时间内连续失败 N 次，冷却一段时间内直接跳过，避免每个请求都等超时。
5. 可观测：每次调用返回模型、耗时、重试次数、token 用量，写入 Trace。
6. 闸门（v1.1）：gates 里任何一个返回原因，就不再调用模型，直接抛 LLMUnavailable，走已有的降级路径。
   灰度开关 llm_enabled 挂在这里；要做预算上限（US-8）也挂在这里，不用改业务代码。
7. 总时限（v1.1）：一轮对话里所有调用共用一份时间，见 budget.py。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

import httpx

from app.config import Settings
from app.llm.budget import SPENT, cap


# ----------------------------------------------------------------------------- 数据结构
@dataclass
class LLMRequest:
    messages: list[dict[str, str]]
    alias: str = "main"              # main=主生成，judge=裁判，light=轻量分类/抽取
    temperature: float = 0.2
    max_tokens: int = 800
    json_mode: bool = False          # 要求模型只输出 JSON 对象
    purpose: str = "chat"            # 用途标签，写入 Trace，Mock 模式也按它返回对应的假数据


@dataclass
class LLMResponse:
    text: str
    model: str
    provider: str
    latency_ms: int
    attempts: int
    fallback_used: bool
    usage: dict[str, int] = field(default_factory=dict)

    def json(self) -> Any:
        return parse_json_loose(self.text)


class LLMError(Exception):
    def __init__(self, message: str, *, retryable: bool, status: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status


class LLMUnavailable(Exception):
    """降级链上所有模型都失败。上层必须兜底（模板话术或转人工），不能 fail-open。"""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class Provider(Protocol):
    name: str

    def complete(self, model: str, req: LLMRequest, timeout_s: float) -> tuple[str, dict[str, int]]: ...


def parse_json_loose(text: str) -> Any:
    """模型偶尔会把 JSON 包在 ```json 代码块里，这里做容错解析。"""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        t = t.rsplit("```", 1)[0]
    start, end = t.find("{"), t.rfind("}")
    if start != -1 and end != -1:
        t = t[start:end + 1]
    return json.loads(t)


# ----------------------------------------------------------------------------- 供应商
class OpenAICompatProvider:
    """OpenAI 兼容的 /chat/completions 接口（阿里云百炼、DeepSeek 等都支持）。"""

    name = "openai_compat"

    def __init__(self, base_url: str, api_key: str, client: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.client = client or httpx.Client()

    def complete(self, model: str, req: LLMRequest, timeout_s: float) -> tuple[str, dict[str, int]]:
        body: dict[str, Any] = {"model": model, "messages": req.messages, "temperature": req.temperature,
                                "max_tokens": req.max_tokens}
        if req.json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            r = self.client.post(f"{self.base_url}/chat/completions", json=body, timeout=timeout_s,
                                 headers={"Authorization": f"Bearer {self._api_key}"})
        except httpx.ProxyError as e:      # 被网络策略拒绝，重试没有意义
            raise LLMError(f"ProxyError: {e}", retryable=False, status=403) from e
        except (httpx.TimeoutException, httpx.TransportError) as e:
            raise LLMError(f"{type(e).__name__}: {e}", retryable=True) from e
        if r.status_code >= 400:
            retryable = r.status_code == 429 or r.status_code >= 500
            raise LLMError(f"HTTP {r.status_code}: {r.text[:200]}", retryable=retryable, status=r.status_code)
        data = r.json()
        text = data["choices"][0]["message"].get("content") or ""
        u = data.get("usage") or {}
        return text, {"prompt_tokens": u.get("prompt_tokens", 0), "completion_tokens": u.get("completion_tokens", 0)}

    def list_models(self) -> list[str]:
        r = self.client.get(f"{self.base_url}/models", timeout=15,
                            headers={"Authorization": f"Bearer {self._api_key}"})
        r.raise_for_status()
        return sorted(m["id"] for m in r.json().get("data", []))


class MockProvider:
    """离线 Mock：不访问网络，按 purpose 返回确定性的结果，保证没有 Key 也能跑通全流程和单测。"""

    name = "mock"

    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}

    def register(self, purpose: str, handler) -> None:
        """handler(req) -> str，供后续检查点（意图识别、裁判等）注册各自的 Mock 行为。"""
        self.handlers[purpose] = handler

    def complete(self, model: str, req: LLMRequest, timeout_s: float) -> tuple[str, dict[str, int]]:
        if req.purpose in self.handlers:
            text = self.handlers[req.purpose](req)
        elif req.json_mode:
            text = json.dumps({"mock": True, "purpose": req.purpose}, ensure_ascii=False)
        else:
            last = next((m["content"] for m in reversed(req.messages) if m["role"] == "user"), "")
            text = f"【Mock 回复】已收到您的问题：“{last[:60]}”。当前为离线演示模式，未调用真实大模型。"
        return text, {"prompt_tokens": 0, "completion_tokens": 0}


# ----------------------------------------------------------------------------- 熔断器
@dataclass
class _Breaker:
    failures: int = 0
    open_until: float = 0.0


class LLMGateway:
    def __init__(self, provider: Provider, chains: dict[str, list[str]], *, timeout_s: float = 20.0,
                 max_retries: int = 1, backoff_s: float = 0.5, breaker_threshold: int = 3,
                 breaker_cooldown_s: float = 30.0, sleep=time.sleep, clock=time.monotonic):
        self.provider = provider
        self.chains = chains
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.backoff_s = backoff_s
        self.breaker_threshold = breaker_threshold
        self.breaker_cooldown_s = breaker_cooldown_s
        self._sleep = sleep
        self._clock = clock
        self._breakers: dict[str, _Breaker] = {}
        self.gates: list[Callable[[], str | None]] = []

    def blocked(self) -> str | None:
        """现在能不能调用模型。返回 None 表示可以，否则返回原因。"""
        return next((why for g in self.gates if (why := g())), None)

    @classmethod
    def from_settings(cls, s: Settings) -> "LLMGateway":
        chains = {
            "main": [s.llm_model, s.llm_backup_model],
            "light": [s.llm_backup_model, s.llm_model],
            "judge": [s.llm_judge_model, s.llm_model],
        }
        if s.resolved_provider == "openai_compat":
            provider: Provider = OpenAICompatProvider(s.llm_base_url, s.llm_api_key)
        else:
            provider = MockProvider()
            chains = {k: ["mock-model"] for k in chains}
        return cls(provider, chains, timeout_s=s.llm_timeout_s, max_retries=s.llm_max_retries)

    def _breaker(self, model: str) -> _Breaker:
        return self._breakers.setdefault(model, _Breaker())

    def complete(self, req: LLMRequest) -> LLMResponse:
        if why := self.blocked():
            raise LLMUnavailable([why])
        chain = self.chains.get(req.alias) or self.chains["main"]
        errors: list[str] = []
        attempts = 0
        t0 = self._clock()
        for idx, model in enumerate(chain):
            br = self._breaker(model)
            if br.open_until > self._clock():
                errors.append(f"{model}: 熔断中，跳过")
                continue
            for i in range(self.max_retries + 1):
                timeout_s = cap(self.timeout_s)
                if timeout_s is None:
                    raise LLMUnavailable([*errors, SPENT])
                attempts += 1
                try:
                    text, usage = self.provider.complete(model, req, timeout_s)
                    br.failures = 0
                    return LLMResponse(text=text, model=model, provider=self.provider.name,
                                       latency_ms=int((self._clock() - t0) * 1000), attempts=attempts,
                                       fallback_used=idx > 0, usage=usage)
                except LLMError as e:
                    errors.append(f"{model}: {e}")
                    br.failures += 1
                    if br.failures >= self.breaker_threshold:
                        br.open_until = self._clock() + self.breaker_cooldown_s
                    if e.status in (401, 403):
                        raise LLMUnavailable(errors) from e   # 鉴权错误换模型也没用
                    if not e.retryable or i == self.max_retries:
                        break
                    if cap(self.timeout_s) is not None:       # 没时间重试了，就不用再等
                        self._sleep(self.backoff_s * (2 ** i))
        raise LLMUnavailable(errors)
