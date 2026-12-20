"""生成 Temu 英国站模拟业务数据（确定性，可重复生成）。

输出到 data/seed/：users.json、products.json、orders.json、logistics.json、aftersales.json

设计要点：
- 固定随机种子 + 固定“模拟今天”，保证每次生成结果一致，评测集可以引用其中的事实。
- 三个演示用户（U1001~U1003）的订单是手工设计的场景订单，覆盖政策版本切换、
  不可退货、延迟补偿、清关超时、签收未收到等关键演示路径；其余用户随机生成。
- 手机号使用 Ofcom 预留给影视作品的虚构号段 07700 900000~900999，不会对应真实用户。
"""
from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "seed"
SEED = 20261215
SIM_TODAY = datetime(2026, 12, 15, 10, 0)  # 模拟“今天”（英国时间）

rng = random.Random(SEED)

# --------------------------------------------------------------------------- 商品
# return_rule: standard=一般 90 天；electronics=按 P-RET-003 版本；hygiene=拆封不可退；personalised=定制不可退
CATEGORY_RULE = {
    "服装鞋包": "standard",
    "家居生活": "standard",
    "电子产品": "electronics",
    "大家电": "electronics",
    "美妆个护": "hygiene",
    "玩具母婴": "standard",
    "运动户外": "standard",
    "定制商品": "personalised",
}

PRODUCTS = [
    # (title, category, price, specs, description)
    ("男士加厚连帽羽绒服", "服装鞋包", 39.99, {"颜色": ["黑色", "藏青", "卡其"], "尺码": ["S", "M", "L", "XL", "XXL"], "材质": "面料 100% 聚酯纤维，填充 90% 白鸭绒"}, "冬季加厚款，可拆卸帽子，适合 -10°C 左右的户外穿着。"),
    ("女士高腰直筒牛仔裤", "服装鞋包", 17.49, {"颜色": ["浅蓝", "深蓝"], "尺码": ["UK6", "UK8", "UK10", "UK12", "UK14"], "材质": "98% 棉，2% 氨纶"}, "微弹面料，九分长度，建议按平时尺码购买。"),
    ("男士轻量跑步鞋", "服装鞋包", 22.99, {"颜色": ["白色", "黑色"], "尺码": ["UK7", "UK8", "UK9", "UK10", "UK11"], "材质": "网面鞋面，EVA 鞋底"}, "透气网面，适合日常慢跑和通勤，偏小半码。"),
    ("羊毛混纺围巾", "服装鞋包", 8.99, {"颜色": ["灰色", "酒红", "格纹"], "材质": "30% 羊毛，70% 腈纶", "尺寸": "180cm × 30cm"}, "柔软保暖，可手洗。"),
    ("大容量通勤双肩包", "服装鞋包", 19.99, {"颜色": ["黑色", "灰色"], "材质": "防泼水牛津布", "容量": "25L，可放 15.6 英寸笔记本"}, "带 USB 充电口外接设计（不含充电宝）。"),
    ("女士针织开衫", "服装鞋包", 14.99, {"颜色": ["米白", "燕麦", "黑色"], "尺码": ["S", "M", "L"], "材质": "60% 棉，40% 腈纶"}, "宽松版型，V 领设计。"),
    ("儿童防水雪地靴", "服装鞋包", 16.49, {"颜色": ["粉色", "蓝色"], "尺码": ["UK10", "UK11", "UK12", "UK13", "UK1"], "材质": "防水 PU 鞋面，加绒内里"}, "魔术贴设计，方便穿脱。"),
    ("加厚珊瑚绒毛毯", "家居生活", 12.99, {"颜色": ["灰色", "奶白"], "尺寸": "150cm × 200cm", "材质": "100% 聚酯纤维"}, "双面加绒，可机洗（30°C）。"),
    ("不锈钢真空保温杯", "家居生活", 9.49, {"容量": "500ml", "材质": "304 不锈钢内胆", "保温时长": "热 12 小时 / 冷 24 小时"}, "防漏杯盖，不可放入洗碗机。"),
    ("可折叠收纳箱 3 件套", "家居生活", 15.99, {"颜色": ["米色", "灰色"], "尺寸": "40cm × 30cm × 25cm（单个）"}, "带盖可叠放，折叠后厚度 5cm。"),
    ("LED 暖光床头灯", "家居生活", 11.99, {"供电": "USB-C 充电，内置 1200mAh 电池", "亮度": "三档调光"}, "触摸开关，适合夜读和起夜。"),
    ("防滑浴室地垫", "家居生活", 7.99, {"尺寸": "50cm × 80cm", "材质": "硅藻泥"}, "吸水速干，背面防滑。"),
    ("厨房硅胶铲勺 8 件套", "家居生活", 13.49, {"材质": "食品级硅胶，耐温 230°C"}, "适合不粘锅使用。"),
    ("遮光窗帘一对", "家居生活", 24.99, {"颜色": ["深灰", "藏青", "米色"], "尺寸": "宽 117cm × 高 137cm（单片）", "遮光率": "约 85%"}, "打孔式安装，不含窗帘杆。"),
    ("香薰加湿器", "家居生活", 18.99, {"容量": "300ml", "供电": "USB 供电"}, "七彩夜灯，定时 1/3/6 小时。"),
    ("主动降噪蓝牙耳机", "电子产品", 29.99, {"蓝牙版本": "5.3", "续航": "单次 6 小时，配合充电盒 30 小时", "降噪": "主动降噪 ANC"}, "支持双设备连接，IPX4 防水。"),
    ("智能运动手表", "电子产品", 34.99, {"屏幕": "1.85 英寸", "续航": "约 7 天", "防水": "IP68"}, "支持心率、血氧和睡眠监测，兼容 iOS 与 Android。"),
    ("20000mAh 快充充电宝", "电子产品", 21.99, {"容量": "20000mAh", "输出": "USB-C PD 22.5W"}, "可带上飞机（74Wh）。"),
    ("65W 氮化镓充电器", "电子产品", 17.99, {"接口": "2 个 USB-C + 1 个 USB-A", "插头": "英标三脚插头"}, "可为笔记本电脑充电。"),
    ("便携蓝牙音箱", "电子产品", 19.49, {"续航": "12 小时", "防水": "IPX7"}, "支持 TWS 双音箱串联。"),
    ("1080P 无线监控摄像头", "电子产品", 23.99, {"分辨率": "1080P", "存储": "支持最大 128GB TF 卡（不含卡）"}, "支持夜视、移动侦测，需 2.4GHz Wi-Fi。"),
    ("机械键盘 87 键", "电子产品", 27.99, {"轴体": "红轴", "连接": "有线 USB-C"}, "RGB 背光，英式布局。"),
    ("负离子吹风机", "电子产品", 25.99, {"功率": "1800W", "插头": "英标三脚插头"}, "三档温度，带冷风档。"),
    ("迷你桌面冰箱", "大家电", 89.99, {"容量": "10L", "功率": "48W"}, "冷暖两用，适合卧室和车载。"),
    ("台式洗碗机", "大家电", 129.99, {"容量": "可放 4 套餐具", "安装": "免安装，需手动加水"}, "六种洗涤程序。"),
    ("哑光口红套装", "美妆个护", 6.99, {"色号": "6 支装", "净含量": "3.5g × 6"}, "卫生类商品，拆封后不可退货。"),
    ("保湿面霜", "美妆个护", 8.49, {"净含量": "50ml", "适用肤质": "干性及混合性"}, "卫生类商品，拆封后不可退货。"),
    ("电动牙刷", "美妆个护", 15.99, {"模式": "5 种清洁模式", "续航": "约 30 天"}, "附 4 个刷头。卫生类商品，拆封后不可退货。"),
    ("一次性化妆棉 200 片", "美妆个护", 3.49, {"规格": "200 片"}, "卫生类商品，拆封后不可退货。"),
    ("儿童益智积木 300 块", "玩具母婴", 14.99, {"适用年龄": "6 岁以上", "材质": "ABS 塑料"}, "含小零件，不适合 3 岁以下儿童。"),
    ("遥控越野车", "玩具母婴", 24.49, {"适用年龄": "8 岁以上", "续航": "约 25 分钟"}, "附两块充电电池。"),
    ("婴儿硅胶围兜 2 件装", "玩具母婴", 5.99, {"材质": "食品级硅胶"}, "可调节扣位。"),
    ("毛绒玩偶抱枕", "玩具母婴", 9.99, {"尺寸": "约 40cm", "材质": "聚酯纤维填充"}, "可机洗。"),
    ("磁力画板", "玩具母婴", 7.49, {"适用年龄": "3 岁以上"}, "附 4 枚印章和一支磁性笔。"),
    ("瑜伽垫 10mm", "运动户外", 12.49, {"尺寸": "183cm × 61cm × 1cm", "材质": "NBR"}, "附收纳绑带。"),
    ("可调节哑铃一对", "运动户外", 39.99, {"重量": "单只 2.5kg 至 10kg 可调"}, "带防滑握把。"),
    ("户外徒步登山杖", "运动户外", 13.99, {"材质": "铝合金", "长度": "65cm 至 135cm 可调"}, "两支装，带减震。"),
    ("自行车 LED 车灯套装", "运动户外", 10.99, {"供电": "USB 充电", "防水": "IPX5"}, "前灯加尾灯。"),
    ("露营折叠椅", "运动户外", 21.49, {"承重": "120kg", "收纳尺寸": "35cm × 15cm × 15cm"}, "带杯架。"),
    ("跳绳 计数款", "运动户外", 6.49, {"长度": "可调，最长 3m"}, "电子计数。"),
    ("刻字不锈钢钥匙扣", "定制商品", 6.99, {"刻字": "最多 12 个字符"}, "定制商品，制作后不可退货（质量问题除外）。"),
    ("定制照片抱枕", "定制商品", 15.99, {"尺寸": "45cm × 45cm", "印刷": "单面印照片"}, "定制商品，制作后不可退货（质量问题除外）。"),
    ("定制宠物名牌", "定制商品", 5.49, {"刻字": "正面名字，背面电话"}, "定制商品，制作后不可退货（质量问题除外）。"),
    ("男士保暖内衣套装", "服装鞋包", 18.99, {"尺码": ["M", "L", "XL"], "材质": "德绒面料"}, "贴身衣物，吊牌完好可退。"),
    ("宠物自动喂食器", "家居生活", 32.99, {"容量": "4L", "供电": "插电 + 电池双供电"}, "可设置每天 4 餐。"),
    ("车载手机支架", "电子产品", 8.99, {"安装": "出风口夹式"}, "兼容 4.7 至 6.9 英寸手机。"),
    ("无线鼠标", "电子产品", 7.99, {"连接": "2.4G 无线 + 蓝牙", "供电": "内置充电电池"}, "静音按键。"),
    ("圣诞树装饰灯串", "家居生活", 9.99, {"长度": "10m，100 颗 LED", "供电": "插电（英标）"}, "8 种灯光模式，室内外两用。"),
    ("儿童保温午餐盒", "玩具母婴", 11.49, {"容量": "750ml", "材质": "304 不锈钢"}, "三格分隔。"),
    ("加热护膝", "运动户外", 19.99, {"供电": "USB 供电", "温度": "三档可调"}, "适合寒冷天气户外活动。"),
]


def make_products() -> list[dict]:
    items = []
    for i, (title, cat, price, specs, desc) in enumerate(PRODUCTS, start=1):
        pid = f"G{600000 + i * 137:06d}"
        stock = rng.choice([0, 3, 12, 48, 150, 500]) if i % 9 else 0  # 少量缺货
        ship_from = "英国本地仓" if i % 5 == 0 else "海外仓直发"
        # 价格历史：用于价格调整场景
        history = [{"date": "2026-07-01", "price_gbp": price, "promo": False}]
        items.append({
            "product_id": pid,
            "title": title,
            "category": cat,
            "price_gbp": price,
            "vat_included": True,
            "specs": specs,
            "description": desc,
            "stock": stock,
            "ship_from": ship_from,
            "return_rule": CATEGORY_RULE[cat],
            "price_history": history,
        })
    return items


# --------------------------------------------------------------------------- 用户
USERS = [
    ("U1001", "陈思远", "Siyuan Chen", "Manchester", "M1 4BT", "12 Portland Street"),
    ("U1002", "Oliver Bennett", "Oliver Bennett", "London", "SE1 7PB", "48 Lower Marsh"),
    ("U1003", "林晓", "Xiao Lin", "Birmingham", "B5 4BU", "7 Hurst Street"),
    ("U1004", "Amelia Hughes", "Amelia Hughes", "Leeds", "LS1 6HD", "21 Briggate"),
    ("U1005", "王浩然", "Haoran Wang", "London", "E14 5AB", "3 Canada Square"),
    ("U1006", "Jack Thompson", "Jack Thompson", "Bristol", "BS1 4DJ", "90 Park Street"),
    ("U1007", "Sophie Turner", "Sophie Turner", "Liverpool", "L1 8JQ", "15 Bold Street"),
    ("U1008", "张雨桐", "Yutong Zhang", "Edinburgh", "EH1 1RE", "102 High Street"),
    ("U1009", "Harry Walker", "Harry Walker", "Glasgow", "G1 3SL", "55 Buchanan Street"),
    ("U1010", "Isla Robinson", "Isla Robinson", "Cardiff", "CF10 1FS", "28 Queen Street"),
    ("U1011", "刘子墨", "Zimo Liu", "Nottingham", "NG1 2DR", "6 Market Street"),
    ("U1012", "Charlie Evans", "Charlie Evans", "Sheffield", "S1 2GH", "40 Fargate"),
    ("U1013", "Grace Wilson", "Grace Wilson", "Newcastle", "NE1 7RU", "17 Grey Street"),
    ("U1014", "赵一鸣", "Yiming Zhao", "Cambridge", "CB2 3QZ", "9 Trinity Street"),
    ("U1015", "Thomas Wright", "Thomas Wright", "Oxford", "OX1 3BD", "33 Cornmarket Street"),
    ("U1016", "Emily Clarke", "Emily Clarke", "Brighton", "BN1 1UF", "11 North Street"),
    ("U1017", "孙佳怡", "Jiayi Sun", "Coventry", "CV1 1GF", "5 Hertford Street"),
    ("U1018", "George Hall", "George Hall", "Southampton", "SO14 7DU", "62 Above Bar Street"),
    ("U1019", "Mia Green", "Mia Green", "Leicester", "LE1 5WW", "24 Gallowtree Gate"),
    ("U1020", "黄子轩", "Zixuan Huang", "York", "YO1 8RA", "14 Stonegate"),
]


def make_users() -> list[dict]:
    users = []
    for i, (uid, name, en, city, pc, street) in enumerate(USERS):
        phone = f"+44 7700 900{100 + i * 37 % 900:03d}"
        users.append({
            "user_id": uid,
            "name": name,
            "name_en": en,
            "email": f"{en.lower().replace(' ', '.')}@example.com",
            "phone": phone,
            "address": {"line1": street, "city": city, "postcode": pc, "country": "United Kingdom"},
            "member_since": f"202{4 + i % 2}-0{1 + i % 9}-1{i % 9}",
            "is_demo": uid in {"U1001", "U1002", "U1003"},
            "first_order_done": True,
        })
    return users


# --------------------------------------------------------------------------- 工具函数
CARRIERS = {
    "Royal Mail": lambda: f"RM{rng.randint(10**8, 10**9 - 1)}GB",
    "Evri": lambda: f"H0{rng.randint(10**13, 10**14 - 1)}",
    "DPD": lambda: f"{rng.randint(10**13, 10**14 - 1)}",
    "Yodel": lambda: f"JD{rng.randint(10**15, 10**16 - 1)}",
}
SHIP_METHODS = {
    "standard": {"name": "标准配送", "fee": 0.0, "days": (6, 15)},
    "express": {"name": "快递配送", "fee": 9.00, "days": (4, 9)},
    "click_collect": {"name": "自提点取件", "fee": 0.0, "days": (6, 10)},
}
STATUS_TEXT = {
    "PENDING_SHIPMENT": "待发货",
    "IN_TRANSIT": "运输中",
    "CUSTOMS_CLEARANCE": "清关中",
    "OUT_FOR_DELIVERY": "派送中",
    "DELIVERED": "已签收",
    "CANCELLED": "已取消",
}


def add_business_days(d: date, n: int) -> date:
    cur, step = d, (1 if n >= 0 else -1)
    n = abs(n)
    while n > 0:
        cur += timedelta(days=step)
        if cur.weekday() < 5:
            n -= 1
    return cur


def business_days_between(a: date, b: date) -> int:
    n, cur = 0, a
    while cur < b:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            n += 1
    return n


def iso(d) -> str:
    return d.isoformat() if isinstance(d, date) and not isinstance(d, datetime) else d.strftime("%Y-%m-%dT%H:%M")


class Builder:
    def __init__(self, products: list[dict], users: list[dict]):
        self.products = {p["title"]: p for p in products}
        self.users = {u["user_id"]: u for u in users}
        self.orders: list[dict] = []
        self.logistics: list[dict] = []
        self.aftersales: list[dict] = []
        self._seq = 0
        self._as_seq = 0

    def order_id(self) -> str:
        self._seq += 1
        return f"PO-086-{(self._seq * 7919 + 3301) % 10**9:09d}{self._seq:02d}"

    def order(self, uid: str, created: datetime, items: list[tuple[str, int, str | None]], method: str = "standard",
              *, deliver_offset_bd: int | None = None, stuck_customs_bd: int | None = None, cancelled: bool = False,
              carrier: str | None = None, scenario: str | None = None, paid_prices: dict | None = None) -> dict:
        """items: (商品标题, 数量, 规格描述)。deliver_offset_bd: 相对下单日的第几个工作日签收（None=按状态推算）。"""
        user = self.users[uid]
        m = SHIP_METHODS[method]
        lines, goods_total = [], 0.0
        for title, qty, spec in items:
            p = self.products[title]
            unit = (paid_prices or {}).get(title, p["price_gbp"])
            lines.append({"product_id": p["product_id"], "title": title, "category": p["category"], "spec": spec,
                          "qty": qty, "unit_price_gbp": unit, "return_rule": p["return_rule"]})
            goods_total += unit * qty
        total = round(goods_total + m["fee"], 2)
        vat = round(total - total / 1.2, 2)
        cdate = created.date()
        est_from = add_business_days(cdate, m["days"][0])
        est_to = add_business_days(cdate, m["days"][1])
        proc_days = rng.randint(1, 3)
        shipped = add_business_days(cdate, proc_days)
        oid = self.order_id()
        today = SIM_TODAY.date()

        delivered, eta = None, None
        status = "PENDING_SHIPMENT"
        if cancelled:
            status = "CANCELLED"
        elif stuck_customs_bd is not None:
            status = "CUSTOMS_CLEARANCE"
            shipped = min(shipped, add_business_days(today, -stuck_customs_bd - 2))
        elif shipped > today:
            status = "PENDING_SHIPMENT"
        else:
            if deliver_offset_bd is None:
                deliver_offset_bd = rng.randint(m["days"][0], m["days"][1]) + (rng.randint(1, 3) if rng.random() < 0.1 else 0)
            dd = add_business_days(cdate, deliver_offset_bd)
            eta = dd
            if dd <= today:
                delivered, status = dd, "DELIVERED"
            else:
                left = business_days_between(today, dd)
                status = "OUT_FOR_DELIVERY" if left <= 1 else ("CUSTOMS_CLEARANCE" if left in (4, 5) else "IN_TRANSIT")

        order = {
            "order_id": oid,
            "user_id": uid,
            "created_at": iso(created),
            "status": status,
            "status_text": STATUS_TEXT[status],
            "items": lines,
            "shipping_method": method,
            "shipping_method_text": m["name"],
            "shipping_fee_gbp": m["fee"],
            "total_gbp": total,
            "vat_gbp": vat,
            "payment_method": rng.choice(["Visa 尾号 4242", "Mastercard 尾号 5454", "PayPal", "Apple Pay"]),
            "est_delivery_from": None if cancelled else iso(est_from),
            "est_delivery_to": None if cancelled else iso(est_to),
            "cancel_note": "发货前已取消，货款已原路退回" if cancelled else None,
            "shipped_at": iso(shipped) if status not in ("PENDING_SHIPMENT", "CANCELLED") else None,
            "delivered_at": iso(delivered) if delivered else None,
            "is_late": bool(delivered and delivered > est_to),
            "ship_to": {"name": user["name_en"], "phone_last4": user["phone"][-4:], "city": user["address"]["city"],
                        "postcode": user["address"]["postcode"]},
            "scenario": scenario,
        }
        self.orders.append(order)
        if order["shipped_at"]:
            self._track(order, carrier, stuck_customs_bd, eta)
            if order["status"] not in ("DELIVERED", "CANCELLED"):
                # 在途订单的状态与最新一条物流轨迹保持一致
                last = self.logistics[-1]["latest"]["desc"]
                order["status"] = {"清关中": "CUSTOMS_CLEARANCE", "派送中": "OUT_FOR_DELIVERY"}.get(last, "IN_TRANSIT")
                order["status_text"] = STATUS_TEXT[order["status"]]
        return order

    def _track(self, order: dict, carrier: str | None, stuck_customs_bd: int | None, eta: date | None) -> None:
        """按“发货 → 出境 → 抵英 → 清关 → 交付承运商 → 派送 → 签收”生成单调递增的物流轨迹。"""
        carrier = carrier or rng.choice(list(CARRIERS))
        today = SIM_TODAY.date()
        shipped = date.fromisoformat(order["shipped_at"])
        hub = "深圳集货仓" if order["items"][0]["category"] == "大家电" else "广州集货仓"
        if stuck_customs_bd is not None:
            arrive = add_business_days(today, -stuck_customs_bd)
            steps = [(shipped, f"卖家已发货，包裹离开{hub}"), (add_business_days(shipped, 1), "包裹已离开始发国"),
                     (arrive, "到达英国（伦敦希思罗机场）"), (arrive, "清关中")]
        else:
            end = eta
            span = max(business_days_between(shipped, end), 4)
            leave = add_business_days(shipped, 1)
            arrive = add_business_days(shipped, max(2, span * 2 // 5))
            clear = add_business_days(arrive, 1 if span < 8 else 2)
            hand = min(add_business_days(clear, 1), end)
            arrive, clear = min(arrive, end), min(clear, end)
            steps = [(shipped, f"卖家已发货，包裹离开{hub}"), (min(leave, end), "包裹已离开始发国"),
                     (arrive, "到达英国（伦敦希思罗机场）"), (arrive, "清关中"), (clear, "清关完成"),
                     (hand, f"已交付英国承运商 {carrier}"), (end, "派送中")]
            if order["delivered_at"]:
                place = "自提点，待取件后视为签收" if order["shipping_method"] == "click_collect" else "前门"
                steps.append((end, f"已签收（放置于{place}）"))
        events, same_day = [], 0
        for k, (d, desc) in enumerate(steps):
            if d > today or (d == today and desc in ("派送中",) and order["status"] not in ("OUT_FOR_DELIVERY", "DELIVERED")):
                continue
            if d == today:
                # 模拟“现在”是今天 10:00：当天的事件只能排在它之前（CP5 之前会生成 10:51 这样的“未来”时间）
                hh, mm = 7 + same_day // 2, 5 + (same_day % 2) * 30
                same_day += 1
            else:
                hh, mm = 7 + k, (k * 17) % 60
            events.append({"ts": f"{d.isoformat()}T{hh:02d}:{mm:02d}", "desc": desc})
        self.logistics.append({
            "order_id": order["order_id"],
            "carrier": carrier,
            "tracking_no": CARRIERS[carrier](),
            "events": events,
            "latest": events[-1] if events else None,
        })

    def aftersale(self, order: dict, kind: str, status: str, created: date, *, reason: str, refund: float | None = None,
                  refund_method: str | None = None, return_fee: float = 0.0, timeline: list[tuple[date, str]] | None = None,
                  items: list[str] | None = None, return_deadline: date | None = None) -> dict:
        self._as_seq += 1
        rec = {
            "aftersale_id": f"AS-{2026}{self._as_seq:05d}",
            "order_id": order["order_id"],
            "user_id": order["user_id"],
            "type": kind,
            "type_text": {"RETURN_REFUND": "退货退款", "REFUND_ONLY": "仅退款", "PRICE_ADJUST": "价格调整",
                          "LATE_COMPENSATION": "延迟到货补偿", "NOT_RECEIVED": "签收未收到调查"}[kind],
            "status": status,
            "status_text": {"AWAITING_RETURN": "待寄回", "RETURN_IN_TRANSIT": "已寄回待质检", "REFUNDING": "退款处理中",
                            "REFUNDED": "已退款", "REJECTED": "已驳回", "EXPIRED": "超时未寄回", "ISSUED": "已发放",
                            "UNDER_REVIEW": "人工审核中"}[status],
            "items": items or [order["items"][0]["title"]],
            "reason": reason,
            "created_at": created.isoformat(),
            "return_ship_by": return_deadline.isoformat() if return_deadline else None,
            "refund_gbp": refund,
            "refund_method": refund_method,
            "return_shipping_fee_deducted_gbp": return_fee,
            "timeline": [{"date": d.isoformat(), "desc": t} for d, t in (timeline or [])],
        }
        self.aftersales.append(rec)
        return rec


def dt(y, m, d, h=14, mi=20) -> datetime:
    return datetime(y, m, d, h, mi)


def build_scenarios(b: Builder) -> None:
    D = date
    # ---------------- U1001 陈思远：政策版本切换 + 价格调整 + 延迟补偿 + 在途
    o = b.order("U1001", dt(2026, 10, 25), [("主动降噪蓝牙耳机", 1, "黑色")], deliver_offset_bd=8,
                scenario="电子产品，10 月 25 日下单，适用 P-RET-003 v1（60 天），可退至 2026-12-24")
    o = b.order("U1001", dt(2026, 11, 10), [("智能运动手表", 1, "黑色表带")], deliver_offset_bd=9,
                scenario="电子产品，11 月 10 日下单，适用 P-RET-003 v2（45 天），可退至 2026-12-25")
    o = b.order("U1001", dt(2026, 12, 8), [("男士加厚连帽羽绒服", 1, "藏青 / L")],
                deliver_offset_bd=12, scenario="在途订单，用于物流查询")
    o = b.order("U1001", dt(2026, 11, 20), [("遮光窗帘一对", 1, "深灰")], deliver_offset_bd=7,
                paid_prices={"遮光窗帘一对": 24.99},
                scenario="下单后商品降价至 £19.99，适用 P-PRC-001 v1（30 天），可申请差价至 2026-12-20")
    b.products["遮光窗帘一对"]["price_history"].append({"date": "2026-12-10", "price_gbp": 19.99, "promo": False})
    b.products["遮光窗帘一对"]["price_gbp"] = 19.99
    o = b.order("U1001", dt(2026, 11, 2), [("加厚珊瑚绒毛毯", 2, "灰色"), ("LED 暖光床头灯", 1, None)],
                deliver_offset_bd=18, carrier="Evri", scenario="延迟到货（最晚预计 11 月 23 日，实际 11 月 26 日），已自动发放 £5 补偿")
    b.aftersale(o, "LATE_COMPENSATION", "ISSUED", D(2026, 11, 25), reason="超过最晚预计送达日仍未送达",
                refund=5.0, refund_method="Temu 余额",
                timeline=[(D(2026, 11, 25), "系统判定延迟，自动发放 £5 余额")])

    # ---------------- U1002 Oliver Bennett：不可退货 + 超过 90 天 + 待寄回 + 签收未收到
    b.order("U1002", dt(2026, 11, 28), [("哑光口红套装", 1, "6 支装")], deliver_offset_bd=7,
            scenario="卫生类商品，用户表示已拆封，不可退货")
    b.order("U1002", dt(2026, 11, 15), [("刻字不锈钢钥匙扣", 2, "刻字：OLIVER")], deliver_offset_bd=10,
            scenario="定制商品，不可退货（质量问题除外）")
    b.order("U1002", dt(2026, 8, 10), [("女士高腰直筒牛仔裤", 1, "深蓝 / UK10")], deliver_offset_bd=9,
            scenario="8 月 10 日下单，90 天自愿退货已于 2026-11-08 截止")
    o = b.order("U1002", dt(2026, 11, 18), [("男士轻量跑步鞋", 1, "白色 / UK9")], deliver_offset_bd=8,
                scenario="退货申请已提交，待寄回，须于 2026-12-23 前寄出")
    b.aftersale(o, "RETURN_REFUND", "AWAITING_RETURN", D(2026, 12, 9), reason="尺码偏小", refund=22.99,
                refund_method="原路退回", return_deadline=D(2026, 12, 23),
                timeline=[(D(2026, 12, 9), "用户提交退货申请"), (D(2026, 12, 9), "系统生成免费退货标签（本订单首次退货）")])
    o = b.order("U1002", dt(2026, 11, 26), [("便携蓝牙音箱", 1, "黑色")], deliver_offset_bd=10, carrier="Royal Mail",
                scenario="物流显示已签收但用户未收到，需转人工调查")

    # ---------------- U1003 林晓：同单两次退货 + 退款中 + 质量问题 + 清关超时 + 快递 + 已取消
    o = b.order("U1003", dt(2026, 10, 30), [("女士针织开衫", 1, "米白 / M"), ("羊毛混纺围巾", 1, "格纹"),
                                            ("男士保暖内衣套装", 1, "L")], deliver_offset_bd=9,
                scenario="同一订单两次退货：第一次免运费，第二次扣 £2.50")
    b.aftersale(o, "RETURN_REFUND", "REFUNDED", D(2026, 11, 16), reason="颜色与预期不符", refund=14.99,
                refund_method="原路退回", items=["女士针织开衫"],
                timeline=[(D(2026, 11, 16), "提交退货申请（首次退货，免运费）"), (D(2026, 11, 19), "已寄回"),
                          (D(2026, 11, 27), "质检通过，退款 £14.99 已原路退回")])
    b.aftersale(o, "RETURN_REFUND", "REFUNDING", D(2026, 12, 1), reason="不喜欢", refund=6.49,
                refund_method="原路退回", return_fee=2.50, items=["羊毛混纺围巾"],
                timeline=[(D(2026, 12, 1), "提交退货申请（本订单第二次退货，收取 £2.50 运费）"),
                          (D(2026, 12, 3), "已寄回"), (D(2026, 12, 8), "质检通过，退款 £6.49（£8.99 扣除 £2.50）处理中")])
    o = b.order("U1003", dt(2026, 11, 20), [("负离子吹风机", 1, None)], deliver_offset_bd=7,
                scenario="收货 20 天内出现故障，适用 CRA 30 天短期拒收权，需人工审核")
    b.aftersale(o, "REFUND_ONLY", "UNDER_REVIEW", D(2026, 12, 12), reason="使用一周后无法开机（质量问题）",
                timeline=[(D(2026, 12, 12), "用户上传故障视频，提交质量问题申请"), (D(2026, 12, 12), "转售后专员审核")])
    b.order("U1003", dt(2026, 11, 24), [("可调节哑铃一对", 1, None)], stuck_customs_bd=7,
            scenario="清关中已 7 个工作日，超过 5 个工作日阈值，应转人工")
    b.order("U1003", dt(2026, 12, 9), [("迷你桌面冰箱", 1, None)], method="express", deliver_offset_bd=7,
            scenario="快递配送 £9.00，4 至 9 个工作日")
    b.order("U1003", dt(2026, 12, 11), [("儿童益智积木 300 块", 1, None)], cancelled=True,
            scenario="发货前已取消，已原路退款")


def build_random(b: Builder, n_orders: int) -> None:
    titles = list(b.products)
    uids = [u for u in b.users if not b.users[u]["is_demo"]]
    start = datetime(2026, 8, 1)
    span = (SIM_TODAY - timedelta(days=1) - start).days
    for _ in range(n_orders):
        uid = rng.choice(uids)
        created = start + timedelta(days=rng.randint(0, span), hours=rng.randint(7, 22), minutes=rng.randint(0, 59))
        picks = rng.sample(titles, k=rng.choice([1, 1, 1, 2, 2, 3]))
        items = []
        for t in picks:
            sp = b.products[t]["specs"]
            spec = " / ".join(v[0] if isinstance(v, list) else None for v in sp.values() if isinstance(v, list)) or None
            items.append((t, rng.choice([1, 1, 1, 2]), spec))
        method = rng.choices(["standard", "express", "click_collect"], [80, 10, 10])[0]
        o = b.order(uid, created, items, method=method, cancelled=rng.random() < 0.04)
        # 少量随机售后
        if o["status"] == "DELIVERED" and rng.random() < 0.2:
            dlv = date.fromisoformat(o["delivered_at"])
            c = dlv + timedelta(days=rng.randint(1, 10))
            if c <= SIM_TODAY.date():
                st = rng.choice(["REFUNDED", "REFUNDING", "RETURN_IN_TRANSIT", "EXPIRED"])
                first = o["items"][0]
                b.aftersale(o, "RETURN_REFUND", st, c, reason=rng.choice(["尺码不合适", "不喜欢", "与图片有色差"]),
                            refund=round(first["unit_price_gbp"], 2), refund_method="原路退回",
                            return_deadline=c + timedelta(days=14),
                            timeline=[(c, "提交退货申请（首次退货，免运费）")])
        if o["is_late"] and o["status"] == "DELIVERED":
            b.aftersale(o, "LATE_COMPENSATION", "ISSUED", date.fromisoformat(o["est_delivery_to"]) + timedelta(days=2),
                        reason="超过最晚预计送达日仍未送达", refund=5.0, refund_method="Temu 余额",
                        timeline=[(date.fromisoformat(o["est_delivery_to"]) + timedelta(days=2), "系统判定延迟，自动发放 £5 余额")])


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    products = make_products()
    users = make_users()
    b = Builder(products, users)
    build_scenarios(b)
    build_random(b, 80 - len(b.orders))
    meta = {"sim_today": SIM_TODAY.isoformat(), "seed": SEED, "currency": "GBP", "market": "Temu 英国站（模拟）",
            "counts": {"users": len(users), "products": len(products), "orders": len(b.orders),
                       "logistics": len(b.logistics), "aftersales": len(b.aftersales)}}
    for name, data in [("users", users), ("products", list(b.products.values())), ("orders", b.orders),
                       ("logistics", b.logistics), ("aftersales", b.aftersales), ("meta", meta)]:
        (OUT / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
