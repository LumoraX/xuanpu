-- 核心集合 0001（Postgres）：文档、事件日志、全文检索、对象元数据。
-- ${schema} / ${prefix} 由迁移工具代入，代入前已按标识符字符集校验。
-- 所有表的主键都以 owner_id 开头：两位主人可以用同一个 id / key，互不影响。
-- 所有表开启并 FORCE 行级安全：只放行本事务用 set_config('xp.owner_id', …, true) 声明的主人。
-- 超级用户与有 BYPASSRLS 的角色总是绕过行级安全，运行时连接的角色不能是它们。
-- collection、id、namespace、key 按 "C" 排序规则（码位序），与内存、SQLite 实现的比较一致。

CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE "${schema}"."${prefix}documents" (
    owner_id    TEXT        NOT NULL,
    collection  TEXT        COLLATE "C" NOT NULL,
    id          TEXT        COLLATE "C" NOT NULL,
    version     BIGINT      NOT NULL,
    body        JSONB       NOT NULL,
    label       JSONB       NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (owner_id, collection, id)
);

CREATE TABLE "${schema}"."${prefix}events" (
    owner_id       TEXT        NOT NULL,
    seq            BIGINT      NOT NULL,
    event_id       TEXT        NOT NULL UNIQUE,
    type           TEXT        NOT NULL,
    actor_kind     TEXT        NOT NULL,
    actor_id       TEXT        NOT NULL,
    label          JSONB       NOT NULL,
    at             TIMESTAMPTZ NOT NULL,
    commission_id  TEXT,
    causation_id   TEXT,
    payload        JSONB       NOT NULL,
    PRIMARY KEY (owner_id, seq)
);

CREATE TABLE "${schema}"."${prefix}event_seq" (
    owner_id  TEXT   NOT NULL PRIMARY KEY,
    last_seq  BIGINT NOT NULL
);

CREATE TABLE "${schema}"."${prefix}text_docs" (
    owner_id   TEXT  NOT NULL,
    namespace  TEXT  COLLATE "C" NOT NULL,
    id         TEXT  COLLATE "C" NOT NULL,
    text       TEXT  NOT NULL,
    fields     JSONB NOT NULL,
    PRIMARY KEY (owner_id, namespace, id)
);

CREATE INDEX "${prefix}text_docs_trgm" ON "${schema}"."${prefix}text_docs"
    USING gin (text gin_trgm_ops);

CREATE TABLE "${schema}"."${prefix}blobs" (
    owner_id      TEXT   NOT NULL,
    key           TEXT   COLLATE "C" NOT NULL,
    file          TEXT   NOT NULL,
    size          BIGINT NOT NULL,
    content_type  TEXT   NOT NULL,
    label         JSONB  NOT NULL,
    PRIMARY KEY (owner_id, key)
);

ALTER TABLE "${schema}"."${prefix}documents" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "${schema}"."${prefix}documents" FORCE ROW LEVEL SECURITY;
CREATE POLICY "${prefix}documents_owner" ON "${schema}"."${prefix}documents"
    USING (owner_id = current_setting('xp.owner_id', true))
    WITH CHECK (owner_id = current_setting('xp.owner_id', true));

ALTER TABLE "${schema}"."${prefix}events" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "${schema}"."${prefix}events" FORCE ROW LEVEL SECURITY;
CREATE POLICY "${prefix}events_owner" ON "${schema}"."${prefix}events"
    USING (owner_id = current_setting('xp.owner_id', true))
    WITH CHECK (owner_id = current_setting('xp.owner_id', true));

ALTER TABLE "${schema}"."${prefix}event_seq" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "${schema}"."${prefix}event_seq" FORCE ROW LEVEL SECURITY;
CREATE POLICY "${prefix}event_seq_owner" ON "${schema}"."${prefix}event_seq"
    USING (owner_id = current_setting('xp.owner_id', true))
    WITH CHECK (owner_id = current_setting('xp.owner_id', true));

ALTER TABLE "${schema}"."${prefix}text_docs" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "${schema}"."${prefix}text_docs" FORCE ROW LEVEL SECURITY;
CREATE POLICY "${prefix}text_docs_owner" ON "${schema}"."${prefix}text_docs"
    USING (owner_id = current_setting('xp.owner_id', true))
    WITH CHECK (owner_id = current_setting('xp.owner_id', true));

ALTER TABLE "${schema}"."${prefix}blobs" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "${schema}"."${prefix}blobs" FORCE ROW LEVEL SECURITY;
CREATE POLICY "${prefix}blobs_owner" ON "${schema}"."${prefix}blobs"
    USING (owner_id = current_setting('xp.owner_id', true))
    WITH CHECK (owner_id = current_setting('xp.owner_id', true));

-- 内核启动时要知道哪些主人有数据（Storage.owners）：安全定义函数以属主（迁移角色）的身份执行，
-- 不受调用者的行级安全约束，只返回主人 id。迁移角色须能绕过行级安全（超级用户或 BYPASSRLS）。
-- 默认不给 PUBLIC 执行权限，由部署把执行权限授给运行时角色。
CREATE FUNCTION "${schema}"."${prefix}owner_ids"() RETURNS SETOF TEXT
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS 'SELECT owner_id FROM "${schema}"."${prefix}documents"
        UNION
        SELECT owner_id FROM "${schema}"."${prefix}events"';

REVOKE ALL ON FUNCTION "${schema}"."${prefix}owner_ids"() FROM PUBLIC;
