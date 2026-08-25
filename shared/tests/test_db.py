"""DBManager 集成测试（真实 MySQL：连接池 / Session 事务边界 / 自动回滚）。

测试表 t_infra_test 为临时表，测试后删除；不触碰业务表（禁止跨库访问的边界由
DBManager 单连接串保证 —— 本测试全部走 gateway_db）。"""
import threading

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from shared.db import DBManager, utcnow


@pytest.fixture(scope="module")
def setup_table(db_manager):
    """创建/清理临时测试表。"""
    with db_manager.engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE IF NOT EXISTS t_infra_test ("
            "id BIGINT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(64) NOT NULL, "
            "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        ))
    yield
    with db_manager.engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS t_infra_test"))


def _insert(session, name):
    session.execute(text(
        "INSERT INTO t_infra_test (name, created_at, updated_at) VALUES (:n, :t, :t)"
    ), {"n": name, "t": utcnow()})


# ---------------- 事务边界 ----------------
def test_session_scope_commits_on_success(db_manager, setup_table):
    with db_manager.session_scope() as s:
        _insert(s, "commit-ok")
    with db_manager.session_factory() as s:
        assert s.execute(text("SELECT COUNT(*) FROM t_infra_test WHERE name='commit-ok'")).scalar() == 1


def test_session_scope_rolls_back_on_error(db_manager, setup_table):
    with pytest.raises(RuntimeError):
        with db_manager.session_scope() as s:
            _insert(s, "rollback-me")
            raise RuntimeError("业务失败")
    with db_manager.session_factory() as s:
        assert s.execute(text("SELECT COUNT(*) FROM t_infra_test WHERE name='rollback-me'")).scalar() == 0


def test_get_db_dependency_transaction(db_manager, setup_table):
    """FastAPI 依赖：请求成功自动 commit，异常自动 rollback。"""
    app = FastAPI()

    def _get_db():
        yield from db_manager.get_db()

    @app.post("/ok/{name}")
    def ok(name: str, session=Depends(_get_db)):
        _insert(session, f"req-{name}")
        return {"ok": name}

    @app.post("/fail/{name}")
    def fail(name: str, session=Depends(_get_db)):
        _insert(session, f"req-{name}")
        raise ValueError("boom")

    client = TestClient(app, raise_server_exceptions=False)  # 500 不向测试线程重抛
    assert client.post("/ok/aaa").status_code == 200
    assert client.post("/fail/bbb").status_code == 500
    with db_manager.session_factory() as s:
        assert s.execute(text("SELECT COUNT(*) FROM t_infra_test WHERE name='req-aaa'")).scalar() == 1
        assert s.execute(text("SELECT COUNT(*) FROM t_infra_test WHERE name='req-bbb'")).scalar() == 0


# ---------------- 连接池 ----------------
def test_pool_concurrent_sessions(db_manager, setup_table):
    """并发 10 个 Session 各自独立提交，互不干扰（连接池复用）。"""
    errors_list: list[Exception] = []

    def worker(i: int):
        try:
            with db_manager.session_scope() as s:
                _insert(s, f"concurrent-{i}")
        except Exception as e:  # noqa: BLE001
            errors_list.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors_list
    with db_manager.session_factory() as s:
        n = s.execute(text("SELECT COUNT(*) FROM t_infra_test WHERE name LIKE 'concurrent-%'")).scalar()
        assert n == 10


def test_db_manager_requires_url():
    with pytest.raises(ValueError):
        DBManager("")
