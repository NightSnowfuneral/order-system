"""服务健康检查测试（服务内独立运行：cd services/gateway && pytest）。"""
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_ok():
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    assert body["message"] == "ok"
    assert body["data"]["status"] == "ok"
    assert body["data"]["service"] == "gateway"
    assert body["request_id"]  # 统一 request_id 已注入
    assert resp.headers["X-Request-ID"] == body["request_id"]


def test_health_unified_exception():
    """统一异常结构验证：不存在的路径返回统一错误结构（404xx 错误码体系，见 shared/errors.py）。"""
    resp = client.get("/not-exist")
    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == 40400  # 错误码体系：404xx 资源不存在
    assert body["data"] is None
    assert body["request_id"]
