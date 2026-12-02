"""原始资料发件箱与按天投影的 PostgreSQL 查询。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from server.contexts.agenda.workspace.material_events import (
    MaterialEvent,
    MaterialRow,
    new_material_events,
)

if TYPE_CHECKING:
    import asyncpg

    from server.contexts.agenda.workspace.material_events import MaterialWindow
    from server.contexts.agenda.workspace.models import WorkspaceState


# 与主对话同样排除已清空游标和共享来源，包括只有残缺来源标记的历史。
_VISIBLE_MESSAGE = """m.message_id>COALESCE((s.settings->>'_chat_cleared_after_id')::bigint,0)
    AND m.record->>'role'='user' AND COALESCE(m.record->>'source_context_id','')=''
    AND m.record->>'source_blocked' IS DISTINCT FROM 'true'
    AND (m.record->'sources' IS NULL OR m.record->'sources'='[]'::jsonb)"""
_ACTIVE_FILE = """i.kind='file' AND i.record->>'trashed_at' IS NULL
    AND i.record#>>'{data,butler_delivery_id}' IS NULL"""


async def save_materials(
    conn: Any, table: str, tenant: str, user: str, old: WorkspaceState, state: WorkspaceState,
) -> None:
    """同一事务记录新正本，不另开连接或复制正文。"""
    events = [
        (tenant, user, e.id, e.kind, e.created_at, e.file_id, e.revision, e.message_id)
        for e in new_material_events(old, state)
    ]
    if events:
        await conn.executemany(
            f"INSERT INTO {table} (tenant_id,user_id,material_id,kind,created_at,file_id,revision,message_id) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT DO NOTHING",
            events,
        )


async def materials_page(
    pool: asyncpg.Pool, tables: dict[str, str], tenant: str, user: str, window: MaterialWindow,
) -> list[MaterialRow]:
    """索引分页同时复核正本所有者、活动状态和消息清空游标。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            f"SELECT e.*,COALESCE(i.record,m.record) AS record FROM {tables['workspace_material']} e "
            f"LEFT JOIN {tables['workspace_item']} i "
            "ON (e.tenant_id,e.user_id,e.file_id)=(i.tenant_id,i.user_id,i.item_id) "
            f"LEFT JOIN {tables['workspace_message']} m "
            "ON (e.tenant_id,e.user_id,e.message_id)=(m.tenant_id,m.user_id,m.message_id) "
            f"LEFT JOIN {tables['workspace_settings']} s ON (e.tenant_id,e.user_id)=(s.tenant_id,s.user_id) "
            "WHERE e.tenant_id=$1 AND e.user_id=$2 AND e.created_at >= $3 AND e.created_at < $4 "
            "AND (e.created_at,e.material_id) < ($5,$6::text COLLATE \"C\") "
            f"AND (({_ACTIVE_FILE}) OR ({_VISIBLE_MESSAGE})) "
            "ORDER BY e.created_at DESC,e.material_id DESC LIMIT $7",
            tenant, user, window.start, window.end, *window.before, window.limit,
        )
    return [
        MaterialRow(MaterialEvent(
            row["material_id"], row["kind"], row["created_at"],
            row["file_id"], row["revision"], row["message_id"],
        ), json.loads(row["record"])) for row in rows
    ]


async def material_message(
    pool: asyncpg.Pool, tables: dict[str, str], tenant: str, user: str, message_id: int,
) -> dict[str, Any] | None:
    """消息打开时复查权限和清空状态，允许读取未载入的较早原话。"""
    async with pool.acquire() as conn:
        raw = await conn.fetchval(
            f"SELECT m.record FROM {tables['workspace_message']} m "
            f"LEFT JOIN {tables['workspace_settings']} s USING(tenant_id,user_id) "
            f"WHERE m.tenant_id=$1 AND m.user_id=$2 AND m.message_id=$3 AND {_VISIBLE_MESSAGE}",
            tenant, user, message_id,
        )
    return json.loads(raw) if raw is not None else None


async def material_attachments(
    pool: asyncpg.Pool, table: str, tenant: str, user: str, file_ids: set[str],
) -> dict[str, dict[str, Any]]:
    """一次查回本页附件名称，不读取其他主人的正本。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            f"SELECT i.item_id,i.record FROM {table} i "
            f"WHERE i.tenant_id=$1 AND i.user_id=$2 AND i.item_id=ANY($3::text[]) AND {_ACTIVE_FILE}",
            tenant, user, sorted(file_ids),
        )
    return {row["item_id"]: json.loads(row["record"]) for row in rows}
