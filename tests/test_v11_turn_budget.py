"""一轮对话的总时限（CR-02）：供应商没挂、只是变慢时，用户不能干等。

故障演练发现的：每次调用都没超过 20 秒的单次超时，但一轮要调 3 次，加起来等了 47 秒。
"""
import time

import pytest
from v11_helpers import LONGTAIL, FakeLLM, make_client, say

from app.llm.budget import cap, turn_budget
from app.llm.embed import EmbeddingClient
from app.llm.gateway import LLMError, LLMUnavailable


class SlowLLM(FakeLLM):
    """每次调用固定要 delay 秒。给的超时不够长，就像真实网络那样等到超时再报错。"""
    delay = 0.0

    def complete(self, model, req, timeout_s):
        time.sleep(min(self.delay, timeout_s))
        if self.delay > timeout_s:
            self.calls.append("timeout")
            raise LLMError("ReadTimeout", retryable=True)
        return super().complete(model, req, timeout_s)


def timed(c, text):
    t = time.monotonic()
    r = say(c, text)
    return time.monotonic() - t, r


@pytest.mark.req("CR-02")
def test_slow_provider_cannot_hold_a_turn_past_the_budget(tmp_path):
    llm = SlowLLM()
    llm.delay = 1.1                                   # 一次来得及，三次来不及
    c = make_client(tmp_path, llm, turn_budget_s=1.5)
    took, r = timed(c, LONGTAIL)
    d = r.json()
    assert took < 2.0 and llm.calls == ["nlu.intent"], (took, llm.calls)
    assert d["action"] == "answer" and "P-RET-001" in d["reply"], "剩下的步骤走降级：直接引用政策原文"


@pytest.mark.req("CR-02")
def test_a_call_already_waiting_is_cut_off(tmp_path):
    llm = SlowLLM()
    llm.delay = 30
    c = make_client(tmp_path, llm, turn_budget_s=1.2)
    took, r = timed(c, LONGTAIL)
    assert took < 1.8 and r.status_code == 200 and llm.calls == ["timeout"], "等到时限就放弃，也不再重试"


@pytest.mark.req("CR-02")
def test_every_turn_gets_its_own_budget(tmp_path):
    """上一轮用完了时间，不能影响下一轮。"""
    llm = SlowLLM()
    llm.delay = 30
    c = make_client(tmp_path, llm, turn_budget_s=1.1)
    timed(c, LONGTAIL)
    llm.delay, llm.calls = 0.0, []
    d = say(c, LONGTAIL).json()
    assert llm.calls == ["nlu.intent", "gen.longtail", "guard.g2"], llm.calls
    assert d["guard"]["g2"], "恢复之后走完整流程"


@pytest.mark.req("CR-02")
def test_retrieval_calls_share_the_same_budget():
    class Http:
        seen = []

        def post(self, url, json, timeout, headers):
            self.seen.append(timeout)
            raise AssertionError("只看超时，不真的请求")

    emb = EmbeddingClient("http://x", "k", "m", client=Http())
    with turn_budget(3):
        with pytest.raises(AssertionError):
            emb.embed(["甲"])
        assert 2.5 < Http.seen[0] <= 3
    with turn_budget(0.5), pytest.raises(LLMUnavailable, match="时限"):
        emb.embed(["乙"])
    assert len(Http.seen) == 1 and cap(20) == 20, "离开这一轮之后，不再有时限"
