"""US-4 并发：不同会话互不等待，同一会话先来后到，连点不重复提交，满了立刻拒绝。

这里尽量不用“耗时小于几秒”来判断，因为 CI 机器有快有慢。改用栅栏和事件：不满足条件就一定卡住或失败。
"""
import threading
import time

import pytest
from v11_helpers import LONGTAIL, U1, FakeLLM, make_client, parallel, say, until

from app.data.db import connect
from app.gateway.concurrency import MAX_WAITING_PER_SESSION, Admission, Busy, SessionLocks
from app.identity.session import SessionStore
from app.identity.verify import Verifier
from app.llm.embed import EmbeddingClient


@pytest.mark.req("AC-4.1")
def test_two_sessions_run_at_the_same_time(tmp_path):
    """两个会话都走到“调用大模型”才一起放行。如果后一个在排队，栅栏会超时，测试失败。"""
    both = threading.Barrier(2, timeout=10)
    seen = threading.local()

    def hook(req):
        if req.purpose == "gen.longtail" and not getattr(seen, "x", False):
            seen.x = True
            both.wait()

    c = make_client(tmp_path, FakeLLM(hook))
    r = parallel([lambda: say(c, LONGTAIL)] * 2)
    assert [x.status_code for x in r] == [200, 200]
    assert r[0].json()["session_id"] != r[1].json()["session_id"]


@pytest.mark.req("AC-4.2")
def test_same_session_is_first_come_first_served():
    locks, order, go = SessionLocks(), [], threading.Event()
    waiting = lambda: len(locks._queues.get("s", ()))      # noqa: E731

    def turn(i):
        with locks.hold("s"):
            go.wait(5)
            order.append(i)

    ts = []
    for i in range(1 + MAX_WAITING_PER_SESSION):
        ts.append(threading.Thread(target=turn, args=(i,), daemon=True))
        ts[-1].start()
        until(lambda: waiting() == i + 1, what=f"第 {i + 1} 条排上队")
    go.set()
    [t.join(5) for t in ts]
    assert order == list(range(1 + MAX_WAITING_PER_SESSION))
    assert len(locks) == 0, "没人用的锁要自动删除，不然会话越多内存越大"


@pytest.mark.req("AC-4.2")
def test_second_message_waits_for_the_first(tmp_path):
    """同一会话的第二句，要等第一句写完会话状态才开始处理。"""
    inside, release = threading.Event(), threading.Event()

    def hook(req):
        if req.purpose == "gen.longtail" and not inside.is_set():
            inside.set()
            release.wait(10)

    c = make_client(tmp_path, FakeLLM(hook))
    sid = say(c, "你好").json()["session_id"]
    a = threading.Thread(target=say, args=(c, LONGTAIL, sid))
    a.start()
    assert inside.wait(10)
    b = threading.Thread(target=say, args=(c, "谢谢", sid))
    b.start()
    time.sleep(0.1)
    db = connect(tmp_path / "t.db")
    users = "SELECT content FROM message WHERE session_id=? AND role='user' ORDER BY rowid"
    assert [r[0] for r in db.execute(users, (sid,))] == ["你好"], "第一句还没处理完，第二句不能先落库"
    release.set()
    a.join(10), b.join(10)
    assert [r[0] for r in db.execute(users, (sid,))] == ["你好", LONGTAIL, "谢谢"]


@pytest.mark.req("AC-4.3")
def test_confirm_card_clicked_five_times_submits_once(tmp_path, monkeypatch):
    c = make_client(tmp_path)
    u = {"Authorization": "Bearer demo-U1007"}
    r = say(c, "帮我取消订单 PO-086-00018543823，手机尾号 0322", headers=u).json()
    assert r["action"] == "confirm_card", r["reply"]
    real = Verifier.is_verified

    def slow(*a, **kw):                               # 把“检查”和“修改”之间的空档放大，让竞争必然出现
        time.sleep(0.02)
        return real(*a, **kw)

    monkeypatch.setattr(Verifier, "is_verified", staticmethod(slow))
    url = f"/v1/cards/{r['card']['card_id']}/confirm"
    out = parallel([lambda: c.post(url, json={"session_id": r["session_id"]}, headers=u)] * 5)
    assert sum("已记录" in x.text for x in out) == 1, [x.text for x in out]
    assert all("已经处理过" in x.text or x.status_code == 429 for x in out if "已记录" not in x.text)
    again = c.post(url, json={"session_id": r["session_id"]}, headers=u).json()
    assert again["status"] == "confirmed" and "已经处理过" in again["message"]


@pytest.mark.req("AC-4.4")
@pytest.mark.parametrize("path", ["/v1/chat", "/v1/chat/stream"])
def test_over_the_limit_is_refused_immediately(tmp_path, path):
    inside, release = threading.Semaphore(0), threading.Event()

    def hook(req):
        if req.purpose == "gen.longtail":
            inside.release()
            release.wait(10)

    c = make_client(tmp_path, FakeLLM(hook), max_inflight=2)
    ts = [threading.Thread(target=say, args=(c, LONGTAIL)) for _ in range(2)]
    [t.start() for t in ts]
    assert inside.acquire(timeout=10) and inside.acquire(timeout=10)
    r = c.post(path, json={"message": "你好"}, headers=U1)            # 这时两个名额都被占着
    assert r.status_code == 503 and "稍后再试" in r.json()["detail"] and r.headers["retry-after"]
    release.set()
    [t.join(10) for t in ts]
    assert c.post(path, json={"message": "你好"}, headers=U1).status_code == 200, "名额释放后要能恢复"


@pytest.mark.req("AC-4.4")
def test_one_session_cannot_occupy_all_workers():
    locks, stop = SessionLocks(max_waiting=1), threading.Event()

    def hold():
        with locks.hold("s"):
            stop.wait(5)

    ts = [threading.Thread(target=hold, daemon=True) for _ in range(2)]
    [t.start() for t in ts]
    until(lambda: len(locks._queues.get("s", ())) == 2)
    with pytest.raises(Busy) as e, locks.hold("s"):
        pass
    assert e.value.status == 429 and e.value.reason == "session_queue"
    stop.set()
    [t.join(5) for t in ts]


def test_admission_limit_must_be_positive():
    with pytest.raises(ValueError):
        Admission(0)


def test_parallel_guesses_still_lock_after_three(tmp_path):
    """并发猜手机尾号，也只能试 3 次。v1.0 的核验接口没有锁，并发时失败次数可能少算。"""
    c = make_client(tmp_path)
    sid = say(c, "你好").json()["session_id"]
    oid = connect(tmp_path / "t.db").execute("SELECT order_id FROM orders WHERE user_id='U1001'").fetchone()[0]
    body = {"session_id": sid, "order_id": oid, "phone_last4": "9999"}
    out = parallel([lambda: c.post("/v1/session/verify", json=body, headers=U1)] * 4)
    assert {r.status_code for r in out} == {200} and any(r.json()["locked"] for r in out)
    n = connect(tmp_path / "t.db").execute("SELECT COUNT(*) FROM verification WHERE session_id=?", (sid,)).fetchone()[0]
    assert n == 3


# ------------------------------------------------------------------ 数据最小化：内存和磁盘
@pytest.mark.req("AC-5.3")
def test_expired_sessions_leave_memory(tmp_path):
    from app.config import Settings
    from app.data.db import ensure_db
    now = [0.0]
    store = SessionStore(ensure_db(Settings(llm_provider="mock", db_path=tmp_path / "t.db")), clock=lambda: now[0])
    for _ in range(50):
        store.get_or_create(None, None)
    now[0] = 24 * 3600
    store.get_or_create(None, None)                   # 第二天来了一个新用户，顺路把昨天的清掉
    assert len(store) == 1


class _FakeResp:
    status_code = 200

    def __init__(self, n):
        self.n = n

    def json(self):
        return {"data": [{"index": i, "embedding": [1.0, float(i)]} for i in range(self.n)]}


class _FakeHttp:
    def __init__(self):
        self.sent = []

    def post(self, url, json, timeout, headers):
        self.sent.append(json["input"])
        return _FakeResp(len(json["input"]))


@pytest.mark.req("AC-5.4")
def test_question_vectors_stay_in_memory_and_are_bounded(tmp_path):
    http = _FakeHttp()
    e = EmbeddingClient("http://x", "k", "m", tmp_path, client=http, max_queries=3)
    e.embed_docs(["条款一", "条款二"])
    file = tmp_path / "emb_m.json"
    before = file.read_bytes()
    for i in range(5):
        e.embed([f"用户的问题 {i}"])
    assert file.read_bytes() == before, "用户问题不能写进磁盘缓存"
    assert len(e._queries) == 3
    n = len(http.sent)
    e.embed(["用户的问题 4"])                          # 还在内存里，不重复调用
    assert len(http.sent) == n
    e.embed(["用户的问题 0"])                          # 已经被淘汰，重新调用
    assert len(http.sent) == n + 1


@pytest.mark.req("AC-5.4")
def test_old_question_vectors_on_disk_are_removed_on_upgrade(tmp_path):
    """v1.0 把用户问题的向量也写在同一个文件里。升级后第一次启动就要清掉，并且条款不用重新计算。"""
    import json
    http = _FakeHttp()
    h = EmbeddingClient._h
    (tmp_path / "emb_m.json").write_text(json.dumps({h("条款一"): [1.0, 0.0], h("我的订单到哪了"): [0.0, 1.0]}))
    e = EmbeddingClient("http://x", "k", "m", tmp_path, client=http)
    e.embed_docs(["条款一"])
    assert list(json.loads((tmp_path / "emb_m.json").read_text())) == [h("条款一")] and http.sent == []
