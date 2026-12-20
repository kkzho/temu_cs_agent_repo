---
policy_id: P-SHP-002
title: 延迟到货补偿
version: v1
effective_from: 2025-08-31
effective_to: null
params: {late_credit_gbp: 5, issue_hours: 48}   # 机器可读参数：事实计算只读这里，和正文同一份文件、同一个版本
authority: soft
scope: {region: [UK], category: ["*"]}
owner: 物流运营组（模拟）
simulated: true
version_note: 真实政策的补偿金额以订单详情为准，本项目统一模拟为每单 £5 余额。
references:
  - title: Temu Late Delivery Compensation Policy
    url: https://www.temu.com/ar-en/late-delivery-compensation-policy.html
---
# 延迟到货补偿

## 1 补偿条件
订单未在预计送达区间的最后一天或之前送达的，视为延迟到货。多包裹订单须全部包裹（补发包裹除外）在该日期前送达，否则视为延迟。

## 2 补偿方式
2.1 符合条件的，平台在最晚预计送达日之后约 48 小时内自动发放补偿。
2.2 补偿以 Temu 余额形式发放，金额为每单 £5（模拟值），每个订单只补偿一次。

## 3 不予补偿的情形
3.1 不可抗力导致的延迟，例如自然灾害、罢工、极端天气。
3.2 收货地址或邮编错误、不完整。
3.3 承运商按时尝试派送但无法联系到收件人，或包裹已放置在自提点或快递柜等待取件。
3.4 订单已全额退款、消费者拒收或更改了派送安排。
3.5 海关法规或政策变化导致的延迟。

## 4 客服口径
客服可以根据订单的预计送达区间和实际送达时间说明是否符合补偿条件；补偿由系统自动发放，客服不得口头承诺额外补偿。
