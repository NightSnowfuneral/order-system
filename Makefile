# ============================================================
# 电商订单履约系统 - Makefile
# 注意：Windows 本地若无 make，可用 scripts/run_all.sh 或直接调用
#       等价命令（见各 target 注释）。
# ============================================================

PYTHON ?= python
PIP    := $(PYTHON) -m pip
VENV   := .venv

SERVICES := gateway product-service inventory-service order-service payment-service logistics-service after-sale-service

# 端口映射（与 docker-compose.yml / docs/architecture.md 一致）
PORTS := gateway:8000 product-service:8001 inventory-service:8002 order-service:8003 payment-service:8004 logistics-service:8005 after-sale-service:8006

.PHONY: venv install install-dev test test-single health-all run-all stop-all docker-up docker-down db-up db-migrate db-revision db-seed db-test help

## venv: 创建本地虚拟环境
venv:
	$(PYTHON) -m venv $(VENV)
	@echo "已创建 $(VENV)，请使用: source $(VENV)/Scripts/activate (Windows) 或 source $(VENV)/bin/activate (Linux/macOS)"

## install: 安装 shared + 全部服务（生产依赖）
install:
	$(PIP) install -e ./shared
	for s in $(SERVICES); do $(PIP) install "./services/$$s"; done

## install-dev: 安装 shared + 全部服务（含 dev 测试依赖）
install-dev:
	$(PIP) install -e ./shared
	for s in $(SERVICES); do $(PIP) install -e "./services/$$s[dev]"; done

## test: 运行 shared 基础设施 + 全部服务测试（各服务独立目录运行，避免同名 app 包冲突；顶层含数据库集成测试）
test:
	@echo "== shared 基础设施 =="
	(cd shared && $(PYTHON) -m pytest tests -q) || exit 1
	@for s in $(SERVICES); do \
		echo "== $$s =="; \
		(cd services/$$s && $(PYTHON) -m pytest tests -q) || exit 1; \
	done
	@echo "== 顶层多服务 health 启动测试 + 数据库集成测试 =="
	$(PYTHON) -m pytest tests -q

## test-single: 运行单个服务测试  make test-single SVC=order-service
test-single:
	cd services/$(SVC) && $(PYTHON) -m pytest tests -q

## health-all: 校验全部服务 /health（需服务已启动）
health-all:
	@for p in $(PORTS); do \
		name="$${p%%:*}"; port="$${p##*:}"; \
		echo -n "$$name :$$port → "; \
		curl -sf "http://127.0.0.1:$$port/health" | $(PYTHON) -c "import sys,json; b=json.load(sys.stdin); print('OK' if b['code']==0 else 'FAIL', b['data'])" || echo "FAIL(未响应)"; \
	done

## run-all: 本地后台启动全部服务（日志在 logs/）
run-all:
	@mkdir -p logs
	@for p in $(PORTS); do \
		name="$${p%%:*}"; port="$${p##*:}"; \
		(cd services/$$name && nohup $(PYTHON) -m uvicorn app.main:app --host 127.0.0.1 --port $$port > ../../logs/$$name.log 2>&1 &); \
		echo "started $$name :$$port → logs/$$name.log"; \
	done

## stop-all: 停止本地后台服务（Windows: taskkill 替代 kill）
stop-all:
	@for p in $(PORTS); do \
		port="$${p##*:}"; \
		pid=$$(netstat -ano | grep "LISTENING" | grep ":$$port " | awk '{print $$5}' | head -1); \
		if [ -n "$$pid" ]; then kill $$pid 2>/dev/null && echo "stopped port $$port (pid $$pid)"; fi; \
	done

## docker-up: Docker Compose 一键启动（首次需构建）
docker-up:
	docker compose up -d --build

## docker-down: 停止 Docker 环境
docker-down:
	docker compose down

## db-up: 启动 MySQL 并等待 healthy
db-up:
	docker compose up -d mysql
	@for i in $$(seq 1 30); do \
		st=$$(docker compose ps mysql --format json 2>/dev/null | grep -o '"Health":"[^"]*"' | head -1); \
		case "$$st" in *healthy*) echo "MySQL healthy"; exit 0;; esac; sleep 5; \
	done; echo "MySQL 未就绪"; exit 1

## db-migrate: 对 7 个 schema 执行 alembic upgrade head（在 venv 中执行）
db-migrate:
	@for db in gateway_db product_db inventory_db order_db payment_db logistics_db after_sale_db; do \
		echo "== $$db =="; \
		(cd database/migrations/$$db && $(PYTHON) -m alembic upgrade head) || exit 1; \
	done

## db-revision: autogenerate 生成新迁移，用法 make db-revision m="描述"
db-revision:
	@for db in gateway_db product_db inventory_db order_db payment_db logistics_db after_sale_db; do \
		echo "== $$db =="; \
		(cd database/migrations/$$db && $(PYTHON) -m alembic revision --autogenerate -m "$(m)") || exit 1; \
	done

## db-seed: 执行 seed 测试数据（幂等，需先 db-migrate）
db-seed:
	docker compose exec -T mysql mysql -uroot -proot123 -h127.0.0.1 < database/init/02-seed-data.sql

## db-test: 数据库集成测试（需 MySQL 已启动）
db-test:
	$(PYTHON) -m pytest tests/test_database_integration.py -v

## help: 显示本帮助
help:
	@sed -n 's/^## //p' $(MAKEFILE_LIST)
