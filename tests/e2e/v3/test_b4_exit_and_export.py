"""第三版端到端场景 B4：退出组织清零工作缓存、保留个人笔记与整份个人导出零组织残留。"""

from __future__ import annotations

import io
import zipfile
from typing import TYPE_CHECKING

import pytest

from server.contexts.governance.compartments_api import CompartmentsApi
from server.contexts.memory.api import AssertionDraft, MemoryApi, SubjectRef
from server.contexts.vault.api import VaultApi
from server.kernel.export_runner import ExportRunner
from server.kernel.scope import (
    OWNER_LABEL,
    CompartmentClosedError,
    Label,
    OwnerId,
    ScopeIssuer,
)
from tests.e2e.v3.conftest import V3World, open_v3_world

if TYPE_CHECKING:
    from pathlib import Path


async def test_b4_exit_organization_clears_org_cache_keeps_notes_and_clean_export(
    tmp_path: Path,
) -> None:
    """B4 闭环：退出组织 A 后工作缓存物理清零、个人笔记与私人记忆保留、导出包零组织 A 缓存。"""
    async with open_v3_world(tmp_path) as v3_world:
        await _run_b4(v3_world)


async def _run_b4(v3_world: V3World) -> None:
    """执行 B4 退出组织与整份导出场景断言。"""
    client = v3_world.client
    issuer: ScopeIssuer = v3_world.port(ScopeIssuer)
    comp_api: CompartmentsApi = v3_world.port(CompartmentsApi)
    memory: MemoryApi = v3_world.port(MemoryApi)
    vault: VaultApi = v3_world.port(VaultApi)
    export_runner: ExportRunner = v3_world.port(ExportRunner)

    li_id, li_private, h_li = await v3_world.register_person(
        "own_li_b4", display_name="李四", email="li.b4@x.test",
    )
    org_a_id = OwnerId("own_org_a_b4")
    comp_a = await comp_api.open_compartment(
        li_private,
        realm_id="rlm_exit_a",
        display_name="晨星组织",
        kind="organization",
        binding_id="bnd_exit_a",  # type: ignore[arg-type]
        org_owner_id=org_a_id,
    )
    scope_a = await issuer.owner(li_id, compartment=comp_a.compartment)
    lbl_a = Label(comp_a.compartment, "owner")

    # 1. 在私人隔间写入个人笔记与私人记忆；在组织 A 隔间同时写入组织缓存文件与个人笔记
    await vault.store(
        li_private, "私人日记.md", b"my private diary stays forever", "text/markdown",
        label=OWNER_LABEL,
    )
    await memory.record(
        li_private,
        AssertionDraft(
            subject=SubjectRef("person", "大学室友小陈"),
            predicate="city",
            value="杭州",
            provenance="owner_said",
            source_kind="conversation",
            source_ref="ref:priv",
            label=OWNER_LABEL,
        ),
    )

    org_cache_ref = await vault.store(
        scope_a, "晨星内部财务报表.csv", b"CONFIDENTIAL_ORG_A_CACHE_998877", "text/csv",
        label=lbl_a, origin_kind="org_cache",
    )
    note_ref = await vault.store(
        scope_a, "我的工作感悟.md", b"PERSONAL_NOTE_KEEP_AFTER_EXIT", "text/markdown",
        label=lbl_a, origin_kind="personal_note",
    )
    await memory.record(
        scope_a,
        AssertionDraft(
            subject=SubjectRef("organization", "晨星机密项目组"),
            predicate="codename",
            value="ORG_A_SECRET_CODE",
            provenance="pending",
            source_kind="observation",
            source_ref="ref:a",
            label=Label(comp_a.compartment, "external"),
        ),
    )

    # 2. 经 HTTP 退出组织 A 隔间
    realm_id = comp_a.compartment.realm_id
    assert realm_id is not None
    exit_res = await client.post(
        f"/v2/compartments/{realm_id}/exit",
        json={"purge_cache": True},
        headers=h_li,
    )
    assert exit_res.status_code == 200
    assert exit_res.json()["ok"] is True

    # 3. 核验退出后隔离与清理：
    #    - 组织 A 隔间准入拒绝（CompartmentAccess 与 HTTP 头均拦截，写入也抛 CompartmentClosedError）
    assert await comp_api.is_active_compartment(li_id, comp_a.compartment) is False
    with pytest.raises(CompartmentClosedError):
        await vault.store(
            scope_a, "退出后禁写.txt", b"denied", "text/plain", label=lbl_a, origin_kind="org_cache",
        )

    closed_http = await client.post(
        "/v2/commands/agenda.create_todo",
        json={"title": "退出后禁写"},
        headers={**h_li, "X-Xuanpu-Compartment": f"realm:{realm_id}"},
    )
    assert closed_http.status_code == 403
    assert closed_http.json()["error"]["code"] == "compartment_closed"

    #    - 组织缓存文件彻底删净（不可读），个人笔记与私人隔间内容完好保留
    assert await memory.entities(li_private, q="小陈") != []
    assert await memory.entities(li_private, q="晨星机密") == []
    assert [f.name for f in await vault.list(li_private)] == ["私人日记.md"]
    assert note_ref.id != org_cache_ref.id

    # 4. 整份导出个人数据：解压 zip 断言含私人日记与个人感悟，零组织 A 工作缓存字节
    export_id = await export_runner.request(li_private)
    await v3_world.wait_for(
        lambda: _export_ready(export_runner, li_private, export_id), timeout=5.0,
    )
    raw_zip = await export_runner.download(li_private, export_id)
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
        joined = b"".join(zf.read(name) for name in zf.namelist())
    assert b"my private diary stays forever" in joined
    assert b"PERSONAL_NOTE_KEEP_AFTER_EXIT" in joined
    assert b"CONFIDENTIAL_ORG_A_CACHE_998877" not in joined
    assert b"ORG_A_SECRET_CODE" not in joined


async def _export_ready(runner: ExportRunner, scope: object, export_id: str) -> bool:
    """判断导出任务是否已就绪。"""
    rows = await runner.list_exports(scope)  # type: ignore[arg-type]
    return any(r["export_id"] == export_id and r["status"] == "ready" for r in rows)
