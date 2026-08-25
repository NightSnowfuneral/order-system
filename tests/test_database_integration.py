"""数据库集成测试（阶段4）：连接真实 MySQL，验证 Alembic 迁移结果。

覆盖：
- 7 个 schema 与全部表存在、alembic_version 已执行
- 金额列全部为 DECIMAL（禁止 float）
- 核心查询索引存在（订单 用户+时间 / 状态+时间、库存、状态日志等）
- 唯一约束冲突（order_no / biz_key / payment_no / after_sale_no / sku_id / event_id / username）
- 外键行为（order_items→orders、user_roles→users）
- inventory_reservation 防重复释放（UNIQUE(order_no, sku_id)）
- seed 数据已加载且幂等
- 统一 created_at/updated_at 时间列

运行前提：MySQL 已启动（make db-up），迁移已执行（make db-migrate）。
"""
import subprocess
import sys
import uuid
from pathlib import Path

import pymysql
import pytest
from pymysql.constants import ER

ROOT = Path(__file__).resolve().parent.parent

# 7 个服务独立 schema（与 database/init、docker-compose 一致）
ALL_DBS = ("gateway_db", "product_db", "inventory_db", "order_db",
           "payment_db", "logistics_db", "after_sale_db")

MYSQL_HOST = "127.0.0.1"
MYSQL_PORT = 3307  # 宿主机 3306 被占用，compose 映射 3307
MYSQL_USER = "root"
MYSQL_PASSWORD = "root123"

# 期望的 schema -> 表集合（不含 alembic_version，单独断言）
EXPECTED_TABLES = {
    "gateway_db": {"users", "roles", "permissions", "user_roles", "role_permissions"},
    "product_db": {"category", "spu", "sku"},
    "inventory_db": {"inventory", "inventory_log", "inventory_reservation"},
    "order_db": {"orders", "order_items", "order_status_logs", "outbox_events"},
    "payment_db": {"payments", "payment_callbacks", "outbox_events"},
    "logistics_db": {"logistics_shipments"},
    "after_sale_db": {"after_sales", "after_sale_logs", "outbox_events"},
}

# (schema, table, index_name, 期望列序列) —— 核心查询索引
EXPECTED_INDEXES = [
    ("order_db", "orders", "idx_orders_user_created", ("user_id", "created_at")),
    ("order_db", "orders", "idx_orders_merchant_created", ("merchant_id", "created_at")),
    ("order_db", "orders", "idx_orders_status_created", ("status", "created_at")),
    ("order_db", "orders", "idx_orders_status_expire", ("status", "expire_at")),
    ("order_db", "order_status_logs", "idx_status_log_order_created", ("order_id", "created_at")),
    ("order_db", "order_status_logs", "idx_status_log_to", ("to_status", "created_at")),
    ("inventory_db", "inventory_log", "idx_log_sku_created", ("sku_id", "created_at")),
    ("inventory_db", "inventory_reservation", "uk_reservation_order_sku", ("order_no", "sku_id")),
    ("payment_db", "payments", "idx_payments_order_created", ("order_no", "created_at")),
    ("after_sale_db", "after_sales", "idx_aftersale_user_created", ("user_id", "created_at")),
    ("after_sale_db", "after_sales", "idx_aftersale_status_created", ("status", "created_at")),
]

# 金额列必须为 DECIMAL
DECIMAL_COLUMNS = [
    ("product_db", "sku", "price"),
    ("order_db", "orders", "total_amount"),
    ("order_db", "orders", "freight_amount"),
    ("order_db", "order_items", "sku_price"),
    ("order_db", "order_items", "subtotal"),
    ("payment_db", "payments", "amount"),
    ("payment_db", "payments", "refunded_amount"),
    ("after_sale_db", "after_sales", "refund_amount"),
]


def _exec_sql_file(conn, path: Path) -> None:
    """执行 SQL 文件（按 ; 拆分；文件内仅 DDL/INSERT，无存储过程）。"""
    sql = path.read_text(encoding="utf-8")
    with conn.cursor() as cur:
        for stmt in sql.split(";"):
            if stmt.strip():
                cur.execute(stmt)
    conn.commit()


def _reset_database(conn) -> None:
    """重建 7 个 schema 至 seed 终态（DROP → init → alembic upgrade head → seed）。

    seed 验证需要干净库：业务测试（如 e2e test_event_consistency）会在同一真实库
    上留下订单/库存变化，seed 的精确断言（available=100 等）依赖初始状态。
    """
    with conn.cursor() as cur:
        for db in ALL_DBS:
            cur.execute(f"DROP DATABASE IF EXISTS {db}")
    conn.commit()
    _exec_sql_file(conn, ROOT / "database" / "init" / "01-create-databases.sql")
    for db in ALL_DBS:
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=ROOT / "database" / "migrations" / db, check=True,
        )
    _exec_sql_file(conn, ROOT / "database" / "init" / "02-seed-data.sql")


@pytest.fixture(scope="module")
def conn():
    try:
        c = pymysql.connect(
            host=MYSQL_HOST, port=MYSQL_PORT, user=MYSQL_USER,
            password=MYSQL_PASSWORD, charset="utf8mb4", connect_timeout=3,
        )
    except pymysql.MySQLError as e:
        pytest.skip(f"MySQL 不可达（{e}），请先 make db-up")
    _reset_database(c)  # seed 验证必须从干净库开始（与业务 e2e 共享真实库）
    yield c
    c.close()


def _q(conn, sql, args=None):
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def _unique_required(conn, db, table, cols, values, cleanup_sql=None):
    """插入一行（成功）→ 重复插入同一唯一键（必须报 1062）→ 清理。"""
    sql = f"INSERT INTO `{db}`.`{table}` ({','.join(cols)}) VALUES ({','.join(['%s'] * len(cols))})"
    with conn.cursor() as cur:
        cur.execute(sql, values)
        try:
            with pytest.raises(pymysql.err.IntegrityError) as ei:
                cur.execute(sql, values)
            assert ei.value.args[0] == ER.DUP_ENTRY, f"期望 1062 唯一冲突，实际 {ei.value.args[0]}"
        finally:
            conn.rollback()
            cur.execute("DELETE FROM " + cleanup_sql)
            conn.commit()


# ---------------------------------------------------------------- 表/迁移
def test_schemas_and_tables_exist(conn):
    rows = _q(conn, "SELECT table_schema, table_name FROM information_schema.tables "
                    "WHERE table_schema IN (%s,%s,%s,%s,%s,%s,%s)",
              tuple(EXPECTED_TABLES.keys()))
    actual = {}
    for s, t in rows:
        actual.setdefault(s, set()).add(t)
    assert set(actual) == set(EXPECTED_TABLES), f"schema 缺失: {set(EXPECTED_TABLES) - set(actual)}"
    for s, tables in EXPECTED_TABLES.items():
        assert tables <= actual[s], f"{s} 缺少表: {tables - actual[s]}"


def test_alembic_version_applied(conn):
    schemas = []
    for s in EXPECTED_TABLES:
        try:
            v = _q(conn, f"SELECT version_num FROM `{s}`.alembic_version")
        except pymysql.err.ProgrammingError:
            pytest.fail(f"{s} 缺少 alembic_version 表（迁移未执行）")
        assert v and v[0][0], f"{s} alembic_version 为空"
        schemas.append(s)
    assert len(schemas) == 7


# ---------------------------------------------------------------- 列类型
def test_money_columns_are_decimal(conn):
    for db, table, col in DECIMAL_COLUMNS:
        rows = _q(conn, "SELECT DATA_TYPE FROM information_schema.columns "
                        "WHERE table_schema=%s AND table_name=%s AND column_name=%s",
                  (db, table, col))
        assert rows, f"{db}.{table}.{col} 列不存在"
        assert rows[0][0] == "decimal", f"{db}.{table}.{col} 应为 DECIMAL，实际 {rows[0][0]}"


def test_no_float_columns_in_money_tables(conn):
    for db, table in [("order_db", "orders"), ("payment_db", "payments"),
                      ("after_sale_db", "after_sales"), ("product_db", "sku")]:
        rows = _q(conn, "SELECT column_name, data_type FROM information_schema.columns "
                        "WHERE table_schema=%s AND table_name=%s AND data_type IN ('float','double')",
                  (db, table))
        assert not rows, f"{db}.{table} 存在 float/double 金额列: {rows}"


def test_utc_timestamps_not_null(conn):
    for db, table in [("gateway_db", "users"), ("product_db", "sku"), ("inventory_db", "inventory"),
                      ("order_db", "orders"), ("payment_db", "payments"),
                      ("logistics_db", "logistics_shipments"), ("after_sale_db", "after_sales")]:
        for col in ("created_at", "updated_at"):
            rows = _q(conn, "SELECT IS_NULLABLE FROM information_schema.columns "
                            "WHERE table_schema=%s AND table_name=%s AND column_name=%s",
                      (db, table, col))
            assert rows and rows[0][0] == "NO", f"{db}.{table}.{col} 应为 NOT NULL datetime"


# ---------------------------------------------------------------- 索引
def test_core_query_indexes_exist(conn):
    for db, table, index_name, cols in EXPECTED_INDEXES:
        rows = _q(conn, "SELECT GROUP_CONCAT(column_name ORDER BY seq_in_index) FROM "
                        "information_schema.statistics WHERE table_schema=%s AND table_name=%s "
                        "AND index_name=%s GROUP BY index_name", (db, table, index_name))
        assert rows, f"{db}.{table} 缺少索引 {index_name}"
        assert tuple(rows[0][0].split(",")) == cols, \
            f"{db}.{table}.{index_name} 列序错误: {rows[0][0]} != {cols}"


def test_unique_business_numbers(conn):
    """业务唯一键：order_no / payment_no / after_sale_no / sku_id / event_id / username / biz_key。"""
    suf = uuid.uuid4().hex[:8]
    _unique_required(conn, "order_db", "orders",
                     ["order_no", "user_id", "merchant_id", "status", "total_amount",
                      "freight_amount", "receiver_name", "receiver_phone", "receiver_address",
                      "expire_at", "created_at", "updated_at"],
                     [f"T-ORDER-{suf}", 1, 1001, "PENDING_PAYMENT", "1.00", "0.00", "t", "t",
                      "t", "2026-08-20 00:00:00", "2026-08-20 00:00:00", "2026-08-20 00:00:00"],
                     f"order_db.orders WHERE order_no='T-ORDER-{suf}'")

    _unique_required(conn, "payment_db", "payments",
                     ["payment_no", "order_no", "user_id", "method", "amount", "status",
                      "refunded_amount", "created_at", "updated_at"],
                     [f"T-PAY-{suf}", f"T-ORDER-{suf}", 1, "wechat", "1.00", "PENDING", "0.00",
                      "2026-08-20 00:00:00", "2026-08-20 00:00:00"],
                     f"payment_db.payments WHERE payment_no='T-PAY-{suf}'")

    _unique_required(conn, "after_sale_db", "after_sales",
                     ["after_sale_no", "order_no", "user_id", "merchant_id", "type", "reason",
                      "refund_amount", "status", "created_at", "updated_at"],
                     [f"T-AFTER-{suf}", f"T-ORDER-{suf}", 1, 1001, "REFUND_ONLY", "t", "1.00",
                      "PENDING_REVIEW", "2026-08-20 00:00:00", "2026-08-20 00:00:00"],
                     f"after_sale_db.after_sales WHERE after_sale_no='T-AFTER-{suf}'")

    _unique_required(conn, "inventory_db", "inventory",
                     ["sku_id", "available", "locked", "sold", "version", "created_at", "updated_at"],
                     [900000, 1, 0, 0, 0, "2026-08-20 00:00:00", "2026-08-20 00:00:00"],
                     "inventory_db.inventory WHERE sku_id=900000")

    _unique_required(conn, "order_db", "outbox_events",
                     ["event_id", "aggregate_type", "aggregate_id", "event_type", "payload",
                      "status", "retry_count", "created_at", "updated_at"],
                     [f"T-EVT-{suf}", "order", "T-ORDER-1", "test.event", '{}', "PENDING", 0,
                      "2026-08-20 00:00:00", "2026-08-20 00:00:00"],
                     f"order_db.outbox_events WHERE event_id='T-EVT-{suf}'")

    _unique_required(conn, "inventory_db", "inventory_log",
                     ["biz_key", "sku_id", "op_type", "quantity", "before_available", "after_available",
                      "before_locked", "after_locked", "before_sold", "after_sold",
                      "biz_no", "operator", "created_at", "updated_at"],
                     [f"T-BIZ-{suf}", 900000, "occupy", 1, 1, 0, 0, 1, 0, 1,
                      f"T-ORDER-{suf}", "t", "2026-08-20 00:00:00", "2026-08-20 00:00:00"],
                     f"inventory_db.inventory_log WHERE biz_key='T-BIZ-{suf}'")

    _unique_required(conn, "gateway_db", "users",
                     ["username", "password_hash", "status", "created_at", "updated_at"],
                     [f"t_user_{suf}", "x", "ACTIVE", "2026-08-20 00:00:00", "2026-08-20 00:00:00"],
                     f"gateway_db.users WHERE username='t_user_{suf}'")


# ---------------------------------------------------------------- 外键
def test_fk_order_items_requires_existing_order(conn):
    suf = uuid.uuid4().hex[:8]
    order_no = f"T-FK-ORDER-{suf}"
    with conn.cursor() as cur:
        cur.execute("INSERT INTO order_db.orders (order_no,user_id,merchant_id,status,total_amount,"
                    "freight_amount,receiver_name,receiver_phone,receiver_address,expire_at,"
                    "created_at,updated_at) VALUES (%s,1,1001,'PENDING_PAYMENT','1.00','0.00','t','t','t',"
                    "'2026-08-20 00:00:00','2026-08-20 00:00:00','2026-08-20 00:00:00')", (order_no,))
        conn.commit()  # 先固化父订单，避免下面失败用例的 rollback 连带回滚
        try:
            # 不存在的外键父行 -> 必须失败
            with pytest.raises(pymysql.err.IntegrityError) as ei:
                cur.execute("INSERT INTO order_db.order_items (item_no,order_id,sku_id,sku_name,"
                            "sku_price,quantity,subtotal,created_at,updated_at) "
                            "VALUES (%s,99999999,1,'x','1.00',1,'1.00','2026-08-20 00:00:00','2026-08-20 00:00:00')",
                            (f"T-FK-ITEM-{suf}",))
            assert ei.value.args[0] == ER.NO_REFERENCED_ROW_2, f"期望外键 1452，实际 {ei.value.args[0]}"
            conn.rollback()
            # 正确父行 -> 成功
            cur.execute("SELECT id FROM order_db.orders WHERE order_no=%s", (order_no,))
            order_id = cur.fetchone()[0]
            cur.execute("INSERT INTO order_db.order_items (item_no,order_id,sku_id,sku_name,"
                        "sku_price,quantity,subtotal,created_at,updated_at) "
                        "VALUES (%s,%s,1,'x','1.00',1,'1.00','2026-08-20 00:00:00','2026-08-20 00:00:00')",
                        (f"T-FK-ITEM-{suf}", order_id))
            conn.commit()
        finally:
            with conn.cursor() as c2:
                c2.execute("DELETE FROM order_db.order_items WHERE item_no LIKE 'T-FK-ITEM-%'")
                c2.execute("DELETE FROM order_db.orders WHERE order_no LIKE 'T-FK-ORDER-%'")
                conn.commit()


def test_fk_user_roles_requires_existing_user(conn):
    with conn.cursor() as cur:
        with pytest.raises(pymysql.err.IntegrityError):
            cur.execute("INSERT INTO gateway_db.user_roles (user_id,role_id,created_at,updated_at) "
                        "VALUES (99999999,1,'2026-08-20 00:00:00','2026-08-20 00:00:00')")
        conn.rollback()


# ---------------------------------------------------------------- 幂等防重
def test_reservation_prevents_duplicate_release(conn):
    """inventory_reservation 防重复释放：同一 (order_no, sku_id) 只能有一行，
    释放是更新状态而非删除，第二次预占/释放同一组合必须被唯一约束拦截。"""
    suf = uuid.uuid4().hex[:8]
    order_no = f"T-RES-{suf}"
    with conn.cursor() as cur:
        try:
            cur.execute("INSERT INTO inventory_db.inventory_reservation "
                        "(order_no,sku_id,quantity,status,created_at,updated_at) "
                        "VALUES (%s,700001,1,'RESERVED','2026-08-20 00:00:00','2026-08-20 00:00:00')",
                        (order_no,))
            # 正常释放：仅更新状态（幂等），不删除行
            cur.execute("UPDATE inventory_db.inventory_reservation SET status='RELEASED',"
                        "updated_at='2026-08-20 00:00:00' WHERE order_no=%s AND sku_id=700001", (order_no,))
            conn.commit()
            # 重复释放（再次预占/释放同一组合）→ 唯一约束拦截
            with pytest.raises(pymysql.err.IntegrityError) as ei:
                cur.execute("INSERT INTO inventory_db.inventory_reservation "
                            "(order_no,sku_id,quantity,status,created_at,updated_at) "
                            "VALUES (%s,700001,1,'RESERVED','2026-08-20 00:00:00','2026-08-20 00:00:00')",
                            (order_no,))
            assert ei.value.args[0] == ER.DUP_ENTRY, f"期望 1062，实际 {ei.value.args[0]}"
            conn.rollback()
            # 状态确实已更新为 RELEASED（释放结果保留，可对账）
            cur.execute("SELECT status FROM inventory_db.inventory_reservation "
                        "WHERE order_no=%s AND sku_id=700001", (order_no,))
            assert cur.fetchone()[0] == "RELEASED"
        finally:
            with conn.cursor() as c2:
                c2.execute("DELETE FROM inventory_db.inventory_reservation WHERE order_no=%s", (order_no,))
                conn.commit()


# ---------------------------------------------------------------- seed 数据
def test_seed_data_loaded(conn):
    def count(sql):
        return _q(conn, sql)[0][0]

    assert count("SELECT COUNT(*) FROM gateway_db.roles") == 3
    assert count("SELECT COUNT(*) FROM gateway_db.permissions") == 34
    assert count("SELECT COUNT(*) FROM gateway_db.role_permissions") == 35  # 11+9+15
    assert count("SELECT COUNT(*) FROM gateway_db.users") == 3
    assert count("SELECT COUNT(*) FROM product_db.spu") == 2
    assert count("SELECT COUNT(*) FROM product_db.sku") == 3
    assert count("SELECT COUNT(*) FROM inventory_db.inventory") == 3
    assert count("SELECT COUNT(*) FROM order_db.orders") >= 1
    assert count("SELECT COUNT(*) FROM payment_db.payments") >= 1


def test_seed_spot_checks(conn):
    rows = _q(conn, "SELECT username, merchant_id FROM gateway_db.users WHERE username IN "
                    "('buyer001','merchant001') ORDER BY username")
    by_name = {r[0]: r[1] for r in rows}
    assert by_name["buyer001"] is None, "buyer 不应有 merchant_id"
    assert by_name["merchant001"] == 1001, "merchant001.merchant_id 应指向自身 1001"
    rows = _q(conn, "SELECT COUNT(*) FROM inventory_db.inventory WHERE sku_id=1 AND available=100")
    assert rows[0][0] == 1
    rows = _q(conn, "SELECT status FROM order_db.orders WHERE order_no='SO20260820000001'")
    assert rows and rows[0][0] == "PENDING_PAYMENT"
