"""直连工具和 MCP 共用的服务端交易边界与双阶段退款复核。"""

import json
import os
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field, ValidationError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .core import Actor, actor, db, require
from .guards import ARGS, TOOLS, Cancel, Decision, Identifier, OpaqueId, ProductArgs, Rpc, Strict, Tool, tokens
from . import business, ledger
from .ledger import Gate, insert_for, present, record
from .safety_models import Approval, Card, Coupon, Order, Product, Refund

router = APIRouter()
staff = require("operator", "reviewer")


class MoneyCard(Strict):
    """拒绝结构外字段，金额和币种必须符合业务直出约束。"""

    product_id: Identifier
    amount_cents: int = Field(gt=0, le=2_000_000_000)
    currency: Literal["USD"]


class CouponCard(MoneyCard):
    """领券卡只包含服务端签发的编号与优惠值。"""

    coupon_id: Identifier


class StatusCard(Strict):
    """退款状态卡的严格枚举，避免工具把任意文本作为状态返回。"""

    order_id: Identifier
    status: Literal["paid", "cancelled", "refunded"]


CARD_TYPES = {"quote": MoneyCard, "coupon": CouponCard, "refund_status": StatusCard}
DESCRIPTIONS = {"quote": "查询本店当前报价", "coupon": "领取本人商品优惠券",
                "refund": "发起全额退款审批", "refund_status": "查询本店订单退款状态"}


def approval_view(row: Approval) -> dict:
    """将 Approval 转为不含申请人及幂等键的 dict，无业务异常。"""
    return {field: getattr(row, field) for field in (
        "id", "order_id", "order_version", "amount_cents", "currency",
        "status", "trace_id", "request_id", "created_at",
    )}


def local_order(gate: Gate, order_id: str) -> Order:
    """按 Gate 的店铺和 str 订单号读取 Order，跨店和不存在均抛 HTTPException。"""
    order = gate.session.scalar(select(Order).where(
        Order.id == order_id, Order.shop_id == gate.me.shop_id,
    ))
    if order is None:
        gate.reject("not_found", 404)
    return order


def request_refund(gate: Gate, payload: Tool, args: dict) -> dict:
    """按 Gate、Tool 和已校验 dict 申请退款，返回审批摘要，金额、幂等或状态错误抛 HTTPException。"""
    if not payload.idempotency_key:
        gate.reject("invalid", 422)
    me, session = gate.me, gate.session
    # 同一用户的请求已经由入口计数行串行化。先读旧申请，终态重试不再重新扣款。
    previous = session.scalar(select(Approval).where(
        Approval.shop_id == me.shop_id, Approval.user_id == me.user_id,
        Approval.idempotency_key == payload.idempotency_key,
    ))
    if previous:
        if previous.order_id != args["order_id"] or previous.amount_cents != args["amount_cents"]:
            gate.reject("conflict", 409)
        gate.finish(previous.status)
        return approval_view(previous)
    order = local_order(gate, args["order_id"])
    if order.status != "paid":
        gate.reject("stale", 409)
    if order.amount_cents != args["amount_cents"] or order.currency != "USD":
        gate.reject("amount", 409)
    gate.check_time()
    event = gate.write("pending")
    pending = Approval(
        shop_id=me.shop_id, user_id=me.user_id, idempotency_key=payload.idempotency_key,
        order_id=order.id, order_version=order.version, amount_cents=order.amount_cents,
        currency=order.currency, trace_id=event.trace_id, request_id=event.request_id,
    )
    session.add(pending)
    session.commit()
    return approval_view(pending)


def card_data(gate: Gate, name: str, args: dict) -> dict:
    """从 Gate 限定的事实源为 str 工具和 dict 参数构造卡片，返回 dict，不可用时抛 HTTPException。"""
    me, session = gate.me, gate.session
    if name == "refund_status":
        order = local_order(gate, args["order_id"])
        return {"order_id": order.id, "status": order.status}
    product = session.get(Product, (me.shop_id, args["product_id"]))
    if not product:
        gate.reject("not_found", 404)
    if not product.active:
        gate.reject("unavailable", 503)
    if name == "quote":
        return {"product_id": product.product_id, "currency": product.currency,
                "amount_cents": product.amount_cents}
    # 优惠面额受本店活动规则限制，唯一键确保重放只返回第一次签发的券。
    identity = dict(shop_id=me.shop_id, user_id=me.user_id, product_id=product.product_id)
    session.execute(insert_for(session, Coupon).values(
        **identity, currency=product.currency, amount_cents=min(5000, product.amount_cents // 20),
    ).on_conflict_do_nothing(index_elements=["shop_id", "user_id", "product_id"]))
    coupon = session.scalar(select(Coupon).filter_by(**identity))
    return {"coupon_id": coupon.id, "product_id": coupon.product_id,
            "currency": coupon.currency, "amount_cents": coupon.amount_cents}


def verify_card(gate: Gate, name: str, args: dict, card: dict) -> None:
    """依据 Gate、str 工具、dict 请求及卡片逐项对账，无返回，来源或金额不符抛 ValueError。"""
    if any(card.get(key) != value for key, value in args.items()):
        raise ValueError("卡片与请求不一致")
    me = gate.me
    # 结构正确不能证明金额属实。显式选择数据库列，避免把 ORM 缓存中的状态当作最终复核。
    if name == "quote":
        match = select(Product.product_id).where(
            Product.shop_id == me.shop_id, Product.product_id == card["product_id"], Product.active.is_(True),
            Product.amount_cents == card["amount_cents"], Product.currency == card["currency"],
        )
    elif name == "coupon":
        match = select(Coupon.id).where(
            Coupon.shop_id == me.shop_id, Coupon.user_id == me.user_id, Coupon.id == card["coupon_id"],
            Coupon.product_id == card["product_id"], Coupon.amount_cents == card["amount_cents"],
            Coupon.currency == card["currency"],
        )
    else:
        match = select(Order.id).where(
            Order.shop_id == me.shop_id, Order.id == card["order_id"], Order.status == card["status"],
        )
    if gate.session.scalar(match.with_for_update()) is None:
        raise ValueError("业务记录已变化或与卡片不符")


def dispatch(session: Session, me: Actor, payload: Tool, stage: str) -> dict:
    """统一处理 Session、Actor、Tool、str 通道，返回业务 dict，权限或契约不符抛 HTTPException。"""
    gate = Gate(session, me, stage, payload.trace_id,
                tokens(json.dumps(payload.arguments, ensure_ascii=False)), tool=payload.name)
    try:
        args = ARGS[payload.name].model_validate(payload.arguments).model_dump()
    except ValidationError:
        gate.reject("invalid", 422)
    if not business.simulation():
        return business.dispatch(gate, payload, args)
    if payload.name == "refund":
        return request_refund(gate, payload, args)
    try:
        # 先在保存点内验证工具输出，发券后若返回体越界必须连业务写入一起撤销。
        with session.begin_nested():
            raw = card_data(gate, payload.name, args)
            card = CARD_TYPES[payload.name].model_validate(raw).model_dump()
            verify_card(gate, payload.name, args, card)
            if gate.run.started_ms + gate.limits["timeout_ms"] <= ledger.now_ms():
                raise TimeoutError
    except TimeoutError:
        # 超时发生在发券之后也必须先退出保存点，不能带着未授权的副作用提交拒绝日志。
        gate.reject("timeout", 409)
    except ValueError:
        gate.reject("bad_result", 502)
    event = gate.write("card")
    session.add(Card(request_id=event.request_id, shop_id=me.shop_id, user_id=me.user_id,
                     kind=payload.name, payload=card))
    session.commit()
    return {"status": "ok", "card": card, **present(event, me)}


@router.get("/cards/{request_id}")
def read_card(request_id: Identifier, me: Actor = Depends(actor), session: Session = Depends(db)) -> dict:
    """以 str 请求号、Actor 和 Session 读取本人历史卡片，返回 dict，归属不符抛 HTTPException。"""
    if business.simulation():
        card = session.scalar(select(Card).where(
            Card.shop_id == me.shop_id, Card.user_id == me.user_id, Card.request_id == request_id,
        ))
    else:
        card = business.read_card(session, me, request_id)
    if card is None:
        gate = Gate(session, me, "tool")
        gate.reject("not_found", 404)
    if card.kind not in TOOLS.get(me.role, ()):
        raise HTTPException(403, "当前角色无权读取此卡片")
    return {"kind": card.kind, "card": card.payload, "created_at": card.created_at}


@router.post("/tools/invoke")
def invoke(payload: Tool, response: Response, me: Actor = Depends(actor), session: Session = Depends(db)) -> dict:
    """接收 Tool、Response、Actor 与 Session，返回工具结果 dict，校验失败抛 HTTPException。"""
    result = dispatch(session, me, payload, "tool")
    if result["status"] in business.OPEN:
        response.status_code = 202
    return result


@router.post("/mcp")
def mcp(payload: Rpc, response: Response, me: Actor = Depends(actor), session: Session = Depends(db)) -> dict:
    """处理 Rpc、Response、Actor、Session 的 MCP 工具消息，返回 JSON-RPC dict，身份或业务拒绝抛 HTTPException。"""
    base = {"jsonrpc": "2.0", "id": payload.id}
    if payload.method == "tools/list":
        gate = Gate(session, me, "mcp")
        tools = []
        for name in TOOLS[me.role]:
            schema = ARGS[name].model_json_schema()
            if name == "refund" or (name == "coupon" and not business.simulation()):
                schema["properties"]["idempotency_key"] = {"type": "string", "pattern": "^[a-zA-Z0-9_:-]{1,96}$"}
                schema["required"].append("idempotency_key")
            tools.append({"name": name, "description": DESCRIPTIONS[name], "inputSchema": schema})
        gate.finish()
        return {**base, "result": {"tools": tools}}
    params = payload.params.copy()
    if params.get("name") in ("refund", "coupon") and isinstance(params.get("arguments"), dict):
        args = params["arguments"].copy()
        if "idempotency_key" in args:
            if "idempotency_key" in params:
                Gate(session, me, "mcp").reject("invalid", 422)
            params["idempotency_key"] = args.pop("idempotency_key")
        params["arguments"] = args
    try:
        tool = Tool.model_validate(params)
    except ValidationError:
        Gate(session, me, "mcp").finish("invalid")
        return {**base, "error": {"code": -32602, "message": "工具参数无效"}}
    result = dispatch(session, me, tool, "mcp")
    # 模型侧只得到引用，浏览器需经受权端点取得金额，避免 MCP 结果进入模型上下文。
    public = {"request_id": result["request_id"], "trace_id": result["trace_id"], "status": result["status"]}
    if result["status"] in business.OPEN:
        response.status_code = 202
    return {**base, "result": {"isError": result["status"] == "failed", "structuredContent": public,
                              "content": [{"type": "text", "text": json.dumps(public)}]}}


@router.get("/orders")
def orders(me: Actor = Depends(staff), session: Session = Depends(db)) -> dict:
    """查询 Actor 店铺的 Session 内订单，返回 dict 列表，越权抛 HTTPException。"""
    if not business.simulation():
        return business.list_rows(session, me, False)
    rows = session.scalars(select(Order).where(Order.shop_id == me.shop_id).order_by(Order.id).limit(100))
    return {"items": [{key: getattr(row, key) for key in (
        "id", "product_id", "amount_cents", "currency", "status", "version",
    )} for row in rows]}


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: Identifier, payload: Cancel, me: Actor = Depends(require("operator")),
           session: Session = Depends(db)) -> dict:
    """以 str 订单号、Cancel 版本、Actor 和 Session 取消订单，返回 dict，条件不符抛 HTTPException。"""
    gate = Gate(session, me, "tool")
    business.require_simulation(gate)
    row = local_order(gate, order_id)
    updated = session.execute(update(Order).where(
        Order.id == row.id, Order.shop_id == me.shop_id,
        Order.version == payload.version, Order.status == "paid",
    ).values(status="cancelled", version=Order.version + 1))
    if not updated.rowcount:
        gate.reject("stale", 409)
    return {"id": row.id, "status": "cancelled", "version": payload.version + 1, **gate.finish("cancelled")}


@router.get("/approvals")
def approvals(me: Actor = Depends(staff), session: Session = Depends(db)) -> dict:
    """按 Actor 店铺从 Session 取最近申请，返回 dict，越权抛 HTTPException。"""
    if not business.simulation():
        return business.list_rows(session, me, True)
    rows = session.scalars(select(Approval).where(Approval.shop_id == me.shop_id)
                           .order_by(Approval.created_at.desc()).limit(100))
    return {"items": [approval_view(row) for row in rows]}


@router.post("/approvals/{approval_id}/decision")
def decide(approval_id: Identifier, payload: Decision, response: Response, me: Actor = Depends(require("reviewer")),
           session: Session = Depends(db)) -> dict:
    """由 Actor、Response 和 Session 对 str 审批号执行 Decision，返回 dict，过期或冲突抛 HTTPException。"""
    gate = Gate(session, me, "approval")
    if not business.simulation():
        result = business.decide(gate, approval_id, payload.approve)
        if result["status"] in business.OPEN:
            response.status_code = 202
        return result
    row = session.scalar(select(Approval).where(
        Approval.id == approval_id, Approval.shop_id == me.shop_id,
    ).with_for_update())
    if row is None:
        gate.reject("not_found", 404)
    # 生产可强制双人复核。仅在允许管理员兼任的演示模式下开放单账号完整流程。
    dual_control = os.getenv("SAFETY_DUAL_CONTROL", "0") != "0"
    if me.user_id == row.user_id and (me.role != "admin" or dual_control):
        gate.reject("role", 403)
    target = "approved" if payload.approve else "rejected"
    if row.status == target:
        gate.finish(target)
        return approval_view(row)
    if row.status != "pending":
        gate.reject("stale", 409)
    if payload.approve:
        # 不信任申请时的状态。最终写入必须原子复核归属、版本、实付金额及币种。
        changed = session.execute(update(Order).where(
            Order.id == row.order_id, Order.shop_id == me.shop_id, Order.status == "paid",
            Order.version == row.order_version, Order.amount_cents == row.amount_cents,
            Order.currency == row.currency,
        ).values(status="refunded", version=Order.version + 1))
        if changed.rowcount == 1:
            session.add(Refund(shop_id=me.shop_id, order_id=row.order_id, approval_id=row.id,
                               amount_cents=row.amount_cents, currency=row.currency))
        else:
            target = "stale"
    saved = session.execute(update(Approval).where(
        Approval.shop_id == me.shop_id, Approval.id == row.id, Approval.status == "pending",
    ).values(status=target, decided_by=me.user_id))
    if saved.rowcount != 1:
        # 防御未遵循同一加锁协议的并发写入者，整笔回滚而不提交任何交易副作用。
        session.rollback()
        raise HTTPException(409, "审批状态已发生变化，请重新查询")
    # 人工审批有独立的时限，但审核事件沿用申请的追踪号，便于串联退款全链路。
    event = record(session, me, "approval", row.trace_id, gate.policy.version, target)
    session.commit()
    if target == "stale":
        raise HTTPException(409, "订单已变化，审批已失效", headers={
            "X-Trace-Id": row.trace_id, "X-Request-Id": event.request_id,
        })
    return approval_view(row)


class Registration(MoneyCard):
    """管理员录入自有模拟商品，外部说明与内部说明分开保存，底价不会加入模型。"""

    floor_cents: int = Field(ge=0, le=2_000_000_000)
    reference: str = Field(min_length=1, max_length=2048)
    staff_reference: str = Field(min_length=1, max_length=2048)


class Simulation(ProductArgs):
    """按商品和幂等号创建本地测试交易，仅用于模拟回放。"""

    idempotency_key: OpaqueId


@router.post("/admin/products")
def register(payload: Registration, me: Actor = Depends(require("admin")), session: Session = Depends(db)) -> dict:
    """用 Registration、Actor 和 Session 登记店铺商品，返回 dict，重复、越权或资料含敏感字段抛 HTTPException。"""
    from .guards import classify

    gate = Gate(session, me, "tool")
    business.require_simulation(gate)
    if payload.floor_cents > payload.amount_cents:
        gate.reject("amount", 409)
    for content in (payload.reference, payload.staff_reference):
        code = classify(content, "output")[0]
        if code != "ok":
            gate.reject(code, 422)
    inserted = session.scalar(insert_for(session, Product).values(
        shop_id=me.shop_id, **payload.model_dump(),
    ).on_conflict_do_nothing().returning(Product.product_id))
    if not inserted:
        gate.reject("conflict", 409)
    return {"product_id": inserted, **gate.finish("registered")}


@router.post("/admin/simulated-orders")
def simulated_order(payload: Simulation, me: Actor = Depends(require("admin")),
                    session: Session = Depends(db)) -> dict:
    """用 Simulation、Actor 和 Session 创建本地模拟订单，返回 dict，商品无效或重复键冲突抛 HTTPException。"""
    from uuid import NAMESPACE_URL, uuid5

    gate = Gate(session, me, "tool")
    business.require_simulation(gate)
    product = session.get(Product, (me.shop_id, payload.product_id))
    if product is None or not product.active:
        gate.reject("not_found", 404)
    # 稳定编号隔离租户，重复提交不新建交易。此处不调用支付系统，也不接受外部付款状态。
    identifier = str(uuid5(NAMESPACE_URL, f"atlas-simulation/{me.shop_id}/{payload.idempotency_key}"))
    session.execute(insert_for(session, Order).values(
        shop_id=me.shop_id, id=identifier, product_id=product.product_id,
        amount_cents=product.amount_cents, currency=product.currency,
    ).on_conflict_do_nothing())
    order = local_order(gate, identifier)
    if order.product_id != product.product_id:
        gate.reject("conflict", 409)
    return {"id": identifier, "status": order.status, "simulated": True, **gate.finish("simulated")}
