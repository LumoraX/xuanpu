-- selfhost 集合 0001（SQLite）：单人自托管的控制面 A 层——租户、凭据、业务包、密钥、会话、用量、留痕。
-- 列与 controlplane 集合（Postgres，0001–0040 的最终形态）逐列对应：JSONB→TEXT（JSON 文本），
-- BYTEA→BLOB，DOUBLE PRECISION→REAL，BOOLEAN→INTEGER（0/1），BIGINT→INTEGER。
-- SQLite 的 TEXT 缺省按码点（BINARY）比较，与 Postgres 上声明的 COLLATE "C" 一致。
-- 会话指向 work_task 的外键属于 B 层（持久执行），这里不建。

CREATE TABLE xp_tenant (
    tenant_id            TEXT PRIMARY KEY,
    name                 TEXT NOT NULL,
    status               TEXT NOT NULL,
    max_active_sessions  INTEGER,
    max_daily_tokens     INTEGER,
    created_at           REAL NOT NULL,
    max_concurrent_turns INTEGER
);

CREATE TABLE xp_api_key (
    key_id          TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL REFERENCES xp_tenant (tenant_id),
    name            TEXT NOT NULL,
    role            TEXT NOT NULL,
    secret_hash     TEXT NOT NULL,
    created_at      REAL NOT NULL,
    revoked_at      REAL,
    can_act_as_user INTEGER NOT NULL DEFAULT 0 CHECK (can_act_as_user IN (0, 1))
);
CREATE INDEX xp_api_key_tenant_idx ON xp_api_key (tenant_id);

CREATE TABLE xp_package_version (
    tenant_id     TEXT NOT NULL REFERENCES xp_tenant (tenant_id),
    name          TEXT NOT NULL,
    version       TEXT NOT NULL,
    digest        TEXT NOT NULL,
    manifest_yaml TEXT NOT NULL,
    location      TEXT NOT NULL,
    published_at  REAL NOT NULL,
    published_by  TEXT NOT NULL,
    PRIMARY KEY (tenant_id, name, version)
);

CREATE TABLE xp_package_active (
    tenant_id    TEXT NOT NULL,
    name         TEXT NOT NULL,
    version      TEXT NOT NULL,
    activated_at REAL NOT NULL,
    PRIMARY KEY (tenant_id, name),
    FOREIGN KEY (tenant_id, name, version)
        REFERENCES xp_package_version (tenant_id, name, version)
);

CREATE TABLE xp_secret (
    tenant_id  TEXT NOT NULL REFERENCES xp_tenant (tenant_id),
    name       TEXT NOT NULL,
    ciphertext BLOB NOT NULL,
    updated_at REAL NOT NULL,
    updated_by TEXT NOT NULL,
    PRIMARY KEY (tenant_id, name)
);

CREATE TABLE xp_session (
    tenant_id               TEXT NOT NULL REFERENCES xp_tenant (tenant_id),
    session_id              TEXT NOT NULL,
    package                 TEXT NOT NULL,
    version                 TEXT NOT NULL,
    entry                   TEXT NOT NULL,
    thread_id               TEXT,
    status                  TEXT NOT NULL,
    owner                   TEXT,
    lease_expires_at        REAL NOT NULL DEFAULT 0,
    created_at              REAL NOT NULL,
    updated_at              REAL NOT NULL,
    created_by              TEXT NOT NULL,
    metadata                TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata)),
    user_id                 TEXT,
    work_task_id            TEXT,
    contains_external_input INTEGER NOT NULL DEFAULT 0 CHECK (contains_external_input IN (0, 1)),
    PRIMARY KEY (tenant_id, session_id)
);
CREATE INDEX xp_session_recent_idx ON xp_session (tenant_id, updated_at DESC, session_id DESC);
CREATE INDEX xp_session_active_idx ON xp_session (tenant_id) WHERE status = 'active';
CREATE INDEX xp_session_creator_idx ON xp_session (tenant_id, created_by, updated_at DESC);
CREATE INDEX xp_session_user_idx ON xp_session (tenant_id, user_id, updated_at DESC, session_id DESC)
    WHERE user_id IS NOT NULL;
CREATE INDEX xp_session_user_scan_idx ON xp_session (tenant_id, user_id, session_id);

CREATE TABLE xp_usage (
    tenant_id     TEXT NOT NULL REFERENCES xp_tenant (tenant_id),
    day           TEXT NOT NULL,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens  INTEGER NOT NULL DEFAULT 0,
    turns         INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, day)
);

-- 留痕只追加。AUTOINCREMENT：删掉某租户的记录后，后来的标识也不会与留下的重复（与 Postgres 的
-- IDENTITY 一致）。引擎事件按 (tenant_id, stream, seq) 去重；其余来源这两列为空，空值互不相等。
CREATE TABLE xp_audit (
    audit_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id  TEXT NOT NULL,
    source     TEXT NOT NULL,
    kind       TEXT NOT NULL,
    at         REAL NOT NULL,
    actor      TEXT NOT NULL,
    session_id TEXT,
    stream     TEXT,
    seq        INTEGER,
    data       TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(data)),
    user_id    TEXT,
    CONSTRAINT xp_audit_stream_key UNIQUE (tenant_id, stream, seq)
);
CREATE INDEX xp_audit_tenant_idx ON xp_audit (tenant_id, audit_id);
CREATE INDEX xp_audit_session_idx ON xp_audit (tenant_id, session_id, audit_id);
CREATE INDEX xp_audit_user_idx ON xp_audit (tenant_id, user_id, audit_id) WHERE user_id IS NOT NULL;
