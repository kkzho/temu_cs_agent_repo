"""LLM Gateway：重试、降级、熔断、鉴权失败、JSON 容错、OpenAI 兼容协议。"""
import json

import httpx
import pytest

from app.llm.gateway import (LLMError, LLMGateway, LLMRequest, LLMUnavailable, MockProvider, OpenAICompatProvider,
                             parse_json_loose)


class ScriptedProvider:
    """按顺序返回预设结果：字符串=成功，LLMError=失败。记录每次调用的模型。"""
    name = "scripted"

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def complete(self, model, req, timeout_s):
        self.calls.append(model)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item, {"prompt_tokens": 1, "completion_tokens": 1}


def gw(script, **kw):
    p = ScriptedProvider(script)
    return LLMGateway(p, {"main": ["m1", "m2"]}, sleep=lambda s: None, **kw), p


REQ = LLMRequest(messages=[{"role": "user", "content": "hi"}])


def test_retry_then_success():
    g, p = gw([LLMError("timeout", retryable=True), "ok"])
    r = g.complete(REQ)
    assert r.text == "ok" and r.attempts == 2 and not r.fallback_used and p.calls == ["m1", "m1"]


def test_non_retryable_falls_back_to_backup_model():
    g, p = gw([LLMError("HTTP 400", retryable=False, status=400), "from backup"])
    r = g.complete(REQ)
    assert r.model == "m2" and r.fallback_used and p.calls == ["m1", "m2"]


def test_all_models_fail_raises_unavailable():
    g, p = gw([LLMError("503", retryable=True, status=503)] * 4)
    with pytest.raises(LLMUnavailable) as ei:
        g.complete(REQ)
    assert len(ei.value.errors) == 4 and p.calls == ["m1", "m1", "m2", "m2"]


def test_auth_error_stops_immediately():
    g, p = gw([LLMError("HTTP 401", retryable=False, status=401), "never"])
    with pytest.raises(LLMUnavailable):
        g.complete(REQ)
    assert p.calls == ["m1"]


def test_circuit_breaker_skips_failing_model():
    now = [0.0]
    e = LLMError("x", retryable=False)
    p = ScriptedProvider([e, "b1", e, "b2", e, "b3"])
    g = LLMGateway(p, {"main": ["m1", "m2"]}, max_retries=0, breaker_threshold=3, breaker_cooldown_s=30,
                   sleep=lambda s: None, clock=lambda: now[0])
    for _ in range(3):
        g.complete(REQ)                  # 每次 m1 失败一次后降级到 m2
    assert p.calls == ["m1", "m2", "m1", "m2", "m1", "m2"]
    p.script = ["skipped"]
    g.complete(REQ)                      # m1 已熔断，直接走 m2
    assert p.calls[-1] == "m2"
    now[0] = 31.0
    p.script = ["m1 recovered"]
    assert g.complete(REQ).model == "m1"  # 冷却结束后恢复尝试 m1


def test_parse_json_loose():
    assert parse_json_loose('```json\n{"intent": "order.logistics"}\n```') == {"intent": "order.logistics"}
    assert parse_json_loose('好的：{"a": 1} 以上') == {"a": 1}


def test_mock_provider_handlers():
    m = MockProvider()
    m.register("intent", lambda req: json.dumps({"intent": "x"}))
    g = LLMGateway(m, {"main": ["mock-model"]})
    assert g.complete(LLMRequest(messages=REQ.messages, purpose="intent")).json() == {"intent": "x"}
    assert "Mock" in g.complete(REQ).text


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_openai_compat_request_shape():
    seen = {}

    def handler(request: httpx.Request):
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{\"ok\": true}"}}],
                                         "usage": {"prompt_tokens": 12, "completion_tokens": 3}})

    p = OpenAICompatProvider("https://example.test/v1/", "sk-test", client=_client(handler))
    text, usage = p.complete("qwen-plus", LLMRequest(messages=REQ.messages, json_mode=True), 5)
    assert seen["url"] == "https://example.test/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"]["model"] == "qwen-plus" and seen["body"]["response_format"] == {"type": "json_object"}
    assert usage == {"prompt_tokens": 12, "completion_tokens": 3}


@pytest.mark.parametrize("status,retryable", [(429, True), (500, True), (400, False), (401, False)])
def test_openai_compat_error_classification(status, retryable):
    p = OpenAICompatProvider("https://example.test/v1", "k", client=_client(lambda r: httpx.Response(status, text="e")))
    with pytest.raises(LLMError) as ei:
        p.complete("m", REQ, 5)
    assert ei.value.retryable is retryable and ei.value.status == status


def test_openai_compat_timeout_is_retryable():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    p = OpenAICompatProvider("https://example.test/v1", "k", client=_client(handler))
    with pytest.raises(LLMError) as ei:
        p.complete("m", REQ, 0.1)
    assert ei.value.retryable


def test_api_key_not_in_repr():
    from app.config import Settings
    assert "sk-secret" not in repr(Settings(llm_api_key="sk-secret"))
