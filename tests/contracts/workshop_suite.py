"""``WorkshopApi`` 的契约（规范第 7.7 节）：假实现与 L9 的真实现都过同一套。

用法：继承 ``WorkshopContract``，实现 ``make_workshop(artisans)``（只有这些匠人）与
``finish_job(ws, scope, job_id)``（让一件派工走到终态 ``accepted``；真实现按自己的办法跑完它）。
本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.contexts.workshop.api import ArtisanInfo, JobSpec
from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.scope import Label
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.workshop.api import JobId, WorkshopApi
    from server.kernel.scope import Scope

A = scope_for("own_a")
B = scope_for("own_b")
ARTISAN = ArtisanInfo("art_1", "文书", "写作", ("text",), ("doc",), "1")


class WorkshopContract:
    """``WorkshopApi`` 的契约用例。"""

    def make_workshop(self, artisans: Sequence[ArtisanInfo]) -> WorkshopApi:
        """造一个只有这些匠人的工坊。"""
        raise NotImplementedError

    async def finish_job(self, ws: WorkshopApi, scope: Scope, job_id: JobId) -> None:
        """让派工走到 ``accepted``。"""
        raise NotImplementedError

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每条用例一个新工坊。"""
        self.ws = self.make_workshop([ARTISAN])

    async def test_dispatch_status_cancel(self) -> None:
        """派工从 queued 第 1 次尝试开始；没完成的能取消；不认识的匠人抛 NotFoundError。"""
        job = await self.ws.dispatch(A, JobSpec("art_1", "写周报", expected=("doc",)))
        status = await self.ws.status(A, job)
        assert (status.job_id, status.state, status.attempt) == (job, "queued", 1)
        await self.ws.cancel(A, job)
        assert (await self.ws.status(A, job)).state == "cancelled"
        with pytest.raises(NotFoundError):
            await self.ws.dispatch(A, JobSpec("nobody", "x"))
        assert await self.ws.artisans(A) == [ARTISAN]

    async def test_terminal_cannot_cancel(self) -> None:
        """走到终态的派工不能再取消。"""
        job = await self.ws.dispatch(A, JobSpec("art_1", "写周报"))
        await self.finish_job(self.ws, A, job)
        assert (await self.ws.status(A, job)).state == "accepted"
        with pytest.raises(ConflictError):
            await self.ws.cancel(A, job)

    async def test_isolates_owners(self) -> None:
        """主人 B 查不到也取消不了主人 A 的派工。"""
        job = await self.ws.dispatch(A, JobSpec("art_1", "x"))
        with pytest.raises(NotFoundError):
            await self.ws.status(B, job)
        with pytest.raises(NotFoundError):
            await self.ws.cancel(B, job)

    async def test_dispatch_accepts_labels(self) -> None:
        """交代带标签（第 2 波 I1）：外部标签的交代照样派出，从 queued 开始。"""
        spec = JobSpec("art_1", "按邮件写周报", labels=(Label(A.compartment, "external"),))
        assert spec.labels[0].trust == "external"
        job = await self.ws.dispatch(A, spec)
        assert (await self.ws.status(A, job)).state == "queued"
