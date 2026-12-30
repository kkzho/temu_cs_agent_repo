"""v1.1 测试共用的小工具：可编排的假模型、并行执行、常用的演示账号。"""
import threading
import time

from fastapi.testclient import TestClient

from app.config import Settings
from app.gateway.api import create_app
from app.llm.gateway import LLMError, LLMGateway

U1 = {"Authorization": "Bearer demo-U1001"}
ANSWER = '{"answer": "一般商品自下单之日起 90 天内可以申请退货【P-RET-001@v1】。", "citations": ["P-RET-001@v1"]}'
PASS = '{"grounded": true, "unsupported": [], "promise": false, "score": 0.95}'
INTENT = '{"intents": [{"name": "policy.return", "confidence": 0.9}], "order_id": null, "product": null}'
LONGTAIL = "圣诞礼物退货期限有什么不一样吗"          # 模板覆盖不到，一定会调用大模型


class FakeLLM:
    """假的大模型供应商。记下每次调用；hook 可以在返回前卡住、报错。"""
    name = "scripted"

    def __init__(self, hook=None, fail=False):
        self.hook, self.fail, self.calls = hook, fail, []

    def complete(self, model, req, timeout_s):
        self.calls.append(req.purpose)
        if self.hook:
            self.hook(req)
        if self.fail:
            raise LLMError("HTTP 500", retryable=False, status=500)
        out = {"nlu.intent": INTENT, "guard.g2": PASS}.get(req.purpose, ANSWER)
        return out, {"prompt_tokens": 100, "completion_tokens": 20}


def make_app(tmp_path, llm=None, **settings):
    s = Settings(llm_provider="mock", db_path=tmp_path / "t.db", **settings)
    gw = None
    if llm is not None:
        gw = LLMGateway(llm, {"main": ["qwen-plus"], "light": ["qwen-flash"], "judge": ["qwen-max"]},
                        sleep=lambda _: None)
    return create_app(s, llm=gw)


def make_client(tmp_path, llm=None, **settings) -> TestClient:
    return TestClient(make_app(tmp_path, llm, **settings))


def say(client, text, sid=None, headers=U1):
    return client.post("/v1/chat", json={"message": text, "session_id": sid}, headers=headers)


def until(cond, timeout_s=5.0, what="条件"):
    """等到条件成立。等不到就失败，不能一直卡住 CI。"""
    end = time.monotonic() + timeout_s
    while not cond():
        assert time.monotonic() < end, f"等了 {timeout_s} 秒，{what}仍未成立"
        time.sleep(0.001)


def parallel(fns):
    """同时运行，返回结果列表；任何一个抛异常都会在这里重新抛出。"""
    out, errors = [None] * len(fns), []

    def go(i, fn):
        try:
            out[i] = fn()
        except Exception as e:                       # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=go, args=x) for x in enumerate(fns)]
    [t.start() for t in ts]
    [t.join(timeout=30) for t in ts]
    if errors:
        raise errors[0]
    return out
