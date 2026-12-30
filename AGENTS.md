# 给 AI 编程助手的项目说明

任何 AI 编程工具（Claude Code、Trae、Cursor、Copilot 等）在这个仓库里工作之前，先读完这一页。人也可以把它当成新人入门。

## 项目一句话

电商 AI 客服智能体，学习演示项目，数据全部模拟。原则：**代码负责结论和权限，模型负责听懂和说话，守卫把关。**

## 常用命令

```bash
pip install -r requirements-dev.txt            # 安装
python -m pytest -q                            # 全部测试，约 25 秒，不需要 Key
python -m pytest -q tests/test_xxx.py          # 只跑相关测试
ruff check app tests scripts                   # 语法检查
python scripts/ci/eval_gate.py                 # 离线评测，对比基线
python scripts/ci/check_secrets.py             # 密钥扫描
uvicorn app.gateway.api:app --port 8000        # 启动，没有 Key 时自动用模拟模型
```

提交之前，上面第 2、4、5、6 条都要通过。

## 不能违反的设计约束

1. **权限只在工具网关判断**（`app/tools/gateway.py`）。不要在提示词里写权限规则，不要在别处预先判断能不能查。
2. **金额、日期、办理资格只能由代码计算**（`app/facts/compute.py`），通过模板变量进入回复。不要让模型写。
3. **模型生成的文字必须经过守卫**（`app/guard/`）。评审不可用时按不通过处理，不要改成放行。
4. **调用模型只能走 `LLMGateway`**，不要直接用供应商的 SDK。
5. **数据库连接不能跨线程共享**，统一用 `app/data/db.py` 的入口。不要用 `check_same_thread=False` 绕过报错。
6. **政策改版要新增文件**，写上生效日期。不要修改已经生效的旧版本。
7. **指标和日志里不放用户原话、订单号、手机号。**
8. 数据库只加表、加列，不改名、不删列，保证上一个版本还能启动。

## 写代码

- 先写会失败的测试，再写实现。测试名字说明行为，文档字符串里写对应的验收标准编号。
- 除了正常情况，必须考虑：**两个人同时操作、同一个请求来两次、依赖超时或报错、否定说法、一单多件商品、版本切换当天。**
- 注释写“为什么这么做”，不写“这行做了什么”。中文，短句。
- 用到新的第三方库，同时改 `requirements.txt`，并重新生成锁文件：
  `uv pip compile requirements.txt --python-version 3.13 --universal --no-header -o requirements.lock`

## 不要做的事

- 不要为了让检查通过而删测试、跳过测试、调低 `eval/baseline.json`。
- 不要修改 `eval/` 里的标注去迁就代码。
- 不要针对留出集的某一条用例写特例。
- 不要顺手重构和任务无关的代码。
- 不要把密钥写进任何文件，包括测试和文档。
- 不确定需求时先问，不要猜。

## 交付

按 `CONTRIBUTING.md` 提 PR。描述里必须主动写出：**哪几处你最没把握、你没有验证到什么。**
人发现了你的错误，就在 `docs/ai-collaboration-log.md` 里加一行。
