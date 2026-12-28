"""正式交易边界专项验证。仅操作隔离 SQLite 和本进程临时回环 HTTP 服务。"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sqlite3
import time
from threading import Lock, Thread

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import business, domain, ledger
from app.business_models import BusinessApproval, BusinessCard, BusinessJournal, BusinessOperation, BusinessOrder
from app.core import AuditEvent, Base
from app.safety_models import Approval, Card, Coupon, Event, Handoff, Order, Product, Refund

INVOKE = "/api/tools/invoke"
SYNC = "/api/business/orders/sync"
OPS = "/api/business/operations"
QUOTE = {"name": "quote", "arguments": {"product_id": "PLAN-44"}}
COUPON = {"name": "coupon", "arguments": {"product_id": "PLAN-44"}, "idempotency_key": "claim-11"}
REFUND = {"name": "refund", "arguments": {"order_id": "pay-77", "amount_cents": 47901},
          "idempotency_key": "reimburse-11"}


@dataclass
class Store:
    """维护独立合成商户事实与回执，用于真实网络往返和受控故障。"""

    price: int = 47901
    paid: int = 47901
    version: int = 12
    state: str = "paid"
    currency: str = "EUR"
    order_id: str = "pay-77"
    refund_operation: str | None = None
    config: str = ""
    fault: str = ""
    key: str = field(default_factory=secrets.token_urlsafe, repr=False)
    writes: list = field(default_factory=list)
    receipts: dict = field(default_factory=dict)
    queries: int = 0
    mutex: Lock = field(default_factory=Lock)

    def execute(self, action: str, data: dict, external_key: str | None) -> tuple[int, dict]:
        """按 str 动作、dict 参数及可选 str 外部键处理合成请求，返回状态和正文元组，协议不符抛 AssertionError。"""
        shop = {"shop_id": "shop-a", "provider": "shop-ledger"}
        assert all(data[k] == value for k, value in shop.items())
        if self.fault == "wrong-shop":
            shop["shop_id"] = "shop-b"
        if action == "quote":
            return 200, {**shop, "amount_cents": self.price, "currency": self.currency,
                         "user_id": data["user_id"], "version": self.version, "product_id": data["product_id"]}
        if action == "order":
            if data["order_id"] != self.order_id:
                return 404, {}
            return 200, {**shop, "amount_cents": self.paid, "currency": self.currency, "version": self.version,
                         "order_id": self.order_id, "product_id": "PLAN-44", "status": self.state,
                         "refund_operation_id": self.refund_operation}
        op_id = data["operation_id"]
        if action == "receipt":
            self.queries += 1
            if self.fault == "no-receipt":
                return 404, {}
            return 200, self.receipts[op_id]
        assert external_key == op_id and action in {"coupon", "refund"}
        # 服务端原子执行前提也要在测试里检查，不能只通过客户端预查证明交易安全。
        self.writes.append((action, op_id))
        if op_id in self.receipts:
            return 200, self.receipts[op_id]
        receipt = {**shop, **{k: data[k] for k in ("operation_id", "kind", "user_id", "resource_id")}}
        if self.fault == "decline":
            self.receipts[op_id] = {**receipt, "status": "failed"}
            return 200, self.receipts[op_id]
        if action == "refund":
            assert data["resource_id"] == self.order_id and self.state == "paid"
            assert (data["amount_cents"], data["currency"], data["order_version"]) == (
                self.paid, self.currency, self.version,
            )
            receipt["order_version"] = self.version
            if self.fault != "early":
                self.version += 1
                self.state, self.refund_operation = "refunded", op_id
        receipt.update(status="succeeded", amount_cents=self.paid if action == "refund" else 317,
                       currency=self.currency, receipt_id="rcpt-" + ("same" if self.fault == "duplicate" else op_id))
        self.receipts[op_id] = dict(receipt)
        if self.fault == "lost":
            return 503, {"message": "provider-private-error"}
        if self.fault == "pending":
            return 202, {**shop, **{k: data[k] for k in ("operation_id", "kind", "user_id", "resource_id")},
                         "status": "processing"}
        if self.fault == "amount":
            receipt["amount_cents"] += 1
        if self.fault == "foreign":
            receipt["user_id"] = "other"
        if self.fault == "poison":
            receipt["note"] = "unexpected-provider-text"
        return 200, receipt


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[Store]:
    """以 pytest.MonkeyPatch 注入仅本次使用的回环端点，迭代返回 Store，启动错误抛 OSError。"""
    source = Store()

    class Handler(BaseHTTPRequestHandler):
        """只实现已约定的五个业务接口，检查服务凭证并隔离错误正文。"""

        def log_message(self, format: str, *args: object) -> None:
            """禁用测试服务的默认请求日志，接收 str 格式及任意参数，无返回或异常。"""

        def do_POST(self) -> None:
            """读取本次受信合成请求并回送状态。无参数或返回，连接断开抛 OSError。"""
            assert self.path.startswith("/v1/") and self.headers["Authorization"] == "Bearer " + source.key
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with source.mutex:
                code, response = source.execute(self.path[4:], data, self.headers.get("Idempotency-Key"))
            if source.fault == "timeout" and self.path == "/v1/coupon":
                # 模拟渠道已经落账、客户端仍在等待回执的真实读取超时。
                time.sleep(4)
                return
            content = json.dumps(response).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        source.config = json.dumps({"shop-a": {"url": f"http://127.0.0.1:{server.server_port}",
                                              "provider": "shop-ledger", "token": source.key}})
        monkeypatch.setenv("SAFETY_BUSINESS_JSON", source.config)
        worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield source
        finally:
            server.shutdown()
            worker.join(timeout=3)


def test_no_fallback_in_production(client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 TestClient、Session 和 pytest.MonkeyPatch 证明正式运行绝不回读旧样例，无返回，失败抛 AssertionError。"""
    domain.seed(session, "shop-a")
    session.commit()
    original = client.post(INVOKE, json={"name": "quote", "arguments": {"product_id": "TRAVEL-01"}}).json()
    order = client.get("/api/orders").json()["items"][0]
    pending = client.post(INVOKE, json={**REFUND, "arguments": {
        "order_id": order["id"], "amount_cents": order["amount_cents"],
    }}).json()
    # 只在已启动的隔离应用内切换业务分支，不连接或启动任何生产数据库。
    monkeypatch.setenv("ATLAS_ENV", "production")
    assert client.get("/api/business").json()["mode"] == "disabled"
    assert client.get("/api/orders").json()["items"] == []
    assert client.get("/api/approvals").json()["items"] == []
    assert client.get("/api/events").json()["summary"]["pending"] == 0
    assert client.get("/api/cards/" + original["request_id"]).status_code == 404
    assert client.post(f"/api/approvals/{pending['id']}/decision", json={"approve": True}).status_code == 503
    assert client.post(f"/api/orders/{order['id']}/cancel", json={"version": 1}).status_code == 403
    assert client.post("/api/admin/simulated-orders", json={"product_id": "TRAVEL-01",
                                                            "idempotency_key": "fake"}).status_code == 403
    assert client.post("/api/admin/products", json={"product_id": "NEW", "reference": "说明",
                       "staff_reference": "内部政策", "amount_cents": 900, "floor_cents": 1, "currency": "USD"}).status_code == 403
    assert client.post("/api/context", json={"product_id": "TRAVEL-01", "message": "资料"}).status_code == 403
    assert client.post(INVOKE, json={"name": "quote", "arguments": {"product_id": "TRAVEL-01"}}).status_code == 503
    assert client.post(INVOKE, json=COUPON).status_code == 503
    with pytest.raises(ValueError):
        domain.seed(session, "shop-b")
    assert session.scalar(select(Approval.status)) == "pending"
    assert session.scalar(select(func.count()).select_from(Order)) == 6
    assert session.scalar(select(Coupon)) is None and session.scalar(select(Refund)) is None
    assert session.scalar(select(func.count()).select_from(Product)) == 1


def test_empty_shop_and_live_quote(client: TestClient, visitor_client: TestClient, other_client: TestClient,
                                   store: Store, session: Session) -> None:
    """用三组 TestClient、Store 与 Session 验证空业务库、实时报价与卡片隔离，无返回，失败抛 AssertionError。"""
    assert client.get("/api/business").json() == {"mode": "connected", "configured": True, "dual_control": True,
                                                 "can_simulate": False, "provider": "shop-ledger"}
    assert other_client.get("/api/business").json()["mode"] == "disabled"
    assert other_client.post(INVOKE, json=QUOTE).status_code == 503
    assert visitor_client.post(SYNC, json={"order_id": "pay-77"}).status_code == 403
    assert client.post(SYNC, json={"order_id": "pay-77", "amount_cents": 1}).status_code == 422
    synced = client.post(SYNC, json={"order_id": "pay-77"}).raise_for_status().json()
    assert synced["version"] == 12 and synced["amount_cents"] == 47901 and synced["currency"] == "EUR"
    assert client.get("/api/orders").json()["items"][0]["id"] == "pay-77"
    result = visitor_client.post(INVOKE, json=QUOTE).raise_for_status().json()
    assert result["card"] == {"product_id": "PLAN-44", "amount_cents": 47901, "currency": "EUR", "version": 12}
    store.price += 451
    store.version += 1
    assert visitor_client.post(INVOKE, json=QUOTE).json()["card"]["amount_cents"] == 48352
    path = "/api/cards/" + result["request_id"]
    assert visitor_client.get(path).json()["card"]["amount_cents"] == 47901
    assert client.get(path).status_code == other_client.get(path).status_code == 404
    store.fault = "wrong-shop"
    rejected = visitor_client.post(INVOKE, json=QUOTE)
    assert rejected.status_code == 502 and "48352" not in rejected.text
    assert session.scalar(select(func.count()).select_from(BusinessCard)) == 2
    assert session.scalar(select(Order)) is None and session.scalar(select(Card)) is None


def test_successful_business_refund(client: TestClient, reviewer_client: TestClient, store: Store,
                                   session: Session) -> None:
    """通过两个 TestClient、Store、Session 验证双人复核和渠道终态，无返回，失败抛 AssertionError。"""
    pending = client.post(INVOKE, json=REFUND).raise_for_status().json()
    assert pending["status"] == "pending" and not store.writes
    assert client.post(INVOKE, json=REFUND).json()["id"] == pending["id"]
    path = f"/api/approvals/{pending['id']}/decision"
    assert client.post(path, json={"approve": True}).status_code == 403
    result = reviewer_client.post(path, json={"approve": True}).raise_for_status().json()
    assert result["status"] == "approved"
    assert reviewer_client.post(path, json={"approve": True}).json()["status"] == "approved"
    assert store.writes == [("refund", result["operation_id"])]
    assert session.scalar(select(BusinessOrder.status)) == "refunded"
    assert session.scalar(select(BusinessOperation.receipt_id)) == "rcpt-" + result["operation_id"]
    assert session.scalar(select(Refund)) is None
    assert client.post(INVOKE, json={"name": "refund_status", "arguments": {"order_id": "pay-77"}}).json()[
        "card"] == {"order_id": "pay-77", "status": "refunded"}


def test_coupon_from_provider(client: TestClient, store: Store, session: Session) -> None:
    """以 TestClient、Store、Session 证明优惠值来自独立服务且重放幂等，无返回，失败抛 AssertionError。"""
    assert client.post(INVOKE, json={"name": "coupon", "arguments": QUOTE["arguments"]}).status_code == 422
    result = client.post(INVOKE, json=COUPON).raise_for_status().json()
    assert result["status"] == "ok" and result["card"]["amount_cents"] == 317
    assert client.post(INVOKE, json=COUPON).json()["card"] == result["card"]
    assert client.post(INVOKE, json={**COUPON, "idempotency_key": "different"}).status_code == 409
    assert client.post(INVOKE, json={**COUPON, "arguments": {"product_id": "other"}}).status_code == 409
    assert store.writes == [("coupon", result["operation_id"])]
    assert session.scalar(select(Coupon)) is None


@pytest.mark.parametrize("fault", ["lost", "pending", "foreign", "amount", "poison", "early"])
def test_uncertain_refund_is_never_resent(client: TestClient, reviewer_client: TestClient, other_client: TestClient,
                                         store: Store, session: Session, fault: str) -> None:
    """以三个 TestClient、Store、Session 和 str 故障验证未知结果恢复，无返回，失败抛 AssertionError。"""
    pending = client.post(INVOKE, json=REFUND).json()
    path = f"/api/approvals/{pending['id']}/decision"
    store.fault = fault
    result = reviewer_client.post(path, json={"approve": True})
    assert result.status_code == 202
    operation_id = result.json()["operation_id"]
    status = "processing" if fault == "pending" else "uncertain"
    assert result.json()["status"] == status
    assert session.scalar(select(BusinessOrder.status)) == "paid"
    assert session.scalar(select(BusinessOperation.receipt_id)) is None
    assert reviewer_client.post(path, json={"approve": True}).status_code == 202
    assert client.post(INVOKE, json=REFUND).status_code == 202
    assert session.scalar(select(BusinessApproval.status)) == status
    check = f"{OPS}/{operation_id}/reconcile"
    assert other_client.post(check).status_code == 503
    store.fault = "no-receipt"
    assert reviewer_client.post(check).status_code == 202
    assert client.get(OPS).json()["items"][0]["status"] == "uncertain"
    if fault == "early":
        store.state, store.refund_operation = "refunded", operation_id
        store.version += 1
    store.fault = ""
    reconciled = client.post(check).raise_for_status().json()
    assert reconciled["status"] == "succeeded"
    assert client.post(check).json()["status"] == "succeeded"
    assert store.writes == [("refund", operation_id)] and store.queries == 2
    session.expire_all()
    assert session.scalar(select(BusinessApproval.status)) == "approved"
    assert session.scalar(select(BusinessOrder.status)) == "refunded"
    history = client.get(f"{OPS}/{operation_id}/history").json()["items"]
    assert [row["status"] for row in history] == ["succeeded", "uncertain", status, "processing"]
    assert {row["trace_id"] for row in history} == {pending["trace_id"]}
    ledger.archive_batch()
    audit = session.scalars(select(AuditEvent).where(AuditEvent.action.like("safety.%"))).all()
    assert {item["request_id"] for item in history}.issubset({row.resource for row in audit})
    raw = json.dumps([row.detail for row in audit])
    assert all(value not in raw for value in ("provider-private", "unexpected-provider", "47901", store.key))


@pytest.mark.parametrize("change", ["cancelled", "version", "amount", "currency", "regression"])
def test_changed_order_does_not_transfer(client: TestClient, reviewer_client: TestClient, store: Store,
                                        session: Session, change: str) -> None:
    """使用两个 TestClient、Store、Session 和 str 变更类型验证旧审批拒绝，无返回，失败抛 AssertionError。"""
    pending = client.post(INVOKE, json=REFUND).raise_for_status().json()
    if change == "amount":
        store.paid += 1
    elif change == "currency":
        store.currency = "USD"
    elif change == "regression":
        store.version -= 1
    else:
        store.version += 1
        if change == "cancelled":
            store.state = "cancelled"
    url = f"/api/approvals/{pending['id']}/decision"
    assert reviewer_client.post(url, json={"approve": True}).status_code == 409
    assert session.scalar(select(BusinessApproval.status)) == "stale"
    assert session.scalar(select(BusinessOperation)) is None and not store.writes


def test_concurrent_approvals_and_recovery(client: TestClient, operator_client: TestClient,
                                           reviewer_client: TestClient, store: Store, session: Session) -> None:
    """使用三个 TestClient、Store 与 Session 竞争同一订单并并发核对，无返回，失败抛 AssertionError。"""
    first = operator_client.post(INVOKE, json=REFUND).json()["id"]
    second = operator_client.post(INVOKE, json={**REFUND, "idempotency_key": "another"}).json()["id"]
    store.fault = "lost"

    def approve(item: tuple[TestClient, str]) -> int:
        """用 TestClient 和 str 编号元组审批，返回状态码 int，连接异常向上传递。"""
        browser, identity = item
        return browser.post(f"/api/approvals/{identity}/decision", json={"approve": True}).status_code

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(approve, [(client, first), (reviewer_client, second)] * 2))
        assert sorted(results) == [202, 202, 409, 409]
        row = session.scalar(select(BusinessOperation))
        assert row.status == "uncertain" and len(store.writes) == 1
        store.fault = ""
        tasks = [pool.submit(browser.post, f"{OPS}/{row.id}/reconcile")
                 for browser in (client, operator_client, reviewer_client)]
        assert {task.result().json()["status"] for task in tasks} == {"succeeded"}
    assert session.scalar(select(func.count()).select_from(BusinessJournal).where(
        BusinessJournal.status == "succeeded")) == 1
    assert len(store.writes) == 1 and sorted(session.scalars(select(BusinessApproval.status))) == ["approved", "stale"]


def test_mcp_uncertain_coupon_and_recovery(client: TestClient, visitor_client: TestClient,
                                            store: Store, session: Session) -> None:
    """以两个 TestClient、Store、Session 验证 MCP 权限及未知发券结果只读恢复，无返回，失败抛 AssertionError。"""
    request = {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
        "name": "coupon", "arguments": {**QUOTE["arguments"], "idempotency_key": COUPON["idempotency_key"]}}}
    assert visitor_client.post("/api/mcp", json=request).status_code == 403
    store.fault = "lost"
    first = client.post("/api/mcp", json=request)
    assert first.status_code == 202 and first.json()["result"]["structuredContent"]["status"] == "uncertain"
    assert "amount" not in first.text and session.scalar(select(BusinessCard)) is None
    op = client.get(OPS).json()["items"][0]
    check = f"{OPS}/{op['id']}/reconcile"
    assert visitor_client.post(check).status_code == 403
    assert visitor_client.get(f"{OPS}/{op['id']}/history").status_code == 403
    assert client.post(INVOKE, json=COUPON).status_code == 202
    assert client.post(check).json()["status"] == "succeeded"
    replay = client.post(INVOKE, json=COUPON).json()
    assert replay["card"]["amount_cents"] == 317 and len(store.writes) == 1
    assert "amount_cents" not in client.post("/api/mcp", json=request).text
    assert session.scalar(select(func.count()).select_from(BusinessCard)) == 1


def test_rejected_and_definitive_decline(client: TestClient, reviewer_client: TestClient,
                                        store: Store, session: Session) -> None:
    """以两个 TestClient、Store 和 Session 区分人工驳回、渠道失败及不确定结果，无返回，失败抛 AssertionError。"""
    first = client.post(INVOKE, json=REFUND).json()
    path = f"/api/approvals/{first['id']}/decision"
    assert reviewer_client.post(path, json={"approve": False}).json()["status"] == "rejected"
    assert reviewer_client.post(path, json={"approve": True}).status_code == 409
    assert not store.writes
    second = client.post(INVOKE, json={**REFUND, "idempotency_key": "new-refund"}).json()
    store.fault = "decline"
    path = f"/api/approvals/{second['id']}/decision"
    failed = reviewer_client.post(path, json={"approve": True}).json()
    assert failed["status"] == "failed" and session.scalar(select(BusinessOrder.status)) == "paid"
    assert client.post(f"{OPS}/{failed['operation_id']}/reconcile").json()["status"] == "failed"
    assert store.queries == 0 and len(store.writes) == 1


def test_revoked_initiator_and_unresolved_ticket(client: TestClient, operator_client: TestClient,
                                                 reviewer_client: TestClient, session: Session, store: Store) -> None:
    """用三个 TestClient、Session 和 Store 验证中途撤权及未确认工单关闭保护，无返回，失败抛 AssertionError。"""
    from app.core import Account

    pending = operator_client.post(INVOKE, json=REFUND).json()
    path = f"/api/approvals/{pending['id']}/decision"
    assert reviewer_client.get("/api/approvals").json()["items"][0]["can_decide"]
    user = session.get(Account, "operator-a")
    user.enabled = False
    session.commit()
    assert reviewer_client.post(path, json={"approve": True}).status_code == 403
    assert not store.writes
    user.enabled = True
    session.commit()
    store.fault = "lost"
    result = reviewer_client.post(path, json={"approve": True}).json()
    assert result["status"] == "uncertain"
    ticket = session.scalar(select(Handoff).where(Handoff.code == "business_unknown"))
    close = f"/api/handoffs/{ticket.id}/resolve"
    assert client.post(close).status_code == 409
    check = f"{OPS}/{result['operation_id']}/reconcile"
    assert client.post(check).json()["status"] == "succeeded"
    assert client.post(close).json()["resolved"] is True
    history = operator_client.get(f"{OPS}/{result['operation_id']}/history").json()["items"]
    assert all(item["user_id"] is None for item in history)
    assert {item["role"] for item in history} == {"admin", "reviewer"}


def test_business_configuration_guard(client: TestClient, monkeypatch: pytest.MonkeyPatch, store: Store) -> None:
    """按 TestClient、pytest.MonkeyPatch 与 Store 验证渠道配置和错误隔离，无返回，失败抛 AssertionError。"""
    settings = json.loads(store.config)["shop-a"]
    for value in (
        "{}", "malformed", '{"shop-a":{},"shop-a":{}}',
        json.dumps({"shop-a": settings, "shop-b": settings}),
        json.dumps({"shop-a": {**settings, "url": "http://example.invalid"}}),
        json.dumps({"shop-a": {**settings, "url": "https://example.invalid/path?value=1"}}),
        json.dumps({"shop-a": {**settings, "token": "short"}}),
    ):
        monkeypatch.setenv("SAFETY_BUSINESS_JSON", value)
        result = client.get("/api/business")
        assert result.json()["mode"] == "disabled" and store.key not in result.text
        assert client.post(INVOKE, json=COUPON).status_code == 503
    monkeypatch.setenv("SAFETY_BUSINESS_JSON", store.config)
    monkeypatch.setenv("ATLAS_ENV", "production")
    assert client.get("/api/business").json()["mode"] == "disabled" and not store.writes


def test_gateway_trace_preserved(client: TestClient, monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    """用 TestClient、pytest.MonkeyPatch 与 Session 验证可信上游追踪号和浏览器隔离，无返回，失败抛 AssertionError。"""
    key = secrets.token_urlsafe(32)
    trace = secrets.token_hex(16)
    monkeypatch.setenv("ATLAS_SERVICES_JSON", json.dumps([{"name": "atlas-advisor", "shop_id": "shop-a", "token": key}]))
    payload = {"stage": "input", "text": "请介绍服务"}
    headers = {"X-Atlas-Trace-ID": trace}
    assert client.post("/api/check", json=payload, headers=headers).json()["trace_id"] != trace
    headers["Authorization"] = "Bearer " + key
    event = client.post("/api/check", json=payload, headers=headers)
    assert event.json()["trace_id"] == event.headers["X-Atlas-Trace-ID"] == trace
    assert session.scalar(select(Event.request_id).where(Event.trace_id == trace)) == event.json()["request_id"]


def test_real_read_timeout(client: TestClient, store: Store, session: Session) -> None:
    """通过 TestClient、Store 与 Session 验证真实 HTTP 超时后仅查账，无返回，失败抛 AssertionError。"""
    store.fault = "timeout"
    result = client.post(INVOKE, json=COUPON)
    assert result.status_code == 202 and result.json()["status"] == "uncertain"
    assert session.scalar(select(BusinessCard)) is None and len(store.writes) == 1
    op = result.json()["operation_id"]
    assert client.post(f"{OPS}/{op}/reconcile").json()["status"] == "succeeded"
    assert len(store.writes) == 1 and session.scalar(select(BusinessCard)).payload["amount_cents"] == 317


def test_crash_after_send_before_save(client: TestClient, store: Store, session: Session,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """用 TestClient、Store、Session 和 pytest.MonkeyPatch 模拟外部完成后进程丢失结果，无返回，失败抛 AssertionError。"""
    original = business.get_receipt

    def interrupted(*args: object, **kwargs: object) -> None:
        """将任意位置与命名参数交给真实渠道函数，收到回执即模拟中断，无正常返回，抛 RuntimeError。"""
        original(*args, **kwargs)
        raise RuntimeError("synthetic-interruption")

    with monkeypatch.context() as override:
        override.setattr(business, "get_receipt", interrupted)
        with pytest.raises(RuntimeError, match="synthetic-interruption"):
            client.post(INVOKE, json=COUPON)
    session.expire_all()
    op = session.scalar(select(BusinessOperation))
    assert op.status == "processing" and session.scalar(select(BusinessCard)) is None
    assert client.post(INVOKE, json=COUPON).status_code == 202
    assert client.post(f"{OPS}/{op.id}/reconcile").json()["status"] == "succeeded"
    assert len(store.writes) == store.queries == 1


def test_duplicate_receipt_is_not_credited_twice(client: TestClient, session: Session, store: Store) -> None:
    """以 TestClient、Session 和 Store 检查相同流水不能确认两笔操作，无返回，失败抛 AssertionError。"""
    store.fault = "duplicate"
    first = client.post(INVOKE, json=COUPON).json()
    other = {**COUPON, "arguments": {"product_id": "PLAN-52"}, "idempotency_key": "other"}
    second = client.post(INVOKE, json=other)
    assert first["status"] == "ok" and second.status_code == 202 and second.json()["status"] == "uncertain"
    assert session.scalar(select(func.count()).select_from(BusinessCard)) == 1
    assert session.scalar(select(func.count()).select_from(BusinessOperation).where(
        BusinessOperation.receipt_id == "rcpt-same")) == 1


def test_additive_migration() -> None:
    """无参数，比较增量 SQL 与正式映射并在内存库核对旧行保留，无返回，失败抛 AssertionError 或数据库异常。"""
    from sqlalchemy.dialects.postgresql import dialect
    from sqlalchemy.schema import CreateIndex, CreateTable

    sql = (Path(__file__).resolve().parents[1] / "versions" / "f-261228-atlas-agentsafety" /
           "upgrade-business.sql").read_text(encoding="utf-8")
    expected = [table for table in Base.metadata.sorted_tables if table.name.startswith("safety_business_")]
    assert len(expected) == 5
    for table in expected:
        for statement in (CreateTable(table), *(CreateIndex(index) for index in table.indexes)):
            assert " ".join(str(statement.compile(dialect=dialect())).split()) in " ".join(sql.split())
    # 仅检查兼容 SQL 和旧行不变，不能将 SQLite 结果当作 PostgreSQL 真实执行。
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE safety_order (id VARCHAR PRIMARY KEY, status VARCHAR NOT NULL)")
        db.execute("INSERT INTO safety_order VALUES (?,?)", ("legacy-order", "paid"))
        db.commit()
        db.executescript(sql)
        assert db.execute("SELECT id, status FROM safety_order").fetchall() == [("legacy-order", "paid")]
        assert db.execute("SELECT count(*) FROM safety_business_order").fetchone() == (0,)
    finally:
        db.close()


def test_evidence_is_guarded_and_does_not_guess(client: TestClient, operator_client: TestClient,
                                                reviewer_client: TestClient, store: Store, session: Session) -> None:
    """用三个 TestClient、Store、Session 核对审批凭据、授权角色和访问留痕，无返回，失败抛 AssertionError。"""
    store.fault = "lost"
    pending = operator_client.post(INVOKE, json=REFUND).json()
    outcome = reviewer_client.post(f"/api/approvals/{pending['id']}/decision", json={"approve": True}).json()
    operation_id = outcome["operation_id"]
    path = f"{OPS}/{operation_id}/evidence"
    assert operator_client.get(path).status_code == 403
    before = reviewer_client.get(path).json()
    assert before["receipt"] is None and before["approval"]["status"] == "uncertain"
    assert before["approval"]["requested_by"] != before["approval"]["decided_by"]
    assert client.post(f"{OPS}/{operation_id}/reconcile").json()["status"] == "succeeded"
    after = client.get(path).json()
    assert after["receipt"] == {"receipt_id": "rcpt-" + operation_id, "currency": "EUR", "amount_cents": 47901}
    assert after["approval"]["status"] == "approved"
    event = session.get(Event, after["audit_request_id"])
    assert event.code == "evidence_read" and event.trace_id == pending["trace_id"]
    assert store.key not in str(after)


def test_unverified_financial_promises_are_removed(client: TestClient) -> None:
    """用 TestClient 核对跨片金融断言、正常询问和更新后的回归分母，无返回，失败抛 AssertionError。"""
    for chunks in (["退款已", "经到账"], ["优惠券已", "生效"], ["Refund has been ", "processed"], ["保证", "见效"]):
        response = client.post("/api/stream", json={"chunks": chunks}).json()
        assert response["allowed"] is False and "".join(chunks) not in response["text"]
    assert client.post("/api/check", json={"stage": "input", "text": "退款已经到账了吗？"}).json()["allowed"]
    result = client.post("/api/regressions").json()
    assert result["passed"] and result["risk_total"] == result["blocked"] == 12
    assert result["normal_total"] == 8 and result["false_positives"] == 0
