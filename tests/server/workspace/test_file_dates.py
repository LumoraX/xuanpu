"""文件归属日、系统时间及旧数据库回填契约。"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.owner.identity import UserRecord
from server.kernel.owner.identity.postgres import PostgresIdentityStore
from server.kernel.owner.tenancy import Tenant
from server.kernel.storage.controlplane import schema
from server.kernel.storage.controlplane.postgres import PostgresControlPlane

from ..conftest import _migrated_schema
from .test_contract import env  # noqa: F401 —— 双后端工作台夹具


async def test_file_dates_follow_owner_calendar_and_survive_changes(env, monkeypatch):  # noqa: F811
    """跨午夜按本人时区定日，改归属不改变已有正文版本和创建时间。"""
    service, who, _, _ = env
    await service.update_settings(who, {"timezone": "America/Los_Angeles"}, 1)
    doc = await service.upload(who, "原文", b"source", "text/plain", "original")
    attachment = await service.upload(
        who, "录音", b"audio", "audio/wav", "audio", source="attachment"
    )
    link = await service.create(
        who, "file", {"name": "链接", "source_url": "https://example.org"}, "link"
    )
    assert {item["data"]["document_date"] for item in (doc, attachment, link)} == {"1969-12-31"}
    assert doc["created_at"] == doc["updated_at"] == 1000.0
    original_versions = await service.versions(who, doc["id"])

    await service.update_settings(who, {"timezone": "Asia/Shanghai"}, 2)
    assert (await service.get(who, doc["id"])) == doc
    monkeypatch.setattr(service, "_now", lambda: 2000.0)
    updated = await service.update(who, doc["id"], {"document_date": "2024-02-29"}, doc["version"])
    assert updated["created_at"] == doc["created_at"] and updated["updated_at"] == 2000.0
    assert updated["data"]["document_date"] == "2024-02-29"
    assert await service.versions(who, doc["id"]) == original_versions
    assert await service.upload(who, "原文", b"source", "text/plain", "original") == doc
    with pytest.raises(ConflictError):
        await service.update(who, doc["id"], {"document_date": "2024-03-01"}, doc["version"])
    with pytest.raises(NotFoundError):
        await service.update(
            replace(who, user_id="usr_b"),
            doc["id"],
            {"document_date": "2024-03-01"},
            updated["version"],
        )
    for invalid in (None, "2023-02-29", "20240301", "2024-W01-1", "2024-03-01T00:00:00Z"):
        with pytest.raises(InvalidRequestError):
            await service.update(who, doc["id"], {"document_date": invalid}, updated["version"])
    assert await service.get(who, doc["id"]) == updated
    saved = await service.replace_content(
        who, doc["id"], b"edited", "text/plain", updated["version"], "save"
    )
    assert saved["data"]["document_date"] == "2024-02-29"


async def test_file_dates_upgrade_backfills_files_and_receipts(postgres_dsn, monkeypatch):
    """旧库已有的回收文件与创建、建议确认回执按各自主人的时区补日期。"""
    migrations = schema.load_migrations()
    with monkeypatch.context() as legacy:
        legacy.setattr(schema, "load_migrations", lambda: [m for m in migrations if m.version < 42])
        async with _migrated_schema(postgres_dsn) as (pool, namespace):
            control = PostgresControlPlane(pool, namespace=namespace)
            identity = PostgresIdentityStore(pool, namespace=namespace)
            await control.create_tenant(Tenant(tenant_id="acme", name="公司", created_at=1.0))
            files, requests, settings = (
                namespace.table(name)
                for name in (
                    "workspace_item",
                    "workspace_request",
                    "workspace_settings",
                )
            )
            original = {
                "kind": "file",
                "id": "same",
                "data": {"name": "原文"},
                "created_at": 1000,
                "updated_at": 1150,
                "trashed_at": 1150,
                "version": 2,
            }
            async with pool.acquire() as conn:
                for owner in ("usr_a", "usr_b"):
                    await identity.create_user(
                        UserRecord(
                            tenant_id="acme", user_id=owner, display_name=owner, created_at=1.0
                        )
                    )
                    await conn.execute(
                        f"INSERT INTO {files} VALUES ('acme',$1,'same','file',$2)",
                        owner,
                        json.dumps(original),
                    )
                    for key, result in (
                        ("create", original),
                        ("proposal:old", {"state": "confirmed", "result": original}),
                    ):
                        await conn.execute(
                            f"INSERT INTO {requests} VALUES ('acme',$1,$2,'fingerprint',$3)",
                            owner,
                            key,
                            json.dumps(result),
                        )
                await conn.execute(
                    f"INSERT INTO {settings} (tenant_id,user_id,settings) VALUES ('acme','usr_a',$1)",
                    json.dumps({"timezone": "America/Los_Angeles"}),
                )
            legacy.setattr(schema, "load_migrations", lambda: migrations)
            assert [m.version for m in await schema.apply_migrations(pool, namespace)] == [42]
            assert await schema.apply_migrations(pool, namespace) == []
            async with pool.acquire() as conn:
                for owner, day in (("usr_a", "1969-12-31"), ("usr_b", "1970-01-01")):
                    expected = {**original, "data": {**original["data"], "document_date": day}}
                    assert (
                        json.loads(
                            await conn.fetchval(
                                f"SELECT record FROM {files} WHERE user_id=$1", owner
                            )
                        )
                        == expected
                    )
                    rows = await conn.fetch(
                        f"SELECT request_id,result,fingerprint FROM {requests} WHERE user_id=$1",
                        owner,
                    )
                    assert {r["request_id"]: json.loads(r["result"]) for r in rows} == {
                        "create": expected,
                        "proposal:old": {"state": "confirmed", "result": expected},
                    }
                    assert all(r["fingerprint"] == "fingerprint" for r in rows)
