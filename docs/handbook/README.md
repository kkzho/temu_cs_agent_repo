# Agent 开发知识手册

> 这本手册以本仓库的电商 AI 客服智能体（英国站，学习演示）为贯穿案例，目标是两件事：
> 讲清“为什么这么设计”，也讲清“这个项目是怎么推进和复盘的”。
>
> 本项目是个人学习与面试演示，与任何电商平台无官方关联，用户、订单和政策数据全部为模拟。
> 手册里引用的数字都来自仓库里的评测报告和运行报告，每章末尾的“项目案例”会写明出处。

## 怎么读

- **准备技术面**：按顺序读第一篇，每章先看“一句话结论”和“面试追问”，答不上来再读中间部分。
- **准备业务面或项目管理面**：先读第 13、14 章，再读第 16 章的复盘样例。
- **面试前一天**：只看第 17 章题库和第 18 章讲解稿，题目后面都标了对应章节，答不顺的回去补。

每章结构相同：

1. **一句话结论**：这一章要你记住的核心观点。
2. **概念讲解**：先用生活里的类比，再讲术语。
3. **流程图**：Mermaid 图，GitHub 上可以直接渲染。
4. **项目案例**：对应到项目里的哪段代码、哪条评测样本、哪次失败。
5. **常见坑与取舍**：为什么不选另一种做法。
6. **面试追问**：这一章最常被追问的 3 到 5 道题，附答题要点。

## 目录

### 第一篇　技术篇（架构设计与技术细节）

| 章 | 讲清什么 | 典型追问 |
| --- | --- | --- |
| [1. Agent 是什么](part1-tech/01-what-is-an-agent.md) | 六要素；Agent、Workflow、Chatbot 的区别 | 你的项目算 Agent 还是 Workflow？ |
| [2. 从业务需求到技术需求](part1-tech/02-business-to-tech-requirements.md) | 四类场景、风险分级、设计原则 P1 到 P6 | 为什么不直接让大模型回答？ |
| [3. 总体架构](part1-tech/03-architecture.md) | L1 到 L9 分层、单轮时序、部署形态 | 单轮 5 秒预算怎么分配？ |
| [4. 编排模式](part1-tech/04-orchestration.md) | ReAct、Plan-and-Execute、显式状态机；LangGraph | 为什么生产客服不用自由 ReAct？ |
| [5. 意图识别与槽位](part1-tech/05-intent-and-slots.md) | 三层漏斗、多意图拆分、指代与补槽 | 意图识别错了怎么兜底？ |
| [6. RAG 深入](part1-tech/06-rag.md) | 分块、BM25、向量、RRF、重排、生效期过滤、引用 | 召回率不够怎么排查？ |
| [7. 工具调用](part1-tech/07-tool-calling.md) | Function Calling、参数校验、`user_id` 注入、只读与写 | 怎么防止模型查别人的订单？ |
| [8. 生成与 Prompt 工程](part1-tech/08-generation-and-prompt.md) | 模板与生成的分界、事实包、结构化输出、引用 | 金额为什么不让模型写？ |
| [9. 防幻觉与合规守卫](part1-tech/09-guards.md) | 四层防幻觉、G1 规则与 G2 评审、业务规则 | 守卫本身误判怎么办？ |
| [10. 记忆与会话](part1-tech/10-memory-and-session.md) | 短期记忆、上下文窗口、身份分级、对话状态 | 多轮对话怎么记住“那个订单”？ |
| [11. 评测与可观测性](part1-tech/11-eval-and-observability.md) | 评测集、指标、LLM-as-judge、Trace 与回放 | 你怎么证明效果好？ |
| [12. 工程化与成本](part1-tech/12-engineering-and-cost.md) | LLM Gateway、降级、延迟、成本；框架与平台选型 | 模型挂了系统怎么办？ |

### 第二篇　业务与项目管理篇

| 章 | 讲清什么 | 典型追问 |
| --- | --- | --- |
| [13. 电商数字化转型中的智能客服](part2-business/13-digital-transformation.md) | 客服在跨境交易链路中的位置、降本与体验两条价值线、ROI 测算 | 这个项目给业务带来什么？ |
| [14. 项目推进全流程](part2-business/14-project-delivery.md) | 调研、POC、MVP、灰度、规模化；角色分工 | 你在项目里负责什么？ |
| [15. 风险与干系人管理](part2-business/15-risk-and-stakeholders.md) | 风险登记、需求变更、跨部门协作、合规评审 | 法务不同意上线怎么办？ |
| [16. 上线运营与复盘](part2-business/16-operations-and-retro.md) | 灰度与 A/B、知识库运营、Badcase 闭环、复盘框架 | 讲一次你项目里失败的经历 |

### 第三篇　面试实战篇

| 章 | 内容 |
| --- | --- |
| [17. 高频题库](part3-interview/17-question-bank.md) | 技术面 40 题 + 业务面 20 题，每题附答题要点和对应章节 |
| [18. 项目讲解稿](part3-interview/18-pitch-scripts.md) | 1 分钟、3 分钟、10 分钟三个版本，STAR 结构，配演示路线 |

## 项目速查卡

面试时最常被问到的数字，集中放在这里。出处见括号里的报告。

| 项 | 数字 |
| --- | --- |
| 规模 | 31 个意图、6 个只读工具、14 项政策 16 个版本、77 条回复模板、17 条业务规则、LangGraph 11 个节点 |
| 测试 | 233 项，没有网络和 Key 也能全部跑通 |
| 意图识别 | 开发集 96/100；L2 阈值 0.85 时只有 37.5% 的问题需要调大模型（`eval/reports/intent_threshold_sweep.md`） |
| 检索 | Recall@3 54/55；改写问法集 Hit@1 从只用 BM25 的 6/16 提到 14/16（`eval/reports/retrieval_llm.md`） |
| 端到端（开发集 120 条） | 动作 118/120，事实 143/147，越权 0，违规 0（`eval/reports/cp7_llm.md`） |
| 留出集 v2（48 条，修复后新写） | 正常问答动作 40/40、事实 61/62；红队 3/6；违规 1 条（同上） |
| 耗时 | 调用大模型的轮次 P50 3.7 秒、P95 5.9 秒；只走模板的轮次 P50 0.37 秒（`eval/reports/cp7_run_report.md`） |
| 成本 | 每千轮对话约 1.21 元，G2 评审占 48%，意图识别占 32%（同上） |
| 模型 | 主模型 qwen-plus，备用 qwen-flash，评审 qwen-max，向量 text-embedding-v4，重排 qwen3.7-text-rerank |

## 和其他文档的关系

| 文档 | 用途 |
| --- | --- |
| `docs/checkpoints/CP1.md` 到 `CP7.md` | 每个检查点做了什么、怎么验证、和方案的偏差 |
| `docs/retrospective.md` | 项目复盘，第 16 章和第 18 章大量引用 |
| `docs/business-setting.md` | 英国站业务设定和政策台账 |
| `docs/intent-taxonomy.md` | 31 个意图的定义 |
| `eval/README.md` | 评测集和评测脚本说明 |
