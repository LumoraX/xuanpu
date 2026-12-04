"""``SilenceWording``：「等我」通知的带期限正文（设计稿第 5.4 节）。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from server.contexts.governance.domain.models import Decision
from server.contexts.governance.silence.application.wording import SilenceWording
from server.contexts.governance.silence.domain.settings import SilenceSettings
from server.kernel.gate.ports import Origin
from tests.fakes.owner import FakeOwnerProfiles
from tests.server.silence.fixtures import BUTLER, NOW, sh

BASE = Decision(id="dec_1", effect="outward", action="outbound.send_mail", target="c1",
                origin=Origin.BUTLER_DRAFTED, tainted=False, summary="给老周回邮件",
                verdict="confirm", rule="R12", reason="要先给你看过再办", waiting="confirm",
                wait_until=sh(9, 15), on_silence="do", created_at=NOW)


def wording(*, enabled: bool = True) -> SilenceWording:
    """上海时区、时钟停在 12-08 15:00。"""
    async def read(scope: Any) -> SilenceSettings:
        """固定设置。"""
        return SilenceSettings(enabled=enabled)

    profiles = FakeOwnerProfiles()
    return SilenceWording(settings=read, profiles=lambda: profiles, clock=lambda: NOW)


@pytest.mark.parametrize(("change", "enabled", "expected"), [
    ({}, True, "给老周回邮件。到 12月9日 15:00 你还没回，我就照这份发出去，署名会注明你还没确认。"),
    ({"on_silence": "skip"}, True, "给老周回邮件。到 12月9日 15:00 你还没回，这件我就先不办了。"),
    ({"tainted": True, "wait_until": None}, True, "这件碰过外面读来的内容"),
    ({"origin": Origin.EXTERNAL_DERIVED, "wait_until": None}, True, "我不会自己办"),
    ({"answers": "ext:s:e", "action": "outbound.respond_invite", "wait_until": None}, True,
     "这是在回应外面来的邀请"),
    ({"answers": "m_1", "wait_until": None}, True, "这是在回应外面来的消息"),
    ({"wait_until": None}, False, "久不回自己判断已关，这件一直等你定。"),
])
async def test_templates(change: dict[str, Any], enabled: bool, expected: str) -> None:
    """按情形选模板。"""
    text = await wording(enabled=enabled).body(BUTLER, replace(BASE, **change), locale="zh-CN")
    assert text is not None and expected in text


async def test_none_when_nothing_to_add() -> None:
    """没说打算、或不是等确认：交回 None，用 W3-0 的缺省。"""
    w = wording()
    assert await w.body(BUTLER, replace(BASE, wait_until=None, on_silence=None),
                        locale="zh") is None
    assert await w.body(BUTLER, replace(BASE, verdict="allow"), locale="zh") is None


async def test_english() -> None:
    """英文同义。"""
    text = await wording().body(BUTLER, BASE, locale="en-US")
    assert text is not None and "Dec 9 15:00" in text and "send it as drafted" in text
