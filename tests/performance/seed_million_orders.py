"""百万级订单数据种子（独立执行，非 pytest）：递归 CTE 批插入 100 万订单。

- 用户：user_id / merchant_id = 500001 + (n % 10)（10 个用户各 ~10 万行）
- 状态分布：PENDING_PAYMENT / PENDING_SHIPMENT / SHIPPED / COMPLETED / CANCELLED 均分
- order_no = 'SOPERF' + n（n 为独立递增序号，与表 id 解耦，保证唯一）
- 幂等：已有 >= 1_000_000 行 SOPERF 订单则跳过；中断后从 have+1 继续
- 明细/状态日志：为详情测试准备最近 300 个订单各 1 条

用法：python tests/performance/seed_million_orders.py
"""
import pymysql

TARGET = 1_000_000
BATCH = 200_000
MYSQL = dict(host="127.0.0.1", port=3307, user="root", password="root123", charset="utf8mb4")

STATUSES = ("PENDING_PAYMENT", "PENDING_SHIPMENT", "SHIPPED", "COMPLETED", "CANCELLED")
ELT = "ELT(1 + ((n + @d) MOD 5), %s)" % ", ".join("'%s'" % s for s in STATUSES)


def main():
    conn = pymysql.connect(autocommit=True, **MYSQL)
    cur = conn.cursor()

    cur.execute("SELECT COUNT(*) FROM order_db.orders WHERE order_no LIKE 'SOPERF%%'")
    have = cur.fetchone()[0]
    if have >= TARGET:
        print(f"已存在 {have} 行 SOPERF 订单，跳过。")
        conn.close()
        return
    print(f"现有 SOPERF 订单 {have} 行，目标 {TARGET}，批大小 {BATCH}。")

    while have < TARGET:
        batch = min(BATCH, TARGET - have)
        cur.execute("SET SESSION cte_max_recursion_depth = %s", (batch + 10,))
        cur.execute("SET @d = (SELECT COUNT(*) FROM order_db.orders "
                    "WHERE order_no LIKE 'SOPERF%%')")
        cur.execute(
            "INSERT INTO order_db.orders (order_no, client_request_id, user_id, merchant_id, "
            "status, total_amount, freight_amount, receiver_name, receiver_phone, "
            "receiver_address, expire_at, created_at, updated_at) "
            "WITH RECURSIVE seq AS (SELECT 1 n UNION ALL SELECT n + 1 FROM seq "
            "WHERE n < %s) "
            "SELECT CONCAT('SOPERF', n + @d), CONCAT('PERFREQ', n + @d), "
            "500001 + ((n + @d) MOD 10), 500001 + ((n + @d) MOD 10), " + ELT + ", "
            "9.90, 0.00, '性能收货人', '13800138000', '上海市浦东新区性能路1号', "
            "DATE_ADD(UTC_TIMESTAMP(), INTERVAL (1800 - (n + @d)) SECOND), "
            "DATE_SUB(UTC_TIMESTAMP(), INTERVAL (n + @d) SECOND), "
            "DATE_SUB(UTC_TIMESTAMP(), INTERVAL (n + @d) SECOND) "
            "FROM seq", (batch,))
        cur.execute("SELECT COUNT(*) FROM order_db.orders WHERE order_no LIKE 'SOPERF%%'")
        have = cur.fetchone()[0]
        print(f"批插入完成：现有 {have} 行")

    # 详情测试数据：最近 300 个订单各 1 条明细 + 1 条状态日志
    cur.execute(
        "INSERT IGNORE INTO order_db.order_items (item_no, order_id, sku_id, sku_name, "
        "sku_price, quantity, subtotal, created_at, updated_at) "
        "SELECT CONCAT('PERFITEM', o.id), o.id, 1, '性能商品', 9.90, 1, 9.90, "
        "UTC_TIMESTAMP(), UTC_TIMESTAMP() FROM order_db.orders o "
        "WHERE o.order_no LIKE 'SOPERF%%' ORDER BY o.id DESC LIMIT 300")
    cur.execute(
        "INSERT IGNORE INTO order_db.order_status_logs (order_id, from_status, to_status, "
        "operator, operator_type, remark, created_at, updated_at) "
        "SELECT o.id, NULL, o.status, 'perf-seed', 'SYSTEM', '性能种子', "
        "UTC_TIMESTAMP(), UTC_TIMESTAMP() FROM order_db.orders o "
        "WHERE o.order_no LIKE 'SOPERF%%' ORDER BY o.id DESC LIMIT 300")
    cur.execute("SELECT COUNT(*) FROM order_db.orders WHERE order_no LIKE 'SOPERF%%'")
    print(f"完成：共 {cur.fetchone()[0]} 行 SOPERF 订单")
    conn.close()


if __name__ == "__main__":
    main()
