"""集中配置：全部从环境变量读取，敏感信息（API Key）只存在于环境变量中，不落盘、不进仓库。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Settings:
    # LLM：provider=mock 时完全离线；openai_compat 时走 OpenAI 兼容接口（本项目接阿里云百炼千问）
    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "auto"))
    llm_api_key: str = field(default_factory=lambda: _env("LLM_API_KEY"), repr=False)
    llm_base_url: str = field(default_factory=lambda: _env(
        "LLM_BASE_URL", "https://ws-a93zpgp6pfmljj5k.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "qwen-plus"))
    llm_backup_model: str = field(default_factory=lambda: _env("LLM_BACKUP_MODEL", "qwen-flash"))
    llm_judge_model: str = field(default_factory=lambda: _env("LLM_JUDGE_MODEL", "qwen-max"))
    llm_timeout_s: float = field(default_factory=lambda: float(_env("LLM_TIMEOUT_S", "20")))
    llm_max_retries: int = field(default_factory=lambda: int(_env("LLM_MAX_RETRIES", "1")))
    # 一轮对话里，所有模型调用加起来最多等多久（CR-02）。平时 P95 约 6 秒，15 秒留了一倍多的余量
    turn_budget_s: float = field(default_factory=lambda: float(_env("TURN_BUDGET_S", "15")))
    # 向量与重排：同一个百炼工作空间提供，重排接口不在 compatible-mode 路径下，单独配置
    embed_model: str = field(default_factory=lambda: _env("EMBED_MODEL", "text-embedding-v4"))
    rerank_model: str = field(default_factory=lambda: _env("RERANK_MODEL", "qwen3.7-text-rerank"))
    rerank_url: str = field(default_factory=lambda: _env("RERANK_URL"))

    # 运行模式：demo 本地演示，决策过程全部可看；pilot 灰度试点，只开放用户需要的接口（AC-6.4）
    app_mode: str = field(default_factory=lambda: _env("APP_MODE", "demo") or "demo")
    # 是否接受演示令牌 demo-用户ID。不设置时跟着模式走：demo 接受，pilot 不接受
    demo_login: bool | None = field(default_factory=lambda: {"1": True, "0": False}.get(_env("DEMO_LOGIN")))

    # 接入层：同时处理的对话轮次上限，满了返回 503（AC-4.4）
    max_inflight: int = field(default_factory=lambda: int(_env("MAX_INFLIGHT", "32")))

    # 值班令牌：看工单、看灰度状态要带上它。不设置就关闭这些接口（AC-2.5）
    ops_token: str = field(default_factory=lambda: _env("OPS_TOKEN"), repr=False)
    # 人工最晚多久响应，单位小时（PRD 第 13 节第 3 个问题，等需求方确认）
    sla_high_h: float = field(default_factory=lambda: float(_env("SLA_HIGH_HOURS", "2")))
    sla_normal_h: float = field(default_factory=lambda: float(_env("SLA_NORMAL_HOURS", "24")))
    # 灰度开关文件（US-1）。设成空字符串表示不用开关，全部放行（测试和离线评测这样用）
    rollout_file: Path | None = field(default_factory=lambda: Path(p) if (
        p := _env("ROLLOUT_FILE", str(ROOT / "config" / "rollout.yaml"))) else None)

    db_path: Path = field(default_factory=lambda: Path(_env("APP_DB_PATH", str(ROOT / "data" / "app.db"))))
    seed_dir: Path = ROOT / "data" / "seed"
    policy_dir: Path = ROOT / "data" / "policies"
    index_dir: Path = field(default_factory=lambda: Path(_env("INDEX_DIR", str(ROOT / "data" / "index"))))
    # 模拟“今天”：所有时效判断都以它为准，保证演示和评测结果可复现
    sim_now: datetime = field(default_factory=lambda: datetime.fromisoformat(_env("SIM_NOW", "2026-12-15T10:00:00")))

    def __post_init__(self) -> None:
        # 写错就不启动。悄悄按 demo 处理，等于把内部接口全部开放
        if self.app_mode not in ("demo", "pilot"):
            raise ValueError(f"APP_MODE 只能是 demo 或 pilot，现在是 {self.app_mode!r}")

    @property
    def pilot(self) -> bool:
        return self.app_mode == "pilot"

    @property
    def accept_demo_login(self) -> bool:
        return not self.pilot if self.demo_login is None else self.demo_login

    @property
    def resolved_rerank_url(self) -> str:
        if self.rerank_url:
            return self.rerank_url
        return self.llm_base_url.rstrip("/").replace("/compatible-mode/v1", "/compatible-api/v1") + "/reranks"

    @property
    def resolved_provider(self) -> str:
        if self.llm_provider in ("mock", "openai_compat"):
            return self.llm_provider
        return "openai_compat" if self.llm_api_key else "mock"


def get_settings() -> Settings:
    return Settings()
