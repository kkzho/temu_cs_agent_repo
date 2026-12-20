---
policy_id: P-CUS-001
title: 清关与进口税费
version: v1
effective_from: 2025-08-31
effective_to: null
authority: soft
scope: {region: [UK], category: ["*"]}
owner: 物流运营组（模拟）
simulated: true
references:
  - title: GOV.UK - VAT and overseas goods sold to customers in the UK using online marketplaces
    url: https://www.gov.uk/guidance/vat-and-overseas-goods-sold-to-customers-in-the-uk-using-online-marketplaces
---
# 清关与进口税费

## 1 低价值包裹
单个包裹价值不超过 £135 的跨境商品，由平台在销售时代收代缴英国增值税，消费者在收货时无需另行缴纳进口增值税。

## 2 高价值包裹
单个包裹价值超过 £135 的，适用常规进口增值税与关税规则，可能产生额外的税费（模拟：本项目中英国站订单均拆分为不超过 £135 的包裹）。

## 3 清关时效
跨境直发包裹通常在入境后 1 至 3 个工作日完成清关（模拟值），清关期间物流状态显示为“清关中”。清关时长计入预计送达区间。

## 4 客服口径
包裹在“清关中”状态超过 5 个工作日的（模拟阈值），转人工联系物流商核查；客服不得猜测具体放行时间。
