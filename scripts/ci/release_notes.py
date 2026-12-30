"""从 CHANGELOG.md 取出某个版本的说明，发布时用。版本号对不上就报错，不发布。

    python scripts/ci/release_notes.py 1.1.0
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def notes(version: str, root: Path = ROOT) -> str:
    code = re.search(r'^__version__ = "(.+)"', (root / "app/version.py").read_text(encoding="utf-8"), re.M)[1]
    if code != version:
        raise SystemExit(f"标签是 {version}，app/version.py 里是 {code}，先改成一致再发布")
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(rf"^## {re.escape(version)}（\d{{4}}-\d{{2}}-\d{{2}}）\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m:
        raise SystemExit(f"CHANGELOG.md 里没有“## {version}（日期）”这一节。把“未发布”改成版本号和日期后再打标签")
    # 相对链接在 Release 页面上打不开，换成绝对地址
    return re.sub(r"\]\((?!http|#)([^)]+)\)", rf"](https://github.com/kkzho/temu_cs_agent_repo/blob/v{version}/\1)",
                  m[1].strip()) + "\n"


if __name__ == "__main__":
    print(notes(sys.argv[1]), end="")
