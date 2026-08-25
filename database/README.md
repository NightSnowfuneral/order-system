# database/ - 数据库脚本与迁移

> 阶段3 骨架占位；阶段4（MySQL 数据库与 Alembic）填充。

规划内容：

```
database/
├── init/                    # 容器启动时自动执行的初始化脚本（docker-entrypoint-initdb.d 挂载）
│   ├── 01-create-databases.sql   # 创建 7 个独立 schema（gateway_db/product_db/...）
│   └── 02-seed-data.sql          # 测试数据（RBAC 五表、商品、库存等）
├── migrations/              # 各服务独立 Alembic 迁移
│   ├── gateway/
│   ├── product/
│   ├── inventory/
│   ├── order/
│   ├── payment/
│   ├── logistics/
│   └── after_sale/
└── er-diagram/              # ER 图（阶段17 交付物）
```

边界（见 docs/架构-architecture.md 第四节）：

- 每服务独立 schema，禁止跨库访问；
- MySQL 为库存/订单/支付状态的最终数据源；
- 表结构以 docs/需求矩阵-requirements-matrix.md 第九章数据表映射为准。
