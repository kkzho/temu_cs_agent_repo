---
policy_id: P-SHP-003
title: 包裹未收到与显示签收未收到
version: v1
effective_from: 2025-08-31
effective_to: null
params: {report_within_days: 90}   # 机器可读参数：事实计算只读这里，和正文同一份文件、同一个版本
authority: soft
scope: {region: [UK], category: ["*"]}
owner: 物流运营组（模拟）
simulated: true
references:
  - title: Temu UK Shipping Info（undelivered packages）
    url: https://temu.com/uk/shipping-info.html
---
# 包裹未收到与显示签收未收到

## 1 适用情形
1.1 超过预计送达区间仍未收到包裹。
1.2 物流显示“已签收”，但消费者实际未收到。

## 2 处理要求
2.1 消费者应尽快联系客服，最迟不超过下单后 90 天。
2.2 显示已签收但未收到的，建议先检查邮箱、门口、邻居和自提点，并核对派送照片（如有）。
2.3 核查后仍未找到的，由人工客服登记调查，根据调查结果补发或退款。

## 3 客服口径
客服可以告知物流轨迹和上述步骤；是否补发或退款由人工调查后决定，客服不得在对话中直接承诺。
