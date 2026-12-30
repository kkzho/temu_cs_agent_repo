"""冒烟测试：新版本启动之后，用一分钟确认最要紧的几条路是通的。CI 构建镜像后、每次发布和回滚后都跑一次。

    python scripts/ci/smoke.py --expect-version 1.1.0          # 令牌从环境变量 OPS_TOKEN 读

只用标准库，发布的机器上不需要装项目依赖。会建一张工单，查到之后立刻关掉。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request


class Client:
    def __init__(self, base: str, token: str):
        self.base, self.token = base.rstrip("/"), token

    def __call__(self, path: str, body: dict | None = None, ops: bool = False) -> tuple[int, str]:
        req = urllib.request.Request(self.base + path, json.dumps(body).encode() if body is not None else None,
                                     {"Content-Type": "application/json"})
        if ops:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()


def wait_ready(call: Client, seconds: int) -> None:
    end = time.monotonic() + seconds
    while True:
        try:
            if call("/readyz")[0] == 200:
                return
        except OSError:
            pass
        if time.monotonic() > end:
            raise AssertionError(f"等了 {seconds} 秒，服务还没有就绪")
        time.sleep(1)


def checks(call: Client, version: str | None):
    def health():
        d = json.loads(call("/healthz")[1])
        assert version is None or d["version"] == version, f"想要 {version}，运行的是 {d['version']}"
        assert d["mode"] == "pilot", "没有用试点模式启动，内部接口是开放的"
        return f"版本 {d['version']}，提交 {d['commit']}，模板 {d['assets']['templates']}"

    def page():
        code, html = call("/")
        assert code == 200 and "<title>" in html
        return "网页能打开"

    def chat():
        c = json.loads(call("/v1/ops/rollout", ops=True)[1])["config"]
        code, text = call("/v1/chat", {"message": "你们的退货政策是什么"})
        d = json.loads(text)
        if d.get("action") == "handoff" and not (c["ai_enabled"] and c["traffic_percent"] == 100):
            return "灰度开关没有全开，问题直接转人工（符合预期）。打开之后请再跑一次"
        assert code == 200 and d["action"] == "answer" and "90" in d["reply"], text[:200]
        return "政策问题答得出来"

    def ticket():
        tid = json.loads(call("/v1/chat", {"message": "我要人工客服（发布后冒烟测试）"})[1])["ticket_id"]
        assert tid, "说了转人工，但没有工单号"
        assert tid in call("/v1/ops/tickets?limit=200", ops=True)[1], "工单列表里查不到"
        code, _ = call(f"/v1/ops/tickets/{tid}/close", {"by": "冒烟测试", "note": "自动关闭"}, ops=True)
        assert code == 200, "关不掉工单"
        return f"转人工会建工单，{tid} 已关闭"

    def closed():
        for path, body in (("/metrics", None), ("/v1/audit/x", None), ("/v1/ops/tickets", None),
                           ("/v1/nlu", {"message": "x"}), ("/v1/retrieve", {"query": "x"})):
            assert call(path, body)[0] == 401, f"{path} 不带令牌也能访问"
        for path in ("/docs", "/openapi.json", "/demo-data.js"):
            assert call(path)[0] == 404, f"{path} 没有关闭"
        return "内部接口都要令牌，接口文档已关闭"

    def ops():
        assert "cs_build_info" in call("/metrics", ops=True)[1]
        d = json.loads(call("/v1/ops/rollout", ops=True)[1])
        assert d["error"] is None, d["error"]
        c = d["config"]
        return (f"监控和灰度开关可用（AI {'开' if c['ai_enabled'] else '关'}，大模型 {'开' if c['llm_enabled'] else '关'}，"
                f"流量 {c['traffic_percent']}%）")

    return [health, page, chat, ticket, closed, ops]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="发布后冒烟测试")
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--expect-version")
    ap.add_argument("--wait", type=int, default=60, help="最多等多少秒启动")
    a = ap.parse_args(argv)
    token = os.environ.get("OPS_TOKEN", "")
    if not token:
        ap.error("请先设置环境变量 OPS_TOKEN，和启动服务时用的一样")
    call, bad = Client(a.base, token), 0
    wait_ready(call, a.wait)
    for check in checks(call, a.expect_version):
        try:
            print("通过  ", check())
        except (AssertionError, KeyError, ValueError, OSError) as e:
            bad += 1
            print("不通过", f"{check.__name__}：{type(e).__name__} {e}")
    print("冒烟测试全部通过" if not bad else f"{bad} 项不通过，建议先退回上一版再查原因")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
