-- 旧文件按本人当前工作台时区和原始创建时间固定归属日，保留既有版本和审计时间。
UPDATE "${schema}"."${prefix}workspace_item" AS i
SET record = jsonb_set(i.record, '{data,document_date}', to_jsonb(to_char(
    to_timestamp((i.record->>'created_at')::double precision)
        AT TIME ZONE COALESCE((
            SELECT s.settings->>'timezone' FROM "${schema}"."${prefix}workspace_settings" AS s
            WHERE (s.tenant_id, s.user_id) = (i.tenant_id, i.user_id)
        ), 'Asia/Shanghai'), 'YYYY-MM-DD'
)))
WHERE i.kind = 'file' AND i.record#>>'{data,document_date}' IS NULL;

-- 上传、保存或建立外链的重试返回当时的回执，补入日期并保留原请求指纹。
UPDATE "${schema}"."${prefix}workspace_request" AS r
SET result = jsonb_set(r.result, '{data,document_date}', i.record#>'{data,document_date}')
FROM "${schema}"."${prefix}workspace_item" AS i
WHERE r.result->>'kind' = 'file' AND r.result#>>'{data,document_date}' IS NULL
    AND i.kind = 'file' AND (i.tenant_id, i.user_id, i.item_id) =
                            (r.tenant_id, r.user_id, r.result->>'id');

-- 通过建议确认建立的链接还在确认回执里保留了首次结果。
UPDATE "${schema}"."${prefix}workspace_request" AS r
SET result = jsonb_set(r.result, '{result,data,document_date}', i.record#>'{data,document_date}')
FROM "${schema}"."${prefix}workspace_item" AS i
WHERE r.request_id LIKE 'proposal:%' AND r.result->>'state' = 'confirmed'
    AND r.result#>>'{result,kind}' = 'file' AND r.result#>>'{result,data,document_date}' IS NULL
    AND i.kind = 'file' AND (i.tenant_id, i.user_id, i.item_id) =
                            (r.tenant_id, r.user_id, r.result#>>'{result,id}');
