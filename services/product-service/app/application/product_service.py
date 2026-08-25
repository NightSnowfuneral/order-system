"""Application Service：商品用例编排（创建 / 上下架 / 查询 / 详情 / 分类）。

数据隔离（docs/permission-model.md / 安全模块）：
- MERCHANT 操作：merchant_id 强制取当前用户（payload.merchant_id），禁止操作他人商品 → 403
- BUYER 查询：只能看到允许购买的商品（status=ON_SALE），SKU 仅返回在售 SKU
- 创建商品默认 OFF_SALE：显式上架后才允许购买（状态机见 app/domain/constants.py）
"""
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.constants import (
    CATEGORY_ACTIVE,
    SPU_OFF_SALE,
    SPU_ON_SALE,
    assert_positive_price,
    assert_skus_present,
    assert_spu_can_publish,
    assert_spu_can_unpublish,
)
from app.infrastructure.repositories import CategoryRepository, SkuRepository, SpuRepository
from app.models.product import Category, Sku, Spu
from app.schemas.product import (
    CategoryOut,
    ProductPageOut,
    SkuCreate,
    SkuInternalOut,
    SkuOut,
    SpuCreate,
    SpuDetailOut,
    SpuOut,
)
from shared import errors
from shared.db import utcnow
from shared.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from shared.security import ROLE_MERCHANT, ROLE_SYSTEM, MerchantDataScope

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


class ProductService:
    """商品应用服务（session 由 get_db 依赖注入，事务边界 = 请求边界）。"""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.spus = SpuRepository(session)
        self.skus = SkuRepository(session)
        self.category_repo = CategoryRepository(session)  # 注意：不叫 categories，避免遮蔽同名方法

    # ---------------- 创建 ----------------
    def create_spu(self, user: dict, data: SpuCreate) -> SpuDetailOut:
        """创建 SPU + 多个 SKU（同事务提交）。merchant_id 强制取当前用户。"""
        scope = MerchantDataScope(user)  # 仅商家可创建商品（403 否则）
        assert_skus_present(data.skus)

        category = self.category_repo.get_by_id(data.category_id)
        if category is None:
            raise NotFoundError("分类不存在", code=errors.NOT_FOUND)
        if category.status != CATEGORY_ACTIVE:
            raise BadRequestError("分类未启用，无法创建商品", code=errors.BAD_REQUEST)

        for sku in data.skus:
            assert_positive_price(sku.price)

        spu_no = data.spu_no or self._gen_no("SPU")
        spu = Spu(
            spu_no=spu_no,
            merchant_id=scope.merchant_id,
            category_id=data.category_id,
            name=data.name.strip(),
            status=SPU_OFF_SALE,  # 领域规则：新建商品默认下架，上架后才允许购买
        )
        try:
            self.spus.create(spu)
            self.session.flush()  # 取得 spu.id 供 SKU 关联（flush 即可能触发唯一约束）

            for i, sku_data in enumerate(data.skus):
                self.skus.create(Sku(
                    sku_no=sku_data.sku_no or self._gen_no("SKU"),
                    spu_id=spu.id,
                    name=sku_data.name.strip(),
                    sale_attrs=sku_data.sale_attrs,
                    price=sku_data.price,
                    status=SPU_OFF_SALE,  # 随 SPU 一起下架，上架后一并可售
                ))
            self.session.commit()
        except IntegrityError:  # 唯一约束兜底：spu_no / sku_no 冲突（flush 或 commit 均可能抛出）
            self.session.rollback()
            raise ConflictError("商品编号冲突（唯一约束），请重试", code=errors.DUPLICATE_OPERATION) from None
        return self.detail(user, spu.id)

    # ---------------- 上下架（状态机） ----------------
    def publish(self, user: dict, spu_id: int) -> SpuOut:
        """上架：OFF_SALE → ON_SALE；重复上架 409；无 SKU 拒绝上架。"""
        scope = MerchantDataScope(user)
        spu = self._get_own_spu(spu_id, scope.merchant_id)
        assert_spu_can_publish(spu.status)
        assert_skus_present(self.skus.list_by_spu(spu_id))  # 上架前置：至少 1 个 SKU
        return self._set_status(spu, SPU_ON_SALE)

    def unpublish(self, user: dict, spu_id: int) -> SpuOut:
        """下架：ON_SALE → OFF_SALE；重复下架 409。"""
        scope = MerchantDataScope(user)
        spu = self._get_own_spu(spu_id, scope.merchant_id)
        assert_spu_can_unpublish(spu.status)
        return self._set_status(spu, SPU_OFF_SALE)

    # ---------------- 查询 / 详情 ----------------
    def query(
        self,
        user: dict,
        *,
        keyword: str | None = None,
        category_id: int | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> ProductPageOut:
        """商品分页查询（数据隔离：商家只见自己的；买家只见允许购买的在售商品）。"""
        page, page_size = self._pagination(page, page_size)
        roles = set(user.get("roles") or [])

        if ROLE_MERCHANT in roles:
            scope = MerchantDataScope(user)
            rows, total = self.spus.page(
                page=page, page_size=page_size, merchant_id=scope.merchant_id,
                category_id=category_id, keyword=keyword, status=status,
            )
        elif ROLE_SYSTEM in roles:
            # 系统内部服务：全量（含状态过滤）
            rows, total = self.spus.page(
                page=page, page_size=page_size, merchant_id=None,
                category_id=category_id, keyword=keyword, status=status,
            )
        else:
            # BUYER 等普通用户：只能看到允许购买的商品（强制 ON_SALE，不区分商家）
            rows, total = self.spus.page(
                page=page, page_size=page_size, merchant_id=None,
                category_id=category_id, keyword=keyword, status=SPU_ON_SALE,
            )
        return ProductPageOut(
            items=[SpuOut.model_validate(r) for r in rows],
            total=total, page=page, page_size=page_size,
        )

    def detail(self, user: dict, spu_id: int) -> SpuDetailOut:
        """商品详情（数据隔离：买家只能看已上架商品；商家只能看自己的）。"""
        roles = set(user.get("roles") or [])

        if ROLE_MERCHANT in roles:
            scope = MerchantDataScope(user)
            spu = self._get_own_spu(spu_id, scope.merchant_id)
            skus = self.skus.list_by_spu(spu_id)  # 商家可见全部 SKU
        elif ROLE_SYSTEM in roles:
            spu = self._get_spu_or_404(spu_id)
            skus = self.skus.list_by_spu(spu_id)
        else:
            # 买家：未上架商品对买家不存在（不泄露）
            spu = self._get_spu_or_404(spu_id)
            if spu.status != SPU_ON_SALE:
                raise NotFoundError("商品不存在或已下架", code=errors.NOT_FOUND)
            skus = self.skus.list_by_spu(spu_id, status=SPU_ON_SALE)  # 仅返回可购买 SKU

        return SpuDetailOut(
            id=spu.id, spu_no=spu.spu_no, merchant_id=spu.merchant_id,
            category_id=spu.category_id, name=spu.name, status=spu.status,
            skus=[SkuOut.model_validate(s) for s in skus],
        )

    # ---------------- 内部查询（SYSTEM 专属，order-service 下单校验） ----------------
    def get_sku_for_order(self, user: dict, sku_id: int) -> SkuInternalOut:
        """内部：SKU + 所属 SPU 快照（下单校验与商品快照来源）。

        返回 SKU 名称/价格（快照）与 SPU 商家归属；可购买性由 order-service
        依据 sku_status/spu_status 判定（本接口只提供事实，不做业务决策）。
        """
        pair = self.skus.get_with_spu(sku_id)
        if pair is None:
            raise NotFoundError("SKU 不存在", code=errors.NOT_FOUND)
        sku, spu = pair
        return SkuInternalOut(
            sku_id=sku.id, sku_no=sku.sku_no, sku_name=sku.name, sku_price=sku.price,
            sku_status=sku.status, spu_id=spu.id, spu_name=spu.name,
            spu_status=spu.status, merchant_id=spu.merchant_id,
        )

    # ---------------- 分类 ----------------
    def categories(self, user: dict) -> list[CategoryOut]:
        """分类查询：仅返回启用分类。"""
        # 校验登录身份（BUYER/MERCHANT/SYSTEM 均可，权限依赖已在 API 层校验）
        return [CategoryOut.model_validate(c) for c in self.category_repo.list_active()]

    # ---------------- 内部辅助 ----------------
    def _get_own_spu(self, spu_id: int, merchant_id: int) -> Spu:
        """商家只能操作自己的商品：查不到（他人商品）→ 403。"""
        spu = self.spus.get_by_merchant_and_id(spu_id, merchant_id)
        if spu is None:
            raise ForbiddenError("无权操作该商品（非本商家商品）", code=errors.FORBIDDEN)
        return spu

    def _get_spu_or_404(self, spu_id: int) -> Spu:
        spu = self.spus.get_by_id(spu_id)
        if spu is None:
            raise NotFoundError("商品不存在", code=errors.NOT_FOUND)
        return spu

    def _set_status(self, spu: Spu, status: str) -> SpuOut:
        spu.status = status
        spu.updated_at = utcnow()
        # SKU 随 SPU 级联上下架：上架后 SKU 一并可售，下架后全部停止售卖
        for sku in self.skus.list_by_spu(spu.id):
            sku.status = status
            sku.updated_at = utcnow()
        self.session.commit()
        return SpuOut.model_validate(spu)

    @staticmethod
    def _pagination(page: int, page_size: int) -> tuple[int, int]:
        page = max(1, page)
        page_size = min(max(1, page_size), MAX_PAGE_SIZE)
        return page, page_size

    @staticmethod
    def _gen_no(prefix: str) -> str:
        """生成业务编号（唯一索引兜底）：前缀 + 时间戳 + 随机。"""
        ts = utcnow().strftime("%Y%m%d%H%M%S")
        return f"{prefix}{ts}{uuid.uuid4().hex[:6].upper()}"
