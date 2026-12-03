-- 原始资料发件箱与正本同事务提交。视图按当前权限与回收状态回查正本。
CREATE TABLE "${schema}"."${prefix}workspace_material" (
    tenant_id TEXT NOT NULL,
    user_id TEXT COLLATE "C" NOT NULL,
    material_id TEXT COLLATE "C" NOT NULL,
    kind TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    file_id TEXT,
    revision INTEGER,
    message_id BIGINT,
    PRIMARY KEY (tenant_id,user_id,material_id),
    CHECK (
        (kind IN ('file','attachment') AND file_id IS NOT NULL AND revision IS NOT NULL AND message_id IS NULL)
        OR (kind='external' AND file_id IS NOT NULL AND revision IS NULL AND message_id IS NULL)
        OR (kind='message' AND file_id IS NULL AND revision IS NULL AND message_id IS NOT NULL)
    ),
    FOREIGN KEY (tenant_id,user_id,file_id)
        REFERENCES "${schema}"."${prefix}workspace_item"(tenant_id,user_id,item_id),
    FOREIGN KEY (tenant_id,user_id,file_id,revision)
        REFERENCES "${schema}"."${prefix}workspace_file_version"(tenant_id,user_id,item_id,revision),
    FOREIGN KEY (tenant_id,user_id,message_id)
        REFERENCES "${schema}"."${prefix}workspace_message"(tenant_id,user_id,message_id)
);
CREATE INDEX "${prefix}workspace_material_day_idx"
    ON "${schema}"."${prefix}workspace_material"(tenant_id,user_id,created_at DESC,material_id DESC);

-- 回填历史版本、外部引用和不含共享来源的原话，只登记已保存的正本标识。
INSERT INTO "${schema}"."${prefix}workspace_material"
    (tenant_id,user_id,material_id,kind,created_at,file_id,revision)
SELECT v.tenant_id,v.user_id,'file:'||v.item_id||':'||v.revision,
    CASE WHEN i.record#>>'{data,input_kind}'='attachment' THEN 'attachment'
        WHEN v.record->>'mime_type' LIKE 'text/%' OR v.record->>'mime_type'='application/markdown'
            THEN 'file' ELSE 'attachment' END,
    (v.record->>'created_at')::float8,v.item_id,v.revision
FROM "${schema}"."${prefix}workspace_file_version" v
JOIN "${schema}"."${prefix}workspace_item" i USING(tenant_id,user_id,item_id)
WHERE i.record#>>'{data,butler_delivery_id}' IS NULL;

INSERT INTO "${schema}"."${prefix}workspace_material"
    (tenant_id,user_id,material_id,kind,created_at,file_id)
SELECT tenant_id,user_id,'file:'||item_id||':0','external',(record->>'created_at')::float8,item_id
FROM "${schema}"."${prefix}workspace_item"
WHERE kind='file' AND record#>>'{data,source_url}' IS NOT NULL
    AND record#>>'{data,butler_delivery_id}' IS NULL;

INSERT INTO "${schema}"."${prefix}workspace_material"
    (tenant_id,user_id,material_id,kind,created_at,message_id)
SELECT tenant_id,user_id,'message:'||message_id,'message',(record->>'created_at')::float8,message_id
FROM "${schema}"."${prefix}workspace_message"
WHERE record->>'role'='user' AND COALESCE(record->>'source_context_id','')=''
    AND record->>'source_blocked' IS DISTINCT FROM 'true'
    AND (record->'sources' IS NULL OR record->'sources'='[]'::jsonb);
