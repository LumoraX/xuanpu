-- selfhost 集合 0002（SQLite）：内核自己的四个子存储——审批回执、执行追踪、转写索引、插件集合。
-- 列与 controlplane 集合的 0009（回执）、0021（执行追踪）、0037（转写索引）、0040（插件集合）逐列对应。
-- 类型映射：JSONB→TEXT（JSON 文本，带 json_valid 检查），BOOLEAN→INTEGER（0/1），
-- DOUBLE PRECISION→REAL，TIMESTAMPTZ→REAL。
-- 时间的存法：TIMESTAMPTZ 列存「UTC 纪元秒」（REAL），只用来排序、分页与清理；带时区的原值在 record
-- 的 JSON 里（pydantic 序列化含偏移），读回时从 record 还原，所以时区与微秒都与写入完全一致，
-- 不依赖这一列的浮点精度。游标与过期时间用同一个换算（datetime.timestamp()），比较是自洽的。

-- 审批回执：整组决定共用一个 operation_id；会话是外键（删租户时先删回执再删会话）。
CREATE TABLE xp_operation_receipt (
    tenant_id     TEXT NOT NULL,
    session_id    TEXT NOT NULL,
    request_id    TEXT NOT NULL,
    operation_id  TEXT NOT NULL,
    fingerprint   TEXT NOT NULL,
    state         TEXT NOT NULL CHECK (state IN
        ('claimed', 'submitted', 'applied', 'rejected', 'cancelled', 'outcome_unknown')),
    submission_id TEXT,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    PRIMARY KEY (tenant_id, session_id, request_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES xp_session (tenant_id, session_id)
);
CREATE INDEX xp_operation_receipt_operation_idx ON xp_operation_receipt (tenant_id, operation_id);

-- 执行追踪：一次请求一条 trace，每个执行单元一个 span。只存元数据。
CREATE TABLE xp_trace (
    tenant_id  TEXT NOT NULL REFERENCES xp_tenant (tenant_id),
    trace_id   TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    created_at REAL NOT NULL,
    active     INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
    record     TEXT NOT NULL CHECK (json_valid(record)),
    PRIMARY KEY (tenant_id, trace_id),
    UNIQUE (trace_id)
);
CREATE INDEX xp_trace_owner_created ON xp_trace (tenant_id, user_id, created_at DESC, trace_id DESC);

CREATE TABLE xp_trace_span (
    tenant_id  TEXT NOT NULL,
    trace_id   TEXT NOT NULL,
    span_id    TEXT NOT NULL,
    started_at REAL NOT NULL,
    terminal   INTEGER NOT NULL CHECK (terminal IN (0, 1)),
    record     TEXT NOT NULL CHECK (json_valid(record)),
    PRIMARY KEY (tenant_id, trace_id, span_id),
    FOREIGN KEY (tenant_id, trace_id) REFERENCES xp_trace (tenant_id, trace_id) ON DELETE CASCADE
);

-- 转写全局元数据索引：只存元数据指针，不存正文。
CREATE TABLE xp_transcript_index (
    tenant_id  TEXT NOT NULL,
    span_id    TEXT NOT NULL,
    trace_id   TEXT NOT NULL,
    user_id    TEXT,
    kind       TEXT NOT NULL,
    node_id    TEXT NOT NULL,
    status     TEXT NOT NULL,
    created_at REAL NOT NULL,
    record     TEXT NOT NULL CHECK (json_valid(record)),
    PRIMARY KEY (tenant_id, span_id)
);
CREATE INDEX xp_transcript_index_trace ON xp_transcript_index (tenant_id, trace_id, created_at, span_id);
CREATE INDEX xp_transcript_index_status ON xp_transcript_index (tenant_id, status, created_at DESC);

-- 插件零 DDL 扩展集合；created_at / updated_at 本来就是 float 纪元秒，原样存 REAL。
CREATE TABLE xp_plugin_collection (
    tenant_id  TEXT NOT NULL,
    plugin_id  TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    collection TEXT NOT NULL,
    record_id  TEXT NOT NULL,
    version    INTEGER NOT NULL DEFAULT 1,
    data       TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(data)),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (tenant_id, plugin_id, user_id, collection, record_id)
);
CREATE INDEX xp_plugin_collection_lookup
    ON xp_plugin_collection (tenant_id, plugin_id, user_id, collection, updated_at DESC);
