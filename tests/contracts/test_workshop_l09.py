"""L9 的真工坊过 ``WorkshopContract``；第 3 波 N7 的会诊与联网工具过 ``WorkshopV2Contract``。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from server.contexts.workshop.application.consult import ConsultCoordinator
from server.contexts.workshop.domain.findings import Findings
from tests.contracts.workshop_suite import WorkshopContract, WorkshopV2Contract
from tests.server.workshop.research.support import ConsultExecutor
from tests.server.workshop.support import deliver, idle, make_workshop, md

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.workshop.api import ArtisanInfo, ConsultId, JobId, WorkshopApi
    from server.kernel.scope import Scope
    from tests.server.workshop.support import Workshop


SAMPLE = {"version": 1, "question": "宁拓储能去年的营收",
          "findings": [{"statement": "营收 12.3 亿元", "value_key": "营收=12.3亿",
                        "url": "https://a.example/ir", "host": "a.example", "title": "IR",
                        "fetched_at": "2026-12-03T08:00:00+00:00", "trust": "external"}],
          "not_found": []}
"""契约稿第 9.2 节的样例形状。"""


class TestWorkshopService(WorkshopContract, WorkshopV2Contract):
    """真实现的契约用例：调度器不启动，派工停在 queued；跑完靠 ``run_until_idle``。

    ``research=True``（第 3 波段生效）；参与者交两种相反的结论，比对按规则写一条分歧。
    """

    env: Workshop

    def make_workshop(self, artisans: Sequence[ArtisanInfo]) -> WorkshopApi:
        """造一个只有这些匠人的工坊；普通派工总交一份 md。"""
        executor = ConsultExecutor({"writer": "这份合同对我们有利，违约金对等",
                                    "researcher": "这份合同对我们不利，违约金过高"},
                                   default=deliver(("成果.md", "md", md("正文"))))
        self.env = make_workshop(artisans, executor, research=True)  # type: ignore[arg-type]
        return self.env.service

    async def finish_job(self, ws: WorkshopApi, scope: Scope, job_id: JobId) -> None:
        """让调度器把这位主人的活跑完。"""
        await idle(self.env.runner, scope)

    async def finish_consult(self, ws: WorkshopApi, scope: Scope, consult_id: ConsultId) -> None:
        """跑参与者 → 推进（派比对）→ 跑比对 → 推进（出结论）。"""
        env = self.env
        coordinator = ConsultCoordinator(env.service, env.issuer, env.vault, env.vault, env.clock)
        for _ in range(3):
            await idle(env.runner, scope)
            await coordinator.reconcile(scope.owner_id)

    def test_findings_json_shape_v1(self) -> None:
        """契约稿第 9.2 节的样例过严格模型；多一个键被拒（开工前收口 C18）。"""
        assert Findings.model_validate(json.loads(json.dumps(SAMPLE))).version == 1
        with pytest.raises(ValidationError):
            Findings.model_validate({**SAMPLE, "extra": True})
        with pytest.raises(ValidationError):
            Findings.model_validate({**SAMPLE, "findings": [{**SAMPLE["findings"][0],  # type: ignore[index]
                                                             "note": "x"}]})
