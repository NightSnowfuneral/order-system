"""数据库基础设施：MySQL 连接池 + SQLAlchemy Session 管理。

约定（见 docs/database.md）：
- 每个服务一个 DBManager，连接串指向**自己**的 schema —— 禁止跨服务数据库连接。
- 每个请求一个 Session：事务边界明确（session_scope / get_db 依赖统一提交/回滚）。
- 任何异常自动 rollback，Session 最终释放回连接池。
- 金额一律 DECIMAL、时间一律 UTC（utcnow()），见 TimestampMixin。
"""
import contextlib
from datetime import datetime, timezone
from typing import Any, Iterator

from sqlalchemy import DateTime, create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from shared.logging_config import logger


def utcnow() -> datetime:
    """当前 UTC 时间（naive，统一入库格式）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TimestampMixin:
    """统一 created_at / updated_at（NOT NULL，UTC naive）。"""

    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class DBManager:
    """MySQL 连接池 + Session 工厂（每服务一个实例，绑定自己的 schema）。

    - engine：QueuePool + pool_pre_ping（失效连接自动重连）+ pool_recycle（防 wait_timeout 断连）
    - session_factory：expire_on_commit=False（commit 后对象仍可读），autoflush=False（事务边界显式）
    """

    def __init__(
        self,
        url: str,
        pool_size: int = 5,
        max_overflow: int = 10,
        pool_recycle: int = 3600,
        pool_timeout: int = 30,
        echo: bool = False,
    ) -> None:
        if not url:
            raise ValueError("db_url 未配置：每个服务必须提供自己的数据库连接串（禁止跨库连接）")
        self.url = url
        self.engine: Engine = create_engine(
            url,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_recycle=pool_recycle,
            pool_timeout=pool_timeout,
            pool_pre_ping=True,
            echo=echo,
        )
        self.session_factory = sessionmaker(
            bind=self.engine,
            class_=Session,
            expire_on_commit=False,
            autoflush=False,
        )
        logger.info("DBManager 初始化: %s (pool=%d+%d)", url.split("@")[-1], pool_size, max_overflow)

    # ---------------- 事务边界 ----------------

    @contextlib.contextmanager
    def session_scope(self) -> Iterator[Session]:
        """显式事务上下文：成功 commit，异常 rollback，无论成败都关闭 Session 归还连接池。"""
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            logger.exception("事务回滚: %s", self.url.split("@")[-1])
            raise
        finally:
            session.close()

    def get_db(self) -> Iterator[Session]:
        """FastAPI 依赖：每请求一个 Session（yield 后统一提交/回滚/关闭）。

        用法：
            app.state.db = DBManager(settings.db_url)
            def _get_db():
                yield from app.state.db.get_db()
        业务代码里如需「业务数据 + outbox_events 同事务」，请勿在业务中自行 commit，
        由本依赖（或 session_scope）统一提交。
        """
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            logger.exception("请求级事务回滚")
            raise
        finally:
            session.close()

    def dispose(self) -> None:
        """关闭连接池（进程退出时调用）。"""
        self.engine.dispose()
