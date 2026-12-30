# v1.1「灰度试点版」项目主页

把 v1.0 从“能演示”推进到“具备小范围试点的条件”，并且按企业里的流程完整走一遍：需求、方案评审、开发、自动检查、发布、回退演练、复盘。

学习演示项目，数据全部模拟，没有对真实消费者上线。

## 分工

| 角色 | 谁 | 做什么 |
| --- | --- | --- |
| 需求方、审批人、验收人 | 仓库所有者 | 批准需求和方案，评审代码，按验收单验收，决定能不能发布 |
| 开发 | AI 编程助手 | 起草文档、写代码和测试、修 CI、写演练记录 |

US-8「每日模型预算上限」两边互换：需求方开发，AI 助手评审。

## 进度

| 阶段 | 产出 | 状态 |
| --- | --- | --- |
| 热修复 v1.0.1 | 并发串号修复和复盘（PR 1） | 待合并 |
| 需求 | [PRD](01-prd.md) | 待评审 |
| 方案 | [技术方案](02-tech-design.md)、[架构决策记录](../adr/README.md) | 待评审 |
| 协作规范与 CI | PR 模板、AI 编程规范、自动检查（PR 11） | 待评审 |
| 开发 | 开关、工单、指标、并发、留存、镜像 | 待评审 |
| 上线准备 | [压测报告](03-load-test.md)、[上线检查单](04-launch-checklist.md)、[验收单](05-uat.md)、[运行手册](../ops/runbook.md)、[演练记录](../ops/drill-record.md)、[交接与培训](../ops/handover.md) | 待评审 |
| 验收与发布 | 需求方按验收单跑一遍，合并到 main，打标签 v1.1.0 | 未开始 |

## 怎么复现压测数据

```bash
# 终端 1：模拟的大模型供应商，不需要 Key
python scripts/fake_llm.py --port 9100
# 终端 2：客服系统连到它
LLM_PROVIDER=openai_compat LLM_API_KEY=fake LLM_BASE_URL=http://127.0.0.1:9100/compatible-mode/v1 \
  APP_DB_PATH=/tmp/load.db INDEX_DIR=/tmp/load_index uvicorn app.gateway.api:app --port 8000
# 终端 3：4 个并发用户，约 80 秒；v1.0 跑到 16 个并发需要约 10 分钟
python scripts/load_test.py --users 1 4
```

v1.0 的原始数据在 [`eval/reports/load_v1.0.json`](../../eval/reports/load_v1.0.json)。
