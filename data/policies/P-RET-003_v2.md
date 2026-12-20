---
policy_id: P-RET-003
title: 品类退货时限例外
version: v2
effective_from: 2026-11-01
effective_to: null
params: {return_days: 45}   # 机器可读参数：事实计算只读这里，和正文同一份文件、同一个版本
authority: hard
scope: {region: [UK], category: [电子产品, 大家电]}
owner: 售后运营组（模拟）
simulated: true
version_note: 模拟版本变更，v1 的 60 天调整为 45 天。
references:
  - title: Temu UK Return and refund policy（voluntary return window）
    url: https://www.temu.com/uk/return-and-refund-policy.html
---
# 品类退货时限例外（v2）

## 1 适用品类
本条款适用于“电子产品”和“大家电”两个品类，优先于《退货与退款总则》（P-RET-001）中的 90 天一般时限。

## 2 退货时限
2.1 电子产品与大家电：自下单之日起 45 天内可申请退货退款。
2.2 超过 45 天的，不再适用自愿退货；如存在质量问题，按《质量问题与描述不符》（P-QUA-001）处理。

## 3 版本说明
本版本适用于 2026 年 11 月 1 日起下单的订单。2026 年 10 月 31 日及以前下单的订单仍按 v1 的 60 天执行。判断适用版本时以订单下单时间为准。
