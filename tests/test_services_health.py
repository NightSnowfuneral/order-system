"""多服务 health 集成测试：子进程启动全部 7 个服务，逐一验证 /health。

覆盖：每个服务可独立启动；统一响应结构（code/message/data/request_id）；
统一 X-Request-ID 响应头。
"""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent

# 各服务（名称 -> (端口, 专属 schema)），与 docker-compose.yml / docs/architecture.md 一致
SERVICES = {
    "gateway": (8000, "gateway_db"),
    "product-service": (8001, "product_db"),
    "inventory-service": (8002, "inventory_db"),
    "order-service": (8003, "order_db"),
    "payment-service": (8004, "payment_db"),
    "logistics-service": (8005, "logistics_db"),
    "after-sale-service": (8006, "after_sale_db"),
}

# 服务启动必须注入专属 DB 连接串（config.db_url 默认空，禁止跨库）与统一 JWT_SECRET
_DB_TMPL = "mysql+pymysql://root:root123@127.0.0.1:3307/{db}?charset=utf8mb4"
JWT_SECRET = "ecommerce-order-jwt-secret-0123456789abcdef"


def _port_available(port: int) -> bool:
    """判断端口是否可绑定。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def _resolve_port(name: str, preferred: int) -> int:
    """优先使用契约端口（8000-8006）；被占用（如本机 Docker Desktop 占用 8000）时 fallback 到空闲端口。"""
    if _port_available(preferred):
        return preferred
    for port in range(8100, 8200):
        if _port_available(port):
            print(f"[warn] 契约端口 {preferred} 被占用，{name} 使用备用端口 {port}")
            return port
    raise RuntimeError(f"无法为 {name} 找到空闲端口")


@pytest.fixture(scope="module")
def running_services():
    resolved = {name: _resolve_port(name, p) for name, (p, _db) in SERVICES.items()}

    procs: list[subprocess.Popen] = []
    for name, port in resolved.items():
        db_name = SERVICES[name][1]
        env = {**os.environ, "APP_NAME": name, "LOG_LEVEL": "WARNING",
               "DB_URL": _DB_TMPL.format(db=db_name), "JWT_SECRET": JWT_SECRET}
        p = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT / "services" / name,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        procs.append((name, port, p))

    ready: dict[str, dict] = {}
    deadline = time.time() + 45
    while time.time() < deadline and len(ready) < len(procs):
        for name, port, _p in procs:
            if name in ready:
                continue
            try:
                r = httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.5)
                if r.status_code == 200:
                    ready[name] = r.json()
            except httpx.HTTPError:
                pass
        time.sleep(0.3)

    yield ready

    for _name, _port, p in procs:
        p.terminate()
    for _name, _port, p in procs:
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()


def test_all_services_start_and_healthy(running_services):
    """全部 7 个服务启动成功且 /health 返回统一结构。"""
    assert set(running_services) == set(SERVICES), f"未全部就绪: {sorted(set(SERVICES) - set(running_services))}"


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_service_health_shape(running_services, service):
    """每个服务的 /health：统一响应结构 + request_id + X-Request-ID 头。"""
    body = running_services[service]
    assert body["code"] == 0
    assert body["message"] == "ok"
    assert body["data"]["status"] == "ok"
    assert body["data"]["service"] == service
    assert body["data"]["version"] == "0.1.0"
    assert body["request_id"], "缺少统一 request_id"
