"""RBAC 认证域模型（gateway_db）：用户 / 角色 / 权限 / 关联表。

设计说明：
- users.merchant_id 逻辑引用商家账号（自身表 id）；BUYER 为 NULL，MERCHANT 为自身 id
- 跨服务不建外键；库内主外键明确（见 docs/database.md）
"""
from sqlalchemy import BigInteger, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from shared.db import TimestampMixin


class User(TimestampMixin, Base):
    """用户/商家账号（BUYER 与 MERCHANT 同表，merchant_id 区分）。"""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="登录名，唯一")
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False, comment="密码哈希（BCrypt）")
    merchant_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="商家账号自身 id（BUYER 为 NULL）")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE", comment="ACTIVE/DISABLED")


class Role(TimestampMixin, Base):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, comment="BUYER/MERCHANT/SYSTEM")
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)


class Permission(TimestampMixin, Base):
    __tablename__ = "permissions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, comment="资源:动作，如 order:create")
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)


class UserRole(TimestampMixin, Base):
    __tablename__ = "user_roles"
    __table_args__ = (UniqueConstraint("user_id", "role_id", name="uk_user_roles"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("roles.id"), nullable=False)


class RolePermission(TimestampMixin, Base):
    __tablename__ = "role_permissions"
    __table_args__ = (UniqueConstraint("role_id", "permission_id", name="uk_role_permissions"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("roles.id"), nullable=False)
    permission_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("permissions.id"), nullable=False)
