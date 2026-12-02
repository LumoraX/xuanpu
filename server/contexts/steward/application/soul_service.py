"""魂与管家档案的读写：默认魂、名字、对外名义与头几天的进度。

魂没改过时读 ``DEFAULT_SOUL_PATH``（``version=0``、``edited_by="default"``）；档案没存过时是
``ButlerProfile.initial()``。写档案与别的写者争用时重试至多 3 次，仍冲突就照实抛出
（不吞冲突）。命令层（``forms.py``）负责事件与撤回，本服务只管读写。

头几天的进度（``ensure_onboarding_started``、``mark_asked``）是管家在一轮里自己记的，一律以
管家执行者写，不借主人的身份。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import anyio

from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.domain.soul import DEFAULT_SOUL_PATH, ButlerProfile, Soul
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.kernel.scope import Scope

_RETRIES = 3


class SoulService:
    """魂与档案的读取、头几天进度的推进。"""

    def __init__(self, docs: StewardDocuments, *, clock: Callable[[], datetime]) -> None:
        """``clock`` 给「头几天开始」「问过对外名义」打时间。"""
        self._docs = docs
        self._clock = clock

    async def soul(self, scope: Scope) -> Soul:
        """当前的魂；主人没改过就读默认魂文件（异步读，不堵事件循环）。"""
        mine = await self._docs.get_soul(scope)
        if mine is not None:
            return mine
        text = await anyio.Path(DEFAULT_SOUL_PATH).read_text(encoding="utf-8")
        return Soul(text, 0, "default")

    async def is_default(self, scope: Scope) -> bool:
        """魂是否还是缺省（主人没改过）。"""
        return await self._docs.get_soul(scope) is None

    async def profile(self, scope: Scope) -> ButlerProfile:
        """管家档案；没存过交回初始档案。"""
        return await self._docs.get_profile(scope) or ButlerProfile.initial()

    async def ensure_onboarding_started(self, scope: Scope) -> ButlerProfile:
        """头几天还没开始就从现在开始（以管家执行者写）；已开始原样交回。"""
        return await self._update(
            scope.as_actor(BUTLER), lambda p: p if p.onboarding_started_at is not None
            else replace(p, onboarding_started_at=self._clock()))

    async def mark_asked(self, scope: Scope, key: str) -> ButlerProfile:
        """记下某个问题问过了（以管家执行者写）。

        ``key == "outward"`` 时同时记下问过对外名义的时间。
        """
        def apply(p: ButlerProfile) -> ButlerProfile:
            """给档案加上这个问题（已有就不重复）。"""
            asked = p.onboarding_asked if key in p.onboarding_asked \
                else (*p.onboarding_asked, key)
            outward = p.outward_asked_at
            if key == "outward" and outward is None:
                outward = self._clock()
            return replace(p, onboarding_asked=asked, outward_asked_at=outward)

        return await self._update(scope.as_actor(BUTLER), apply)

    async def _update(self, scope: Scope,
                      change: Callable[[ButlerProfile], ButlerProfile]) -> ButlerProfile:
        """读—改—按版本写；没有变化不写；版本争用重试至多 3 次，仍冲突照实抛。"""
        for attempt in range(_RETRIES):
            current = await self.profile(scope)
            changed = change(current)
            if changed == current:
                return current
            try:
                return await self._docs.put_profile(
                    scope, changed,
                    expected_version=None if current.version == 0 else current.version)
            except VersionConflict:
                if attempt == _RETRIES - 1:
                    raise
        raise AssertionError("不可达")  # pragma: no cover
