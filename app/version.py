"""现在运行的是哪一版：代码版本、提交号，以及提示词、模板和流程图的版本。

AI 应用里改一句提示词，影响可能比改一百行代码还大，所以它们和代码一起出现在健康检查和指标里：
线上效果变了，先看这几个版本号有没有变。
提交号在构建镜像时写进环境变量 GIT_SHA；本地直接运行时显示 dev。
"""
from __future__ import annotations

import os

__version__ = "1.1.0"


def commit() -> str:
    return os.environ.get("GIT_SHA", "").strip()[:12] or "dev"


def assets(template_version: str) -> dict:
    from app.cognition import nlu
    from app.generation import longtail
    from app.guard import g2
    from app.orchestrator.graph import GRAPH_VERSION
    return {"templates": template_version, "graph": GRAPH_VERSION,
            "prompts": {"nlu": nlu.PROMPT_VERSION, "longtail": longtail.PROMPT_VERSION, "g2": g2.PROMPT_VERSION}}
