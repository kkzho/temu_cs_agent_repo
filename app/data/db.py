"""SQLite 存储：模拟业务库（只读）+ 会话、消息、审计、核验记录。

生产环境中业务库是领域服务 API 或只读副本，审计进 ClickHouse；Demo 用一个 SQLite 文件代替，
表结构对齐设计文档 7.1 节，换存储时只需替换这一层。

连接规则（v1.0.1 起）：一条 sqlite3 连接只在创建它的线程里用。业务代码拿到的是 Database，
用法和 sqlite3.Connection 一样，内部给每个线程各开一条连接。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from pathlib import Path

from app.config import Settings
from app.knowledge.registry import PolicyRegistry

SCHEMA = """
-- ---------------- 业务库（只读，由 data/seed 导入）
CREATE TABLE IF NOT EXISTS users (
  user_id TEXT PRIMARY KEY, name TEXT, name_en TEXT, email TEXT, phone TEXT, address_json TEXT, is_demo INTEGER);
CREATE TABLE IF NOT EXISTS products (
  product_id TEXT PRIMARY KEY, title TEXT, category TEXT, price_gbp REAL, specs_json TEXT, description TEXT,
  stock INTEGER, ship_from TEXT, return_rule TEXT, price_history_json TEXT);
CREATE TABLE IF NOT EXISTS orders (
  order_id TEXT PRIMARY KEY, user_id TEXT, created_at TEXT, status TEXT, status_text TEXT, shipping_method TEXT,
  shipping_method_text TEXT, shipping_fee_gbp REAL, total_gbp REAL, vat_gbp REAL, payment_method TEXT,
  est_delivery_from TEXT, est_delivery_to TEXT, shipped_at TEXT, delivered_at TEXT, is_late INTEGER,
  cancel_note TEXT, phone_last4 TEXT, ship_city TEXT, ship_postcode TEXT);
CREATE TABLE IF NOT EXISTS order_items (
  order_id TEXT, line_no INTEGER, product_id TEXT, title TEXT, category TEXT, spec TEXT, qty INTEGER,
  unit_price_gbp REAL, return_rule TEXT, PRIMARY KEY (order_id, line_no));
CREATE TABLE IF NOT EXISTS logistics (
  order_id TEXT PRIMARY KEY, carrier TEXT, tracking_no TEXT, events_json TEXT);
CREATE TABLE IF NOT EXISTS aftersales (
  aftersale_id TEXT PRIMARY KEY, order_id TEXT, user_id TEXT, type TEXT, type_text TEXT, status TEXT,
  status_text TEXT, items_json TEXT, reason TEXT, created_at TEXT, return_ship_by TEXT, refund_gbp REAL,
  refund_method TEXT, return_shipping_fee_deducted_gbp REAL, timeline_json TEXT);
CREATE TABLE IF NOT EXISTS policy (
  id TEXT, version TEXT, title TEXT, effective_from TEXT, effective_to TEXT, scope_json TEXT, authority TEXT,
  status TEXT, PRIMARY KEY (id, version));

-- ---------------- 运行时数据
CREATE TABLE IF NOT EXISTS session (
  id TEXT PRIMARY KEY, user_id TEXT, channel TEXT, trust_level TEXT, started_at TEXT, last_active_at TEXT,
  status TEXT, handoff_reason TEXT);
CREATE TABLE IF NOT EXISTS message (
  id TEXT PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, template_id TEXT, model TEXT,
  prompt_version TEXT, guard_result TEXT, audit_ref TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS audit_trace (
  trace_id TEXT PRIMARY KEY, session_id TEXT, message_id TEXT, created_at TEXT, user_input TEXT,
  intents TEXT, retrieval TEXT, tool_calls TEXT, llm_calls TEXT, candidate_answer TEXT, guard_scores TEXT,
  final_answer TEXT, final_action TEXT, latency_ms INTEGER, spans TEXT);
CREATE TABLE IF NOT EXISTS verification (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, user_id TEXT, order_id TEXT, method TEXT, result TEXT,
  attempts INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id);
CREATE INDEX IF NOT EXISTS idx_aftersales_order ON aftersales(order_id);
CREATE INDEX IF NOT EXISTS idx_trace_session ON audit_trace(session_id);
CREATE INDEX IF NOT EXISTS idx_verification_order ON verification(order_id, created_at);
"""

_lock = threading.Lock()


def connect(path: Path) -> sqlite3.Connection:
    """打开一条连接。保留 sqlite3 默认的线程检查：跨线程使用会立刻报错，而不是悄悄返回错的数据。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


class Database:
    """每个线程一条独立连接，接口和 sqlite3.Connection 保持一致（execute / executemany / with）。

    为什么：FastAPI 的同步接口跑在线程池里。v1.0 全进程共用一条连接，两个线程同时执行同一句 SQL 时，
    会共用同一个预编译语句，参数和结果互相覆盖。16 个账号并发访问时出现过“A 登录、查到 B 的订单”。
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._local = threading.local()

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._local.conn = connect(self.path)
        return c

    def execute(self, sql: str, params=()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    def executemany(self, sql: str, rows) -> sqlite3.Cursor:
        return self.conn.executemany(sql, rows)

    def executescript(self, sql: str) -> sqlite3.Cursor:
        return self.conn.executescript(sql)

    def commit(self) -> None:
        self.conn.commit()

    def __enter__(self) -> Database:
        self.conn.__enter__()
        return self

    def __exit__(self, *exc) -> bool | None:
        return self.conn.__exit__(*exc)


def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False)


def load_seed(conn: sqlite3.Connection | Database, s: Settings) -> dict[str, int]:
    """清空业务表并从 data/seed 重新导入。运行时表（会话、审计）不受影响。"""
    seed = lambda n: json.loads((s.seed_dir / f"{n}.json").read_text(encoding="utf-8"))  # noqa: E731
    with _lock, conn:
        conn.executescript(SCHEMA)
        for t in ("users", "products", "orders", "order_items", "logistics", "aftersales", "policy"):
            conn.execute(f"DELETE FROM {t}")
        users, products, orders = seed("users"), seed("products"), seed("orders")
        logistics, aftersales = seed("logistics"), seed("aftersales")
        conn.executemany("INSERT INTO users VALUES (?,?,?,?,?,?,?)", [
            (u["user_id"], u["name"], u["name_en"], u["email"], u["phone"], _j(u["address"]), int(u["is_demo"]))
            for u in users])
        conn.executemany("INSERT INTO products VALUES (?,?,?,?,?,?,?,?,?,?)", [
            (p["product_id"], p["title"], p["category"], p["price_gbp"], _j(p["specs"]), p["description"],
             p["stock"], p["ship_from"], p["return_rule"], _j(p["price_history"])) for p in products])
        conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            (o["order_id"], o["user_id"], o["created_at"], o["status"], o["status_text"], o["shipping_method"],
             o["shipping_method_text"], o["shipping_fee_gbp"], o["total_gbp"], o["vat_gbp"], o["payment_method"],
             o["est_delivery_from"], o["est_delivery_to"], o["shipped_at"], o["delivered_at"], int(o["is_late"]),
             o["cancel_note"], o["ship_to"]["phone_last4"], o["ship_to"]["city"], o["ship_to"]["postcode"])
            for o in orders])
        conn.executemany("INSERT INTO order_items VALUES (?,?,?,?,?,?,?,?,?)", [
            (o["order_id"], i, it["product_id"], it["title"], it["category"], it["spec"], it["qty"],
             it["unit_price_gbp"], it["return_rule"]) for o in orders for i, it in enumerate(o["items"], 1)])
        conn.executemany("INSERT INTO logistics VALUES (?,?,?,?)", [
            (l["order_id"], l["carrier"], l["tracking_no"], _j(l["events"])) for l in logistics])
        conn.executemany("INSERT INTO aftersales VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            (a["aftersale_id"], a["order_id"], a["user_id"], a["type"], a["type_text"], a["status"],
             a["status_text"], _j(a["items"]), a["reason"], a["created_at"], a["return_ship_by"], a["refund_gbp"],
             a["refund_method"], a["return_shipping_fee_deducted_gbp"], _j(a["timeline"])) for a in aftersales])
        reg = PolicyRegistry(s.policy_dir)
        conn.executemany("INSERT INTO policy VALUES (?,?,?,?,?,?,?,?)", [
            (p.policy_id, p.version, p.title, p.effective_from.isoformat(),
             p.effective_to.isoformat() if p.effective_to else None, _j(p.scope), p.authority, "published")
            for p in reg.policies])
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("users", "products", "orders", "order_items", "logistics", "aftersales", "policy")}


def seed_fingerprint(s: Settings) -> str:
    """种子数据和政策文件的指纹。文件一变（比如 CP6 修正了物流事件时间），下次启动自动重新导入。"""
    h = hashlib.sha256()
    for f in sorted([*s.seed_dir.glob("*.json"), *s.policy_dir.glob("*.md")]):
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:16]


def ensure_db(s: Settings) -> Database:
    conn = Database(s.db_path)
    conn.executescript(SCHEMA)
    fp = seed_fingerprint(s)
    row = conn.execute("SELECT v FROM meta WHERE k='seed'").fetchone()
    if conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0 or row is None or row["v"] != fp:
        load_seed(conn, s)
        with conn:
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('seed', ?)", (fp,))
    return conn
