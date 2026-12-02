"""L9 的真工坊过 ``WorkshopContract``。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.contracts.workshop_suite import WorkshopContract
from tests.server.workshop.support import ScriptedExecutor, deliver, make_workshop, md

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
        return self.env.service

    async def finish_job(self, ws: WorkshopApi, scope: Scope, job_id: JobId) -> None:
        """让调度器把这位主人的活跑完。"""
        await self.env.runner.run_until_idle(scope.owner_id)
