"""gateway 服务 ORM 模型聚合导出（Alembic 与业务代码共用）。"""
from app.models.auth import Permission, Role, RolePermission, User, UserRole
from app.models.base import Base

__all__ = ["Base", "User", "Role", "Permission", "UserRole", "RolePermission"]
