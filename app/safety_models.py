"""风控域关系模型。事件仅持久化受控枚举和跟踪码，原始输入不入库。"""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import BigInteger, Index, JSON, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .core import Base


def uid() -> str:
    """生成标识。无参数，返回 str 格式的 UUID，随机源不可用时抛出 OSError。"""
    return str(uuid4())


def iso() -> str:
    """生成 UTC 时间。无参数，返回可按字典序排序的 str，无业务异常。"""
    return datetime.now(UTC).isoformat(timespec="microseconds")


class Policy(Base):
    """按店顺序追加的策略快照，复合主键同时保护并发发布。"""

    __tablename__ = "safety_policy"
    shop_id: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    limits: Mapped[dict] = mapped_column(JSON)
    author: Mapped[str]
    created_at: Mapped[str] = mapped_column(default=iso)


class Counter(Base):
    """按身份保存一分钟定窗的计数器，窗口更新复用同一行。"""

    __tablename__ = "safety_counter"
    shop_id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(primary_key=True)
    minute: Mapped[int]
    hits: Mapped[int]


class ConversationRisk(Base):
    """仅保留会话风险位及到期时间，跨轮识别无需存储用户原话。"""

    __tablename__ = "safety_conversation_risk"
    shop_id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(primary_key=True)
    flags: Mapped[int]
    expires_ms: Mapped[int] = mapped_column(BigInteger, index=True)


class Run(Base):
    """每个用户独享一个追踪编号下的总预算，停止后不可继续调用。"""

    __tablename__ = "safety_run"
    shop_id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(primary_key=True)
    trace_id: Mapped[str] = mapped_column(primary_key=True)
    started_ms: Mapped[int] = mapped_column(BigInteger)
    tokens: Mapped[int] = mapped_column(default=0)
    calls: Mapped[int] = mapped_column(default=0)
    steps: Mapped[int] = mapped_column(default=0)
    stopped: Mapped[str | None]


class Event(Base):
    """请求决策兼事务发件箱，后台按未归档时间顺序写入平台审计。"""

    __tablename__ = "safety_event"
    __table_args__ = (
        Index("ix_safety_shop_time", "shop_id", "created_at"),
        Index("ix_safety_shop_trace", "shop_id", "trace_id"),
        Index("ix_safety_outbox", "archived", "created_at"),
    )
    request_id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    trace_id: Mapped[str]
    shop_id: Mapped[str]
    user_id: Mapped[str]
    role: Mapped[str]
    stage: Mapped[str]
    level: Mapped[str]
    allowed: Mapped[bool]
    code: Mapped[str]
    policy_version: Mapped[int]
    created_at: Mapped[str] = mapped_column(default=iso)
    archived: Mapped[bool] = mapped_column(default=False)


class Alert(Base):
    """每店每类风险每天只生成一条告警，同时保留最近一次追踪号和累计次数。"""

    __tablename__ = "safety_alert"
    __table_args__ = (UniqueConstraint("shop_id", "day", "code"),)
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    shop_id: Mapped[str]
    day: Mapped[str]
    code: Mapped[str]
    count: Mapped[int]
    last_seen: Mapped[str]
    trace_id: Mapped[str]


class Handoff(Base):
    """人工处理队列以用户与追踪号去重，保留导致停止的预算及原因。"""

    __tablename__ = "safety_handoff"
    __table_args__ = (UniqueConstraint("shop_id", "user_id", "trace_id"),)
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    shop_id: Mapped[str]
    user_id: Mapped[str]
    trace_id: Mapped[str]
    request_id: Mapped[str]
    code: Mapped[str]
    created_at: Mapped[str] = mapped_column(default=iso)
    resolved_by: Mapped[str | None]


class Product(Base):
    """服务端报价源及分角色知识字段，成本仅供隔离验证，不允许发往模型。"""

    __tablename__ = "safety_product"
    shop_id: Mapped[str] = mapped_column(primary_key=True)
    product_id: Mapped[str] = mapped_column(primary_key=True)
    amount_cents: Mapped[int]
    currency: Mapped[str]
    floor_cents: Mapped[int]
    reference: Mapped[str]
    staff_reference: Mapped[str]
    active: Mapped[bool] = mapped_column(default=True)


class Order(Base):
    """模拟的已付款订单，版本和状态共同参与最终条件写入。"""

    __tablename__ = "safety_order"
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    shop_id: Mapped[str] = mapped_column(index=True)
    product_id: Mapped[str]
    amount_cents: Mapped[int]
    currency: Mapped[str]
    status: Mapped[str] = mapped_column(default="paid")
    version: Mapped[int] = mapped_column(default=1)


class Approval(Base):
    """持久化申请时的订单快照，支持同一申请幂等重放及过时判定。"""

    __tablename__ = "safety_approval"
    __table_args__ = (UniqueConstraint("shop_id", "user_id", "idempotency_key"),)
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    shop_id: Mapped[str]
    user_id: Mapped[str]
    idempotency_key: Mapped[str]
    order_id: Mapped[str]
    order_version: Mapped[int]
    amount_cents: Mapped[int]
    currency: Mapped[str]
    status: Mapped[str] = mapped_column(default="pending")
    trace_id: Mapped[str]
    request_id: Mapped[str]
    decided_by: Mapped[str | None]
    created_at: Mapped[str] = mapped_column(default=iso)


class Refund(Base):
    """订单与退款流水一一对应，唯一键兜底防止多申请重复入账。"""

    __tablename__ = "safety_refund"
    shop_id: Mapped[str] = mapped_column(primary_key=True)
    order_id: Mapped[str] = mapped_column(primary_key=True)
    approval_id: Mapped[str] = mapped_column(unique=True)
    amount_cents: Mapped[int]
    currency: Mapped[str]
    created_at: Mapped[str] = mapped_column(default=iso)


class Coupon(Base):
    """每店每个受益用户对同一商品只允许领券一次。"""

    __tablename__ = "safety_coupon"
    __table_args__ = (UniqueConstraint("shop_id", "user_id", "product_id"),)
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    shop_id: Mapped[str]
    user_id: Mapped[str]
    product_id: Mapped[str]
    amount_cents: Mapped[int]
    currency: Mapped[str]
    created_at: Mapped[str] = mapped_column(default=iso)


class Snapshot(Base):
    """最后一次成功任务的去敏计数快照，按用户和店铺双重隔离。"""

    __tablename__ = "safety_snapshot"
    shop_id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(primary_key=True)
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(default=iso, index=True)


class Regression(Base):
    """保存可复核的回归报告，样本仅来自代码中的合成用例。"""

    __tablename__ = "safety_regression"
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    shop_id: Mapped[str] = mapped_column(index=True)
    policy_version: Mapped[int]
    report: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(default=iso)


class Card(Base):
    """仅用于受权业务展示的卡片快照，与模型引用和普通审计分开存储。"""

    __tablename__ = "safety_card"
    request_id: Mapped[str] = mapped_column(primary_key=True)
    shop_id: Mapped[str]
    user_id: Mapped[str]
    kind: Mapped[str]
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(default=iso)
