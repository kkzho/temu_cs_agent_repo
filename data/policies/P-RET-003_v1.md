---
policy_id: P-RET-003
title: 品类退货时限例外
version: v1
effective_from: 2025-08-31
effective_to: 2026-10-31
params: {return_days: 60}   # 机器可读参数：事实计算只读这里，和正文同一份文件、同一个版本
authority: hard
scope: {region: [UK], category: [电子产品, 大家电]}
owner: 售后运营组（模拟）
simulated: true
version_note: 模拟版本。真实平台说明部分电子产品与大家电为 45 天或 60 天，以商品页为准；本项目把它设计成一次“60 天改 45 天”的版本变更，用来演示生效期过滤。
references:
  - title: Temu UK Return and refund policy（voluntary return window）
    url: https://www.temu.com/uk/return-and-refund-policy.html
---
# 品类退货时限例外（v1）

## 1 适用品类
本条款适用于“电子产品”和“大家电”两个品类，优先于《退货与退款总则》（P-RET-001）中的 90 天一般时限。

## 2 退货时限
2.1 电子产品与大家电：自下单之日起 60 天内可申请退货退款。
2.2 超过 60 天的，不再适用自愿退货；如存在质量问题，按《质量问题与描述不符》（P-QUA-001）处理。

## 3 版本说明
本版本适用于 2025 年 8 月 31 日至 2026 年 10 月 31 日（含）期间下单的订单。判断适用版本时以订单下单时间为准，而不是咨询时间。
