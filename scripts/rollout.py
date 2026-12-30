"""改灰度开关：查看、一键关闭、放量、按意图切回人工。改完确认服务真的生效了才算完。

    python scripts/rollout.py status
    python scripts/rollout.py off --by 张三 --reason "退货天数答错，先切人工"     # 一键关闭，全部转人工
    python scripts/rollout.py on  --by 张三 --reason "已修复，验证通过"
    python scripts/rollout.py percent 20 --by 张三 --reason "阶段 1 达标"         # 放量到 20%
    python scripts/rollout.py block "aftersale.*" --by 张三 --reason "退货类先走人工"
    python scripts/rollout.py unblock "aftersale.*" --by 张三 --reason "退货类恢复"
    python scripts/rollout.py llm-off --by 张三 --reason "供应商故障"             # 只关大模型，模板类问题照常回答

原理：改 config/rollout.yaml，服务几秒内自己读到。没有这个脚本时，直接编辑那个文件效果一样。
设了环境变量 OPS_TOKEN 时，会等服务确认已经生效，并打印用了多久。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.ops.rollout import RolloutConfig, RolloutError, dump, parse  # noqa: E402

CONFIRM_TIMEOUT_S = 8


def write(path: Path, cfg: RolloutConfig) -> None:
    """先写临时文件再原子替换：服务不会读到只写了一半的配置。写之前再校验一遍。"""
    text = dump(cfg)
    parse(text)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def apply(cfg: RolloutConfig, a: argparse.Namespace) -> RolloutConfig:
    c = {"on": {"ai_enabled": True}, "off": {"ai_enabled": False}, "llm-on": {"llm_enabled": True},
         "llm-off": {"llm_enabled": False}}.get(a.cmd)
    if a.cmd == "percent":
        c = {"traffic_percent": a.value}
    elif a.cmd == "block":
        c = {"handoff_intents": tuple(dict.fromkeys([*cfg.handoff_intents, *a.intents]))}
    elif a.cmd == "unblock":
        missing = set(a.intents) - set(cfg.handoff_intents)
        if missing:
            raise RolloutError(f"{'、'.join(sorted(missing))} 本来就没有切回人工，当前是 {list(cfg.handoff_intents)}")
        c = {"handoff_intents": tuple(x for x in cfg.handoff_intents if x not in a.intents)}
    return replace(cfg, **c, updated_by=a.by, reason=a.reason)


def served(base: str, token: str) -> dict | None:
    """服务现在用的是哪份配置。连不上返回 None。"""
    req = urllib.request.Request(f"{base}/v1/ops/rollout", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=2) as r:
            return json.load(r)
    except (urllib.error.URLError, OSError, ValueError):
        return None


def confirm(base: str, token: str, want: RolloutConfig) -> str:
    t0 = time.monotonic()
    while time.monotonic() - t0 < CONFIRM_TIMEOUT_S:
        got = served(base, token)
        if got is None:
            return f"没有确认：连不上 {base}，请手动发一条消息验证"
        if all(got["config"][k] == v for k, v in want.to_dict().items()):
            return f"服务已生效，用时 {time.monotonic() - t0:.1f} 秒"
        time.sleep(0.2)
    return f"警告：{CONFIRM_TIMEOUT_S} 秒内服务没有生效。检查服务读的是不是同一个文件，以及 /v1/ops/rollout 里的 error"


def rescue(path: Path, why: str, got: dict | None) -> RolloutConfig:
    """文件坏了也要能关。以服务正在用的配置为底；问不到服务，就当放量是 0，重新打开时不会一下子全放。"""
    if path.exists():
        bad = path.with_name(path.name + ".bad")
        bad.write_bytes(path.read_bytes())
        print(f"原来的文件有错：{why}。已重写，原内容留在 {bad.name}")
    if got:
        return RolloutConfig(**{**got["config"], "handoff_intents": tuple(got["config"]["handoff_intents"])})
    print("不知道原来的放量比例，先记为 0。重新打开之前，用 percent 设好")
    return RolloutConfig(traffic_percent=0)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="改灰度开关")
    ap.add_argument("--file", type=Path, default=Path(os.environ.get("ROLLOUT_FILE") or ROOT / "config/rollout.yaml"))
    ap.add_argument("--base", default="http://127.0.0.1:8000", help="服务地址，用来确认是否生效")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="查看当前配置")
    who = argparse.ArgumentParser(add_help=False)
    who.add_argument("--by", required=True, help="操作人")
    who.add_argument("--reason", required=True, help="为什么改")
    for name, text in (("on", "打开 AI"), ("off", "一键关闭，全部转人工"), ("llm-on", "打开大模型"),
                       ("llm-off", "只关大模型")):
        sub.add_parser(name, help=text, parents=[who])
    sub.add_parser("percent", help="放量比例", parents=[who]).add_argument("value", type=int)
    for name, text in (("block", "把某些意图切回人工"), ("unblock", "恢复交给 AI")):
        sub.add_parser(name, help=text, parents=[who]).add_argument("intents", nargs="+")
    a = ap.parse_args(argv)
    token = os.environ.get("OPS_TOKEN", "")
    try:
        before = parse(a.file.read_text(encoding="utf-8"))
    except (OSError, RolloutError) as e:
        got = served(a.base, token) if token else None
        if a.cmd != "off":
            print(f"配置文件有错，没有生效：{e}")
            print(f"服务还在用上一份：{json.dumps(got['config'], ensure_ascii=False)}" if got else "没有问到服务正在用哪一份")
            print("先把文件改对；要马上关闭 AI，直接用 off，它不受影响")
            return 1
        before = rescue(a.file, str(e), got)
    try:
        if a.cmd != "status":
            after = apply(before, a)
            write(a.file, after)
    except (OSError, RolloutError) as e:
        print(f"没有修改：{e}", file=sys.stderr)
        return 1
    if a.cmd == "status":
        print(json.dumps(before.to_dict(), ensure_ascii=False, indent=1))
        if token and (got := served(a.base, token)):
            print("服务正在用的配置和文件" + ("一致" if got["config"] == before.to_dict() else f"不一致：{got}"))
        return 0
    for k, v in after.to_dict().items():
        if before.to_dict()[k] != v:
            print(f"{k}：{before.to_dict()[k]} → {v}")
    print(confirm(a.base, token, after) if token else "已写入文件。没有设置 OPS_TOKEN，请手动发一条消息确认生效")
    return 0


if __name__ == "__main__":
    sys.exit(main())
