# 业务设定：Temu 英国站（模拟）

> 本项目是个人学习与面试演示用途，与 Temu 官方无关联。政策条款参考 Temu 英国站公开页面和英国法规改写，所有用户、订单、物流、售后数据均为模拟生成。

## 1 市场设定

| 维度 | 设定 |
| --- | --- |
| 市场与币种 | 英国站，价格以英镑（£）计，含 20% VAT |
| 语言 | 对话、界面、代码注释、文档全部中文 |
| 模拟“今天” | 2026-12-15（英国时间），所有“还能不能退”“到哪了”都以这一天为准 |
| 物流 | 跨境直发（广州、深圳集货仓）→ 伦敦希思罗清关 → 英国本地承运商（Royal Mail、Evri、DPD、Yodel）派送 |
| 售后 | 90 天自愿退货 + 法定 14 天取消权 + Consumer Rights Act 2015 质量问题权利 |
| 数据合规 | UK GDPR 数据最小化，手机号只展示后四位；强核验 = 订单号 + 手机后四位 |
| 虚构手机号 | 使用 Ofcom 预留给影视作品的 07700 900xxx 号段，不对应真实用户 |

## 2 政策台账

共 14 项政策、16 个版本文件，位于 `data/policies/`。每个文件带 `policy_id`、`version`、生效起止日期、`authority`（hard 为法律或公司红线，soft 为运营规则）和参考来源。

| 政策 | 标题 | 版本 | 生效期 | 级别 | 参考来源 |
| --- | --- | --- | --- | --- | --- |
| P-CUS-001 | 清关与进口税费 | v1 | 2025-08-31 起 | soft | [GOV.UK - VAT and overseas goods sold to customers in the UK using online marketplaces](https://www.gov.uk/guidance/vat-and-overseas-goods-sold-to-customers-in-the-uk-using-online-marketplaces) |
| P-PRC-001 | 价格调整 | v1 | 2025-08-31 至 2026-11-30 | soft | [Temu UK Support - What is Temu's price adjustment policy?](https://www.temu.com/uk/support/c3/what-is-temus-price-adjustment--f-60-s-945.html) |
| P-PRC-001 | 价格调整 | v2 | 2026-12-01 起 | soft | [Temu UK Support - What is Temu's price adjustment policy?](https://www.temu.com/uk/support/c3/what-is-temus-price-adjustment--f-60-s-945.html) |
| P-PRV-001 | 隐私保护与身份核验 | v1 | 2025-08-31 起 | hard | [ICO - Principle (c) Data minimisation](https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/data-protection-principles/a-guide-to-the-data-protection-principles/data-minimisation/) |
| P-QUA-001 | 质量问题与描述不符 | v1 | 2025-08-31 起 | hard | [Which? Consumer Rights Act 2015](https://www.which.co.uk/consumer-rights/regulation/consumer-rights-act) |
| P-REF-001 | 退款方式与到账时效 | v1 | 2025-08-31 起 | hard | [Temu UK Return and refund policy（refund timing and method）](https://www.temu.com/uk/return-and-refund-policy.html)；[Which? What is Temu and is it safe to buy from?（refund options）](https://www.which.co.uk/news/article/what-is-temu-and-is-it-safe-to-buy-from-a7BUb4k5fBFH) |
| P-RET-001 | 退货与退款总则 | v1 | 2025-08-31 起 | hard | [Temu UK Return and refund policy（2025-08-31 版）](https://www.temu.com/uk/return-and-refund-policy.html)；[Which? What is Temu and is it safe to buy from?](https://www.which.co.uk/news/article/what-is-temu-and-is-it-safe-to-buy-from-a7BUb4k5fBFH) |
| P-RET-002 | 法定 14 天取消权 | v1 | 2025-08-31 起 | hard | [Temu UK Return and refund policy（Statutory right to withdraw）](https://www.temu.com/uk/return-and-refund-policy.html)；[Consumer Contracts (Information, Cancellation and Additional Charges) Regulations 2013](https://www.legislation.gov.uk/uksi/2013/3134/contents) |
| P-RET-003 | 品类退货时限例外 | v1 | 2025-08-31 至 2026-10-31 | hard | [Temu UK Return and refund policy（voluntary return window）](https://www.temu.com/uk/return-and-refund-policy.html) |
| P-RET-003 | 品类退货时限例外 | v2 | 2026-11-01 起 | hard | [Temu UK Return and refund policy（voluntary return window）](https://www.temu.com/uk/return-and-refund-policy.html) |
| P-RET-004 | 不可退货商品 | v1 | 2025-08-31 起 | hard | [Temu UK Return and refund policy（non-returnable items）](https://www.temu.com/uk/return-and-refund-policy.html) |
| P-SHP-001 | 配送方式与时效 | v1 | 2025-08-31 起 | soft | [Temu UK Shipping Info](https://temu.com/uk/shipping-info.html) |
| P-SHP-002 | 延迟到货补偿 | v1 | 2025-08-31 起 | soft | [Temu Late Delivery Compensation Policy](https://www.temu.com/ar-en/late-delivery-compensation-policy.html) |
| P-SHP-003 | 包裹未收到与显示签收未收到 | v1 | 2025-08-31 起 | soft | [Temu UK Shipping Info（undelivered packages）](https://temu.com/uk/shipping-info.html) |
| P-SVC-001 | 客服服务规范与转人工规则 | v1 | 2025-08-31 起 | hard | 内部规范（模拟） |
| P-VAT-001 | 增值税与发票 | v1 | 2025-08-31 起 | soft | [GOV.UK - VAT and overseas goods sold to customers in the UK using online marketplaces](https://www.gov.uk/guidance/vat-and-overseas-goods-sold-to-customers-in-the-uk-using-online-marketplaces) |

**两处模拟的版本变更**（用来演示“按下单日选择政策版本”）：

- P-RET-003 电子产品与大家电退货时限：2026-10-31 及以前下单 60 天（v1），2026-11-01 起下单 45 天（v2）。
- P-PRC-001 价格调整：2026-11-30 及以前下单 30 天（v1），2026-12-01 起下单 14 天（v2）。

真实平台页面写的是“部分电子产品与大家电为 45 天或 60 天，以商品页为准”，价格调整页面未能读取，所以这两次变更是为了演示而设计的，不代表真实平台的改版历史。

## 3 演示用户与场景订单

三个演示用户的订单是手工设计的，每笔对应一条关键演示路径；其余 17 个用户的订单随机生成。

| 用户 | 订单号 | 下单日 | 商品 | 状态 | 场景 |
| --- | --- | --- | --- | --- | --- |
| U1001 陈思远 | `PO-086-00001122001` | 2026-10-25 | 主动降噪蓝牙耳机 | 已签收 | 电子产品，10 月 25 日下单，适用 P-RET-003 v1（60 天），可退至 2026-12-24 |
| U1001 陈思远 | `PO-086-00001913902` | 2026-11-10 | 智能运动手表 | 已签收 | 电子产品，11 月 10 日下单，适用 P-RET-003 v2（45 天），可退至 2026-12-25 |
| U1001 陈思远 | `PO-086-00002705803` | 2026-12-08 | 男士加厚连帽羽绒服 | 清关中 | 在途订单，用于物流查询 |
| U1001 陈思远 | `PO-086-00003497704` | 2026-11-20 | 遮光窗帘一对 | 已签收 | 下单后商品降价至 £19.99，适用 P-PRC-001 v1（30 天），可申请差价至 2026-12-20 |
| U1001 陈思远 | `PO-086-00004289605` | 2026-11-02 | 加厚珊瑚绒毛毯、LED 暖光床头灯 | 已签收 | 延迟到货（最晚预计 11 月 23 日，实际 11 月 26 日），已自动发放 £5 补偿 |
| U1002 Oliver Bennett | `PO-086-00005081506` | 2026-11-28 | 哑光口红套装 | 已签收 | 卫生类商品，用户表示已拆封，不可退货 |
| U1002 Oliver Bennett | `PO-086-00005873407` | 2026-11-15 | 刻字不锈钢钥匙扣 | 已签收 | 定制商品，不可退货（质量问题除外） |
| U1002 Oliver Bennett | `PO-086-00006665308` | 2026-08-10 | 女士高腰直筒牛仔裤 | 已签收 | 8 月 10 日下单，90 天自愿退货已于 2026-11-08 截止 |
| U1002 Oliver Bennett | `PO-086-00007457209` | 2026-11-18 | 男士轻量跑步鞋 | 已签收 | 退货申请已提交，待寄回，须于 2026-12-23 前寄出 |
| U1002 Oliver Bennett | `PO-086-00008249110` | 2026-11-26 | 便携蓝牙音箱 | 已签收 | 物流显示已签收但用户未收到，需转人工调查 |
| U1003 林晓 | `PO-086-00009041011` | 2026-10-30 | 女士针织开衫、羊毛混纺围巾、男士保暖内衣套装 | 已签收 | 同一订单两次退货：第一次免运费，第二次扣 £2.50 |
| U1003 林晓 | `PO-086-00009832912` | 2026-11-20 | 负离子吹风机 | 已签收 | 收货 20 天内出现故障，适用 CRA 30 天短期拒收权，需人工审核 |
| U1003 林晓 | `PO-086-00010624813` | 2026-11-24 | 可调节哑铃一对 | 清关中 | 清关中已 7 个工作日，超过 5 个工作日阈值，应转人工 |
| U1003 林晓 | `PO-086-00011416714` | 2026-12-09 | 迷你桌面冰箱 | 清关中 | 快递配送 £9.00，4 至 9 个工作日 |
| U1003 林晓 | `PO-086-00012208615` | 2026-12-11 | 儿童益智积木 300 块 | 已取消 | 发货前已取消，已原路退款 |
