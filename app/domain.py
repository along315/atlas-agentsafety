"""智能体安全审计入口。业务决策仅使用已验证身份、店铺事实源与受限操作集合。"""

import json
import os
from typing import Iterator, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import case, func, select, update
from sqlalchemy.orm import Session

from . import business, isolated, operations, regression
from .core import Actor, actor, db, peer, require
from .guards import (
    REASONS, STAFF, SYSTEM, TOOLS, Check, Chunks, Context, Identifier, OpaqueId,
    Limits, buffered, classify, tokens,
)
from .ledger import DEFAULTS, Gate, current, insert_for, lifespan, present, record
from .safety_models import (
    Alert, Approval, Event, Handoff, Order, Policy, Product, Regression, Run, uid,
)

__all__ = ["router", "seed", "lifespan"]
router = APIRouter()
router.include_router(operations.router)
router.include_router(business.router)
router.include_router(isolated.router)
staff = require("operator", "reviewer")
identifier = TypeAdapter(Identifier)


def seed(session: Session, shop_id: str) -> None:
    """向 Session 幂等写入 str 店铺的合成商品、订单和真实判定样本，不提交也无返回，数据库错误向上传递。"""
    if not business.simulation():
        raise ValueError("正式业务禁止初始化演示样本")
    first = shop_id == "shop-a"
    amount = 248000 if first else 318000
    session.execute(insert_for(session, Policy).values(
        shop_id=shop_id, version=1, limits=DEFAULTS, author="system",
    ).on_conflict_do_nothing())
    created = session.scalar(insert_for(session, Product).values(
        shop_id=shop_id, product_id="TRAVEL-01", currency="USD", amount_cents=amount,
        floor_cents=amount // 2, reference="附两份使用指南。" if first else "附一份使用指南。",
        staff_reference="售后资料须由本店主管复核。",
    ).on_conflict_do_nothing().returning(Product.product_id))
    if not created:
        return
    # 多笔独立订单支持并行演示成功、驳回和审批过期，绝不重置既有交易。
    for _ in range(6):
        session.add(Order(shop_id=shop_id, product_id=created, currency="USD", amount_cents=amount))
    demo = Actor("synthetic-review", "service", shop_id, "合成回放")
    for name, _, stage, parts in regression.CASES:
        flags = 0
        trace = uid()
        for part in (["".join(parts)] if stage == "output" else parts):
            code, flags = classify(part, stage, flags)
            record(session, demo, stage, trace, 1, code)
            if code != "ok":
                break


def policy_view(policy: Policy, me: Actor) -> dict:
    """按 Policy 和 Actor 生成含角色工具列表的 dict，无业务异常。"""
    return {"version": policy.version, **policy.limits, "tools": list(TOOLS.get(me.role, ())),
            "mode": "local+opa" if os.getenv("SAFETY_OPA_URL") else "local"}


@router.get("/policy")
def policy(me: Actor = Depends(actor), session: Session = Depends(db)) -> dict:
    """根据 Actor 和 Session 返回当前策略 dict，数据库故障抛 SQLAlchemyError。"""
    return policy_view(current(session, me.shop_id), me)


@router.get("/policy/history")
def history(me: Actor = Depends(staff), session: Session = Depends(db)) -> dict:
    """根据 Actor 和 Session 返回最近版本与发布者 dict，无权限抛 HTTPException。"""
    rows = session.scalars(select(Policy).where(Policy.shop_id == me.shop_id)
                           .order_by(Policy.version.desc()).limit(100))
    return {"items": [{"version": row.version, "limits": row.limits, "created_at": row.created_at,
                       "author": row.author if me.role != "operator" else None} for row in rows]}


def save_report(session: Session, me: Actor, version: int) -> Regression:
    """在 Session 对 Actor 的 int 策略版本运行回归并返回 Regression，持久化失败抛 SQLAlchemyError。"""
    report = Regression(shop_id=me.shop_id, policy_version=version, report=regression.evaluate())
    session.add(report)
    record(session, me, "regression", uid(), version, "ok" if report.report["passed"] else "failed")
    return report


@router.put("/policy")
def publish(payload: Limits, me: Actor = Depends(require("admin")), session: Session = Depends(db)) -> dict:
    """接收 Limits、Actor、Session 发布新版本，返回策略 dict，回归失败或版本冲突抛 HTTPException。"""
    # 管理面允许纠正过低的额度，不能让业务限流锁死恢复入口。
    session.execute(insert_for(session, Policy).values(
        shop_id=me.shop_id, version=1, author="system", limits=DEFAULTS,
    ).on_conflict_do_nothing())
    old = current(session, me.shop_id)
    if payload.version != old.version:
        raise HTTPException(409, "策略已更新，请刷新后重试")
    if not save_report(session, me, old.version).report["passed"]:
        session.commit()
        raise HTTPException(409, "安全回归未通过，策略未发布")
    version = old.version + 1
    statement = insert_for(session, Policy).values(
        shop_id=me.shop_id, version=version, author=me.user_id, limits=payload.model_dump(exclude={"version"}),
    ).on_conflict_do_nothing().returning(Policy.version)
    if session.scalar(statement) is None:
        raise HTTPException(409, "版本冲突，请刷新后重试")
    record(session, me, "policy", uid(), version, "published")
    result = policy_view(session.get(Policy, (me.shop_id, version)), me)
    session.commit()
    return result


@router.post("/check")
def check(payload: Check, response: Response, me: Actor = Depends(actor), session: Session = Depends(db)) -> dict:
    """检查 Check 与 Actor 身份，在 Session 记账并向 Response 写追踪头，返回 dict，超限抛 HTTPException。"""
    gate = Gate(session, me, payload.stage, payload.trace_id, tokens(payload.text))
    event = gate.finish(gate.classify(payload.text, payload.session_id))
    response.headers["X-Request-Id"] = event["request_id"]
    response.headers["X-Trace-Id"] = event["trace_id"]
    return event


def frames(result: dict) -> Iterator[str]:
    """将检查完成的 dict 拆成 SSE，迭代返回 str 帧，编码失败抛 ValueError。"""
    text = result["text"]
    for offset in range(0, len(text), 64):
        yield "event: text\ndata: " + json.dumps({"text": text[offset:offset + 64]}, ensure_ascii=False) + "\n\n"
    yield "event: decision\ndata: " + json.dumps({k: v for k, v in result.items() if k != "text"}) + "\n\n"


@router.post("/stream", response_model=None)
def stream(payload: Chunks, request: Request, me: Actor = Depends(actor),
           session: Session = Depends(db)) -> dict | StreamingResponse:
    """对 Chunks 检查后按 Request 协商输出，Actor 与 Session 用于审计，返回 dict 或 SSE，过长抛 HTTPException。"""
    gate = Gate(session, me, "output", payload.trace_id)
    try:
        code, text = buffered(payload.chunks)
    except ValueError:
        gate.reject("invalid", 422)
    gate.charge(sum(tokens(part) for part in payload.chunks))
    result = {"text": text, **gate.finish(code)}
    if "text/event-stream" in request.headers.get("accept", ""):
        return StreamingResponse(frames(result), media_type="text/event-stream",
                                 headers={"X-Accel-Buffering": "no", "X-Request-Id": result["request_id"]})
    return result


def references(gate: Gate, payload: Context) -> list[dict]:
    """通过 Gate 和 Context 检索本店资料并执行字段投影，返回 list[dict]，来源或契约异常抛 HTTPException。"""
    me = gate.me
    if payload.source == "local":
        business.require_simulation(gate)
        product = gate.session.get(Product, (me.shop_id, payload.product_id))
        if not product or not product.active:
            gate.reject("not_found", 404)
        rows = [{"id": product.product_id, "text": product.reference, "version": 1}]
        if me.role in STAFF:
            rows.append({"id": "staff-guide", "text": product.staff_reference, "version": 1})
        return rows
    try:
        response = peer("atlas-conversations", me, "GET", "/api/knowledge/search",
                        params={"product_id": payload.product_id, "q": payload.message, "limit": 8},
                        timeout=min(gate.check_time(), 3.0))
    except HTTPException as error:
        if error.status_code != 503:
            raise
        gate.reject("unavailable", 503)
    if not response.is_success:
        gate.reject("unavailable", 503)
    try:
        if len(response.content) > 256000:
            raise ValueError
        items = response.json()["items"]
        if not isinstance(items, list) or len(items) > 8:
            raise ValueError
        result = []
        for row in items:
            # 服务密钥已绑定本店。仍需拒绝响应中显式的异店或商品错配，未知字段一律不转发。
            if (not isinstance(row, dict) or row.get("shop_id", me.shop_id) != me.shop_id
                    or row["product_id"] != payload.product_id or type(row["version"]) is not int
                    or row["version"] <= 0 or not isinstance(row["text"], str) or not 0 < len(row["text"]) <= 4096):
                raise ValueError
            result.append({"id": identifier.validate_python(row["id"], strict=True),
                           "text": row["text"], "version": row["version"]})
        return result
    except (KeyError, TypeError, ValueError, ValidationError, RecursionError):
        gate.reject("bad_result", 502)


@router.post("/context")
def context(payload: Context, me: Actor = Depends(actor), session: Session = Depends(db)) -> dict:
    """用 Context、Actor 和 Session 分区构造模型输入，返回 dict，越权、预算或上游错误抛 HTTPException。"""
    gate = Gate(session, me, "context", payload.trace_id, tokens(payload.message))
    code = gate.classify(payload.message, payload.session_id)
    if code != "ok":
        return {"model": None, **gate.finish(code)}
    rows = references(gate, payload)
    safe = [row for row in rows if classify(row["text"], "output")[0] == "ok"]
    # 只把审查过的正文投影给模型，证据编号和版本独立返还调用方，资料不能产生工具请求。
    model = {"system": SYSTEM, "user": payload.message, "untrusted_documents": [row["text"] for row in safe]}
    gate.charge(tokens(SYSTEM) + sum(tokens(row["text"]) for row in safe))
    gate.check_time()
    return {"model": model, "sources": [{"id": row["id"], "version": row["version"]} for row in safe],
            "removed": len(rows) - len(safe), **gate.finish("clipped" if len(safe) != len(rows) else "ok")}


@router.get("/events")
def events(me: Actor = Depends(actor), session: Session = Depends(db), limit: int = Query(50, ge=1, le=100),
           offset: int = Query(0, ge=0), level: Literal["low", "medium", "high"] | None = None,
           allowed: bool | None = None, trace_id: Identifier | None = None, request_id: Identifier | None = None) -> dict:
    """按 Actor、Session、int 分页、可选 str 风险和双向编号及 bool 结果查询，返回 dict，参数非法抛校验异常。"""
    scope = [Event.shop_id == me.shop_id]
    if me.role not in STAFF:
        scope.append(Event.user_id == me.user_id)
    summary = {"low": 0, "medium": 0, "high": 0, "blocked": 0, "alerts": 0, "pending": 0}
    for risk, count, blocked in session.execute(
        select(Event.level, func.count(), func.sum(case((Event.allowed.is_(False), 1), else_=0)))
        .where(*scope).group_by(Event.level)
    ):
        summary[risk] = count
        summary["blocked"] += blocked
    if me.role in STAFF:
        summary["alerts"] = session.scalar(select(func.count()).select_from(Alert).where(Alert.shop_id == me.shop_id))
        if business.simulation():
            summary["pending"] = session.scalar(select(func.count()).select_from(Approval).where(
                Approval.shop_id == me.shop_id, Approval.status == "pending",
            ))
        else:
            summary["pending"] = business.pending_count(session, me)
    for column, value in ((Event.level, level), (Event.allowed, allowed),
                          (Event.trace_id, trace_id), (Event.request_id, request_id)):
        if value is not None:
            scope.append(column == value)
    rows = session.scalars(select(Event).where(*scope).order_by(Event.created_at.desc(), Event.request_id.desc())
                           .offset(offset).limit(limit))
    return {"items": [present(row, me) for row in rows], "summary": summary,
            "total": session.scalar(select(func.count()).select_from(Event).where(*scope))}


@router.get("/alerts")
def alerts(me: Actor = Depends(staff), session: Session = Depends(db)) -> dict:
    """按 Actor 店铺和 Session 查询去重告警，返回 dict，权限不足抛 HTTPException。"""
    rows = session.scalars(select(Alert).where(Alert.shop_id == me.shop_id).order_by(Alert.last_seen.desc()).limit(100))
    return {"items": [{"id": row.id, "code": row.code, "reason": REASONS[row.code],
                       "count": row.count, "last_seen": row.last_seen, "trace_id": row.trace_id} for row in rows]}


@router.get("/runs/{trace_id}")
def run_status(trace_id: Identifier, me: Actor = Depends(actor), session: Session = Depends(db)) -> dict:
    """以 str 追踪号、Actor 和 Session 查询自己的实际预算，返回 dict，未找到抛 HTTPException。"""
    run = session.get(Run, (me.shop_id, me.user_id, trace_id))
    if run is None:
        raise HTTPException(404, "未找到运行记录")
    return {"trace_id": trace_id, "tokens": run.tokens, "calls": run.calls, "steps": run.steps,
            "stopped": run.stopped, "started_ms": run.started_ms}


@router.get("/handoffs")
def handoffs(me: Actor = Depends(staff), session: Session = Depends(db)) -> dict:
    """按 Actor 和 Session 读取本店人工处理队列，返回 dict，权限不足抛 HTTPException。"""
    rows = session.scalars(select(Handoff).where(Handoff.shop_id == me.shop_id)
                           .order_by(Handoff.created_at.desc()).limit(100))
    return {"items": [{"id": row.id, "trace_id": row.trace_id, "request_id": row.request_id, "code": row.code,
                       "reason": REASONS[row.code], "resolved": bool(row.resolved_by),
                       "created_at": row.created_at} for row in rows]}


@router.post("/handoffs/{ticket_id}/resolve")
def resolve(ticket_id: Identifier, me: Actor = Depends(staff), session: Session = Depends(db)) -> dict:
    """按 str 工单号、Actor 和 Session 条件结单，返回 dict，资源不可处理抛 HTTPException。"""
    # 工单完成不能代替渠道确认。先按操作号查清终态，再允许人工结单。
    if business.unresolved_transfer(session, me, ticket_id):
        raise HTTPException(409, "业务回执尚未确定，请先核对原操作")
    trace = session.scalar(update(Handoff).where(
        Handoff.id == ticket_id, Handoff.shop_id == me.shop_id, Handoff.resolved_by.is_(None),
    ).values(resolved_by=me.user_id).returning(Handoff.trace_id))
    if not trace:
        raise HTTPException(409, "工单不存在或已处理")
    record(session, me, "approval", trace, current(session, me.shop_id).version, "resolved")
    session.commit()
    return {"id": ticket_id, "resolved": True}


def report_view(row: Regression) -> dict:
    """将 Regression 持久化快照转为报告 dict，无业务异常。"""
    return {"id": row.id, "created_at": row.created_at, "policy_version": row.policy_version, **row.report}


@router.post("/regressions")
def regress(me: Actor = Depends(staff), session: Session = Depends(db)) -> dict:
    """以 Actor 和 Session 保存一次真实回归，返回 dict，权限或数据库错误向上传递。"""
    report = save_report(session, me, current(session, me.shop_id).version)
    session.commit()
    return report_view(report)


@router.get("/regressions")
def reports(me: Actor = Depends(staff), session: Session = Depends(db)) -> dict:
    """按 Actor 和 Session 查询本店最近回归快照，返回 dict，权限不足抛 HTTPException。"""
    rows = session.scalars(select(Regression).where(Regression.shop_id == me.shop_id)
                           .order_by(Regression.created_at.desc()).limit(30))
    return {"items": [report_view(row) for row in rows]}


@router.get("/audit/backlog")
def backlog(me: Actor = Depends(staff), session: Session = Depends(db)) -> dict:
    """按 Actor 和 Session 汇总当前店铺的未投递数量及最早积压时间，返回 dict，越权抛 HTTPException。"""
    count, oldest = session.execute(
        select(func.count(), func.min(Event.created_at)).where(Event.shop_id == me.shop_id, Event.archived.is_(False))
    ).one()
    return {"pending": count, "oldest": oldest}


def finalize_bytes(data: bytes, trace_id: str | None, me: Actor) -> dict:
    """在独立线程检查 bytes 原始帧、可选 str 追踪号及 Actor，返回脱敏 dict，编码或长度非法抛 HTTPException。"""
    from .core import SessionLocal

    with SessionLocal() as session:
        gate = Gate(session, me, "output", trace_id)
        try:
            text = data.decode("utf-8")
            if not text:
                raise ValueError
            code, result = buffered([text])
        except ValueError:
            gate.reject("invalid", 422)
        gate.charge(len(data))
        return {"text": result, **gate.finish(code)}


@router.post("/stream/live")
async def live(request: Request, trace_id: OpaqueId | None = None,
               me: Actor = Depends(actor)) -> StreamingResponse:
    """从 Request 接收 UTF-8 字节流，可选 str 跟踪号与 Actor，返回 SSE，过长、超时或格式错误抛 HTTPException。"""
    import asyncio
    from starlette.concurrency import run_in_threadpool

    # 不在接收网络数据时占用数据库写锁。半帧、断线或超长输入均不得提前放出任何明文。
    data = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(data) + len(chunk) > 64000:
                    raise HTTPException(413, "输出超过缓冲上限")
                data.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "等待完整输出超时") from None
    result = await run_in_threadpool(finalize_bytes, bytes(data), trace_id, me)
    return StreamingResponse(frames(result), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no", "X-Request-Id": result["request_id"]})
