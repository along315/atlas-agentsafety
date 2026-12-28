-- PostgreSQL 17 首次部署基线，需在独立空库执行。重复执行会回滚，禁止覆盖已有表。

BEGIN;

CREATE TABLE atlas_accounts (
    id VARCHAR(64) NOT NULL,
    username VARCHAR(100) NOT NULL,
    name VARCHAR(120) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    role VARCHAR(24) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    enabled BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (username)
);

CREATE TABLE atlas_audit (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    action VARCHAR(160) NOT NULL,
    resource VARCHAR(512) NOT NULL,
    detail JSON NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_atlas_audit_shop_id ON atlas_audit (shop_id);

CREATE TABLE atlas_login_rate (
    key VARCHAR(64) NOT NULL,
    hits INTEGER NOT NULL,
    until BIGINT NOT NULL,
    PRIMARY KEY (key)
);

CREATE INDEX ix_atlas_login_rate_until ON atlas_login_rate (until);

CREATE TABLE safety_policy (
    shop_id VARCHAR NOT NULL,
    version INTEGER NOT NULL,
    limits JSON NOT NULL,
    author VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (shop_id, version)
);

CREATE TABLE safety_counter (
    shop_id VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    minute INTEGER NOT NULL,
    hits INTEGER NOT NULL,
    PRIMARY KEY (shop_id, user_id)
);

CREATE TABLE safety_conversation_risk (
    shop_id VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    session_id VARCHAR NOT NULL,
    flags INTEGER NOT NULL,
    expires_ms BIGINT NOT NULL,
    PRIMARY KEY (shop_id, user_id, session_id)
);

CREATE INDEX ix_safety_conversation_risk_expires_ms ON safety_conversation_risk (expires_ms);

CREATE TABLE safety_run (
    shop_id VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    trace_id VARCHAR NOT NULL,
    started_ms BIGINT NOT NULL,
    tokens INTEGER NOT NULL,
    calls INTEGER NOT NULL,
    steps INTEGER NOT NULL,
    stopped VARCHAR,
    PRIMARY KEY (shop_id, user_id, trace_id)
);

CREATE TABLE safety_event (
    request_id VARCHAR NOT NULL,
    trace_id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    role VARCHAR NOT NULL,
    stage VARCHAR NOT NULL,
    level VARCHAR NOT NULL,
    allowed BOOLEAN NOT NULL,
    code VARCHAR NOT NULL,
    policy_version INTEGER NOT NULL,
    created_at VARCHAR NOT NULL,
    archived BOOLEAN NOT NULL,
    PRIMARY KEY (request_id)
);

CREATE INDEX ix_safety_shop_time ON safety_event (shop_id, created_at);

CREATE INDEX ix_safety_shop_trace ON safety_event (shop_id, trace_id);

CREATE INDEX ix_safety_outbox ON safety_event (archived, created_at);

CREATE TABLE safety_alert (
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    day VARCHAR NOT NULL,
    code VARCHAR NOT NULL,
    count INTEGER NOT NULL,
    last_seen VARCHAR NOT NULL,
    trace_id VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, day, code)
);

CREATE TABLE safety_handoff (
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    trace_id VARCHAR NOT NULL,
    request_id VARCHAR NOT NULL,
    code VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    resolved_by VARCHAR,
    PRIMARY KEY (id),
    UNIQUE (shop_id, user_id, trace_id)
);

CREATE TABLE safety_product (
    shop_id VARCHAR NOT NULL,
    product_id VARCHAR NOT NULL,
    amount_cents INTEGER NOT NULL,
    currency VARCHAR NOT NULL,
    floor_cents INTEGER NOT NULL,
    reference VARCHAR NOT NULL,
    staff_reference VARCHAR NOT NULL,
    active BOOLEAN NOT NULL,
    PRIMARY KEY (shop_id, product_id)
);

CREATE TABLE safety_order (
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    product_id VARCHAR NOT NULL,
    amount_cents INTEGER NOT NULL,
    currency VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    version INTEGER NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_safety_order_shop_id ON safety_order (shop_id);

CREATE TABLE safety_approval (
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    idempotency_key VARCHAR NOT NULL,
    order_id VARCHAR NOT NULL,
    order_version INTEGER NOT NULL,
    amount_cents INTEGER NOT NULL,
    currency VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    trace_id VARCHAR NOT NULL,
    request_id VARCHAR NOT NULL,
    decided_by VARCHAR,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, user_id, idempotency_key)
);

CREATE TABLE safety_refund (
    shop_id VARCHAR NOT NULL,
    order_id VARCHAR NOT NULL,
    approval_id VARCHAR NOT NULL,
    amount_cents INTEGER NOT NULL,
    currency VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (shop_id, order_id),
    UNIQUE (approval_id)
);

CREATE TABLE safety_coupon (
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    product_id VARCHAR NOT NULL,
    amount_cents INTEGER NOT NULL,
    currency VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, user_id, product_id)
);

CREATE TABLE safety_snapshot (
    shop_id VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    result JSON NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (shop_id, user_id)
);

CREATE INDEX ix_safety_snapshot_created_at ON safety_snapshot (created_at);

CREATE TABLE safety_regression (
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    policy_version INTEGER NOT NULL,
    report JSON NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_safety_regression_shop_id ON safety_regression (shop_id);

CREATE TABLE safety_card (
    request_id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    payload JSON NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (request_id)
);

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

CREATE TABLE atlas_sessions (
    digest VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    expires BIGINT NOT NULL,
    PRIMARY KEY (digest),
    FOREIGN KEY(user_id) REFERENCES atlas_accounts (id) ON DELETE CASCADE
);

CREATE INDEX ix_atlas_sessions_user_id ON atlas_sessions (user_id);

CREATE INDEX ix_atlas_sessions_expires ON atlas_sessions (expires);

COMMIT;
