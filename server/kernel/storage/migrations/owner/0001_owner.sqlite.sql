-- 主人集合 0001（SQLite）：主人、登录方式、会话、一次性令牌、OAuth 尝试、旧对应、注销进度。
-- 时间一律存定宽 UTC ISO 字符串（YYYY-MM-DDTHH:MM:SS.ffffff+00:00），可直接按字符串比较大小。
-- 不开行级安全，不建外键：注销时按表逐个删。

CREATE TABLE xp_owners (
    owner_id    TEXT NOT NULL PRIMARY KEY,
    kind        TEXT NOT NULL,
    status      TEXT NOT NULL,
    created_at  TEXT,
    erased_at   TEXT
);

CREATE TABLE xp_owner_logins (
    kind           TEXT    NOT NULL,
    subject        TEXT    NOT NULL,
    owner_id       TEXT    NOT NULL,
    email          TEXT,
    verified_at    TEXT,
    password_hash  TEXT,
    failed_count   INTEGER NOT NULL DEFAULT 0,
    locked_until   TEXT,
    created_at     TEXT    NOT NULL,
    PRIMARY KEY (kind, subject)
);

CREATE INDEX xp_owner_logins_owner ON xp_owner_logins (owner_id);

CREATE TABLE xp_owner_sessions (
    token_hash    TEXT NOT NULL PRIMARY KEY,
    owner_id      TEXT NOT NULL,
    client        TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL
);

CREATE INDEX xp_owner_sessions_owner ON xp_owner_sessions (owner_id);

CREATE TABLE xp_owner_tokens (
    token_hash  TEXT NOT NULL PRIMARY KEY,
    purpose     TEXT NOT NULL,
    email       TEXT,
    owner_id    TEXT,
    payload     TEXT NOT NULL,
    expires_at  TEXT NOT NULL
);

CREATE TABLE xp_owner_oauth_attempts (
    state_hash        TEXT NOT NULL PRIMARY KEY,
    provider          TEXT NOT NULL,
    code_verifier     TEXT NOT NULL,
    nonce             TEXT NOT NULL,
    intent            TEXT NOT NULL,
    link_owner_id     TEXT,
    return_to         TEXT NOT NULL,
    setup_token_hash  TEXT,
    expires_at        TEXT NOT NULL
);

CREATE TABLE xp_owner_legacy_links (
    tenant_id  TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    owner_id   TEXT NOT NULL,
    linked_at  TEXT NOT NULL,
    PRIMARY KEY (tenant_id, user_id)
);

CREATE INDEX xp_owner_legacy_links_owner ON xp_owner_legacy_links (owner_id);

CREATE TABLE xp_owner_erasure_progress (
    owner_id  TEXT NOT NULL,
    step      TEXT NOT NULL,
    done_at   TEXT NOT NULL,
    PRIMARY KEY (owner_id, step)
);
