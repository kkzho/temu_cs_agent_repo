"""真实大模型连通测试：python scripts/llm_ping.py

依次检查：环境变量是否就绪 → 列出可用模型 → 主模型 / 备用模型 / 裁判模型各做一次调用（含 JSON 模式）。
只打印模型名、耗时和回复摘要，不打印 API Key。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings  # noqa: E402
from app.llm.gateway import LLMGateway, LLMRequest, LLMUnavailable, OpenAICompatProvider  # noqa: E402


def main() -> int:
    s = get_settings()
    if not s.llm_api_key:
        print("未检测到 LLM_API_KEY，请先在环境变量中配置。")
        return 2
    print(f"接口地址：{s.llm_base_url}")
    print(f"模型配置：main={s.llm_model}  backup={s.llm_backup_model}  judge={s.llm_judge_model}")
    prov = OpenAICompatProvider(s.llm_base_url, s.llm_api_key)
    try:
        models = prov.list_models()
        qwen = [m for m in models if m.startswith("qwen")]
        print(f"可用模型共 {len(models)} 个，其中 qwen 系列示例：{qwen[:15]}")
    except Exception as e:  # 部分网关不开放 /models，不影响后续调用
        print(f"列出模型失败（可忽略）：{type(e).__name__}: {str(e)[:120]}")
    gw = LLMGateway(prov, {"main": [s.llm_model], "backup": [s.llm_backup_model], "judge": [s.llm_judge_model]},
                    timeout_s=s.llm_timeout_s, max_retries=0)
    ok = True
    for alias in ("main", "backup", "judge"):
        try:
            r = gw.complete(LLMRequest(messages=[{"role": "user", "content": "用一句话介绍你自己，不超过 20 个字。"}],
                                       alias=alias, max_tokens=60, purpose="ping"))
            print(f"[{alias}] {r.model} 成功，耗时 {r.latency_ms} ms，tokens={r.usage}，回复：{r.text.strip()[:40]}")
        except LLMUnavailable as e:
            ok = False
            print(f"[{alias}] 失败：{e.errors[-1][:200]}")
    try:
        r = gw.complete(LLMRequest(messages=[{"role": "system", "content": "只输出 JSON 对象。"},
                                             {"role": "user", "content": "把“我的耳机到哪了”分类，输出 {\"intent\": \"...\"}"}],
                                   alias="main", json_mode=True, max_tokens=60, purpose="ping.json"))
        print(f"[json 模式] {r.model} 成功：{json.dumps(r.json(), ensure_ascii=False)}")
    except Exception as e:
        ok = False
        print(f"[json 模式] 失败：{str(e)[:200]}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
