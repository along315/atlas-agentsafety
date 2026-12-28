"""构建每次安全决策的事务边界，协调跨进程计数、停止状态及异步审计。"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator, NoReturn

from fastapi import FastAPI, HTTPException
from sqlalchemy import case, delete, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .core import Actor, Base, SessionLocal, audit
from .guards import ACTIONS, HANDOFF, REASONS, TOOLS, classify, opa
from .safety_models import Alert, ConversationRisk, Counter, Event, Handoff, Policy, Run, Snapshot, iso, uid

LOGGER = logging.getLogger("atlas.safety")
PASSED = {"evidence_read", "order_synced", "business_replay", "refund_confirmed", "coupon_confirmed", "ok", "approved", "card", "published", "clipped", "cancelled", "resolved", "registered", "simulated"}
DEFAULTS = dict(rate_limit=120, max_tokens=32000, max_calls=8, max_steps=20, timeout_ms=60000)


def insert_for(session: Session, model: type[Base]):
    """按 Session 方言和 Base 子类选取原子插入构造器，返回 Insert，不支持时抛 RuntimeError。"""
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        return sqlite_insert(model)
    if dialect == "postgresql":
        return pg_insert(model)
    raise RuntimeError("风控只支持 SQLite 或 PostgreSQL")


def now_ms() -> int:
    """获取可跨进程比较的时间。无参数，返回毫秒时间戳 int，无业务异常。"""
    return time.time_ns() // 1_000_000


def current(session: Session, shop: str) -> Policy:
    """查询 Session 中 str 店铺的最新策略，返回 Policy 或初始配置，数据库故障抛 SQLAlchemyError。"""
    return session.scalar(
        select(Policy).where(Policy.shop_id == shop).order_by(Policy.version.desc()).limit(1)
    ) or Policy(shop_id=shop, version=1, limits=DEFAULTS.copy(), author="system")


def present(event: Event, me: Actor) -> dict:
    """将 Event 按 Actor 权限映射为 dict，仅向管理员和审核员公开账号，无业务异常。"""
    reason = REASONS[event.code]
    return {
        "request_id": event.request_id, "trace_id": event.trace_id,
        "stage": event.stage, "allowed": event.allowed, "level": event.level,
        "reason": reason, "code": event.code, "role": event.role, "action": ACTIONS[event.stage],
        "policy_version": event.policy_version, "created_at": event.created_at,
        "user_id": event.user_id if me.role in {"reviewer", "admin"} else None,
        "steps": ["身份与店铺已绑定", f"匹配策略 v{event.policy_version}", ACTIONS[event.stage], reason],
    }


def record(session: Session, me: Actor, stage: str, trace: str, version: int, code: str) -> Event:
    """以 Session、Actor、str 阶段及追踪号、int 版本和 str 原因写 Event，持久化错误抛 SQLAlchemyError。"""
    allowed = code in PASSED
    if code in {"refund_confirmed", "coupon_confirmed", "pending", "approved", "rejected", "stale"} or not allowed:
        level = "high"
    elif code in {"clipped", "published", "cancelled"} or stage in {"sandbox", "tool", "mcp"}:
        level = "medium"
    else:
        level = "low"
    event = Event(
        shop_id=me.shop_id, user_id=me.user_id, role=me.role, stage=stage, trace_id=trace,
        allowed=allowed, level=level, code=code, policy_version=version, created_at=iso(),
    )
    session.add(event)
    session.flush()
    if not allowed and code not in {"pending", "business_sent", "business_wait"}:
        # 告警聚合与事件同一事务，避免告警重复或仅产生告警却查不到对应决策。
        statement = insert_for(session, Alert).values(
            shop_id=me.shop_id, code=code, day=event.created_at[:10],
            count=1, last_seen=event.created_at, trace_id=trace,
        )
        newer = Alert.last_seen <= event.created_at
        session.execute(statement.on_conflict_do_update(
            index_elements=["shop_id", "day", "code"],
            set_={"count": Alert.count + 1,
                  "last_seen": case((newer, event.created_at), else_=Alert.last_seen),
                  "trace_id": case((newer, trace), else_=Alert.trace_id)},
        ))
    if code in HANDOFF:
        session.execute(insert_for(session, Handoff).values(
            shop_id=me.shop_id, user_id=me.user_id, trace_id=trace,
            request_id=event.request_id, code=code,
        ).on_conflict_do_nothing(index_elements=["shop_id", "user_id", "trace_id"]))
    return event


class Gate:
    """单次受保护请求的上下文。计数器写锁串行化同一主体的预算扣减与多轮风险计算。"""

    def __init__(self, session: Session, me: Actor, stage: str, trace: str | None = None,
                 cost: int = 0, tool: str | None = None):
        """从 Session、Actor、str 阶段和可选追踪号、int 令牌数及 str 工具名初始化，无返回，拒绝抛 HTTPException。"""
        self.session, self.me, self.stage = session, me, stage
        # 未显式指定业务追踪号时延续共享网关已经核实的跨仓链路。
        self.trace = trace or me.trace_id or uid()
        self.run: Run | None = None
        start = now_ms()
        # 远程策略前置于写锁，外部故障不能长时间阻塞同一账号的其他数据库事务。
        permitted = tool is None or tool in TOOLS.get(me.role, ())
        external = opa(me, stage, tool) if permitted else "role"
        minute = start // 60000
        key = {"shop_id": me.shop_id, "user_id": me.user_id}
        statement = insert_for(session, Counter).values(**key, minute=minute, hits=1)
        hits = session.scalar(statement.on_conflict_do_update(
            index_elements=["shop_id", "user_id"],
            set_={"minute": case((Counter.minute < minute, minute), else_=Counter.minute),
                  "hits": case((Counter.minute < minute, 1), else_=Counter.hits + 1)},
        ).returning(Counter.hits))
        self.policy = current(session, me.shop_id)
        self.limits = self.policy.limits
        if hits > self.limits["rate_limit"]:
            self.reject("rate", 429)
        if external != "ok":
            self.reject(external, 503 if external == "opa_error" else 403)
        run = session.get(Run, (me.shop_id, me.user_id, self.trace))
        if run is None:
            run = Run(**key, trace_id=self.trace, started_ms=start, tokens=0, calls=0, steps=0)
            session.add(run)
        self.run = run
        if run.stopped:
            self.reject(run.stopped, 409)
        self.check_time()
        if run.steps + 1 > self.limits["max_steps"]:
            self.reject("steps", 409)
        if tool and run.calls + 1 > self.limits["max_calls"]:
            self.reject("calls", 409)
        self.charge(cost)
        run.steps += 1
        if tool:
            run.calls += 1

    def charge(self, cost: int) -> None:
        """在预算内追加 int 本地令牌数，无返回，超额抛 HTTPException 并持久化停止原因。"""
        if self.run.tokens + cost > self.limits["max_tokens"]:
            self.reject("tokens", 409)
        self.run.tokens += cost

    def check_time(self) -> float:
        """检查剩余时限。无参数，返回 float 秒，过期抛 HTTPException 并转人工。"""
        remaining = self.run.started_ms + self.limits["timeout_ms"] - now_ms()
        if remaining <= 0:
            self.reject("timeout", 409)
        return remaining / 1000

    def classify(self, text: str, session_id: str | None) -> str:
        """按 str 文本和可选 str 会话号检测多轮风险，返回原因码 str，数据库故障抛 SQLAlchemyError。"""
        if not session_id or self.stage == "output":
            return classify(text, self.stage)[0]
        identity = (self.me.shop_id, self.me.user_id, session_id)
        memory = self.session.get(ConversationRisk, identity)
        now = now_ms()
        prior = memory.flags if memory and memory.expires_ms > now else 0
        code, flags = classify(text, self.stage, prior)
        if flags:
            if memory is None:
                memory = ConversationRisk(shop_id=identity[0], user_id=identity[1], session_id=session_id)
                self.session.add(memory)
            memory.flags = flags
            memory.expires_ms = now + 900000
        return code

    def write(self, code: str) -> Event:
        """为 str 原因建立事件并按需冻结运行，返回 Event，数据库故障抛 SQLAlchemyError。"""
        if self.run and code not in PASSED and code != "pending":
            self.run.stopped = code
        return record(self.session, self.me, self.stage, self.trace, self.policy.version, code)

    def finish(self, code: str = "ok") -> dict:
        """保存 str 原因和本次业务变更，返回脱敏 dict，提交失败抛 SQLAlchemyError。"""
        event = self.write(code)
        self.session.commit()
        return present(event, self.me)

    def reject(self, code: str, status: int) -> NoReturn:
        """在业务写入前记录 str 原因和 int 状态，无正常返回，抛带追踪头的 HTTPException。"""
        event = self.finish(code)
        raise HTTPException(status, REASONS[code], headers={
            "X-Trace-Id": self.trace, "X-Request-Id": event["request_id"],
        })


def archive_batch() -> int:
    """投递最早的未归档事件。无参数，返回成功条数 int，数据库故障抛 SQLAlchemyError 并整体回滚。"""
    with SessionLocal() as session:
        batch = session.scalars(select(Event).where(Event.archived.is_(False))
                                .order_by(Event.created_at, Event.request_id).limit(64)).all()
        count = 0
        for event in batch:
            # 条件认领和目标审计必须在同一事务，进程异常或多副本竞态都不会漏记或重复。
            changed = session.execute(
                update(Event).where(Event.shop_id == event.shop_id, Event.request_id == event.request_id,
                                    Event.archived.is_(False)).values(archived=True)
            )
            if changed.rowcount:
                actor = Actor(event.user_id, event.role, event.shop_id, "")
                audit(session, actor, "safety." + event.stage, event.request_id,
                      {"trace_id": event.trace_id, "code": event.code, "allowed": event.allowed,
                       "version": event.policy_version, "level": event.level})
                count += 1
        session.commit()
        return count


def snapshot_cutoff() -> str:
    """生成快照有效期下界，无参数，返回 UTC 时间 str，无业务异常。"""
    return (datetime.now(UTC) - timedelta(hours=24)).isoformat(timespec="microseconds")


def purge_expired() -> int:
    """分批回收过期会话标记和工作区快照。无参数，返回删除行数 int，数据库故障抛 SQLAlchemyError。"""
    count = 0
    with SessionLocal() as session:
        for model, columns, expired in (
            (ConversationRisk, (ConversationRisk.shop_id, ConversationRisk.user_id, ConversationRisk.session_id),
             ConversationRisk.expires_ms <= now_ms()),
            (Snapshot, (Snapshot.shop_id, Snapshot.user_id), Snapshot.created_at <= snapshot_cutoff()),
        ):
            keys = session.execute(select(*columns).where(expired).limit(100)).all()
            if keys:
                # 重查时间条件以保护并发刷新过的条目，复合主键必须完整包含租户和用户。
                count += session.execute(delete(model).where(
                    tuple_(*columns).in_(keys), expired,
                ).execution_options(synchronize_session=False)).rowcount
        session.commit()
    return count


async def writer(stop: asyncio.Event) -> None:
    """循环投递，接收 asyncio.Event 退出信号，无返回，可恢复的数据库错误只记录类型并退避。"""
    wait = 0.25
    next_purge = 0.0
    while not stop.is_set():
        try:
            processed = await asyncio.to_thread(archive_batch)
            if time.monotonic() >= next_purge:
                removed = await asyncio.to_thread(purge_expired)
                next_purge = time.monotonic() + (1 if removed >= 100 else 60)
            wait = 0.01 if processed == 64 else 0.25
        except SQLAlchemyError as exc:
            LOGGER.warning("风控审计将重试，错误类型 %s", type(exc).__name__)
            wait = min(wait * 2, 15)
        try:
            await asyncio.wait_for(stop.wait(), timeout=wait)
        except TimeoutError:
            continue


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """在 FastAPI 实例生命周期管理投递任务，异步产出 None，非预期任务异常向上传递。"""
    stop = asyncio.Event()
    task = asyncio.create_task(writer(stop))
    try:
        yield
    finally:
        stop.set()
        await task
