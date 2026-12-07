"""``LearningStewardExtension`` 过 ``StewardExtensionContract`` 全部用例。"""

from __future__ import annotations

from typing import Any, ClassVar

from server.composition import Composer
from server.composition.learning import add_extension
from server.contexts.steward.extensions import StewardExtension, StewardExtensions
from server.contexts.steward.learning.adapters.documents import LearningDocuments
from server.contexts.steward.learning.application.correction import (
    ApplyCorrectionArgs,
    CorrectionOrchestrator,
)
from server.contexts.steward.learning.application.extension import (
    TOOL,
    LearningStewardExtension,
)
from server.kernel.config_sections import V1Config, V2Config, V3Config
from server.kernel.connectors.sources import Observation
from server.kernel.scope import EXTERNAL_LABEL
from tests.contracts.steward_extension_suite import (
    MARKER,
    StewardExtensionContract,
    _at,
    _turn_handle,
)
from tests.server.steward.harness import make_world
from tests.server.steward.turn_rig import rig


def _make_ext() -> LearningStewardExtension:
    """用内存世界装配一份 ``LearningStewardExtension``。"""
    world = make_world()
    docs = LearningDocuments(lambda: world.storage)
    orchestrator = CorrectionOrchestrator(
        docs,
        agenda=lambda: world.agenda,
        memory=lambda: world.memory,
        governance=lambda: world.governance,
        clock=lambda: world.clock.now,
    )
    return LearningStewardExtension(orchestrator=orchestrator, memory=lambda: world.memory)


class TestLearningExtensionContract(StewardExtensionContract):
    """真扩展 ``LearningStewardExtension`` 过管家扩展点契约。"""

    segment: ClassVar[str] = "learning"

    def make_extension(self) -> StewardExtension:
        """造一个待测的 ``LearningStewardExtension``。"""
        return _make_ext()

    def register(self, composer: Composer) -> None:
        """组合模块登记扩展的那一步（第三版 ``learning`` 段生效才登记）。"""
        world = make_world()
        add_extension(
            composer,
            docs=LearningDocuments(lambda: world.storage),
            agenda=lambda: world.agenda,
            memory=lambda: world.memory,
            governance=lambda: world.governance,
        )

    def sample_call(self) -> tuple[str, dict[str, Any]]:
        """一个合法的单次纠偏调用：交回中文结果、不触碰未注册命令。"""
        return TOOL, {
            "kind": "schedule",
            "summary": "已确认预算会时间",
        }

    async def test_off_when_segment_off(self) -> None:
        """第三版段关着或第三版总开关关着时不登记；全开时恰好登记一个。"""
        off_seg = Composer(
            V1Config(enabled=True),
            v2=V2Config(enabled=True),
            v3=V3Config.model_validate({"enabled": True, "learning": {"enabled": False}}),
        )
        self.register(off_seg)
        assert off_seg.extensions(StewardExtension) == ()  # type: ignore[type-abstract]

        off_v3 = Composer(
            V1Config(enabled=True),
            v2=V2Config(enabled=True),
            v3=V3Config(enabled=False),
        )
        self.register(off_v3)
        assert off_v3.extensions(StewardExtension) == ()  # type: ignore[type-abstract]

        on = Composer(
            V1Config(enabled=True),
            v2=V2Config(enabled=True),
            v3=V3Config(enabled=True),
        )
        self.register(on)
        assert len(on.extensions(StewardExtension)) == 1  # type: ignore[type-abstract]

    async def test_no_external_text_in_handle_result(self) -> None:
        """染了外来内容的一轮不提供纠偏工具；直接调 ``handle`` 拒绝写入且不泄露外来原文。"""
        turn = await _turn_handle(rig())
        turn.add_external(Observation(
            source="mail", external_id="m_1", kind="message", summary=MARKER,
            ref="mail://m_1", fetched_at=_at(turn), label=EXTERNAL_LABEL,
        ))
        ext = self.make_extension()
        assert StewardExtensions([ext]).tools(turn) == []
        name, args = self.sample_call()
        out = await ext.handle(turn, name, ApplyCorrectionArgs.model_validate(args))
        assert MARKER not in out
        assert "不执行" in out
