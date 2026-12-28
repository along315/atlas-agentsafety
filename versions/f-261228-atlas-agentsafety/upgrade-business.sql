-- 正式业务渠道的增量升级。仅用于旧版已建库的 PostgreSQL 17，在停写并备份后以表所有者执行。

-- 全程只增加独立表和索引，不转换、不覆盖或复制旧版本模拟数据。新建空库请使用完整 ddl.sql。

BEGIN;

CREATE TABLE safety_business_approval (
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    idempotency_key VARCHAR NOT NULL,
    order_id VARCHAR NOT NULL,
    order_version INTEGER NOT NULL,
    product_id VARCHAR NOT NULL,
    amount_cents INTEGER NOT NULL,
    currency VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    trace_id VARCHAR NOT NULL,
    request_id VARCHAR NOT NULL,
    decided_by VARCHAR,
    operation_id VARCHAR,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, provider, user_id, idempotency_key)
);

CREATE INDEX ix_business_approval_time ON safety_business_approval (shop_id, provider, created_at);

CREATE TABLE safety_business_card (
    request_id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    payload JSON NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (request_id)
);

CREATE TABLE safety_business_journal (
    request_id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    operation_id VARCHAR NOT NULL,
    trace_id VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    code VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (request_id)
);

CREATE INDEX ix_business_journal_operation ON safety_business_journal (shop_id, provider, operation_id, created_at);

CREATE TABLE safety_business_operation (
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    business_key VARCHAR NOT NULL,
    idempotency_key VARCHAR NOT NULL,
    resource_id VARCHAR NOT NULL,
    approval_id VARCHAR,
    amount_cents INTEGER,
    currency VARCHAR,
    order_version INTEGER,
    status VARCHAR NOT NULL,
    code VARCHAR NOT NULL,
    trace_id VARCHAR NOT NULL,
    request_id VARCHAR NOT NULL,
    receipt_id VARCHAR,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, kind, business_key),
    UNIQUE (shop_id, kind, user_id, idempotency_key),
    UNIQUE (shop_id, provider, kind, receipt_id)
);

CREATE INDEX ix_business_operation_time ON safety_business_operation (shop_id, provider, created_at);

CREATE TABLE safety_business_order (
    shop_id VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    id VARCHAR NOT NULL,
    product_id VARCHAR NOT NULL,
    amount_cents INTEGER NOT NULL,
    currency VARCHAR NOT NULL,
    version INTEGER NOT NULL,
    status VARCHAR NOT NULL,
    refund_operation_id VARCHAR,
    updated_at VARCHAR NOT NULL,
    PRIMARY KEY (shop_id, provider, id)
);

COMMIT;

-- 回退前先切断新写请求，按渠道逐一核对 processing 和 uncertain 操作并保留备份。
-- 应用可回退至旧二进制，五张新增表保留原样，旧代码不会读写这些表。
-- 回退后必须在反向代理封闭交易与模拟写入口，旧版本不具备正式模式保护，禁止重新发送未明回执的请求。
-- 再次启用新版时若已升级，先运行 python -m app.schema_check 核对，不重复执行本文件。
