"""执行 seed 数据（database/init/02-seed-data.sql，幂等）。

SQL 文件为纯 INSERT（含 USE 语句与 ON DUPLICATE KEY UPDATE / INSERT IGNORE），
无存储过程/DELIMITER；按分号切分为单语句逐条执行（PyMySQL 不支持 multi）。
"""
import os
import sys

import pymysql


def main() -> int:
    sql_path = "/init/02-seed-data.sql"
    if not os.path.exists(sql_path):
        print(f"seed 文件不存在: {sql_path}", file=sys.stderr)
        return 1
    with open(sql_path, encoding="utf-8") as f:
        sql = f.read()

    conn = pymysql.connect(
        host=os.getenv("MYSQL_HOST", "mysql"),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        user="root",
        password=os.getenv("MYSQL_ROOT_PASSWORD", "root123"),
        charset="utf8mb4",
        autocommit=True,
    )
    cursor = conn.cursor()
    try:
        statements = [s.strip() for s in sql.split(";") if s.strip()]
        for stmt in statements:
            cursor.execute(stmt)  # 段首注释为合法 SQL，逐条执行即可
        print(f"seed 执行完成（{len(statements)} 条语句）")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
