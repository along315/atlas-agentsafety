"""受信交易通道编排。先记录意图并提交，调用后只根据核对通过的渠道事实确认终态。"""

import json
import os
import time
from typing import NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .business_channel import (
    Channel, ChannelError, OrderReply, QuoteReply, ReceiptReply, call, connection, fetch_order, simulation,
)
from .business_models import BusinessApproval, BusinessCard, BusinessJournal, BusinessOperation, BusinessOrder
from .core import Account, Actor, actor, db, require
from .guards import Identifier, OrderArgs, REASONS, Tool
from .ledger import Gate, insert_for, now_ms, present, record
from .safety_models import Event, Handoff, iso, uid

router = APIRouter()
staff = require("operator", "reviewer")
OPEN = {"processing", "uncertain"}


def channel_or_none(shop: str) -> Channel | None:
    """按 str 店铺加载连接，返回 Channel 或 None，非法配置统一视为不可用。"""
    try:
        return connection(shop)
    except ChannelError:
        return None


def connected(gate: Gate) -> Channel:
    """为 Gate 解析唯一的正式 Channel，缺失时审计并抛 HTTPException。"""
    channel = channel_or_none(gate.me.shop_id)
    if not channel:
        gate.reject("channel_off", 503)
    return channel


def require_simulation(gate: Gate) -> None:
    """仅允许演练 Gate 执行本地交易，无返回，正式通道抛 HTTPException。"""
    if not simulation():
        gate.reject("simulation_denied", 403)


@router.get("/business")
def mode(me: Actor = Depends(actor)) -> dict:
    """返回 Actor 所在店铺的业务模式 dict，仅披露渠道代号，无业务异常。"""
    channel = channel_or_none(me.shop_id)
    demo = simulation()
    return {"mode": "simulation" if demo else "connected" if channel else "disabled",
            "configured": channel is not None, "provider": channel.provider if channel else None,
            "dual_control": not demo or os.getenv("SAFETY_DUAL_CONTROL", "0") != "0",
            "can_simulate": demo and me.role == "admin"}


def decline(gate: Gate, error: ChannelError) -> NoReturn:
    """把 Gate 和 ChannelError 转为有审计编号的 HTTPException，无正常返回。"""
    code = str(error)
    gate.reject(code, {"bad_result": 502, "not_found": 404, "stale": 409}.get(code, 503))


def store_order(session: Session, source: OrderReply) -> BusinessOrder:
    """在 Session 内按 OrderReply 保存单调版本，返回 BusinessOrder，回滚版本或同版异内容抛 ChannelError。"""
    key = {"shop_id": source.shop_id, "provider": source.provider, "id": source.order_id}
    fields = source.model_dump(exclude={"shop_id", "provider", "order_id"})
    session.execute(insert_for(session, BusinessOrder).values(**key, **fields).on_conflict_do_nothing())
    row = session.scalar(select(BusinessOrder).filter_by(**key).with_for_update().execution_options(populate_existing=True))
    if source.version < row.version:
        raise ChannelError("stale")
    if source.version == row.version:
        if any(getattr(row, name) != value for name, value in fields.items()):
            raise ChannelError("stale")
        return row
    # 支付终态不可退回已支付，也不能改变原订单的商品身份。
    if row.product_id != source.product_id:
        raise ChannelError("stale")
    if row.status != "paid" and any(getattr(row, k) != v for k, v in fields.items() if k != "version"):
        raise ChannelError("stale")
    for name, value in fields.items():
        setattr(row, name, value)
    row.updated_at = iso()
    session.flush()
    return row


def refresh_order(gate: Gate, channel: Channel, order_id: str) -> BusinessOrder:
    """使用 Gate、Channel 与 str 订单号刷新快照并返回 BusinessOrder，服务或时限异常抛 HTTPException。"""
    try:
        response = fetch_order(channel, order_id, gate.check_time())
        gate.check_time()
        return store_order(gate.session, response)
    except ChannelError as error:
        decline(gate, error)


def order_view(order: BusinessOrder) -> dict:
    """按 BusinessOrder 裁剪返回订单 dict，不公开第三方流水号，无业务异常。"""
    return {key: getattr(order, key) for key in ("id", "product_id", "amount_cents", "currency", "status", "version")}


@router.post("/business/orders/sync")
def sync_order(payload: OrderArgs, me: Actor = Depends(require("operator")),
               session: Session = Depends(db)) -> dict:
    """按 OrderArgs、Actor 和 Session 读取真实订单并落库，返回 dict，归属或来源异常抛 HTTPException。"""
    gate = Gate(session, me, "tool")
    order = refresh_order(gate, connected(gate), payload.order_id)
    return {**order_view(order), **gate.finish("order_synced")}


def approval_view(row: BusinessApproval) -> dict:
    """将 BusinessApproval 投影为可展示的 dict，不包含服务凭据或申请幂等键，无业务异常。"""
    return {key: getattr(row, key) for key in (
        "id", "order_id", "order_version", "amount_cents", "currency", "status",
        "trace_id", "request_id", "created_at", "operation_id",
    )}


def list_rows(session: Session, me: Actor, approvals: bool) -> dict:
    """以 Session、Actor 及 bool 审批标志返回本渠道列表 dict，无配置返回空集，数据库异常向上传递。"""
    channel = channel_or_none(me.shop_id)
    if not channel:
        return {"items": []}
    model = BusinessApproval if approvals else BusinessOrder
    sort = BusinessApproval.created_at if approvals else BusinessOrder.updated_at
    project = approval_view if approvals else order_view
    rows = session.scalars(select(model).where(model.shop_id == me.shop_id, model.provider == channel.provider)
                           .order_by(sort.desc(), model.id).limit(100))
    items = []
    for row in rows:
        item = project(row)
        if approvals:
            item["can_decide"] = me.role in {"admin", "reviewer"} and row.user_id != me.user_id and row.status == "pending"
        items.append(item)
    return {"items": items}


def pending_count(session: Session, me: Actor) -> int:
    """按 Session、Actor 统计当前正式渠道待审数量，返回 int，数据库故障向上传递。"""
    channel = channel_or_none(me.shop_id)
    if not channel:
        return 0
    return session.scalar(select(func.count()).select_from(BusinessApproval).where(
        BusinessApproval.shop_id == me.shop_id, BusinessApproval.provider == channel.provider,
        BusinessApproval.status == "pending",
    ))


def save_card(session: Session, channel: Channel, user_id: str, request_id: str, kind: str, card: dict) -> None:
    """以 Session、Channel、str 用户号、请求号、卡片类别和 dict 内容保存快照，无返回，提交错误由调用方处理。"""
    session.add(BusinessCard(shop_id=channel.shop_id, provider=channel.provider, user_id=user_id,
                             request_id=request_id, kind=kind, payload=card))


def read_card(session: Session, me: Actor, request_id: str) -> BusinessCard | None:
    """按 Session、Actor、str 请求号查询本渠道本人 BusinessCard 或 None，数据库故障向上传递。"""
    channel = channel_or_none(me.shop_id)
    if not channel:
        return None
    return session.scalar(select(BusinessCard).where(
        BusinessCard.shop_id == me.shop_id, BusinessCard.provider == channel.provider,
        BusinessCard.user_id == me.user_id, BusinessCard.request_id == request_id,
    ))


def request_refund(gate: Gate, channel: Channel, payload: Tool, args: dict) -> dict:
    """按 Gate、Channel、Tool 及 dict 参数创建全额申请，返回 dict，错单、重复键错配或金额差异抛 HTTPException。"""
    me, session = gate.me, gate.session
    if not payload.idempotency_key:
        gate.reject("invalid", 422)
    old = session.scalar(select(BusinessApproval).where(
        BusinessApproval.shop_id == me.shop_id, BusinessApproval.provider == channel.provider,
        BusinessApproval.user_id == me.user_id, BusinessApproval.idempotency_key == payload.idempotency_key,
    ))
    if old:
        if old.order_id != args["order_id"] or old.amount_cents != args["amount_cents"]:
            gate.reject("conflict", 409)
        gate.finish("business_replay")
        return approval_view(old)
    order = refresh_order(gate, channel, args["order_id"])
    if order.status != "paid":
        gate.reject("stale", 409)
    if order.amount_cents != args["amount_cents"]:
        gate.reject("amount", 409)
    if gate.session.scalar(select(BusinessOperation.id).where(
        BusinessOperation.shop_id == me.shop_id, BusinessOperation.kind == "refund",
        BusinessOperation.business_key == order.id,
    )):
        gate.reject("conflict", 409)
    event = gate.write("pending")
    approval = BusinessApproval(
        shop_id=me.shop_id, provider=channel.provider, user_id=me.user_id,
        idempotency_key=payload.idempotency_key, order_id=order.id, order_version=order.version,
        product_id=order.product_id, amount_cents=order.amount_cents, currency=order.currency,
        status="pending", trace_id=event.trace_id, request_id=event.request_id,
    )
    session.add(approval)
    session.commit()
    return approval_view(approval)


def operation_view(row: BusinessOperation) -> dict:
    """将 BusinessOperation 转为状态摘要 dict，省略金额和受益人等字段，无业务异常。"""
    return {"reason": REASONS[row.code], **{name: getattr(row, name) for name in (
        "id", "kind", "resource_id", "status", "trace_id", "request_id", "approval_id", "created_at", "updated_at",
    )}}


def journal(gate: Gate, op: BusinessOperation, code: str) -> Event:
    """从 Gate、BusinessOperation 与 str 原因写同事务审计和时间线，返回 Event，数据库错误向上传递。"""
    event = record(gate.session, gate.me, gate.stage, op.trace_id, gate.policy.version, code)
    op.request_id, op.code, op.updated_at = event.request_id, code, event.created_at
    gate.session.add(BusinessJournal(
        request_id=event.request_id, shop_id=op.shop_id, provider=op.provider,
        operation_id=op.id, trace_id=op.trace_id, status=op.status, code=code, created_at=event.created_at,
    ))
    return event


def verify_authority(gate: Gate, approval: BusinessApproval | None) -> None:
    """在 Gate 保存写意图前，对可选 BusinessApproval 复查双方账号，无返回，账号禁用或失权抛 HTTPException。"""
    expected = {gate.me.user_id: {"operator", "admin"}}
    if approval:
        expected = {gate.me.user_id: {"reviewer", "admin"}, approval.user_id: {"operator", "admin"}}
    # 外部预查可能耗时，最终授权要读取仍启用的本店账号。固定加锁顺序避免相互审批造成锁顺序反转。
    rows = gate.session.execute(select(Account.id, Account.role).where(
        Account.shop_id == gate.me.shop_id, Account.enabled.is_(True), Account.id.in_(list(expected)),
    ).order_by(Account.id).with_for_update()).all()
    if len(rows) != len(expected) or any(role not in expected[user] for user, role in rows):
        gate.reject("role", 403)


def reserve(gate: Gate, channel: Channel, resource: str, key: str,
            approval: BusinessApproval | None = None) -> BusinessOperation:
    """用 Gate、Channel、str 对象和幂等键及可选 BusinessApproval 原子占位，返回操作，冲突抛 HTTPException。"""
    applicant = approval.user_id if approval else gate.me.user_id
    verify_authority(gate, approval)
    gate.check_time()
    # 退款以本店原支付单防重，领券按受益人及商品防重。更换渠道或客户端键也不能重复执行。
    values = dict(
        id=uid(), shop_id=gate.me.shop_id, provider=channel.provider, kind="refund" if approval else "coupon",
        user_id=applicant, idempotency_key=key, resource_id=resource,
        business_key=resource if approval else json.dumps([applicant, resource], separators=(",", ":")),
        approval_id=approval.id if approval else None, amount_cents=approval.amount_cents if approval else None,
        currency=approval.currency if approval else None, order_version=approval.order_version if approval else None,
        status="processing", code="business_sent", trace_id=approval.trace_id if approval else gate.trace,
        request_id=uid(),
    )
    session = gate.session
    inserted = session.scalar(insert_for(session, BusinessOperation).values(**values)
                              .on_conflict_do_nothing().returning(BusinessOperation.id))
    if not inserted:
        if approval:
            approval.status, approval.decided_by = "stale", gate.me.user_id
            gate.trace = approval.trace_id
        gate.reject("conflict", 409)
    op = session.get(BusinessOperation, inserted)
    if approval:
        approval.status, approval.operation_id, approval.decided_by = "processing", op.id, gate.me.user_id
    journal(gate, op, "business_sent")
    # 任何外部写之前必须完成本地持久化。提交后进程崩溃只允许以原操作号核对。
    session.commit()
    return op


def get_receipt(channel: Channel, op: BusinessOperation, send: bool, timeout: float) -> tuple[ReceiptReply, OrderReply | None]:
    """以 Channel、操作、bool 首发开关及 float 秒时限核对回执，返回回执和订单元组，异常抛 ChannelError。"""
    deadline = time.monotonic() + timeout
    values = {"operation_id": op.id, "kind": op.kind, "user_id": op.user_id, "resource_id": op.resource_id}
    if op.kind == "refund" and send:
        # 业务端必须把原订单版本和金额当作原子执行前提，避免预查后付款事实发生变化。
        values.update(amount_cents=op.amount_cents, currency=op.currency, order_version=op.order_version,
                      approval_id=op.approval_id)
    receipt = call(channel, op.kind if send else "receipt", values, ReceiptReply, timeout)
    if (receipt.operation_id != op.id or receipt.kind != op.kind or receipt.resource_id != op.resource_id
            or receipt.user_id != op.user_id):
        raise ChannelError("bad_result")
    if receipt.status != "succeeded":
        if any(value is not None for value in (receipt.receipt_id, receipt.amount_cents, receipt.currency,
                                               receipt.order_version)):
            raise ChannelError("bad_result")
        return receipt, None
    if not receipt.receipt_id or receipt.amount_cents is None or not receipt.currency:
        raise ChannelError("bad_result")
    if op.kind == "coupon":
        if receipt.order_version is not None:
            raise ChannelError("bad_result")
        return receipt, None
    if (receipt.amount_cents != op.amount_cents or receipt.currency != op.currency
            or receipt.order_version != op.order_version):
        raise ChannelError("bad_result")
    # 外部写已消耗的时间不能在终态核对时重新获得，超时只允许进入待确认流程。
    order = fetch_order(channel, op.resource_id, deadline - time.monotonic())
    if (order.status != "refunded" or order.version <= op.order_version or order.currency != op.currency
            or order.amount_cents != op.amount_cents or order.refund_operation_id != op.id):
        raise ChannelError("bad_result")
    return receipt, order


def accept_receipt(session: Session, channel: Channel, op: BusinessOperation,
                   receipt: ReceiptReply, order: OrderReply | None) -> None:
    """用 Session、Channel、操作、已校验回执及可选终态订单落账，无返回，事实冲突抛 ChannelError 或 IntegrityError。"""
    if order is not None:
        approved = session.scalar(select(BusinessApproval).where(
            BusinessApproval.shop_id == op.shop_id, BusinessApproval.provider == op.provider,
            BusinessApproval.id == op.approval_id, BusinessApproval.operation_id == op.id,
            BusinessApproval.status.in_(OPEN),
        ).with_for_update().execution_options(populate_existing=True))
        if (not approved or approved.user_id == approved.decided_by or not approved.decided_by
                or approved.product_id != order.product_id or approved.order_id != order.order_id
                or approved.order_version != op.order_version or approved.amount_cents != order.amount_cents
                or approved.currency != order.currency):
            raise ChannelError("bad_result")
        store_order(session, order)
    op.amount_cents, op.currency, op.receipt_id = receipt.amount_cents, receipt.currency, receipt.receipt_id
    op.status = "succeeded"
    session.flush()


def settle(gate: Gate, channel: Channel, op: BusinessOperation, send: bool) -> BusinessOperation:
    """按 Gate、Channel、操作和 bool 首发标志执行一次写或只读核对，返回最新操作，持久化冲突抛 HTTPException。"""
    session = gate.session
    deadline = gate.run.started_ms + gate.limits["timeout_ms"]
    receipt, order = None, None
    try:
        receipt, order = get_receipt(channel, op, send, (deadline - now_ms()) / 1000)
        if now_ms() >= deadline:
            receipt, order = None, None
    except ChannelError:
        # 连接中断、非严格回执或查询 404 均无法证明交易未发生，禁止据此重新派发。
        pass
    # 对已终态的操作不重复归档、不回退状态。条件更新在 SQLite 与 PostgreSQL 都能选出写入者。
    locked = session.execute(update(BusinessOperation).where(
        BusinessOperation.id == op.id, BusinessOperation.shop_id == channel.shop_id,
        BusinessOperation.provider == channel.provider, BusinessOperation.status.in_(OPEN),
    ).values(updated_at=iso()))
    session.refresh(op)
    if not locked.rowcount:
        record(session, gate.me, gate.stage, op.trace_id, gate.policy.version, "business_replay")
        session.commit()
        return op
    previous = op.status
    op.status, code = "uncertain", "business_unknown"
    if receipt and receipt.status == "failed":
        op.status, code = "failed", "business_failed"
    elif receipt and receipt.status == "processing":
        op.status = "processing" if previous == "processing" else "uncertain"
        code = "business_wait" if op.status == "processing" else "business_unknown"
    elif receipt:
        try:
            # 重复流水或终态冲突只回滚保存点，保留待核对状态和拒绝证据。
            with session.begin_nested():
                accept_receipt(session, channel, op, receipt, order)
            code = "refund_confirmed" if op.kind == "refund" else "coupon_confirmed"
        except (ChannelError, IntegrityError):
            session.refresh(op)
            op.status, code = "uncertain", "business_unknown"
    if op.approval_id:
        status = "approved" if op.status == "succeeded" else op.status
        updated = session.execute(update(BusinessApproval).where(
            BusinessApproval.shop_id == op.shop_id, BusinessApproval.provider == op.provider,
            BusinessApproval.id == op.approval_id, BusinessApproval.operation_id == op.id,
            BusinessApproval.status.in_(OPEN),
        ).values(status=status))
        if updated.rowcount != 1:
            session.rollback()
            raise HTTPException(409, "审批关联已变化，请按操作编号核对")
    event = journal(gate, op, code)
    if op.status == "succeeded" and op.kind == "coupon":
        save_card(session, channel, op.user_id, event.request_id, "coupon", {
            "product_id": op.resource_id, "coupon_id": op.receipt_id,
            "amount_cents": op.amount_cents, "currency": op.currency,
        })
    session.commit()
    return op


def coupon(gate: Gate, channel: Channel, payload: Tool, product_id: str) -> dict:
    """以 Gate、Channel、Tool 和 str 商品号发券或读取原操作，返回 dict，缺幂等键或冲突抛 HTTPException。"""
    if not payload.idempotency_key:
        gate.reject("invalid", 422)
    op = gate.session.scalar(select(BusinessOperation).where(
        BusinessOperation.shop_id == channel.shop_id, BusinessOperation.provider == channel.provider,
        BusinessOperation.kind == "coupon", BusinessOperation.user_id == gate.me.user_id,
        BusinessOperation.idempotency_key == payload.idempotency_key,
    ))
    if op:
        if op.resource_id != product_id:
            gate.reject("conflict", 409)
        gate.finish("business_replay")
    else:
        op = reserve(gate, channel, product_id, payload.idempotency_key)
        op = settle(gate, channel, op, True)
    result = {"operation_id": op.id, "status": op.status, "request_id": op.request_id,
              "trace_id": op.trace_id, "reason": REASONS[op.code]}
    if op.status == "succeeded":
        card = read_card(gate.session, gate.me, op.request_id)
        if not card:
            raise HTTPException(409, "渠道已确认，未找到匹配的业务卡片，请核对")
        return {**result, "status": "ok", "card": card.payload}
    if op.status == "failed":
        raise HTTPException(409, REASONS[op.code], headers={"X-Request-Id": op.request_id, "X-Trace-Id": op.trace_id})
    return result


def dispatch(gate: Gate, payload: Tool, args: dict) -> dict:
    """根据 Gate、Tool 和 dict 校验参数派发正式业务，返回安全结果 dict，越权或服务异常抛 HTTPException。"""
    channel = connected(gate)
    if payload.name == "refund":
        return request_refund(gate, channel, payload, args)
    if payload.name == "coupon":
        return coupon(gate, channel, payload, args["product_id"])
    if payload.name == "quote":
        try:
            reply = call(channel, "quote", {"product_id": args["product_id"], "user_id": gate.me.user_id},
                         QuoteReply, gate.check_time())
        except ChannelError as error:
            decline(gate, error)
        if reply.product_id != args["product_id"] or reply.user_id != gate.me.user_id:
            gate.reject("bad_result", 502)
        card = reply.model_dump(include={"product_id", "currency", "amount_cents", "version"})
    elif payload.name == "refund_status":
        order = refresh_order(gate, channel, args["order_id"])
        card = {"order_id": order.id, "status": order.status}
    else:
        gate.reject("role", 403)
    gate.check_time()
    event = gate.write("card")
    save_card(gate.session, channel, gate.me.user_id, event.request_id, payload.name, card)
    gate.session.commit()
    return {"status": "ok", "card": card, **present(event, gate.me)}


def decide(gate: Gate, approval_id: str, approve: bool) -> dict:
    """由 Gate 审核 str 申请号的 bool 决定，返回审批 dict，越权、状态失效或重放冲突抛 HTTPException。"""
    channel = connected(gate)
    session = gate.session
    row = session.scalar(select(BusinessApproval).where(
        BusinessApproval.id == approval_id, BusinessApproval.shop_id == channel.shop_id,
        BusinessApproval.provider == channel.provider,
    ).with_for_update())
    if not row:
        gate.reject("not_found", 404)
    gate.trace = row.trace_id
    if gate.me.user_id == row.user_id:
        gate.reject("role", 403)
    if row.status != "pending":
        if (approve and row.operation_id) or (not approve and row.status == "rejected"):
            gate.finish("business_replay")
            return approval_view(row)
        gate.reject("stale", 409)
    if not approve:
        row.status, row.decided_by = "rejected", gate.me.user_id
        gate.finish("rejected")
        return approval_view(row)
    # 只在可验证的失效事实下关闭旧审批。服务暂不可用时保留待审，绝不提前发送。
    try:
        source = fetch_order(channel, row.order_id, gate.check_time())
        order = store_order(session, source)
        if (order.status != "paid" or order.version != row.order_version or order.product_id != row.product_id
                or order.amount_cents != row.amount_cents or order.currency != row.currency):
            raise ChannelError("stale")
    except ChannelError as error:
        if str(error) in {"stale", "not_found"}:
            row.status, row.decided_by = "stale", gate.me.user_id
            gate.reject("stale", 409)
        decline(gate, error)
    op = reserve(gate, channel, row.order_id, row.idempotency_key, row)
    settle(gate, channel, op, True)
    session.refresh(row)
    return approval_view(row)


@router.get("/business/operations")
def operations(me: Actor = Depends(staff), session: Session = Depends(db),
               offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=100)) -> dict:
    """用 Actor、Session、int 偏移与上限分页查询本渠道操作，返回 dict，权限不符抛 HTTPException。"""
    channel = channel_or_none(me.shop_id)
    if not channel:
        return {"items": []}
    rows = session.scalars(select(BusinessOperation).where(
        BusinessOperation.shop_id == me.shop_id, BusinessOperation.provider == channel.provider,
    ).order_by(BusinessOperation.status.in_(OPEN).desc(), BusinessOperation.created_at.desc(),
               BusinessOperation.id).offset(offset).limit(limit))
    return {"items": [operation_view(row) for row in rows]}


def unresolved_transfer(session: Session, me: Actor, ticket_id: str) -> bool:
    """按 Session、Actor 和 str 工单号判断关联业务是否未终结，返回 bool，数据库故障向上传递。"""
    return session.scalar(select(BusinessOperation.id).select_from(Handoff).join(
        BusinessJournal, BusinessJournal.request_id == Handoff.request_id,
    ).join(BusinessOperation, BusinessOperation.id == BusinessJournal.operation_id).where(
        Handoff.id == ticket_id, Handoff.shop_id == me.shop_id,
        BusinessJournal.shop_id == me.shop_id, BusinessOperation.shop_id == me.shop_id,
        BusinessOperation.provider == BusinessJournal.provider, BusinessOperation.status.in_(OPEN),
    )) is not None


def operation(session: Session, channel: Channel, operation_id: str) -> BusinessOperation | None:
    """按 Session、Channel 及 str 操作号精确读取 BusinessOperation 或 None，数据库故障向上传递。"""
    return session.scalar(select(BusinessOperation).where(
        BusinessOperation.shop_id == channel.shop_id, BusinessOperation.provider == channel.provider,
        BusinessOperation.id == operation_id,
    ))


@router.post("/business/operations/{operation_id}/reconcile")
def reconcile(operation_id: Identifier, response: Response, me: Actor = Depends(staff),
              session: Session = Depends(db)) -> dict:
    """用 str 操作号、Response、Actor 和 Session 只读核对渠道，返回操作 dict，归属或权限错误抛 HTTPException。"""
    gate = Gate(session, me, "tool")
    channel = connected(gate)
    op = operation(session, channel, operation_id)
    if not op:
        gate.reject("not_found", 404)
    if op.status in OPEN:
        # 释放入口计数锁，避免网络等待阻塞其他店铺的工作。此入口不会再次调用写接口。
        session.commit()
        op = settle(gate, channel, op, False)
    else:
        gate.trace = op.trace_id
        gate.finish("business_replay")
    if op.status in OPEN:
        response.status_code = 202
    return operation_view(op)


@router.get("/business/operations/{operation_id}/history")
def history(operation_id: Identifier, me: Actor = Depends(staff), session: Session = Depends(db)) -> dict:
    """以 str 操作号、Actor 和 Session 读取脱敏状态沿革，返回 dict，跨店或无权限抛 HTTPException。"""
    channel = channel_or_none(me.shop_id)
    if not channel or not operation(session, channel, operation_id):
        raise HTTPException(404, "未找到业务操作")
    rows = session.execute(select(BusinessJournal, Event).join(
        Event, Event.request_id == BusinessJournal.request_id,
    ).where(BusinessJournal.shop_id == channel.shop_id, BusinessJournal.provider == channel.provider,
            BusinessJournal.operation_id == operation_id, Event.shop_id == me.shop_id)
        .order_by(BusinessJournal.created_at.desc()).limit(100))
    return {"items": [{"status": row.status, "reason": REASONS[row.code], "request_id": row.request_id,
                       "trace_id": row.trace_id, "created_at": row.created_at, "role": event.role,
                       "stage": event.stage, "policy_version": event.policy_version,
                       "user_id": event.user_id if me.role in {"admin", "reviewer"} else None}
                      for row, event in rows]}


@router.get("/business/operations/{operation_id}/evidence")
def evidence(operation_id: Identifier, me: Actor = Depends(require("reviewer")),
             session: Session = Depends(db)) -> dict:
    """依据 str 操作号、Actor 与 Session 受权调阅渠道核对字段，返回 dict，越权、缺失或配置异常抛 HTTPException。"""
    gate = Gate(session, me, "tool")
    channel = connected(gate)
    op = operation(session, channel, operation_id)
    if not op:
        gate.reject("not_found", 404)
    gate.trace = op.trace_id
    # 只有已确认回执才显示记账金额。待决申请的金额是审核快照，不能冒充外部结算事实。
    receipt = None
    if op.status == "succeeded":
        receipt = {"receipt_id": op.receipt_id, "amount_cents": op.amount_cents, "currency": op.currency}
    approval = None
    if op.approval_id:
        row = session.scalar(select(BusinessApproval).where(
            BusinessApproval.shop_id == me.shop_id, BusinessApproval.provider == channel.provider,
            BusinessApproval.id == op.approval_id, BusinessApproval.operation_id == op.id,
        ))
        if not row:
            gate.reject("bad_result", 409)
        approval = {**approval_view(row), "requested_by": row.user_id, "decided_by": row.decided_by}
    view = gate.finish("evidence_read")
    return {"operation": operation_view(op), "approval": approval, "receipt": receipt,
            "provider": channel.provider, "audit_request_id": view["request_id"]}
