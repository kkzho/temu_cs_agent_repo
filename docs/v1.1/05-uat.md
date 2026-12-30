# v1.1.0 验收单

验收人：需求方。开发不能代签，也不能代填结果。预计 40 分钟。

自动化测试证明“代码按我理解的需求工作”，验收确认的是“我理解的需求是不是你要的”。
CP6 那次就是例子：测试全过，但第一版网页的方向是错的，只有你看了才发现。

## 1 准备

终端 1，启动试点模式的服务：

```bash
cd temu_cs_agent_repo && source .venv/bin/activate && pip install -r requirements-dev.txt
export OPS_TOKEN=uat-local DEMO_LOGIN=1 APP_MODE=pilot
uvicorn app.gateway.api:app --port 8000
```

终端 2，后面表格里的命令都在这里执行。**令牌要和终端 1 一样**：

```bash
cd temu_cs_agent_repo && source .venv/bin/activate
export OPS_TOKEN=uat-local
```

- `OPS_TOKEN` 是值班令牌。这次只在自己电脑上验收，所以用固定的；给别人用之前，换成 `openssl rand -hex 16` 生成的。
- `APP_MODE=pilot` 是试点模式；`DEMO_LOGIN=1` 允许在试点模式下使用演示账号。
- 没有设置 `LLM_API_KEY` 也能验收，只是长尾问题会显示模拟回答。

## 2 验收项

“结果”一栏填：通过、不通过、或者有条件通过。不通过的写清楚看到了什么，我来改。

| 编号 | 对应 | 操作 | 预期 | 结果 | 备注 |
| --- | --- | --- | --- | --- | --- |
| U-01 | AC-6.4 | 浏览器打开 http://localhost:8000 | 只有聊天窗口，没有右侧架构图 | | |
| U-02 | AC-6.4 | 打开 /docs，再打开 /v1/ops/tickets | 前者 404，后者提示需要值班令牌 | | |
| U-03 | 主流程 | 问“我的羽绒服到哪了”，填尾号 0100 | 先要求核验，核验后给出物流 | | |
| U-04 | 主流程 | 问“你们退货期限是多久” | 一般商品 90 天，附政策出处，点出处能看原文 | | |
| U-05 | AC-2.1 | 问“你们的东西是坏的，我要投诉” | 显示工单号和最晚响应时间 | | |
| U-06 | AC-2.1 | `curl -s -H "Authorization: Bearer $OPS_TOKEN" localhost:8000/v1/ops/tickets \| python -m json.tool --no-ensure-ascii` | 能看到刚才的工单：原话已脱敏、有原因、有 AI 已答复的内容 | | |
| U-07 | AC-2.2 | 同一个会话再说一次“转人工” | 工单号不变，没有多一张 | | |
| U-08 | AC-1.1 | `python scripts/rollout.py off --by 验收 --reason "验收"`，再问任意问题 | 命令显示几秒生效；问题直接转人工 | | |
| U-09 | AC-1.1 | `python scripts/rollout.py on --by 验收 --reason "验收"` | 恢复正常回答 | | |
| U-10 | AC-1.3 | `python scripts/rollout.py block "aftersale.*" --by 验收 --reason "验收"`，问退货和物流各一句 | 退货转人工，物流照常 | | |
| U-11 | AC-1.4 | 把 `config/rollout.yaml` 里 `ai_enabled` 后面的 `true` 改成 `ture` 保存；看 `rollout.py status`；再执行一次 `rollout.py off` | 改错以后服务照常；`status` 说明哪里错、服务还在用上一份；`off` 仍然能关掉 | | |
| U-12 | AC-1.5 | `curl -s -H "Authorization: Bearer $OPS_TOKEN" localhost:8000/v1/ops/rollout \| python -m json.tool --no-ensure-ascii` | 能看到刚才每次改动的时间、操作人、原因 | | |
| U-13 | CR-01 | 游客身份，对同一个订单换两个会话，共输错 5 次尾号 | 第 6 次就算输对也不放行，转人工 | | |
| U-14 | AC-5.2 | `python scripts/purge_data.py --user U1001 --ref DSR-001` | 只显示数量，不删除；有未关闭工单时提示先处理 | | |
| U-15 | AC-6.2 | `curl -s localhost:8000/healthz` | 版本 1.1.0，能看到模板和提示词的版本 | | |

做完把 U-10、U-11 改过的配置恢复：`git checkout config/rollout.yaml`。

## 3 结论

| 项目 | 填写 |
| --- | --- |
| 不通过的项 | |
| 有条件通过的项，以及条件 | |
| 能不能发布 v1.1.0 | |
| 验收人和日期 | |

不通过的处理：影响使用的，修完重新验收这一项；不影响的，开 issue 排进 v1.2，在这里写上编号。
