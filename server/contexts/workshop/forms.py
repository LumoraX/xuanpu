"""工坊的命令与查询：取消一件派工，以及「更多」事项栏里的派工列表。

红线 8：取消有声明式表单，不靠模型也能在「更多」里做完。取消不可撤回（被取消的活不会复活，
要再做就重新派）。查询的结果可直接转 JSON，时间写成 ISO 字符串。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from server.contexts.workshop.api import JobId, JobState  # noqa: TC001 —— pydantic 运行时解析
from server.kernel.commands import CommandResult, CommandSpec, QuerySpec
from server.kernel.errors import ConflictError
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from server.contexts.workshop.application import Provider
    from server.contexts.workshop.application.service import WorkshopService
    from server.contexts.workshop.domain.job import Job
    from server.kernel.commands import CommandContext
    from server.kernel.scope import Scope

__all__ = ["command_specs", "query_specs"]

SECTION = "matters"
LIST_QUERY = "workshop.jobs"


class CancelInput(BaseModel):
    """取消一件派工的入参。"""

    job_id: str = Field(min_length=1,
                        json_schema_extra={"label": {"zh": "派工", "en": "Job"}})


class JobsParams(BaseModel):
    """列派工的参数：按委托、按状态筛，都可不给。"""

    commission_id: str | None = Field(
        None, json_schema_extra={"label": {"zh": "委托", "en": "Commission"}})
    state: JobState | None = Field(
        None, json_schema_extra={"label": {"zh": "状态", "en": "State"}})


def _row(job: Job) -> dict[str, object]:
    """一件派工在列表里的样子。"""
    return {"job_id": job.id, "artisan_id": job.artisan_id, "state": job.state,
            "attempt": job.attempt, "artifact_ids": list(job.artifacts),
            "blocker": job.blocker, "reason_code": job.reason_code,
            "commission_id": job.commission_id, "created_at": job.created_at.isoformat()}


def command_specs(*, service: Provider[WorkshopService]) -> list[CommandSpec]:
    """工坊的一条命令：取消派工；服务延迟取（组合时还没造）。"""

    async def cancel(scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """取消；已到终态的活不能取消，交回 ``ok=False`` 与原因（不是异常）。

        别人的、没有的派工抛 ``NotFoundError``（HTTP 404），不说它在不在。
        """
        assert isinstance(payload, CancelInput)
        job_id = JobId(payload.job_id)
        try:
            await service().cancel(scope, job_id)
        except ConflictError as exc:
            return CommandResult(ok=False, data={"job_id": job_id}, reason=str(exc))
        return CommandResult(ok=True, data={"job_id": job_id, "state": "cancelled"})

    return [CommandSpec(
        name="workshop.cancel_job", input_model=CancelInput, handler=cancel,
        form=replace(form_from_model(CancelInput, section=SECTION), list_query=LIST_QUERY),
        effect=EffectClass.OWNER_DOMAIN, change="modify", undoable=False,
        title={"zh": "取消一件派工", "en": "Cancel a job"})]


def query_specs(*, service: Provider[WorkshopService]) -> list[QuerySpec]:
    """工坊的一条查询：按委托或状态列这位主人的派工，先派的在前。"""

    async def jobs(scope: Scope, params: BaseModel) -> dict[str, object]:
        """列派工。"""
        assert isinstance(params, JobsParams)
        rows = await service().jobs(scope, commission_id=params.commission_id,
                                    state=params.state)
        return {"jobs": [_row(job) for job in rows]}

    return [QuerySpec(name="workshop.jobs", params_model=JobsParams, handler=jobs)]
