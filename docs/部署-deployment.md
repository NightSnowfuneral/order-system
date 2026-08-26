# 电商订单履约系统部署文档

## 1. 系统架构

本项目为电商订单履约系统，由 7 个微服务与 3 个基础设施组件组成，全部通过 Docker Compose 一键部署。服务间通过独立的 Docker 桥接网络（`ecommerce-net`）以服务名互访，禁止使用 `localhost`（容器内 localhost 仅代表当前容器）。

```
                         ┌──────────────┐
   外部客户端(8000) ───▶ │   Gateway    │   API 网关：认证透传 / 反向代理 / 统一请求ID
                         └──────┬───────┘
              ┌─────────────────┼──────────────────┐──────────────┐
              ▼                 ▼                  ▼              ▼
   ┌────────────────┐  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐
   │ Product Service│  │Inventory Svc │  │ Order Service│  │Payment Svc   │
   │      :8001     │  │    :8002     │  │    :8003     │  │    :8004     │
   └────────────────┘  └──────────────┘  └──────────────┘  └──────────────┘
              ┌────────────────┐         ┌────────────────┐
              ▼                ▼         ▼                ▼
   ┌──────────────┐  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐
   │Logistics Svc │  │AfterSale Svc │  │    MySQL     │  │ Redis/RabbitMQ│
   │    :8005     │  │    :8006     │  │    :3306     │  │ 6379 / 5672   │
   └──────────────┘  └──────────────┘  └──────────────┘  └──────────────┘
```

- **Gateway**（:8000）：API 网关，统一请求 ID、异常处理、认证透传；按路径前缀将 `/api/v1/products`、`/api/v1/orders` 等转发到对应微服务。外部客户端只访问 Gateway。
- **Product Service**（:8001）：商品域（SPU/SKU/分类），独立 `product_db`。
- **Inventory Service**（:8002）：库存域（可用库存/预留/确认/回补），独立 `inventory_db`，消费 MQ 事件回补库存。
- **Order Service**（:8003）：订单域（下单/状态机/取消/发货/确认收货/超时任务），独立 `order_db`，消费支付成功/退款完成事件。
- **Payment Service**（:8004）：支付域（发起支付/回调验签/幂等/退款），独立 `payment_db`。
- **Logistics Service**（:8005）：物流域（物流单创建/同步），独立 `logistics_db`。
- **After Sale Service**（:8006）：售后域（仅退款/退货退款/审核/退货签收），独立 `after_sale_db`。
- **MySQL**（8.0）：7 个业务库，数据保存在命名卷 `mysql-data`；端口映射宿主机 `3307:3306`（宿主机 3306 被本机其它进程占用）。
- **Redis**（7-alpine）：MQ 消费幂等键存储，AOF 持久化，数据卷 `redis-data`。
- **RabbitMQ**（3-management-alpine）：可靠消息（Outbox → 直连队列 + DLQ），数据卷 `rabbitmq-data`；固定 hostname 保证 Mnesia 节点名稳定（节点漂移会导致重建后队列"丢失"）。

## 2. 环境要求

- **Docker**：已安装并可用（本机验证版本见下）。
- **Docker Compose**：v2 及以上（`docker compose` 子命令形式）。
- **操作系统**：Windows 10 19045（本机验证环境）/ macOS / Linux 均可（Docker Desktop 或 Docker Engine）。
- **端口**：8000-8006（业务）、3307（MySQL）、6379（Redis）、5672/15672（RabbitMQ）需可对外监听。
- **镜像**：首次启动需拉取 `mysql:8.0`、`redis:7-alpine`、`rabbitmq:3-management-alpine`、`python:3.12-slim`。
- **CPU/内存**：项目未声明明确基准，未编造。单机验证环境可运行全部 10 个容器；性能基准见 [docs/性能报告-performance-report.md](性能报告-performance-report.md)（当前 NOT READY）。

## 3. 环境变量

- `.env.example`：全部可配置项模板（含默认值），提交在 Git 中。
- `.env`：实际部署配置，**被 .gitignore 忽略，不提交 Git**（敏感信息不得入库）。

启动时未提供 `.env` 也可直接使用默认值启动（默认密钥仅用于本地开发，生产必须通过 `.env` 覆盖）。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MYSQL_ROOT_PASSWORD` | `root123` | MySQL root 密码（生产必须改） |
| `RABBITMQ_DEFAULT_USER` / `RABBITMQ_DEFAULT_PASS` | `app` / `app123` | RabbitMQ 账号（生产必须改） |
| `ENV` | `dev` | 运行环境 |
| `LOG_LEVEL` | `INFO` | 日志级别 |
| `SERVICE_TOKEN` | `dev-service-token` | 服务间调用令牌（生产必须改） |
| `JWT_SECRET` | `dev-jwt-secret` | JWT 签名密钥，**生产必须用 `openssl rand -hex 32` 生成** |
| `PAYMENT_SIGN_SECRET` | `dev-callback-sign-secret` | 支付回调签名密钥，**生产必须改** |

> 安全红线：敏感配置一律经环境变量注入（compose `environment` / `.env`），未写死在 Python 代码、Dockerfile 或 docker-compose 中；`.env` 不提交 Git。

## 4. 一键启动

```bash
# 可选：复制环境变量模板（默认值可直接启动）
cp .env.example .env

# 一键启动（首次构建镜像 + 启动全部 10 个容器）
docker compose up -d
```

启动顺序由 `depends_on` 保证：MySQL/Redis/RabbitMQ 先健康 → 一次性 `migrate` 服务执行 Alembic 迁移 + seed（`service_completed_successfully`）→ 业务服务再启动。所有容器 `restart: unless-stopped`（崩溃自动重启，migrate 除外）。

## 5. 查看状态

```bash
docker compose ps
```

预期：`mysql`、`redis`、`rabbitmq`、`gateway`、`product-service`、`inventory-service`、`order-service`、`payment-service`、`logistics-service`、`after-sale-service` 全部 `Up (healthy)`；`migrate` 为 `Exited (0)`（一次性服务，正常）。

## 6. 查看日志

```bash
# 全部服务实时日志
docker compose logs -f

# 单个服务日志
docker compose logs -f order-service
```

## 7. 停止

```bash
docker compose down
```

停止并删除全部容器与网络，**数据卷保留**（MySQL/Redis/RabbitMQ 数据不丢失）。如需彻底清理测试数据才使用 `down -v`（同时删除数据卷，**生产禁止**）。

## 8. 数据持久化

| 组件 | 卷 | 持久化机制 |
|---|---|---|
| MySQL | `mysql-data`（命名卷，/var/lib/mysql） | InnoDB 数据文件；容器删除后数据仍在 |
| Redis | `redis-data`（命名卷，/data） | AOF（`--appendonly yes`）；MQ 消费幂等键持久化 |
| RabbitMQ | `rabbitmq-data`（命名卷，/var/lib/rabbitmq） | Mnesia 节点数据；**固定 hostname `order-rabbitmq`** 保证节点名稳定，重建后队列/交换机自动恢复 |

已实测验证：`docker compose down`（不删卷）→ 再次 `up -d` 后，MySQL 数据（7 库 2 SPU）、Redis 幂等键、RabbitMQ 队列（10 个含 DLQ）全部恢复。

## 9. 数据库初始化

首次启动初始化链路（全部幂等，可重复执行）：

1. **建库**：`database/init/01-create-databases.sql` 挂载到 MySQL 的 `/docker-entrypoint-initdb.d/`，首次初始化时创建 7 个业务库（`gateway_db`/`product_db`/`inventory_db`/`order_db`/`payment_db`/`logistics_db`/`after_sale_db`）。
2. **迁移**：一次性 `migrate` 服务（`deploy/migrate/`）对 7 个 schema 依次执行 `alembic upgrade head`（DATABASE_URL 由环境变量注入，env.py 自动发现各库 models）。
3. **种子数据**：`deploy/migrate/seed.py` 执行 `database/init/02-seed-data.sql`（14 张表，`ON DUPLICATE KEY UPDATE` / `INSERT IGNORE` 幂等）。

第二次及以后启动：`01-create-databases.sql` 不再执行（仅首次）；migrate 服务的 `alembic upgrade head` 与 seed 均为幂等，**不破坏已有数据**（已实测：重建容器后 2 SPU / 3 用户等数据完整保留）。

## 10. RabbitMQ 初始化

- **Exchange**：业务采用默认 exchange（直连队列），无自定义 topic/fanout exchange。
- **Queue**（启动时由各服务消费者代码自动声明，durable；幂等重复声明无副作用，**未在 compose 中重复创建**）：
  - `payment.succeeded`（order-service 消费，支付成功 → 订单待发货）
  - `refund.completed`（order-service 消费，退款完成 → 订单关闭）
  - `order.shipped`（inventory-service 消费，发货 → 库存扣减确认）
  - `after_sale.inventory_refund`（inventory-service 消费，售后 → 库存回补）
  - `order.created` / `order.cancelled` / `inventory.released`（审计/预留释放，无消费者）
- **DLQ**：每个主队列对应 `*.dlq`（处理失败超限进入，不允许无限重试）。
- **Binding**：直连队列（默认 exchange 按队列名路由），无额外绑定。

## 11. 健康检查

| 组件 | 方式 |
|---|---|
| MySQL | `mysqladmin ping`（interval 10s / timeout 5s / retries 10 / start_period 30s） |
| Redis | `redis-cli ping` |
| RabbitMQ | `rabbitmq-diagnostics -q ping`（interval 15s / timeout 20s——CLI 冷启动较慢，放宽超时） |
| Gateway / 各微服务 | 复用既有 `/health` 接口（`urllib` GET `http://localhost:<port>/health` 200 判定） |

业务服务 `depends_on` 基础设施 `condition: service_healthy`，基础设施健康后才启动。

## 12. API 访问

- **Gateway 地址**：`http://localhost:8000`（唯一对外入口）。
- 认证：`Authorization: Bearer <JWT>`（JWT_SECRET 签名，无注册/登录 HTTP 接口，token 由服务端签发）。
- 路由前缀 → 目标服务：`/api/v1/products*`、`/api/v1/categories*` → product；`/api/v1/inventory*` → inventory；`/api/v1/orders*` → order；`/api/v1/payments*` → payment；`/api/v1/logistics*` → logistics；`/api/v1/after-sales*` → after-sale。
- 内部接口 `/api/v1/internal/**` 由 Gateway 拦截（404），不对外暴露。
- OpenAPI：`http://localhost:8000/docs`。

## 13. 完整验收

```bash
# 业务验收 F01-F10（conftest 自动启动 7 服务子进程，连接 Docker 中的 MySQL/Redis/RabbitMQ）
# 运行前需停掉业务容器避免端口冲突：docker compose down（保留数据卷）
pytest tests/acceptance/ -v

# 服务健康 / 数据库集成 / 事件一致性
pytest tests/test_services_health.py tests/test_database_integration.py tests/test_event_consistency.py -v
```

- **AUTH01-AUTH10（角色权限与数据隔离）**：项目无独立 `tests/security/` 目录（实际目录结构为 `tests/acceptance/`、`tests/performance/` 及三个顶层测试文件）。权限与隔离验证由 acceptance 用例覆盖：F01 买家身份伪造拒绝/商家禁下单、F04 不能取消他人订单、F05 BUYER/MERCHANT 不能调回调、F06/F07 商家不能发货/确认他人订单、F08 越权超时取消拒绝、F09 买家不能操作他人售后/商家不能审核他商售后、F10 数据隔离。BUYER（11 项）/MERCHANT（9 项）/SYSTEM（15 项）权限矩阵与 seed 装配一致。
- 说明：验收测试使用与生产一致的 JWT 签名与角色权限装配，越权调用即真实权限拒绝。

## 14. 运行环境标准

本项目采用容器化运行方式。

| 环境 | 用途 | 要求 |
|---|---|---|
| **正式部署** | Linux + Docker Engine + Docker Compose | 正式验收环境 |
| **开发环境** | Windows + Docker Desktop / Linux + Docker | 本地开发与验证 |

禁止要求 Windows 宿主机直接安装 Python / MySQL / Redis / RabbitMQ 作为系统运行环境；所有业务服务必须运行在 Docker 容器中（本项目全部 10 个组件均已容器化）。

## 15. 跨平台要求

Windows（Docker Desktop + Linux Containers）与 Linux（Docker Engine + Docker Compose）使用**同一套**：

- docker-compose.yml（无 docker-compose-windows.yml / docker-compose-linux.yml 两套配置）
- Dockerfile（7 个业务服务 + migrate）
- Python 依赖（shared + 各服务 pyproject.toml）
- 环境变量定义（.env.example）
- 数据库初始化方式（01-create-databases.sql + migrate 服务 + seed）
- 测试代码（tests/）

已检查：entrypoint.sh 为 POSIX shell（LF）；配置中无 Windows/Linux 专用分支。

## 16. 正式部署验收

正式部署验收以 **Linux + Docker Engine + Docker Compose** 为标准环境，必须在 Linux 环境实际执行：

```bash
docker compose up -d
docker compose ps
pytest tests/acceptance/ -v    # F01-F10（权限/隔离 AUTH 由同套用例覆盖）
```

验收范围（本阶段不重新执行性能测试，性能测试已在前一阶段完成）：

1. Docker Compose 启动
2. 服务健康状态
3. 基础设施可用性
4. 服务之间连通性
5. 数据库初始化
6. 数据持久化
7. Redis 连接
8. RabbitMQ 连接
9. Gateway 访问
10. F01-F10
11. AUTH01-AUTH10

只有 Linux 环境全部通过，才输出 DEPLOYMENT ACCEPTANCE: PASS。

## 17. Windows 开发验证

Windows + Docker Desktop 仅用于本地开发、本地联调、开发人员验收。Windows 环境可以执行 `docker compose up -d` 并完成基础启动验证，**但 Windows 测试结果不能替代 Linux 正式部署验收**。

## 18. 故障排查

**MySQL 连接失败**
- `docker compose ps` 确认 mysql 为 healthy（首次启动初始化约 30s）。
- 业务服务报 `Access denied`：检查 `.env` 中 `MYSQL_ROOT_PASSWORD` 与 compose 一致；改密码需 `down -v` 重建（删数据，谨慎）。
- 宿主机 3306 被占用：compose 已映射 `3307:3306`，客户端用 3307。

**Redis 连接失败**
- `docker compose ps` 确认 redis healthy；`docker exec order-redis redis-cli ping` 应返回 PONG。
- 服务报连接拒绝：确认容器内连接串为 `redis://redis:6379/0`（服务名，禁止 localhost）。

**RabbitMQ 连接失败**
- `docker compose ps` 确认 rabbitmq healthy；healthcheck 为 `rabbitmq-diagnostics -q ping`（CLI 冷启动慢，timeout 已放宽至 20s，短暂 unhealthy 属正常波动）。
- 认证失败：确认 `.env` 的 `RABBITMQ_DEFAULT_USER/PASS` 与业务服务连接串（`amqp://<user>:<pass>@rabbitmq:5672`）一致。
- **队列"丢失"**：重建 rabbitmq 容器后队列消失 → 检查 compose 中 `hostname: order-rabbitmq` 是否存在（hostname 漂移会导致 Mnesia 数据孤岛）。
- Management UI：`http://localhost:15672`（app/app123）。

**服务启动失败（Restarting 循环）**
- `docker logs order-<service>` 查看崩溃原因（常见：镜像缺依赖——重建镜像 `docker compose build --no-cache <service>`）。
- 依赖声明：业务服务 pyproject 须包含运行依赖（如 `pymysql`、`httpx` 曾在 optional-dependencies 中导致容器启动失败，已提升至运行依赖）。

**Migration 失败**
- `docker compose logs migrate` 查看报错（env.py 依赖挂载路径：`/workspace/database/migrations`、`/workspace/services`、`/init`）。
- 迁移幂等：`docker compose up -d` 会重跑 migrate（restart: no，仅当容器不存在时执行一次；重复 `up -d` 不重跑已完成容器）。

---

## 19. 腾讯云 Rocky Linux 9 部署指南（2核2GB 测试环境）

> 适用：腾讯云轻量/CVM 2核 2GB 40GB 系统盘，Rocky Linux 9。全部命令在服务器 root 下执行（或 sudo）。

### 19.1 安全组 / 防火墙放行端口

腾讯云**安全组**（控制台）放行（仅演示联调需要，生产只放 8000 + 22）：

| 端口 | 用途 |
|---|---|
| 22 | SSH |
| 8000 | Gateway 唯一对外入口（Postman 只需这个） |
| 8001-8006 | 各微服务直连调试（可选） |
| 3307 | MySQL 外部直连（可选，建议不放） |
| 6379 / 5672 / 15672 | Redis / RabbitMQ（建议不放外网） |

服务器内 `firewalld`（Rocky 默认）：`firewall-cmd --permanent --add-port=8000/tcp && firewall-cmd --reload`（放行端口以实际需要为准）。

### 19.2 系统准备：swap（2GB 内存必须）

```bash
# 创建 2G swap 兜底（OOM 保护）
fallocate -l 2G /swapfile
chmod 600 /swapfile
mkswap /swapfile
swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
free -h   # 确认 Swap 已生效
```

### 19.3 安装 Docker（腾讯云内网镜像加速）

```bash
# 1) 配置 docker-ce 源（腾讯云内网，速度快）
dnf install -y dnf-utils
dnf config-manager --add-repo https://mirrors.cloud.tencent.com/docker-ce/linux/centos/docker-ce.repo
# Rocky 9 需替换 repo 中的 $releasever
sed -i 's/\$releasever/9/g' /etc/yum.repos.d/docker-ce.repo

# 2) 安装
dnf install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin

# 3) 配置镜像加速器（腾讯云服务器内网地址，不产生外网流量）
mkdir -p /etc/docker
cat > /etc/docker/daemon.json <<'EOF'
{"registry-mirrors": ["https://mirrors.tencentyun.com"]}
EOF
systemctl enable --now docker
docker version   # 确认 Client/Server 均可用
```

> 带宽只有 3Mbps，首次拉取 mysql:8.0 / python:3.12-slim 等镜像约 1.5GB——用内网加速器后秒级拉取，不走外网。

### 19.4 上传项目代码

```bash
# 方式 A（推荐）：Git 仓库拉取（代码已提交）
yum install -y git && git clone <你的仓库地址> ecommerce && cd ecommerce

# 方式 B：本机打包上传（不传 .env/卷数据）
# 本机执行：git archive -o ecommerce.tar HEAD && scp ecommerce.tar root@<服务器IP>:~/
tar xf ecommerce.tar
```

### 19.5 配置 .env（测试环境直接默认值）

```bash
cp .env.example .env
```

> 测试环境：默认密钥（dev-jwt-secret 等）即可直接使用，与仓库内 Linux 演示 token / Postman 文件匹配，导入即用。
> 生产/正式：必须改 `JWT_SECRET`、`PAYMENT_SIGN_SECRET`、`SERVICE_TOKEN`、`MYSQL_ROOT_PASSWORD`、`RABBITMQ_DEFAULT_USER/PASS`（`openssl rand -hex 32` 生成），改后需用 `python3 scripts/gen_linux_demo.py --secret 新值` 重新生成演示 token。

### 19.6 启动

```bash
# 2GB 内存优化自动生效（docker-compose.override.yml：MySQL buffer 256M + 关 performance_schema + RabbitMQ 水位 0.4）
# --build-arg 使用腾讯云内网 pip 源：国内访问 pypi.org 的 CDN（files.pythonhosted.org）会超时导致
# "pip install ... did not complete successfully: exit code: 2"（Dockerfile 已支持可选 PIP_INDEX_URL，不传则用默认源）
docker compose build --build-arg PIP_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple
docker compose up -d

# 等待初始化（MySQL 首次建库 ~30s + 迁移/seed），观察健康状态
watch -n 3 'docker compose ps'
```

预期：`mysql/redis/rabbitmq/gateway/各服务` 共 10 个容器 `Up (healthy)`，`migrate` 为 `Exited (0)`。

### 19.7 验证

```bash
# 1) 网关健康
curl -s http://127.0.0.1:8000/health

# 2) 数据库表（Alembic 迁移已建 25 张业务表）
docker exec order-mysql mysql -uroot -proot123 -e "SHOW DATABASES;" | grep _db

# 3) 加载演示数据（幂等，可重复执行）——对应 Linux 演示 token/Postman
docker compose exec -T mysql mysql -uroot -proot123 --default-character-set=utf8mb4 \
  < database/demo/01-demo-data.sql
# 预期输出：demo-data loaded OK

# 4) 查看 seed 数据
docker exec order-mysql mysql -uroot -proot123 -e "SELECT id,spu_no,name FROM product_db.spu;"
```

### 19.8 Postman 联调（走完整流程）

完整操作步骤、8 步请求体、期望响应、验证点与故障排查见 [Postman联调指南-postman-guide.md](Postman联调指南-postman-guide.md)。快速开始：

1. 下载本仓库 `postman/linux/` 下两个文件：`电商演示-集合.postman_collection.json`、`电商演示-环境.postman_environment.json`（URL 已内置服务器地址+端口 `http://124.220.72.7:8003` 等，token 内嵌，导入即用；换服务器时改集合 URL 或重新生成）。
2. Postman → Import 导入两个文件。
3. 右上角环境切换为 **ecommerce-demo-linux**，依次执行 ①创建订单 → ②支付 → ③回调 → ④发货 → ⑤确认收货 → ⑥查询 → ⑦⑧售后。
4. 依次执行：①创建订单 → ②发起支付 → ③支付回调 → ④商家发货 → ⑤确认收货 → ⑥查询（验证手机号脱敏）→ ⑦⑧售后退款（可选）。
5. token 已内嵌（无过期），无需手工复制；回调签名由 pre-request 脚本自动计算。

### 19.9 2GB 内存常见问题

| 现象 | 处理 |
|---|---|
| 容器反复重启 / MySQL 退出 | 确认 swap 已生效（19.2）；`docker compose logs mysql` 看是否 OOM killed |
| 内存接近满 | `free -h` 确认；`docker stats` 看各容器占用；可删除 override 中不必要项或升级配置 |
| 3Mbps 下构建很慢 | 确认 daemon.json 加速器配置后 `systemctl restart docker` 再重新构建 |
| 端口不通 | 腾讯云安全组 + 服务器 firewalld 两层都要放行 |

---

## 最终部署验收表

> 状态说明：**Windows 开发验证** = 本机（Windows 10 + Docker Desktop）实际执行结果；**Linux 正式验收** = 以 Linux + Docker Engine + Docker Compose 为标准环境的正式部署验收（见第 16 节）。Windows 结果不能替代 Linux 验收。

| 检查项 | Windows 开发验证 | Linux 正式验收 | 备注 |
|---|---|---|---|
| Docker Compose启动 | PASS | 未执行 | Windows：10/10 容器启动 |
| MySQL | PASS | 未执行 | healthy；7 库/表/Alembic/读写 |
| Redis | PASS | 未执行 | PONG；幂等键；AOF |
| RabbitMQ | PASS | 未执行 | 10 队列（含 DLQ）；Publish/Consume/ACK |
| Gateway | PASS | 未执行 | /health 200；8 项代理冒烟通过 |
| Product Service | PASS | 未执行 | /health 200 |
| Inventory Service | PASS | 未执行 | /health 200 |
| Order Service | PASS | 未执行 | /health 200 |
| Payment Service | PASS | 未执行 | /health 200 |
| Logistics Service | PASS | 未执行 | /health 200 |
| After Sale Service | PASS | 未执行 | /health 200 |
| Healthcheck | PASS | 未执行 | 10/10 healthy |
| MySQL持久化 | PASS | 未执行 | down+up 数据完整（2 SPU/用户） |
| Redis持久化 | PASS | 未执行 | down+up 幂等键完整 |
| RabbitMQ持久化 | PASS | 未执行 | 固定 hostname；down+up 队列恢复 |
| 环境变量 | PASS | 未执行 | .env.example/.env/.gitignore 机制 |
| F01-F10 | PASS | 未执行 | 27/27（pytest tests/acceptance/） |
| AUTH01-AUTH10 | PASS | 未执行 | 权限/隔离由 acceptance 用例覆盖（无独立 security 目录，如实说明） |

**结论：Windows 开发验证全部通过；Linux 正式部署验收未执行（本机无 Linux + Docker Engine 环境）。按第 16 节标准，DEPLOYMENT ACCEPTANCE: NOT READY（待 Linux 环境验收）。**
