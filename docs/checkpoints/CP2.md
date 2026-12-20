# CP2 检查点报告：工程骨架

**结论**：一条请求从 HTTP 接口进来，经过会话装载、输入检查、LLM 生成、守卫占位、落库，全程写入 Trace，可以按 trace_id 完整回放；已用真实千问模型跑通（qwen-plus 主模型、qwen-flash 备用、qwen-max 裁判、JSON 模式均调用成功）。53 项测试全部通过。请确认后进入 CP3。

## 1 完成内容

| 模块 | 位置 | 要点 |
| --- | --- | --- |
| 配置 | `app/config.py`、`.env.example` | 全部来自环境变量；没有 Key 自动进入 Mock 模式；Key 不出现在 `repr` 和日志里 |
| LLM Gateway | `app/llm/gateway.py` | 模型别名（main、light、judge）、超时、指数退避重试、降级链、熔断、401 立即失败、JSON 容错解析、用量与耗时记录 |
| Mock 供应商 | 同上 `MockProvider` | 离线可跑；后续检查点按 purpose 注册各自的 Mock 行为，单测不依赖网络 |
| 业务库 | `app/data/db.py`、`scripts/init_db.py` | SQLite，表结构对齐设计文档 7.1：业务 7 张表 + session、message、audit_trace、verification |
| 政策台账 | `app/knowledge/registry.py` | 加载 16 个政策版本，`applicable(policy_id, 下单日)` 选择版本 |
| 会话 | `app/identity/session.py` | 演示登录 token（`demo-U1001`）→ L2；会话 30 分钟 TTL、最近 10 轮原文、结构化状态；换账号自动开新会话 |
| Trace 与审计 | `app/audit/trace.py` | span 树（输入、输出、耗时、状态）+ 结构化摘要（意图、检索、工具、LLM 调用、候选回复、守卫结果、最终动作）；落库前统一 PII 脱敏 |
| 接口 | `app/gateway/api.py` | `POST /v1/chat`、`GET /v1/audit/{trace_id}`、`GET /v1/sessions/{id}/traces`、`GET /healthz` |
| 最小链路 | `app/orchestrator/skeleton.py` | 模型全部不可用时不 fail-open：固定兜底话术 + 转人工，span 标记为 degraded |
| 连通测试 | `scripts/llm_ping.py` | 主、备、裁判模型和 JSON 模式各调用一次，只打印模型名、耗时和回复摘要 |

## 2 真实模型运行结果（2026-12-20）

| 调用 | 模型 | 结果 | 耗时 |
| --- | --- | --- | --- |
| 主模型 | qwen-plus | 成功 | 768 ms |
| 备用模型 | qwen-flash | 成功 | 518 ms |
| 裁判模型 | qwen-max | 成功 | 904 ms |
| JSON 模式 | qwen-plus | 成功，返回合法 JSON | — |
| 端到端 `/v1/chat` | qwen-plus | 成功，trace 含 5 个 span，总耗时 3.5 s | 3471 ms |

端到端那次问的是“英国站退货要运费吗”，模型按系统提示说明“尚未接入政策数据”，没有编造运费规则。这说明骨架阶段的约束生效了，但也说明真正的回答要等 CP4 接入政策检索。

另外确认了同一接口地址提供向量模型（`text-embedding-v3` 返回 200，另有 `qwen3.7-text-embedding`）和重排模型（`qwen3.7-text-rerank`）。CP4 准备直接用它们，不再从 Hugging Face 下载本地模型（当前环境也访问不了 Hugging Face）。

## 3 你怎么验证

```bash
git checkout checkpoint/cp2
pip install -r requirements-dev.txt
python -m pytest -q                         # 预期：53 passed
uvicorn app.gateway.api:app --port 8000     # 没有 Key 时为 Mock 模式
curl -s localhost:8000/v1/chat -H 'Authorization: Bearer demo-U1001' \
     -H 'Content-Type: application/json' -d '{"message": "你好"}'
curl -s localhost:8000/v1/audit/<上一步返回的 trace_id>
LLM_API_KEY=... python scripts/llm_ping.py   # 真实模型连通测试
```

## 4 请重点检查

1. **回放内容**是否够你在面试里讲清“出了问题怎么定位”：`/v1/audit/{trace_id}` 返回 span 树和结构化摘要，见测试 `test_one_request_is_fully_replayable`。
2. **降级策略**：主模型失败重试 1 次后切备用模型；同一模型连续失败 3 次熔断 30 秒；鉴权失败（401）和被网络策略拒绝不重试；全部失败时转人工。参数都在 `.env.example`。
3. **模型分工**：主模型 qwen-plus、备用 qwen-flash、裁判 qwen-max。设计文档建议裁判用不同厂商；目前只有千问一家的 Key，所以用同厂商的更大模型。

## 5 关键决策与取舍

- **自己写 Gateway，不用 OpenAI SDK**：重试、降级、熔断的每一步都在 120 行代码里可见可测，面试时能讲清楚；SDK 的内置重试会和网关的重试叠加，难以控制总时延。
- **SQLite 代替 Redis 与 ClickHouse**：克隆即跑；会话和审计都通过一层接口访问，换存储只改这一层。
- **PII 在写 Trace 时脱敏**：手机号只留后四位，邮箱只留首字母和域名，卡号只留后四位；订单号不受影响。

## 6 与方案的偏差

| 方案 | 实际 | 原因 |
| --- | --- | --- |
| 本地 bge 向量与重排模型 | 改用百炼接口提供的向量与重排模型（CP4 实施） | 环境访问不了 Hugging Face；接口已验证可用，部署更简单 |
| SSE 流式 | 放到 CP6 | 守卫要在流式输出前完成，等 CP5 守卫落地后再加流式更合理 |

## 7 需要你处理的一件事

环境里的 `LLM_API_KEY` 变量目前是空值，Key 实际放在名为 `CONFIG` 的变量里（内容是 `LLM_API_KEY=...`）。这次测试我在命令里临时从 `CONFIG` 读取。建议在云端环境设置里把 Key 直接设为 `LLM_API_KEY` 变量，之后的会话和代码就能直接读到。

## 8 下一步（CP3 认知层）

意图三层漏斗（规则关键词 → 轻量模型 → 主模型结构化输出）、槽位抽取（订单号、商品、日期）、多意图拆分、多轮指代消解，并用评测集里 100 条用例的 `expected.intents` 出第一版意图准确率报告。
