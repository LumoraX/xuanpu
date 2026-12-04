"""``GrantLookup.mark_used``（裁定 N2-1）：在闸门写判定的同一个事务里记一次用到、计数、重验。

``match`` 在闸门事务之外读，判定在事务里写；两件事之间主人收回、或两件同时到的事都看到「本周已用
n-1 次」都会出事。所以这里在同一个 ``uow`` 里：

1. 同一判定号已记过（``governance.grant_use`` 的 id 是判定号）→ 交回真，不再计数（幂等）；
2. 重读授权：仍 ``active``、未到期、动作仍在里面、``max_per_week`` 没用满，否则交回假；
3. 带 ``expected_version=match.version`` 把授权文档 ``uses_count + 1``——并发的另一次用到、收回、
   延期都会让这里版本冲突，接住转成交回假（闸门改判 R12）；
4. 写用到记录。提交时的冲突由闸门处理（整件判定失败）。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from server.contexts.governance.grants.adapters.documents import USES, load, save, use_body
from server.kernel.errors import ConflictError

if TYPE_CHECKING:
    from datetime import datetime

    from server.contexts.governance.grants.application.lookup import GrantMatcher
    from server.kernel.gate.ports import GrantMatch
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import UnitOfWork


async def mark_used(matcher: GrantMatcher, uow: UnitOfWork, scope: Scope, match: GrantMatch, *,
                    decision_id: str, action: str, counterparty_ids: tuple[str, ...],
                    now: datetime) -> bool:
    """记一次用到；授权刚被收回、到期、用满或版本变了交回 ``False``。"""
    docs = uow.documents
    seen = await docs.get(scope, USES, decision_id)
    if seen is not None:
        return bool(seen.body["grant_id"] == match.grant_id)
    if match.version is None:
        return False  # 没带读到时的版本就比较交换不了：不记、改判 R12
    rec = await load(docs, scope, match.grant_id)
    if rec is None:
        return False
    grant = rec.grant
    if grant.state != "active" or now >= grant.scope.until or action not in grant.scope.actions:
        return False
    if not await matcher.under_cap(docs, scope, rec, now):
        return False
    expected = match.version
    try:
        # 带 match 时的版本写回：之间的收回、延期、另一次用到都会冲突
        await save(docs, scope, replace(rec, version=expected, uses_count=rec.uses_count + 1,
                                        last_used_at=now))
    except ConflictError:
        return False
    await docs.put(scope, USES, decision_id,
                   use_body(grant.id, decision_id=decision_id, action=action,
                            counterparty_ids=counterparty_ids, at=now),
                   label=grant.label, expected_version=None)
    return True


__all__ = ["mark_used"]
