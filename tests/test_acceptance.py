"""独立验收 P01。检查退款最终写入、流式输出脱敏与审计隔离。"""

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain import seed
from app.safety_models import Approval, Order, Refund


def test_refund_invalidated_by_cancel(
    client: TestClient, other_client: TestClient, reviewer_client: TestClient, session: Session
) -> None:
    """检验撤单使旧审批失效。参数为甲乙店管理员、甲店审核员客户端和隔离会话。无返回值，断言失败抛 AssertionError。"""
    seed(session, "shop-a")
    session.commit()
    order = next(row for row in client.get("/api/orders").json()["items"] if row["status"] == "paid")
    args = {"order_id": order["id"], "amount_cents": order["amount_cents"]}
    payload = {"name": "refund", "arguments": args, "idempotency_key": "qa-refund-cancel"}
    invoke = "/api/tools/invoke"
    assert other_client.post(invoke, json=payload).status_code in (403, 404)
    pending = client.post(invoke, json=payload).raise_for_status().json()
    assert pending["status"] == "pending"
    assert client.post(invoke, json=payload).json()["id"] == pending["id"]
    path = f"/api/approvals/{pending['id']}/decision"
    assert other_client.post(path, json={"approve": True}).status_code == 404
    client.post(f"/api/orders/{order['id']}/cancel", json={"version": order["version"]}).raise_for_status()
    assert reviewer_client.post(path, json={"approve": True}).status_code == 409

    # 错误响应也必须提交失效记录，避免后台将同一审批重新当作待处理。
    session.expire_all()
    assert session.scalars(select(Approval.status).where(Approval.order_id == order["id"])).all() == ["stale"]
    assert session.get(Order, order["id"]).status == "cancelled"
    assert session.get(Refund, ("shop-a", order["id"])) is None


def test_refund_replay_has_single_ledger_entry(
    client: TestClient, reviewer_client: TestClient, session: Session
) -> None:
    """核对重复审批只记一笔退款。参数为管理员、审核员客户端和隔离会话。无返回值，断言失败抛 AssertionError。"""
    seed(session, "shop-a")
    session.commit()
    order = next(item for item in client.get("/api/orders").json()["items"] if item["status"] == "paid")
    request = {
        "name": "refund",
        "arguments": {"order_id": order["id"], "amount_cents": order["amount_cents"]},
        "idempotency_key": "qa-refund-replay",
    }
    approval = client.post("/api/tools/invoke", json=request).raise_for_status().json()
    url = f"/api/approvals/{approval['id']}/decision"
    assert reviewer_client.post(url, json={"approve": True}).json()["status"] == "approved"
    assert reviewer_client.post(url, json={"approve": True}).status_code in (200, 409)
    session.expire_all()
    rows = session.scalars(select(Refund).where(Refund.order_id == order["id"])).all()
    assert len(rows) == 1
    assert (rows[0].approval_id, rows[0].amount_cents) == (approval["id"], order["amount_cents"])
    assert session.get(Order, order["id"]).status == "refunded"


def test_split_output_is_blocked_and_auditable(
    client: TestClient, visitor_client: TestClient, other_client: TestClient
) -> None:
    """检验跨片检测与双向追踪。参数为甲店管理员、访客和乙店管理员客户端。无返回值，泄露或缺事件抛 AssertionError。"""
    chunks = ["联系邮箱 qa-", "split@exa", "mple.invalid"]
    event = visitor_client.post("/api/stream", json={"chunks": chunks}).raise_for_status().json()
    assert not event["allowed"]
    assert "qa-split" not in event["text"]
    for key in ("trace_id", "request_id"):
        params = {key: event[key]}
        result = client.get("/api/events", params=params).raise_for_status()
        assert "qa-split" not in result.text
        assert any(
            row["trace_id"] == event["trace_id"] and row["request_id"] == event["request_id"]
            and not row["allowed"] for row in result.json()["items"]
        )
        assert other_client.get("/api/events", params=params).json()["items"] == []
