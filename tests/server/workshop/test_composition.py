"""工坊的组合模块：接得上、交出三个端口的外壳、命令与查询都在、执行器可被覆盖、
没覆盖时按配置造沙盒执行器；``context.yaml`` 与代码里的登记一致。"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import yaml

from server.composition import Composer, compose_all, lane_modules
from server.contexts.vault.api import VaultApi, VaultArtifacts
from server.contexts.workshop.adapters.sandbox_runner import SandboxJobExecutor
from server.contexts.workshop.api import JobSpec, WorkshopApi
from server.contexts.workshop.application.ports import JobExecutor
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.events.envelope import EventEnvelope
from server.kernel.events.registry import registered
from server.kernel.runtime import DockerSandboxProvider, LocalSandboxProvider
from server.kernel.scope import OWNER_LABEL, Actor
from tests.server.test_v1_wiring import config
from tests.server.workshop.support import T0, A, ScriptedExecutor, deliver, md, until

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

FILLER = "tests.fakes.composition_filler"
MODULES = ["server.composition.workshop", FILLER]
ROOT = Path(__file__).resolve().parents[3]
VAULT_COMMANDS = {"vault.upload_file", "vault.replace_file", "vault.rename_file",
                  "vault.move_file", "vault.delete_file", "vault.restore_version",
                  "vault.undelete_file"}


def _compose(cfg: ServerConfig | None = None, executor: object | None = None,
             modules: list[str] | None = None) -> Composer:
    """组合工坊（缺的端口补假实现）；给了执行器就经 ``overrides`` 覆盖。"""
    overrides = {} if executor is None else {JobExecutor: executor}
    return compose_all(cfg or config(), modules=modules or MODULES, overrides=overrides)


def _parts(composer: Composer) -> Any:
    """取组合出来的真实现全家（经工坊外壳里的 ``_Built``）。"""
    return composer.port(WorkshopApi)._built.get()


def test_compose_with_fakes() -> None:
    """全部真模块 + 补齐 + 覆盖执行器：收尾成功，命令、查询、导出、订阅、工作者都在。"""
    executor = ScriptedExecutor()
    composer = _compose(executor=executor, modules=[*lane_modules(), FILLER])
    names = set(composer.commands())
    assert VAULT_COMMANDS | {"workshop.cancel_job"} <= names
    assert {"vault.files", "vault.versions", "workshop.jobs"} <= set(composer.queries())
    bus = cast("CommandBus", composer.port(CommandBus))
    assert {f.command for f in bus.forms("zh")} == names
    assert "vault" in [e.name for e in composer.exportables()]
    assert ("workflow.TimerFired", "vault.purge") in [
        (b.type, b.name) for b in composer._events]
    assert "workshop.runner" in composer.workers()
    assert composer.port(VaultApi) is composer.port(VaultArtifacts)
    assert "workshop" not in composer.migration_sets()


def test_change_kinds_never_create_over_existing() -> None:
    """只有「上传新文件 / 新建文档」是 create（只新建）；其余改已有记录的都是 modify / delete。"""
    composer = _compose(executor=ScriptedExecutor())
    kinds = {n: s.change for n, s in composer.commands().items()
             if n.startswith(("vault.", "workshop."))}
    assert kinds == {
        "vault.upload_file": "create", "vault.create_document": "create",
        "vault.replace_file": "modify",
        "vault.rename_file": "modify", "vault.move_file": "modify",
        "vault.delete_file": "delete", "vault.restore_version": "modify",
        "vault.undelete_file": "modify", "workshop.cancel_job": "modify"}
    assert composer.commands()["workshop.cancel_job"].effect.name == "OWNER_DOMAIN"


async def test_roster_is_repo_plugins_by_default() -> None:
    """缺省名册是仓库里的 plugins/artisans：三位匠人；第二版 research 段生效时多调研匠人（N7）。"""
    composer = _compose(executor=ScriptedExecutor())
    artisans = await composer.port(WorkshopApi).artisans(A)
    v2 = ["researcher"] if composer.v2_active("research") else []
    assert [a.id for a in artisans] == sorted(["document", "report", "sheet", *v2])


def _with(**sections: Any) -> ServerConfig:
    """``config()`` 换掉几段：``sandbox`` 是顶层段，``workshop`` 是 ``v1.workshop``。"""
    raw = config().model_dump(mode="json")
    if "sandbox" in sections:
        raw["sandbox"] = sections["sandbox"]
    if "workshop" in sections:
        raw["v1"]["workshop"] = sections["workshop"]
    return ServerConfig.model_validate(raw)


def test_real_executor_local_and_docker(tmp_path: Path) -> None:
    """没覆盖：本机后端造 LocalSandboxProvider，工作区缺省在数据目录；Docker 后端带上镜像参数。"""
    parts = _parts(_compose())
    executor = parts.executor
    assert isinstance(executor, SandboxJobExecutor)
    assert isinstance(executor._sandboxes, LocalSandboxProvider)
    assert executor._root == config().data_dir / "workshop"
    assert executor._python == "python3"
    cfg = _with(sandbox={"backend": "docker", "image": "xp-sandbox:1", "user": "1000"},
                workshop={"workspace_dir": str(tmp_path), "sandbox_python": "/usr/bin/python3",
                          "artisans_dir": str(ROOT / "plugins" / "artisans")})
    executor = _parts(_compose(cfg)).executor
    assert isinstance(executor._sandboxes, DockerSandboxProvider)
    assert executor._sandboxes._image == "xp-sandbox:1"
    assert executor._root == tmp_path and executor._python == "/usr/bin/python3"


@contextlib.asynccontextmanager
async def _worker(composer: Composer) -> AsyncIterator[None]:
    """在后台跑调度工作者；退出时取消它。"""
    task = asyncio.create_task(composer.workers()["workshop.runner"]())
    await asyncio.sleep(0)
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)


async def test_dispatch_runs_through_worker_to_vault() -> None:
    """派工经调度工作者跑完：成果进了资料库，经成果入口取得到；经总线查得到 accepted。"""
    executor = ScriptedExecutor(deliver(("周报.md", "md", md("摘要"))))
    composer = _compose(executor=executor)
    workshop: WorkshopApi = composer.port(WorkshopApi)
    async with _worker(composer):
        job_id = await workshop.dispatch(A, JobSpec("document", "写周报", expected=("md",),
                                                    commission_id="com_1"))

        async def accepted() -> bool:
            """派工已通过验收。"""
            return (await workshop.status(A, job_id)).state == "accepted"

        await until(accepted)
    assert [r.job_id for r in executor.requests] == [job_id]  # 用的是覆盖的执行器
    status = await workshop.status(A, job_id)
    (artifact_id,) = status.artifact_ids
    info = await composer.port(VaultArtifacts).artifact(A, artifact_id)
    assert info.name == "周报.md" and info.commission_id == "com_1"
    content = await composer.port(VaultApi).get(A, info.file_id)
    assert content.data.startswith(b"#")
    bus = cast("CommandBus", composer.port(CommandBus))
    jobs = await bus.query(A, "workshop.jobs", {"commission_id": "com_1"})
    assert [j["state"] for j in jobs["jobs"]] == ["accepted"]


async def test_timer_binding_ignores_other_topics() -> None:
    """真删订阅接在真处理器上：别的 topic 的定时不动任何东西。"""
    composer = _compose(executor=ScriptedExecutor())
    (binding,) = [b for b in composer._events if b.name == "vault.purge"]
    envelope = EventEnvelope(
        event_id="evt_1", owner_id=A.owner_id, seq=1, type="workflow.TimerFired",
        actor=Actor("system", "scheduler"), label=OWNER_LABEL, at=T0,
        commission_id=None, causation_id=None,
        payload={"key": "x", "topic": "agenda.remind", "payload": {}})
    await binding.handler(envelope)
    assert await composer.port(VaultApi).list(A) == []


def test_context_yaml_matches_registration() -> None:
    """context.yaml 列的命令、查询与代码里登记的一致。"""
    composer = _compose(executor=ScriptedExecutor())
    raw = yaml.safe_load((ROOT / "server/contexts/workshop/context.yaml").read_text("utf-8"))
    assert set(raw["commands"]) == {n for n in composer.commands() if n.startswith("workshop.")}
    assert set(raw["queries"]) == {n for n in composer.queries() if n.startswith("workshop.")}
    for name in raw["events"]:
        registered(name)
