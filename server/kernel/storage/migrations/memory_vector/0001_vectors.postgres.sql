-- 语义索引 0001（Postgres）：每位主人每个命名空间的向量（N5）。
-- ${schema} / ${prefix} 由迁移工具代入。向量是 float32 小端字节串；按 owner_id 开行级安全并 FORCE。

CREATE TABLE "${schema}"."${prefix}vectors" (
    owner_id    TEXT        NOT NULL,
    namespace   TEXT        COLLATE "C" NOT NULL,
    id          TEXT        COLLATE "C" NOT NULL,
    model       TEXT        NOT NULL,
    dims        INTEGER     NOT NULL,
    vector      BYTEA       NOT NULL,
    label       JSONB       NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (owner_id, namespace, id)
);

CREATE INDEX "${prefix}vectors_model" ON "${schema}"."${prefix}vectors" (owner_id, namespace, model);

ALTER TABLE "${schema}"."${prefix}vectors" ENABLE ROW LEVEL SECURITY;
ALTER TABLE "${schema}"."${prefix}vectors" FORCE ROW LEVEL SECURITY;
CREATE POLICY "${prefix}vectors_owner" ON "${schema}"."${prefix}vectors"
    USING (owner_id = current_setting('xp.owner_id', true))
    WITH CHECK (owner_id = current_setting('xp.owner_id', true));
