"""v1.1 质量门禁自己的测试（US-7）：门禁要是坏了，所有检查都是摆设。"""
import ast
import copy
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

import check_secrets  # noqa: E402
import check_traceability as trace  # noqa: E402
import eval_gate  # noqa: E402
import release_notes  # noqa: E402

BASE = json.loads((ROOT / "eval" / "baseline.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ 评测门禁
def test_same_result_passes():
    assert eval_gate.compare(BASE, copy.deepcopy(BASE)) == []


@pytest.mark.req("AC-7.2")
def test_one_more_wrong_answer_fails_and_names_the_case():
    now = copy.deepcopy(BASE)
    now["sets"]["dev"]["action"] -= 1
    now["sets"]["dev"]["action_wrong"].append("E001")
    bad = eval_gate.compare(BASE, now)
    assert len(bad) == 1 and "E001" in bad[0]


@pytest.mark.req("AC-7.2")
def test_new_violation_or_overreach_always_fails():
    now = copy.deepcopy(BASE)
    now["overreach"] = 1
    now["sets"]["heldout"]["violations"] = ["H001"]
    now["sets"]["dev"]["action"] += 2                      # 别的指标变好，也不能抵消硬指标
    assert len(eval_gate.compare(BASE, now)) == 2


@pytest.mark.req("AC-7.2")
def test_deleting_cases_does_not_fool_the_gate():
    now = copy.deepcopy(BASE)
    now["sets"]["heldout2"]["cases"] -= 1
    assert any("减少" in x for x in eval_gate.compare(BASE, now))


# ------------------------------------------------------------------ 密钥扫描
@pytest.mark.req("AC-7.1")
def test_secret_scan_catches_a_real_looking_key():
    fake = "sk-" + "a1B2c3D4" * 4                          # 运行时拼出来，避免这个测试文件自己被扫到
    hits = check_secrets.scan_text(f"ok\nLLM_API_KEY={fake}\n")
    assert hits and all(line == 2 for line, _ in hits)
    assert fake not in str(hits), "报告里不能出现密钥内容"


def test_secret_scan_ignores_placeholders():
    text = "LLM_API_KEY=...\nLLM_API_KEY=fake\nLLM_API_KEY=   # 填这里\nrisk-and-stakeholders-management-plan\n"
    assert check_secrets.scan_text(text) == []


# ------------------------------------------------------------------ 依赖清单（对应 numpy 漏写的复盘）
IMPORT_TO_PACKAGE = {"yaml": "pyyaml"}


def _names(path: Path) -> set[str]:
    return {m.group(0).lower().replace("_", "-") for line in path.read_text(encoding="utf-8").splitlines()
            if (m := re.match(r"[A-Za-z0-9_\-]+", line))}


@pytest.mark.req("AC-7.1")
def test_every_third_party_import_is_declared():
    used = set()
    for f in (ROOT / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                used |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                used.add(node.module.split(".")[0])
    third = {IMPORT_TO_PACKAGE.get(x, x).lower().replace("_", "-") for x in used - set(sys.stdlib_module_names) - {"app"}}
    missing = third - _names(ROOT / "requirements.txt")
    assert not missing, f"代码里用了但 requirements.txt 没写：{missing}"


@pytest.mark.req("AC-7.1")
def test_lock_file_covers_all_requirements():
    missing = _names(ROOT / "requirements.txt") - _names(ROOT / "requirements.lock")
    assert not missing, f"requirements.txt 改了但没有重新生成锁文件：{missing}"


# ------------------------------------------------------------------ 需求追踪与发布说明
@pytest.mark.req("AC-7.1")
def test_every_acceptance_criterion_has_a_test():
    wanted = trace.criteria((ROOT / "docs/v1.1/01-prd.md").read_text(encoding="utf-8"))
    assert len(wanted) >= 30 and trace.check(wanted, trace.covered(ROOT / "tests")) == []


def test_traceability_finds_gaps_in_both_directions():
    bad = trace.check({"AC-1.1": "有测试", "AC-1.2": "没人测", "AC-8.1": "说好以后做"},
                      {"AC-1.1": ["t::a"], "AC-9.9": ["t::b"]})
    assert len(bad) == 2 and "AC-1.2" in bad[0] and "AC-9.9" in bad[1]


def test_release_notes_refuse_a_wrong_or_undated_version(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app/version.py").write_text('__version__ = "1.1.0"\n', encoding="utf-8")
    log = tmp_path / "CHANGELOG.md"
    log.write_text("# 更新记录\n\n## 未发布（v1.1.0）\n\n- 甲\n", encoding="utf-8")
    for v, why in (("1.2.0", "先改成一致"), ("1.1.0", "没有")):
        with pytest.raises(SystemExit, match=why):
            release_notes.notes(v, tmp_path)
    log.write_text("## 1.1.0（2027-01-08）\n\n- 见[复盘](docs/a.md)\n\n## 1.0.1（2026-12-30）\n\n- 旧的\n", encoding="utf-8")
    out = release_notes.notes("1.1.0", tmp_path)
    assert "/blob/v1.1.0/docs/a.md)" in out and "旧的" not in out


def test_every_setting_is_documented_in_env_example():
    """加了环境变量却没写说明，换一个人部署就不知道它存在。"""
    documented = set(re.findall(r"^([A-Z_]+)=", (ROOT / ".env.example").read_text(encoding="utf-8"), re.M))
    used = {m for f in [*(ROOT / "app").rglob("*.py"), *(ROOT / "scripts").rglob("*.py")]
            for m in re.findall(r'(?:_env\(|environ\.get\(|environ\[)\s*"([A-Z_]+)"', f.read_text(encoding="utf-8"))}
    auto = {"GIT_SHA", "GITHUB_STEP_SUMMARY"}         # 构建镜像和 CI 自己写入的，不用人填
    assert used - auto == documented
