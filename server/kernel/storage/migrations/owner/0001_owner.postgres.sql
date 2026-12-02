-- 主人集合 0001（Postgres）：主人、登录方式、会话、一次性令牌、OAuth 尝试、旧对应、注销进度。
-- ${schema} / ${prefix} 由迁移工具代入。
-- 不开行级安全：这些表要在还没有 Scope 时按邮箱、令牌摘要查；不建外键：注销时按表逐个删。
-- owner_id 按 "C" 排序规则（码位序），与内存、SQLite 实现的升序一致。

CREATE TABLE "${schema}"."${prefix}owners" (
    owner_id    TEXT        COLLATE "C" NOT NULL PRIMARY KEY,
    kind        TEXT        NOT NULL,
    status      TEXT        NOT NULL,
    created_at  TIMESTAMPTZ,
    erased_at   TIMESTAMPTZ
);

CREATE TABLE "${schema}"."${prefix}owner_logins" (
    kind           TEXT        NOT NULL,
    subject        TEXT        NOT NULL,
    owner_id       TEXT        COLLATE "C" NOT NULL,
    email          TEXT,
    verified_at    TIMESTAMPTZ,
    password_hash  TEXT,
    failed_count   INTEGER     NOT NULL DEFAULT 0,
    locked_until   TIMESTAMPTZ,
    created_at     TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (kind, subject)
);

CREATE INDEX "${prefix}owner_logins_owner" ON "${schema}"."${prefix}owner_logins" (owner_id);

CREATE TABLE "${schema}"."${prefix}owner_sessions" (
    token_hash    TEXT        NOT NULL PRIMARY KEY,
    owner_id      TEXT        COLLATE "C" NOT NULL,
    client        TEXT        NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL,
    expires_at    TIMESTAMPTZ NOT NULL,
    last_seen_at  TIMESTAMPTZ NOT NULL
);

CREATE INDEX "${prefix}owner_sessions_owner" ON "${schema}"."${prefix}owner_sessions" (owner_id);

CREATE TABLE "${schema}"."${prefix}owner_tokens" (
    token_hash  TEXT        NOT NULL PRIMARY KEY,
    purpose     TEXT        NOT NULL,
    email       TEXT,
    owner_id    TEXT        COLLATE "C",
    payload     JSONB       NOT NULL,
    expires_at  TIMESTAMPTZ NOT NULL
);

CREATE TABLE "${schema}"."${prefix}owner_oauth_attempts" (
    state_hash         TEXT        NOT NULL PRIMARY KEY,
    provider           TEXT        NOT NULL,
    code_verifier      TEXT        NOT NULL,
    nonce              TEXT        NOT NULL,
    intent             TEXT        NOT NULL,
    link_owner_id      TEXT        COLLATE "C",
    return_to          TEXT        NOT NULL,
    setup_token_hash   TEXT,
    expires_at         TIMESTAMPTZ NOT NULL
);

CREATE TABLE "${schema}"."${prefix}owner_legacy_links" (
    tenant_id  TEXT        NOT NULL,
    user_id    TEXT        NOT NULL,
    owner_id   TEXT        COLLATE "C" NOT NULL,
    linked_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, user_id)
);

CREATE INDEX "${prefix}owner_legacy_links_owner" ON "${schema}"."${prefix}owner_legacy_links" (owner_id);

CREATE TABLE "${schema}"."${prefix}owner_erasure_progress" (
    owner_id  TEXT        COLLATE "C" NOT NULL,
    step      TEXT        NOT NULL,
    done_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (owner_id, step)
);
