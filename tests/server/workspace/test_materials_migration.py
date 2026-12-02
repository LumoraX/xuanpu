"""旧数据库升级时由保留的正本回填资料事件。"""

from __future__ import annotations

import json

from server.kernel.owner.identity import UserRecord
from server.kernel.owner.identity.postgres import PostgresIdentityStore
from server.kernel.owner.tenancy import Tenant
from server.kernel.storage.controlplane import schema
from server.kernel.storage.controlplane.postgres import PostgresControlPlane

from ..conftest import _migrated_schema


async def test_materials_migration_backfills_old_sources(postgres_dsn, monkeypatch):
    """从迁移前的版本与消息表回填，重复启动不会重放事件。"""
    all_migrations = schema.load_migrations()
    with monkeypatch.context() as legacy:
        legacy.setattr(schema, "load_migrations", lambda: [item for item in all_migrations if item.version < 41])
        async with _migrated_schema(postgres_dsn) as (pool, namespace):
            control = PostgresControlPlane(pool, namespace=namespace)
            identity = PostgresIdentityStore(pool, namespace=namespace)
            await control.create_tenant(Tenant(tenant_id="acme", name="公司", created_at=1.0))
            await identity.create_user(UserRecord(
                tenant_id="acme", user_id="usr_a", display_name="主人", created_at=1.0,
            ))
            file = namespace.table("workspace_item")
            versions = namespace.table("workspace_file_version")
            messages = namespace.table("workspace_message")
            async with pool.acquire() as conn:
                for file_id, data in (
                    ("original", {"name": "原件", "input_kind": "attachment"}),
                    ("external", {"name": "链接", "source_url": "https://example.org/source"}),
                ):
                    await conn.execute(
                        f"INSERT INTO {file} VALUES ('acme','usr_a',$1,'file',$2)",
                        file_id, json.dumps({"created_at": 3, "data": data}),
                    )
                await conn.execute(
                    f"INSERT INTO {versions} VALUES ('acme','usr_a','original',1,$1)",
                    json.dumps({"created_at": 4, "mime_type": "text/plain"}),
                )
                for identifier, record in (
                    (1, {"role": "user", "created_at": 5}),
                    (2, {"role": "user", "created_at": 6, "source_context_id": "restricted"}),
                    (3, {"role": "assistant", "created_at": 7}),
                ):
                    await conn.execute(
                        f"INSERT INTO {messages} (tenant_id,user_id,message_id,request_id,record) "
                        "VALUES ('acme','usr_a',$1,$2,$3)", identifier, f"req-{identifier}", json.dumps(record),
                    )
            legacy.setattr(schema, "load_migrations", lambda: all_migrations)
            assert 41 in [step.version for step in await schema.apply_migrations(pool, namespace)]
            assert await schema.apply_migrations(pool, namespace) == []
            async with pool.acquire() as conn:
                material = namespace.table("workspace_material")
                rows = await conn.fetch(
                    f"SELECT material_id,kind,revision,message_id FROM {material} ORDER BY created_at",
                )
            assert [tuple(row) for row in rows] == [
                ("file:external:0", "external", None, None),
                ("file:original:1", "attachment", 1, None),
                ("message:1", "message", None, 1),
            ]
