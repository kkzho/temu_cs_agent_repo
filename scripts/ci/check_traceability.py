"""需求追踪：PRD 里的每条验收标准，都要能找到保证它的测试。漏了就不通过。

    python scripts/ci/check_traceability.py           # 打印追踪表（Markdown），CI 里会显示在运行摘要中

为什么要查：需求写了、代码写了、测试也写了，但没人发现有一条需求其实没人测。人工对一遍很快就会过时，所以让机器对。
反过来也查：测试标了一个 PRD 里没有的编号，说明需求改了、测试没跟着改。
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LATER = {"US-8": "需求方自己开发，放在 v1.2.0"}          # 已经说好这一版不做的


def criteria(prd: str) -> dict[str, str]:
    """验收标准（AC-1.1）和需求变更（CR-01），编号 -> 内容。"""
    found = re.findall(r"^- (AC-\d+\.\d+) (.+)$", prd, re.M) + re.findall(r"^\| (CR-\d+) \| ([^|]+) \|", prd, re.M)
    dup = {k for k, _ in found if [x for x, _ in found].count(k) > 1}
    if dup:
        raise SystemExit(f"PRD 里编号重复：{'、'.join(sorted(dup))}")
    return dict(found)


def covered(tests_dir: Path) -> dict[str, list[str]]:
    """从测试代码里找 @pytest.mark.req(...)，编号 -> 测试名。用语法树解析，不会被注释和换行骗到。"""
    out: dict[str, list[str]] = {}
    for f in sorted(tests_dir.glob("test_*.py")):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            for d in getattr(node, "decorator_list", []):
                if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr == "req":
                    for a in d.args:
                        out.setdefault(a.value, []).append(f"{f.stem}::{node.name}")
    return out


def check(wanted: dict[str, str], have: dict[str, list[str]]) -> list[str]:
    later = tuple(k.replace("US-", "AC-") + "." for k in LATER)
    return ([f"{k} 没有测试保证：{v}" for k, v in wanted.items() if k not in have and not k.startswith(later)]
            + [f"{k} 在 PRD 里找不到，却被测试引用：{have[k][0]}" for k in have if k not in wanted])


def table(wanted: dict[str, str], have: dict[str, list[str]]) -> str:
    rows = ["| 编号 | 验收标准 | 由哪些测试保证 |", "| --- | --- | --- |"]
    for k, v in wanted.items():
        tests = "<br>".join(f"`{t}`" for t in have.get(k, [])) or LATER.get("US-" + k[3:].split(".")[0], "**缺**")
        rows.append(f"| {k} | {v.strip()} | {tests} |")
    return "\n".join(rows)


def main() -> int:
    wanted = criteria((ROOT / "docs/v1.1/01-prd.md").read_text(encoding="utf-8"))
    have = covered(ROOT / "tests")
    print(table(wanted, have))
    bad = check(wanted, have)
    later = sum(k not in have for k in wanted) if not bad else 0
    print(f"\n共 {len(wanted)} 条，" + (f"{len(bad)} 处有问题：" if bad else
                                  f"{len(wanted) - later} 条有测试，{later} 条说好放到以后的版本。"))
    for b in bad:
        print(f"- {b}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
