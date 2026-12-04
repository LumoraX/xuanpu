"""``WorkshopApi`` 的契约（规范第 7.7 节）：假实现与 L9 的真实现都过同一套。

用法：继承 ``WorkshopContract``，实现 ``make_workshop(artisans)``（只有这些匠人）与
``finish_job(ws, scope, job_id)``（让一件派工走到终态 ``accepted``；真实现按自己的办法跑完它）。
第 3 波的加法（契约稿第 9.2 节）写在混入类 ``WorkshopV2Contract`` 里：沿用 ``make_workshop``，另加钩子
``finish_consult(ws, scope, consult_id)``（让一场会诊走到 ``concluded``、有结论、列出分歧）；``WorkshopContract``
本身不加用例（它已被 L9 的真实现继承，开工前收口 C19）。``test_findings_json_shape_v1`` 要 N7 的
``domain/findings.py``，由 N7 加进它的混入测试（开工前收口 C18）。
本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.contexts.workshop.api import ArtisanInfo, ConsultSpec, JobSpec
from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.scope import Label
from tests.fakes.scope import scope_for
from tests.fakes.workshop import RESEARCHER

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.workshop.api import ConsultId, JobId, WorkshopApi
    from server.kernel.scope import Scope

A = scope_for("own_a")
B = scope_for("own_b")
ARTISAN = ArtisanInfo("art_1", "文书", "写作", ("text",), ("doc",), "1")
WRITER = ArtisanInfo("writer", "写手", "写成文", ("text",), ("md", "docx"), "1")
"""交得出文字结论、不联网的匠人（第一版的 ``ARTISAN`` 只产 ``doc``，按裁定 N7-4 进不了会诊）。"""
PAINTER = ArtisanInfo("painter", "画师", "画图", ("text",), ("png",), "1")
"""只产图、交不了文字结论的匠人。"""
V2_ROSTER = (ARTISAN, RESEARCHER, WRITER, PAINTER)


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


class WorkshopV2Contract:
    """``WorkshopApi`` 第 3 波加法的契约：派工的联网工具与会诊（混入类）。"""

    def make_workshop(self, artisans: Sequence[ArtisanInfo]) -> WorkshopApi:
        """钩子：造一个只有这些匠人的工坊。"""
        raise NotImplementedError

    async def finish_consult(self, ws: WorkshopApi, scope: Scope, consult_id: ConsultId) -> None:
        """钩子：让会诊走到 ``concluded``，有结论、至少一条分歧。"""
        raise NotImplementedError

    def _v2(self) -> WorkshopApi:
        """名册是第一版的文书、调研匠人、写手、画师的工坊。"""
        return self.make_workshop(V2_ROSTER)

    async def test_job_tools_default_empty(self) -> None:
        """派工与名片的联网工具缺省都是空：不联网。"""
        assert JobSpec("art_1", "写周报").tools == ()
        assert ARTISAN.tools == ()
        cards = {a.id: a for a in await self._v2().artisans(A)}
        assert cards["researcher"].tools == ("web_search", "web_read")

    async def test_job_tools_must_be_subset_of_card(self) -> None:
        """管家给不了名片上没有的联网能力。"""
        ws = self._v2()
        with pytest.raises(ValueError):
            await ws.dispatch(A, JobSpec("art_1", "查一下", tools=("web_read",)))
        job = await ws.dispatch(A, JobSpec("researcher", "查一下", tools=("web_read",)))
        assert (await ws.status(A, job)).state == "queued"

    async def test_consult_needs_2_to_4_distinct(self) -> None:
        """1 位、5 位、有重复、有不认识的 → ``ValueError``。"""
        ws = self._v2()
        for ids in (("writer",), ("writer", "researcher", "art_1", "painter", "nobody"),
                    ("writer", "writer"), ("writer", "nobody")):
            with pytest.raises(ValueError):
                await ws.consult(A, ConsultSpec("哪家合适", ids))

    async def test_consult_rejects_artisan_without_text_output(self) -> None:
        """交不了文字结论的匠人（只产 png）不能会诊。"""
        with pytest.raises(ValueError):
            await self._v2().consult(A, ConsultSpec("哪家合适", ("writer", "painter")))

    async def test_consult_concluded_lists_disagreements(self) -> None:
        """会诊各自给结论再比对：分歧照实列出，结论不超过 1000 字。"""
        ws = self._v2()
        cid = await ws.consult(A, ConsultSpec("哪家合适", ("writer", "researcher"),
                                              commission_id="c1"))
        running = await ws.consult_status(A, cid)
        assert running.state == "running" and len(running.job_ids) == 2
        await self.finish_consult(ws, A, cid)
        s = await ws.consult_status(A, cid)
        assert s.state == "concluded" and s.disagreements and len(s.conclusion or "") <= 1000

    async def test_one_consult_per_commission(self) -> None:
        """同一委托同时至多一场会诊；结束之后可以再开。"""
        ws = self._v2()
        cid = await ws.consult(A, ConsultSpec("哪家合适", ("writer", "researcher"),
                                              commission_id="c1"))
        with pytest.raises(ConflictError):
            await ws.consult(A, ConsultSpec("再看看", ("writer", "researcher"), commission_id="c1"))
        await self.finish_consult(ws, A, cid)
        assert await ws.consult(A, ConsultSpec("再看看", ("writer", "researcher"),
                                               commission_id="c1")) != cid

    async def test_consult_status_isolated(self) -> None:
        """主人 B 查不到主人 A 的会诊。"""
        ws = self._v2()
        cid = await ws.consult(A, ConsultSpec("哪家合适", ("writer", "researcher")))
        with pytest.raises(NotFoundError):
            await ws.consult_status(B, cid)
