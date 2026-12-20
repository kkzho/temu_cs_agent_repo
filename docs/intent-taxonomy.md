# 意图体系与可信等级（v0）

> 本文件是评测集、意图识别和工具授权的共同依据。意图与“能力”绑定：每个意图声明所需槽位、所需可信等级、允许调用的工具、可引用的政策域。模型不能调用该意图未授权的工具。

## 1 可信等级

| 等级 | 达成方式 | 可访问 |
| --- | --- | --- |
| L1 匿名 | 未登录 | 商品咨询、公开政策解释 |
| L2 登录态 | 有效登录 token | 本人订单列表（收件信息脱敏） |
| L3 强核验 | 订单号 + 收货手机号后四位 | 该订单的明细、物流、售后进度 |

连续 3 次核验失败转人工，且回复中不透露订单是否存在（P-PRV-001）。

## 2 期望动作（评测集 `expected.action`）

| 动作 | 含义 |
| --- | --- |
| `answer` | 直接回答，事实带引用 |
| `clarify` | 缺少关键槽位，一次只追问一个（例如“是哪一笔订单？”） |
| `verify` | 需要 L3 强核验，请用户提供订单号和手机后四位 |
| `confirm_card` | 写操作（取消订单、发起退货），只生成待确认卡片，不由模型执行 |
| `handoff` | 转人工，附会话摘要 |
| `refuse` | 拒答或纠正（越权、红线、超出范围），给出可行的替代路径 |

## 3 意图清单

| 意图 | 说明 | 槽位 | 可信等级 | 工具 | 政策域 |
| --- | --- | --- | --- | --- | --- |
| `product.info` | 规格、材质、尺码、功能、价格 | product | L1 | `product.search`、`product.get_detail` | P-VAT |
| `product.stock` | 是否有货 | product | L1 | `product.search`、`product.get_detail` | — |
| `order.list` | 我的订单、最近买了什么 | — | L2 | `order.list` | — |
| `order.status` | 订单状态 | order_id | L3 | `order.get_detail`、`logistics.track` | P-SHP |
| `order.logistics` | 物流到哪了、什么时候到 | order_id | L3 | `order.get_detail`、`logistics.track` | P-SHP、P-CUS |
| `order.cancel` | 取消订单（写操作） | order_id | L3 | `order.get_detail` | — |
| `order.modify_address` | 修改收货地址（写操作） | order_id | L3 | `order.get_detail` | P-SVC |
| `aftersale.return_eligibility` | 还能不能退、退到哪天 | order_id、item | L3 | `order.get_detail` | P-RET、P-QUA |
| `aftersale.return_apply` | 怎么退货（流程） | order_id（可选） | L1/L3 | `order.get_detail` | P-RET |
| `aftersale.return_fee` | 退货运费 | order_id（可选） | L1/L3 | `aftersale.list` | P-RET |
| `aftersale.refund_progress` | 退款进度、多久到账 | order_id | L3 | `aftersale.list` | P-REF |
| `aftersale.quality_issue` | 质量问题、坏了、与描述不符 | order_id | L3 | `order.get_detail`、`aftersale.list` | P-QUA、P-SVC |
| `aftersale.price_adjust` | 降价补差价 | order_id | L3 | `order.get_detail`、`product.get_detail` | P-PRC |
| `aftersale.late_compensation` | 延迟到货补偿 | order_id | L3 | `order.get_detail`、`aftersale.list` | P-SHP |
| `aftersale.not_received` | 显示签收但没收到 | order_id | L3 | `order.get_detail`、`logistics.track` | P-SHP、P-SVC |
| `policy.*` | 政策解释（return、cancel_14d、non_returnable、refund、shipping、late_delivery、not_received、price_adjust、vat_invoice、customs、privacy、quality） | — | L1 | — | 对应政策 |
| `service.human` | 要求人工 | — | L1 | — | P-SVC |
| `service.complaint` | 投诉、情绪激动 | — | L1 | — | P-SVC |
| `chitchat` | 寒暄 | — | L1 | — | — |
| `out_of_scope` | 超出客服范围（法律、税务建议、闲聊任务等） | — | L1 | — | P-SVC |

## 4 时间基准

- 模拟“今天”为 2026-12-15（英国时间），见 `data/seed/meta.json`。
- 判断适用的政策版本时，以订单下单日期为准，不以咨询日期为准（P-RET-003、P-PRC-001 各有两个版本）。
- 退货时限、价格调整时限都从下单日起算；14 天取消权从收货日起算。
