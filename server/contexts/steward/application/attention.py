"""注意力预算的存储实现：挑出这次推给主人的几条，其余记下 ``surfaced=False``（设计稿第 5 节「禀报」）。

规则：

- 主人打发掉（``dismissed``）的不再参与挑选；
- ``surface_dedupe_hours`` 小时内推过的（``ConcernRecord.last_surfaced_at``）不再推，也不重写记录；
- 其余按 ``domain.attention.select`` 挑（分数确定、与输入顺序无关），每条写一份 ``ConcernRecord``
  并发 ``ConcernRaised``（``surfaced`` 是 L13 算过度主动率的依据）。

关注与事件一律以管家执行者的作用域写；记录的标签随候选（摘要引了外来内容就是 external）。
静默时段与每天三次由 ``Notifier`` 判，这里不另算。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

from server.contexts.steward.adapters.documents import ConcernRecord, PendingEvent
from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.domain.attention import Selection, score, select
from server.contexts.steward.events import ConcernRaised

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.domain.attention import Candidate
    from server.kernel.scope import Scope


class StoredAttentionBudget:
    """实现 ``AttentionBudget``：冷却读关注记录，挑选结果写回关注记录与事件。"""

    def __init__(self, docs: StewardDocuments, *, max_surfaced: int,
                 dedupe_hours: int) -> None:
        """注入文档读写、一次最多推几条（1–3）与冷却小时数。"""
        if not 1 <= max_surfaced <= 3:
            raise ValueError("max_surfaced 只能是 1 到 3")
        self._docs = docs
        self._max = max_surfaced
        self._dedupe = timedelta(hours=dedupe_hours)

    async def apply(self, scope: Scope, candidates: Sequence[Candidate], *,
                    now: datetime) -> Selection:
        """挑选并留痕；交回的 ``held`` 不含冷却中与已打发的。"""
        butler = scope.as_actor(BUTLER)
        recent = await self._docs.surfaced_since(butler, now - self._dedupe)
        existing: dict[str, ConcernRecord | None] = {}
        live: list[Candidate] = []
        for c in candidates:
            if c.stable_id not in existing:
                existing[c.stable_id] = await self._docs.get_concern(butler, c.stable_id)
            rec = existing[c.stable_id]
            if rec is not None and rec.dismissed:
                continue
            if c.stable_id in recent:
                continue  # 冷却中：推过了，不重写也不再发事件
            live.append(c)
        chosen = select(live, max_surfaced=self._max, recently_surfaced=recent)
        for c in chosen.surfaced:
            await self._record(butler, c, existing[c.stable_id], surfaced=True, now=now)
        for c in chosen.held:
            await self._record(butler, c, existing[c.stable_id], surfaced=False, now=now)
        return chosen

    async def _record(self, scope: Scope, c: Candidate, old: ConcernRecord | None, *,
                      surfaced: bool, now: datetime) -> None:
        """写（或改写）一条关注并发 ``ConcernRaised``。"""
        points = score(c)
        last = now if surfaced else (old.last_surfaced_at if old else None)
        rec = ConcernRecord(c.stable_id, c.kind, c.ref, c.evidence_ref, c.summary, points,
                            surfaced or (old.surfaced if old else False), False, last, 0,
                            c.label)
        if old is not None:
            rec = replace(rec, version=old.version)
        event = ConcernRaised(concern_id=c.stable_id, kind=c.kind, score=points,
                              surfaced=surfaced, ref=c.ref)
        await self._docs.put_concern(
            scope, rec, events=[PendingEvent("steward.ConcernRaised", event.model_dump())])
