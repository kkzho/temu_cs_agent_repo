"""密钥扫描：仓库里只要出现像真的密钥，就让检查失败。

    python scripts/ci/check_secrets.py            # 扫描所有会进仓库的文件
    python scripts/ci/check_secrets.py a.py b.md  # 只扫描指定文件

为什么放在合并之前：密钥一旦进了公开仓库的历史，删掉文件也没用，只能作废重发。
真实团队常用 gitleaks、trufflehog 这类工具；这里用 60 行代码实现同样的思路，规则一眼能看完。
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULES = {
    "大模型 Key（sk- 开头）": re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{20,}"),
    "GitHub 令牌": re.compile(r"\b(ghp|gho|ghs|ghu)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}"),
    "云厂商 AccessKey": re.compile(r"\b(AKIA[0-9A-Z]{16}|LTAI[0-9A-Za-z]{12,})\b"),
    "私钥文件": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "写死的 LLM_API_KEY": re.compile(r"LLM_API_KEY\s*[=:]\s*[\"']?(?!\.\.\.|fake|sk-test|\$|\{|<|os\.|\s|#|\"|')[A-Za-z0-9_\-]{12,}"),
}
SKIP_SUFFIX = {".png", ".jpg", ".gif", ".zip", ".db", ".ico", ".woff2"}


def tracked_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True,
                         check=True).stdout
    return [ROOT / x for x in out.splitlines() if x]


def scan_text(text: str) -> list[tuple[int, str]]:
    """返回（行号，规则名）。不返回密钥内容，避免把它印进日志。"""
    return [(i, name) for i, line in enumerate(text.splitlines(), 1) for name, rx in RULES.items() if rx.search(line)]


def main(argv: list[str]) -> int:
    files = [Path(a).resolve() for a in argv] or tracked_files()
    bad = []
    for f in files:
        if f.name == ".env" or (f.name.startswith(".env.") and f.name != ".env.example"):
            bad.append((f, 0, ".env 文件不能进仓库"))
            continue
        if f.suffix in SKIP_SUFFIX or not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        bad += [(f, line, name) for line, name in scan_text(text)]
    for f, line, name in bad:
        rel = f.relative_to(ROOT) if f.is_relative_to(ROOT) else f
        print(f"::error file={rel},line={line}::{name}")
    print(f"扫描 {len(files)} 个文件，发现 {len(bad)} 处疑似密钥")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
