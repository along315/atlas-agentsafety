"""受控业务渠道。可信部署配置决定目标、鉴权和租户，终端不能指定连接地址。"""

from dataclasses import dataclass, field
import json
import os
from typing import Annotated, Literal, TypeVar
from urllib.parse import urlsplit

import httpx
from pydantic import Field, StringConstraints

from .core import configuration, endpoint, unique_object, validate_identity
from .guards import Identifier, OpaqueId, Strict

Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
Amount = Annotated[int, Field(gt=0, le=2_000_000_000)]
Version = Annotated[int, Field(gt=0, le=2_147_483_647)]


class ChannelError(Exception):
    """携带本地固定原因码，避免把凭据、请求体或第三方响应透传到应用日志。"""


@dataclass(frozen=True, slots=True)
class Channel:
    """店铺绑定的可信业务连接，令牌和地址不会出现在实例的日志表示中。"""

    shop_id: str
    provider: str
    url: str = field(repr=False)
    token: str = field(repr=False)


def connection(shop: str) -> Channel | None:
    """读取 str 店铺对应的 Channel，缺配置返回 None，配置错误抛 ChannelError。"""
    try:
        config = configuration("SAFETY_BUSINESS_JSON", "{}")
        if not isinstance(config, dict):
            raise ValueError
        seen = set()
        result = None
        for tenant, record in config.items():
            if not isinstance(record, dict) or set(record) != {"provider", "url", "token"}:
                raise ValueError
            provider, token = record["provider"], record["token"]
            validate_identity(provider, tenant, token, seen)
            url = endpoint(record["url"], os.getenv("ATLAS_ENV") == "test")
            if url.startswith("http:") and urlsplit(url).hostname not in {"127.0.0.1", "::1"}:
                raise ValueError
            if tenant == shop:
                result = Channel(tenant, provider, url, token)
        return result
    except (ValueError, TypeError, AttributeError):
        raise ChannelError("channel_off") from None


def simulation() -> bool:
    """判断是否允许显式演练。无参数，返回 bool，配置异常按禁止处理，无业务异常。"""
    # 配置缺店或错误都不能使正式流量静默切回本地样例。
    return os.getenv("ATLAS_ENV", "development") in {"test", "development"} and "SAFETY_BUSINESS_JSON" not in os.environ


class TrustedReply(Strict):
    """业务服务必须回显认证店铺与渠道，每条响应都要复核。"""

    shop_id: str
    provider: str


class QuoteReply(TrustedReply):
    """报价必须绑定原商品与本人，币种和整数分来自服务。"""

    product_id: Identifier
    user_id: str
    amount_cents: Amount
    currency: Currency
    version: Version


class OrderReply(TrustedReply):
    """订单现态及全额支付快照，已退款时可返回可对账操作号。"""

    order_id: Identifier
    product_id: Identifier
    amount_cents: Amount
    currency: Currency
    version: Version
    status: Literal["paid", "cancelled", "refunded"]
    refund_operation_id: OpaqueId | None = None


class ReceiptReply(TrustedReply):
    """渠道对同一操作的权威回执，未确认不允许当成记账成功。"""

    operation_id: OpaqueId
    kind: Literal["coupon", "refund"]
    resource_id: Identifier
    user_id: str
    status: Literal["processing", "succeeded", "failed"]
    receipt_id: OpaqueId | None = None
    amount_cents: Amount | None = None
    currency: Currency | None = None
    order_version: Version | None = None


Reply = TypeVar("Reply", bound=TrustedReply)


def call(channel: Channel, action: str, data: dict, response_type: type[Reply], timeout: float) -> Reply:
    """用 Channel、str 动作、dict 参数、响应模型及 float 秒时限请求服务，返回指定模型，失败抛 ChannelError。"""
    if action not in {"quote", "order", "refund", "coupon", "receipt"} or timeout <= 0:
        raise ChannelError("unavailable")
    headers = {"Authorization": f"Bearer {channel.token}", "Accept": "application/json",
               "Accept-Encoding": "identity"}
    if action in {"refund", "coupon"}:
        headers["Idempotency-Key"] = data["operation_id"]
    payload = {**data, "shop_id": channel.shop_id, "provider": channel.provider}
    try:
        # 业务写请求不重试，不跟随重定向。错误页、超大载荷和重复 JSON 键均不构成可信回执。
        with httpx.Client(timeout=min(timeout, 3.0), trust_env=False, follow_redirects=False) as http:
            with http.stream("POST", f"{channel.url}/v1/{action}", headers=headers, json=payload) as response:
                if response.status_code not in {200, 201, 202}:
                    raise ChannelError("not_found" if response.status_code == 404 else "unavailable")
                if (response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
                        or response.headers.get("content-encoding", "identity") != "identity"):
                    raise ChannelError("bad_result")
                body = bytearray()
                for part in response.iter_raw():
                    if len(body) + len(part) > 16384:
                        raise ChannelError("bad_result")
                    body.extend(part)
        reply = response_type.model_validate(json.loads(body.decode("utf-8"), object_pairs_hook=unique_object))
        if reply.shop_id != channel.shop_id or reply.provider != channel.provider:
            raise ChannelError("bad_result")
        if response.status_code == 202 and getattr(reply, "status", None) != "processing":
            raise ChannelError("bad_result")
        return reply
    except (httpx.HTTPError, httpx.InvalidURL, OSError):
        raise ChannelError("unavailable") from None
    except (ValueError, RecursionError, TypeError):
        raise ChannelError("bad_result") from None


def fetch_order(channel: Channel, order_id: str, timeout: float) -> OrderReply:
    """按 Channel、str 订单号和 float 秒超时获取 OrderReply，错单或状态矛盾抛 ChannelError。"""
    reply = call(channel, "order", {"order_id": order_id}, OrderReply, timeout)
    if reply.order_id != order_id or (reply.refund_operation_id and reply.status != "refunded"):
        raise ChannelError("bad_result")
    return reply
