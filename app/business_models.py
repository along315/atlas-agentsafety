"""正式业务专用表。旧版本本地演示数据不参与真实渠道判断或记账。"""

from sqlalchemy import Index, JSON, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .core import Base
from .safety_models import iso, uid


class BusinessOrder(Base):
    """渠道复核过的订单快照，按店铺、渠道和外部订单号隔离。"""

    __tablename__ = "safety_business_order"
    shop_id: Mapped[str] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(primary_key=True)
    id: Mapped[str] = mapped_column(primary_key=True)
    product_id: Mapped[str]
    amount_cents: Mapped[int]
    currency: Mapped[str]
    version: Mapped[int]
    status: Mapped[str]
    refund_operation_id: Mapped[str | None]
    updated_at: Mapped[str] = mapped_column(default=iso)


class BusinessApproval(Base):
    """冻结申请时的渠道、商品和支付快照，审批人与申请人必须不同。"""

    __tablename__ = "safety_business_approval"
    __table_args__ = (
        UniqueConstraint("shop_id", "provider", "user_id", "idempotency_key"),
        Index("ix_business_approval_time", "shop_id", "provider", "created_at"),
    )
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    shop_id: Mapped[str]
    provider: Mapped[str]
    user_id: Mapped[str]
    idempotency_key: Mapped[str]
    order_id: Mapped[str]
    order_version: Mapped[int]
    product_id: Mapped[str]
    amount_cents: Mapped[int]
    currency: Mapped[str]
    status: Mapped[str]
    trace_id: Mapped[str]
    request_id: Mapped[str]
    decided_by: Mapped[str | None]
    operation_id: Mapped[str | None]
    created_at: Mapped[str] = mapped_column(default=iso)


class BusinessOperation(Base):
    """持久化写意图与核对结果，按业务对象、请求幂等键与外部流水三层去重。"""

    __tablename__ = "safety_business_operation"
    __table_args__ = (
        UniqueConstraint("shop_id", "kind", "business_key"),
        UniqueConstraint("shop_id", "kind", "user_id", "idempotency_key"),
        UniqueConstraint("shop_id", "provider", "kind", "receipt_id"),
        Index("ix_business_operation_time", "shop_id", "provider", "created_at"),
    )
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    shop_id: Mapped[str]
    provider: Mapped[str]
    kind: Mapped[str]
    user_id: Mapped[str]
    business_key: Mapped[str]
    idempotency_key: Mapped[str]
    resource_id: Mapped[str]
    approval_id: Mapped[str | None]
    amount_cents: Mapped[int | None]
    currency: Mapped[str | None]
    order_version: Mapped[int | None]
    status: Mapped[str]
    code: Mapped[str]
    trace_id: Mapped[str]
    request_id: Mapped[str]
    receipt_id: Mapped[str | None]
    created_at: Mapped[str] = mapped_column(default=iso)
    updated_at: Mapped[str] = mapped_column(default=iso)


class BusinessJournal(Base):
    """不可通过业务接口修改的交易过程记录，按风控请求号关联脱敏审计。"""

    __tablename__ = "safety_business_journal"
    __table_args__ = (Index("ix_business_journal_operation", "shop_id", "provider", "operation_id", "created_at"),)
    request_id: Mapped[str] = mapped_column(primary_key=True)
    shop_id: Mapped[str]
    provider: Mapped[str]
    operation_id: Mapped[str]
    trace_id: Mapped[str]
    status: Mapped[str]
    code: Mapped[str]
    created_at: Mapped[str]


class BusinessCard(Base):
    """本人授权的正式卡片，只保存经过结构与对象对账的服务端业务字段。"""

    __tablename__ = "safety_business_card"
    request_id: Mapped[str] = mapped_column(primary_key=True)
    shop_id: Mapped[str]
    provider: Mapped[str]
    user_id: Mapped[str]
    kind: Mapped[str]
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(default=iso)
