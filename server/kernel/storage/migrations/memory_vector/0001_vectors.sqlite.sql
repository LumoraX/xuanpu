-- 语义索引 0001（SQLite）：每位主人每个命名空间的向量（N5）。
-- 向量是 float32 小端字节串；updated_at 存 UTC 微秒整数。单人自托管，不开行级安全。

CREATE TABLE xp_vectors (
    owner_id    TEXT    NOT NULL,
    namespace   TEXT    NOT NULL,
    id          TEXT    NOT NULL,
    model       TEXT    NOT NULL,
    dims        INTEGER NOT NULL,
    vector      BLOB    NOT NULL,
    label       TEXT    NOT NULL,
    updated_at  INTEGER NOT NULL,
    PRIMARY KEY (owner_id, namespace, id)
);

CREATE INDEX xp_vectors_model ON xp_vectors (owner_id, namespace, model);
