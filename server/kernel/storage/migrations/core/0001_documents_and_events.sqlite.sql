-- 核心集合 0001（SQLite）：文档、事件日志、全文检索、对象元数据。
-- 所有表的主键都以 owner_id 开头：两位主人可以用同一个 id / key，互不影响。

CREATE TABLE xp_documents (
    owner_id    TEXT    NOT NULL,
    collection  TEXT    NOT NULL,
    id          TEXT    NOT NULL,
    version     INTEGER NOT NULL,
    body        TEXT    NOT NULL CHECK (json_valid(body)),
    label       TEXT    NOT NULL CHECK (json_valid(label)),
    updated_at  TEXT    NOT NULL,
    PRIMARY KEY (owner_id, collection, id)
) WITHOUT ROWID;

CREATE TABLE xp_events (
    owner_id       TEXT    NOT NULL,
    seq            INTEGER NOT NULL,
    event_id       TEXT    NOT NULL UNIQUE,
    type           TEXT    NOT NULL,
    actor_kind     TEXT    NOT NULL,
    actor_id       TEXT    NOT NULL,
    label          TEXT    NOT NULL CHECK (json_valid(label)),
    at             TEXT    NOT NULL,
    commission_id  TEXT,
    causation_id   TEXT,
    payload        TEXT    NOT NULL CHECK (json_valid(payload)),
    PRIMARY KEY (owner_id, seq)
) WITHOUT ROWID;

CREATE TABLE xp_event_seq (
    owner_id  TEXT    NOT NULL PRIMARY KEY,
    last_seq  INTEGER NOT NULL
) WITHOUT ROWID;

CREATE TABLE xp_text_docs (
    rowid      INTEGER PRIMARY KEY,
    owner_id   TEXT NOT NULL,
    namespace  TEXT NOT NULL,
    id         TEXT NOT NULL,
    text       TEXT NOT NULL,
    fields     TEXT NOT NULL CHECK (json_valid(fields)),
    UNIQUE (owner_id, namespace, id)
);

CREATE VIRTUAL TABLE xp_text_index USING fts5(
    text, content='xp_text_docs', content_rowid='rowid', tokenize="trigram"
);

CREATE TRIGGER xp_text_docs_ai AFTER INSERT ON xp_text_docs BEGIN
    INSERT INTO xp_text_index (rowid, text) VALUES (new.rowid, new.text);
END;

CREATE TRIGGER xp_text_docs_ad AFTER DELETE ON xp_text_docs BEGIN
    INSERT INTO xp_text_index (xp_text_index, rowid, text) VALUES ('delete', old.rowid, old.text);
END;

CREATE TRIGGER xp_text_docs_au AFTER UPDATE ON xp_text_docs BEGIN
    INSERT INTO xp_text_index (xp_text_index, rowid, text) VALUES ('delete', old.rowid, old.text);
    INSERT INTO xp_text_index (rowid, text) VALUES (new.rowid, new.text);
END;

CREATE TABLE xp_blobs (
    owner_id      TEXT    NOT NULL,
    key           TEXT    NOT NULL,
    file          TEXT    NOT NULL,
    size          INTEGER NOT NULL,
    content_type  TEXT    NOT NULL,
    label         TEXT    NOT NULL CHECK (json_valid(label)),
    PRIMARY KEY (owner_id, key)
) WITHOUT ROWID;
