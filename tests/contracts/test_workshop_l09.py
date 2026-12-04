"""L9 的真工坊过 ``WorkshopContract``。"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from tests.contracts.workshop_suite import WorkshopContract
from tests.server.workshop.support import ScriptedExecutor, deliver, idle, make_workshop, md

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.workshop.api import ArtisanInfo, JobId, WorkshopApi
    from server.kernel.scope import Scope
    from tests.server.workshop.support import Workshop


class TestWorkshopService(WorkshopContract):
    """真实现的契约用例：调度器不启动，派工停在 queued；跑完靠 ``run_until_idle``。"""

    env: Workshop

    def make_workshop(self, artisans: Sequence[ArtisanInfo]) -> WorkshopApi:
        """造一个只有这些匠人的工坊；执行器总交一份 md。"""
        executor = ScriptedExecutor(deliver(("成果.md", "md", md("正文"))))
        self.env = make_workshop(artisans, executor)
        # N7 合入前真服务还没有第 3 波的方法（consult 等），先 cast 过渡；N7 补齐后去掉
        return cast("WorkshopApi", self.env.service)

    async def finish_job(self, ws: WorkshopApi, scope: Scope, job_id: JobId) -> None:
        """让调度器把这位主人的活跑完。"""
        await idle(self.env.runner, scope)
