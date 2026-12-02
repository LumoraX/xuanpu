"""派工的输入：先只查概况与标签（机密的不读内容），再按需读出只读副本交给匠人。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from server.contexts.workshop.adapters.jobs import JobDocuments
from server.contexts.workshop.application.ports import JobInput
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from server.contexts.vault.api import VaultApi, VaultArtifacts
    from server.contexts.workshop.domain.job import Job
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import DocumentStore

_JOBS = JobDocuments()


@dataclass(frozen=True)
class Source:
    """一份输入的出处：资料库里的哪个文件（哪一版）、来自哪件上游、标签。"""

    file_id: str
    version: int
    """钉住的版本：主人的文件取查标签时的最新版，上游成果取交付时的那一版。"""
    name: str | None
    """上游成果用成果名；主人的文件取那一版自己的名字。"""
    relay_from: str | None
    label: Label


async def sources(store: DocumentStore, artifacts: VaultArtifacts, scope: Scope,
                  job: Job) -> list[Source]:
    """列出派工的全部输入及标签，不读内容；文件已删或上游不在了抛 ``NotFoundError``。

    主人的文件钉在查标签时看到的那一版：之后再加的版本（标签可能更严）不会混进来。
    """
    out: list[Source] = []
    for file_id in job.inputs:
        info = await artifacts.info(scope, file_id)
        if info.deleted_at is not None:
            raise NotFoundError(f"文件 {file_id} 已删除")
        out.append(Source(file_id, info.ref.version, None, None, info.label))
    for upstream in job.relay_from:
        found = await _JOBS.get(store, scope, upstream)
        if found is None:
            raise NotFoundError(f"上游派工 {upstream} 不在了")
        for artifact_id in found[0].artifacts:
            art = await artifacts.artifact(scope, artifact_id)
            info = await artifacts.info(scope, art.file_id)
            if info.deleted_at is not None:
                raise NotFoundError(f"上游成果 {artifact_id} 的文件已删除")
            out.append(Source(art.file_id, art.version, art.name, upstream, info.label))
    return out


async def read(vault: VaultApi, scope: Scope, items: list[Source]) -> tuple[JobInput, ...]:
    """读出每份输入的内容（只读副本）；读不到抛 ``NotFoundError``。"""
    inputs: list[JobInput] = []
    for src in items:
        content = await vault.get(scope, src.file_id, version=src.version)
        inputs.append(JobInput(src.name or content.ref.name, content.ref.content_type,
                               content.data, src.relay_from))
    return tuple(inputs)
