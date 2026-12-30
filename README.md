# Temu 英国站 AI 客服智能体（学习演示项目）

> 个人学习与面试演示项目，与 Temu 官方无关联。所有用户、订单、物流、售后数据均为模拟生成；政策条款参考 Temu 英国站公开页面与英国消费者法规改写，并在每份政策文件中注明来源。

一个面向消费者的电商客服智能体：意图识别 → 查订单或检索政策 → 模板化生成 → 出口守卫校验，每句事实都带来源引用，答不了就转人工，任意一条回复都能按 trace_id 回放决策链。

## 当前进度

| 检查点 | 内容 | 状态 |
| --- | --- | --- |
| CP1 业务底座 | 业务设定、模拟数据、政策库、评测集 v0 | 已通过 |
| CP2 工程骨架 | 项目结构、LLM Gateway、Trace 与审计 | 已通过 |
| CP3 认知层 | 意图三层漏斗、槽位、多意图、指代（真实千问 96/100） | 已通过 |
| CP4 事实层 | 只读工具与 L3 核验（越权 0 次）、政策混合检索（Recall@3 54/55） | 已通过 |
| CP5 编排闭环 | LangGraph 状态图、事实计算、模板 + 长尾生成、业务规则、G1/G2 守卫、确认卡片 | 已通过 |
| CP6 演示与评测 | 演示网页（手机客服 + 架构图实时可视化）、SSE 流式接口、统一评分与留出集 | 已通过 |
| CP7 真实验证与交付 | 修复留出集发现的问题、留出集 v2、真实大模型全量评测、运行报告、复盘 | 已通过 |

| v1.1 灰度试点版 | 按会话并发、灰度与一键关闭、转人工工单、监控告警、数据留存、镜像与自动发布，见[项目主页](docs/v1.1/README.md) | 待验收 |

每个检查点的报告在 `docs/checkpoints/`，代码快照在 `checkpoint/cpN` 分支，可随时切换回看。
`main` 是 CP7 通过后的交付版本，`dev` 是开发分支。项目复盘见 `docs/retrospective.md`。
配套的 Agent 开发知识手册（四篇 22 章，以本项目为贯穿案例）见 [`docs/handbook/`](docs/handbook/README.md)。

## 目录

```
app/config.py      配置（全部来自环境变量）
app/llm/           LLM Gateway：模型别名、超时重试、降级链、熔断、Mock；向量与重排客户端
app/audit/         Trace 与审计落库、回放
app/data/          SQLite 业务库与运行时表
app/identity/      登录态、会话短期记忆、L3 订单核验
app/cognition/     认知层：意图体系、槽位抽取、L1 规则、L2 分类器、三层漏斗
app/tools/         领域只读工具与工具网关（意图白名单、参数校验、核验与归属校验）
app/facts/         事实收集（核验 → 工具 → 政策检索 → 事实包）与事实计算（截止日、差价、清关是否超时……）
app/knowledge/     政策台账与版本选择、政策混合检索（BM25 + 向量 + 意图先验 + 重排）
app/orchestrator/  编排：业务规则与决策（decide.py）、LangGraph 状态图（graph.py）；skeleton.py 为 CP4 线性链路，留作对照
app/generation/    模板渲染（政策版本自动填入）、长尾问题的“只根据资料”生成与抽取式兜底
app/guard/         出口守卫：G1 确定性规则、G2 千问评审
app/gateway/       HTTP 接口（api.py）与演示网页的页面接口（web.py）
app/ops/           运行管理：灰度开关、转人工工单、指标、数据留存
app/web/           演示网页：左边手机客服，右边架构图随后端逐节点推送实时绘制；没有后端时回放 demo-data.js
data/policies/     政策台账（14 项政策、16 个版本，带生效期）
data/seed/         模拟业务数据（用户、商品、订单、物流、售后）
data/nlu/          L2 意图分类器训练语料
data/templates/    回复模板（结论 → 依据 → 下一步，变量只能来自事实计算）
data/ui/           演示网页的意图分类与建议问题
eval/              评测集 v0（100 条）、红队用例（20 条）、留出集 v1（40 条）、留出集 v2（48 条）与评测报告（eval/reports/）
config/            灰度开关（rollout.yaml，改完约 1 秒生效，不用重启）
deploy/            Prometheus 抓取与告警规则、Grafana 运行看板
scripts/           数据与评测集生成脚本（固定随机种子，可重复生成）；rollout.py 改开关，purge_data.py 删到期数据，
                   load_test.py 压测，fake_llm.py 模拟供应商；scripts/ci/ 是自动检查用的脚本
tests/             单元与接口测试（按检查点分文件）
docs/              业务设定、意图体系、检查点报告、项目复盘（docs/retrospective.md）、知识手册（docs/handbook/）；
                   v1.1/ 需求到验收的全套文档，adr/ 架构决策，ops/ 值班手册与演练记录，postmortems/ 事故复盘
```

## 运行

```bash
pip install -r requirements-dev.txt
python -m pytest -q                       # 全部测试
python scripts/init_db.py                 # 用模拟数据重建 SQLite（首次启动会自动建库，种子数据变了也会自动重新导入）
uvicorn app.gateway.api:app --port 8000   # 启动服务，浏览器打开 http://localhost:8000 就是演示网页
```

用 Docker 启动，连同监控一起（试点模式，只有聊天窗口）：

```bash
export OPS_TOKEN=$(openssl rand -hex 16)          # 值班令牌，看工单、指标和审计都要用
export DEMO_LOGIN=1                               # 本地演练才设，允许用演示账号登录
docker compose --profile monitoring up -d --build # 聊天 http://localhost:8000   看板 http://localhost:3000
python scripts/rollout.py off --by 我 --reason 试一下   # 一键关闭 AI；on 恢复，status 查看
docker compose --profile monitoring down          # 停止，数据保留在卷里
```

演示网页（CP6）：左边是手机客服，可以打字发送，也可以先点意图分类再选建议问题；右边是智能体的分层架构图，
后端每执行完一个节点就推送一次，光迹按真实顺序流过被调用的模块（意图识别、规则筛查、工具网关、RAG 检索、千问、守卫……）。
运行结束后点任意模块或下方步骤条，弹窗显示这一轮的详细运行信息。手机上方可以切换“演示账号 U1001 / 游客”和开始新会话。
演示账号名下订单的收货手机尾号都是 `0100`。直接用浏览器打开 `app/web/index.html`（不经过后端）会进入回放模式，播放录制好的 8 轮真实运行。

没有设置 `LLM_API_KEY` 时自动进入 Mock 模式，不访问网络也能跑通全流程。接入千问：

```bash
export LLM_API_KEY=...                    # 只放在环境变量里，不要写进文件
python scripts/llm_ping.py                # 连通测试：主模型、备用模型、裁判模型、JSON 模式
```

其余配置见 `.env.example`。

```bash
curl -s localhost:8000/v1/chat -H 'Authorization: Bearer demo-U1001' \
     -H 'Content-Type: application/json' -d '{"message": "你好"}'
curl -s localhost:8000/v1/audit/<trace_id>   # 回放这条回复的完整决策链
```

`demo-U1001` 是演示用登录 token，代表用户 U1001 已登录（L2）；不带 token 为匿名（L1）。

只看意图识别（不写会话）：

```bash
curl -s localhost:8000/v1/nlu -H 'Content-Type: application/json' \
     -d '{"message": "订单 PO-086-00001122001 的耳机还能退吗？另外退款多久到账？"}'
python scripts/eval_intent.py --mode offline   # 意图评测（离线）；--mode llm 用真实千问，--mode sweep 做阈值扫描
```

订单核验与政策检索（CP4）：

```bash
# 1) 问订单 → 返回 action=verify；2) 同一 session_id 回“手机尾号 0100” → 核验通过并回答
curl -s localhost:8000/v1/chat -H 'Authorization: Bearer demo-U1001' -H 'Content-Type: application/json' \
     -d '{"message": "订单 PO-086-00001122001 的耳机不想要了，还能退吗？"}'
curl -s localhost:8000/v1/retrieve -H 'Content-Type: application/json' \
     -d '{"query": "电子产品退货期多少天", "on": "2026-10-25"}'
python scripts/eval_retrieval.py --mode offline  # 检索消融；--mode llm 加千问向量与重排
python scripts/eval_facts.py --mode offline      # 事实层整链：越权、核验、工具、政策、事实覆盖
```

完整对话（CP5）：确定性结论走模板，长尾问题走生成 + 守卫，写操作只出确认卡片：

```bash
# 返回 action=confirm_card 和 card.card_id；确认卡片（演示环境只记录，不真正改订单）
curl -s localhost:8000/v1/chat -H 'Authorization: Bearer demo-U1007' -H 'Content-Type: application/json' \
     -d '{"message": "订单 PO-086-00018543823 还没发货，帮我取消"}'
curl -s localhost:8000/v1/cards/<card_id>/confirm -H 'Authorization: Bearer demo-U1007' \
     -H 'Content-Type: application/json' -d '{"session_id": "<session_id>"}'
python scripts/eval_e2e.py --mode offline        # 端到端：六类动作、事实、禁止内容、引用、守卫、耗时；--mode llm 用千问全链路
python scripts/demo_cp5.py                       # 真实模型多轮演示（需要 LLM_API_KEY），输出 eval/reports/cp5_live_demo.md
```

接口文档在 `http://localhost:8000/docs`。

流式对话与 CP6 评测：

```bash
# SSE：每个节点开始推 enter、结束推 node（附这个节点的 span），最后推 done（回复 + 完整审计）
curl -N localhost:8000/v1/chat/stream -H 'Authorization: Bearer demo-U1001' -H 'Content-Type: application/json' \
     -d '{"message": "你们退货期限是多久？"}'
python scripts/eval_cp6.py --mode offline        # 开发集 + 留出集，统一评分（归一化事实匹配、结论类语义判分）
python scripts/eval_cp6.py --mode llm            # 真实千问全链路，约 10 分钟，报告在 eval/reports/cp6_llm.md
```

CP7 评测与运行报告：

```bash
python scripts/eval_cp7.py --mode offline                     # 开发集 + 留出集 v1 + 留出集 v2
python scripts/eval_cp7.py --mode llm --db /tmp/cp7_eval.db   # 真实千问全链路，约 15 分钟，报告在 eval/reports/cp7_llm.md
python scripts/run_report.py --db /tmp/cp7_eval.db            # 运行报告：耗时、模型调用量、每千轮成本、守卫介入
python scripts/gen_heldout_v2.py --dry-run                    # 查看留出集 v2 的场景卡和标注（不加 --dry-run 会调 qwen-max 重新出题）
```

数据与评测集可以重新生成：`python scripts/gen_seed_data.py`、`python scripts/build_eval_v0.py`。
