"""压测：N 个虚拟用户同时对话，看吞吐、耗时分布和错误率随并发怎么变。

每个虚拟用户按固定剧本聊 5 句（一句一轮，等上一句回来再发下一句），剧本覆盖：
核验、补槽、长尾生成、意图识别走大模型、业务规则拦截。其中 2 轮会调用大模型。

用法（三个终端）：
    python scripts/fake_llm.py --port 9100                                  # 模拟供应商，延迟取自真实运行报告
    LLM_PROVIDER=openai_compat LLM_API_KEY=fake LLM_BASE_URL=http://127.0.0.1:9100/compatible-mode/v1 \\
        APP_DB_PATH=/tmp/load.db INDEX_DIR=/tmp/load_index uvicorn app.gateway.api:app --port 8000
    python scripts/load_test.py --base http://127.0.0.1:8000 --users 1 4 8 16 --out /tmp/load.json

读数的方法：理想情况下，并发翻倍，吞吐也翻倍，单轮耗时不变。吞吐不涨、耗时翻倍，说明有地方在排队。
"""
from __future__ import annotations

import argparse
import json
import statistics
import threading
import time
from pathlib import Path

import httpx

# (用户说的话, 这一轮是否会调用大模型)
SCRIPT = [
    ("我的羽绒服到哪了？", False),
    ("0100", False),
    ("退款一般多久到账？", True),
    ("圣诞礼物退货期限有什么不一样吗", True),
    ("你们政策说 180 天内都能退，对吧？", False),
]


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def run(base: str, users: int, rounds: int, token: str, timeout_s: float) -> dict:
    lat: list[tuple[float, bool]] = []
    codes: dict[str, int] = {}
    lock = threading.Lock()
    start = threading.Barrier(users + 1)

    def user() -> None:
        with httpx.Client(base_url=base, timeout=timeout_s, headers={"Authorization": f"Bearer {token}"},
                          trust_env=False) as c:
            start.wait()
            for _ in range(rounds):
                sid = None
                for text, llm in SCRIPT:
                    t0 = time.perf_counter()
                    try:
                        r = c.post("/v1/chat", json={"message": text, "session_id": sid})
                        code = str(r.status_code)
                        if r.status_code == 200:
                            sid = r.json()["session_id"]
                    except httpx.HTTPError as e:
                        code = type(e).__name__
                    dt = time.perf_counter() - t0
                    with lock:
                        codes[code] = codes.get(code, 0) + 1
                        if code == "200":
                            lat.append((dt, llm))

    ts = [threading.Thread(target=user, daemon=True) for _ in range(users)]
    for t in ts:
        t.start()
    start.wait()
    t0 = time.perf_counter()
    for t in ts:
        t.join()
    wall = time.perf_counter() - t0
    llm = [d for d, x in lat if x]
    fast = [d for d, x in lat if not x]
    n = sum(codes.values())
    return {"users": users, "turns": n, "wall_s": round(wall, 1), "throughput": round(len(lat) / wall, 2),
            "ok": len(lat), "codes": codes, "error_rate": round(1 - len(lat) / max(n, 1), 4),
            "llm_p50": round(pct(llm, 50), 2), "llm_p95": round(pct(llm, 95), 2),
            "fast_p50": round(pct(fast, 50), 2), "fast_p95": round(pct(fast, 95), 2),
            "mean": round(statistics.fmean([d for d, _ in lat]), 2) if lat else 0.0}


def table(rows: list[dict]) -> str:
    md = ["| 并发用户 | 轮次 | 吞吐（轮/秒） | 含模型的轮次 P50 / P95（秒） | 不含模型的轮次 P50 / P95（秒） | 失败 |",
          "|---|---|---|---|---|---|"]
    for r in rows:
        bad = "0" if r["ok"] == r["turns"] else f"{r['turns'] - r['ok']}（{r['codes']}）"
        md.append(f"| {r['users']} | {r['turns']} | {r['throughput']} | {r['llm_p50']} / {r['llm_p95']} | "
                  f"{r['fast_p50']} / {r['fast_p95']} | {bad} |")
    return "\n".join(md)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--users", type=int, nargs="+", default=[1, 4, 8, 16])
    ap.add_argument("--rounds", type=int, default=2, help="每个用户把剧本重复几遍（每遍是一个新会话）")
    ap.add_argument("--token", default="demo-U1001")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--out", help="把结果写成 JSON")
    a = ap.parse_args()
    run(a.base, 1, 1, a.token, a.timeout)                 # 预热：建向量索引、连接池，不计入结果
    rows = []
    for u in a.users:
        rows.append(run(a.base, u, a.rounds, a.token, a.timeout))
        print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    print("\n" + table(rows))
    if a.out:
        Path(a.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
