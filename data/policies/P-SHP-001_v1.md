---
policy_id: P-SHP-001
title: 配送方式与时效
version: v1
effective_from: 2025-08-31
effective_to: null
params: {express_fee_gbp: 9.00, min_order_first_gbp: 10, min_order_gbp: 15}   # 机器可读参数：事实计算只读这里，和正文同一份文件、同一个版本
authority: soft
scope: {region: [UK], category: ["*"]}
owner: 物流运营组（模拟）
simulated: true
references:
  - title: Temu UK Shipping Info
    url: https://temu.com/uk/shipping-info.html
---
# 配送方式与时效

## 1 配送方式
| 方式 | 费用 | 预计送达 |
| --- | --- | --- |
| 标准配送 | 绝大多数订单免运费 | 6 至 15 个工作日 |
| 快递配送 | £9.00 | 4 至 9 个工作日 |
| 自提点取件（Click & Collect） | 绝大多数订单免运费 | 6 至 10 个工作日 |

## 2 订单处理
2.1 订单通常需要 1 至 3 天处理后发货，发货后会通知消费者。
2.2 跨境直发的包裹由英国本地承运商完成最后一段派送，物流轨迹可能不会显示每一个环节。
2.3 每个订单的预计送达区间以订单详情页显示为准。

## 3 最低订单金额
首单最低消费 £10，之后每单最低消费 £15（按使用优惠券和折扣后的金额计算）；卖家自发货商品不受此限制。
