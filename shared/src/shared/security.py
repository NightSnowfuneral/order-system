"""统一安全模块：角色/权限常量 + 数据范围（DataScope）—— 越权防护的核心。

- 角色常量与权限常量与 database/init/02-seed-data.sql 保持一致（3 角色 / 27 权限）。
- DataScope 三件套：业务查询强制附加数据范围条件，杜绝横向越权：
    BuyerDataScope    → 仅能看到 buyer_id == 当前用户 的数据
    MerchantDataScope → 仅能看到 merchant_id == 当前商家 的数据
    SystemDataScope   → 仅内部服务身份（service token / SYSTEM 角色），无数据边界
- 用法（业务层）：
    user = Depends(require_permission(settings.jwt_secret, "order:view"))
    scope = BuyerDataScope(user)
    rows = session.scalars(select(Order).where(scope.where(Order.buyer_id))).all()
"""
from typing import Any

from sqlalchemy import true

from shared import errors
from shared.auth import SERVICE_TOKEN, USER_TOKEN
from shared.exceptions import ForbiddenError, UnauthorizedError

# ---------------- 角色常量（与 database/init/02-seed-data.sql roles 表一致） ----------------
ROLE_BUYER = "BUYER"
ROLE_MERCHANT = "MERCHANT"
ROLE_SYSTEM = "SYSTEM"
ROLES = (ROLE_BUYER, ROLE_MERCHANT, ROLE_SYSTEM)


class PERM:
    """权限常量（code 与 database/init/02-seed-data.sql permissions 表一一对应，资源:动作）。

    角色-权限装配见 02-seed-data.sql 的 role_permissions：
    BUYER 11 项 / MERCHANT 10 项 / SYSTEM 13 项。
    """
    # 商品
    PRODUCT_CREATE = "product:create"
    PRODUCT_UPDATE = "product:update"
    PRODUCT_VIEW = "product:view"
    # 库存
    INVENTORY_VIEW = "inventory:view"
    INVENTORY_ADJUST = "inventory:adjust"
    INVENTORY_RESERVE = "inventory:reserve"
    INVENTORY_RELEASE = "inventory:release"
    INVENTORY_CONFIRM = "inventory:confirm"
    # 订单（_self = 买家自己的订单；裸名 = SYSTEM 内部操作）
    ORDER_CREATE = "order:create"
    ORDER_VIEW = "order:view"  # 内部：SYSTEM 服务间查询订单
    ORDER_VIEW_SELF = "order:view_self"
    ORDER_VIEW_MERCHANT = "order:view_merchant"
    ORDER_CANCEL = "order:cancel"  # 内部：SYSTEM 超时取消
    ORDER_CANCEL_SELF = "order:cancel_self"
    ORDER_SHIP = "order:ship"
    ORDER_CONFIRM = "order:confirm"  # 内部：SYSTEM 自动确认收货
    ORDER_CONFIRM_SELF = "order:confirm_self"
    ORDER_REFUND = "order:refund"  # 内部：SYSTEM 售后审核通过后订单迁移 REFUNDING
    # 支付（_self = 买家自己的支付；callback/refund = SYSTEM 内部）
    PAYMENT_CREATE = "payment:create"
    PAYMENT_VIEW_SELF = "payment:view_self"
    PAYMENT_CALLBACK = "payment:callback"
    PAYMENT_REFUND = "payment:refund"  # 内部：SYSTEM 售后执行退款
    # 物流（_self = 买家自己的物流；裸名 = SYSTEM 内部操作；sync = SYSTEM 状态同步）
    LOGISTICS_CREATE = "logistics:create"  # 内部：SYSTEM 发货时创建物流单
    LOGISTICS_VIEW = "logistics:view"  # 内部：SYSTEM 服务间查询物流（订单详情聚合）
    LOGISTICS_VIEW_SELF = "logistics:view_self"
    LOGISTICS_SYNC = "logistics:sync"  # 内部：SYSTEM 物流状态同步（模拟第三方回传）
    # 售后（C-7 与 seed id 20-24 对齐：receive=确认收货并退款；view_self=买家查询自己的售后）
    AFTER_SALE_CREATE = "after_sale:create"
    AFTER_SALE_AUDIT = "after_sale:audit"
    AFTER_SALE_RETURN_SHIP = "after_sale:return_ship"
    AFTER_SALE_RECEIVE = "after_sale:receive"
    AFTER_SALE_VIEW_SELF = "after_sale:view_self"
    # 系统
    SYSTEM_JOB = "system:job"
    SYSTEM_MQ = "system:mq"
    SYSTEM_SYNC = "system:sync"


# ---------------- 数据范围 ----------------
class BuyerDataScope:
    """BUYER 数据范围：强制 buyer_id == 当前用户（防买家横向越权）。

    仅接受「用户 token 且角色含 BUYER」；业务查询必须附加 where() 条件。
    """

    def __init__(self, user: dict) -> None:
        self.user = user
        if user.get("token_type") != USER_TOKEN:
            raise ForbiddenError("业务端点需要用户 token", code=errors.TOKEN_TYPE_MISMATCH)
        if ROLE_BUYER not in set(user.get("roles") or []):
            raise ForbiddenError("仅买家可访问该数据", code=errors.FORBIDDEN)
        if "user_id" not in user:
            raise UnauthorizedError("缺少用户身份", code=errors.UNAUTHORIZED)

    @property
    def user_id(self) -> int:
        return int(self.user["user_id"])

    def where(self, column: Any) -> Any:
        """返回强制过滤条件：column == 当前用户 id。"""
        return column == self.user_id


class MerchantDataScope:
    """MERCHANT 数据范围：强制 merchant_id == 当前商家（防商家横向越权）。

    仅接受「用户 token 且角色含 MERCHANT 且 payload 携带 merchant_id」。
    """

    def __init__(self, user: dict) -> None:
        self.user = user
        if user.get("token_type") != USER_TOKEN:
            raise ForbiddenError("业务端点需要用户 token", code=errors.TOKEN_TYPE_MISMATCH)
        if ROLE_MERCHANT not in set(user.get("roles") or []):
            raise ForbiddenError("仅商家可访问该数据", code=errors.FORBIDDEN)
        merchant_id = user.get("merchant_id")
        if not merchant_id:
            raise ForbiddenError("商家身份缺少 merchant_id", code=errors.FORBIDDEN)
        self._merchant_id = int(merchant_id)

    @property
    def merchant_id(self) -> int:
        return self._merchant_id

    def where(self, column: Any) -> Any:
        """返回强制过滤条件：column == 当前商家 merchant_id。"""
        return column == self._merchant_id


class SystemDataScope:
    """SYSTEM 数据范围：仅允许内部服务身份（service token 或 SYSTEM 角色），无数据边界。"""

    def __init__(self, user: dict) -> None:
        self.user = user
        token_type = user.get("token_type")
        roles = set(user.get("roles") or [])
        if token_type != SERVICE_TOKEN and ROLE_SYSTEM not in roles:
            raise ForbiddenError("仅系统内部服务可访问", code=errors.FORBIDDEN)

    def where(self, column: Any) -> Any:
        """内部服务无数据边界：恒真条件。"""
        return true()
