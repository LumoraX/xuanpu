"""席位领域纯规则：三种坐席形态校验与换人交接转换。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from server.kernel.errors import InvalidRequestError

if TYPE_CHECKING:
    from server.contexts.organization.api import Seat, SeatHolderKind
    from server.kernel.federation.ports import BindingId

MIN_SLA_HOURS = 1
"""席位响应时限下限（小时）。"""
MAX_SLA_HOURS = 720
"""席位响应时限上限（小时）。"""
MAX_SEAT_NAME = 200
"""席位名称上限。"""
MAX_RESPONSIBILITY = 200
"""席位职责描述上限（契约稿第 6.1 节）。"""


@dataclass(frozen=True)
class SeatState:
    """存储里的席位状态：含席位值对象与离职待补人标记。"""

    seat: Seat
    vacant: bool = False
    vacant_reason: str | None = None


def validate_seat(seat: Seat) -> None:
    """校验席位字段与 ``holder_kind`` 一致、名称与职责长度及响应时限合法。

    Raises:
        InvalidRequestError: 任一项不合规。
    """
    needs_member = seat.holder_kind in ("member", "assisted")
    needs_artisan = seat.holder_kind in ("artisan", "assisted")
    if needs_member != (seat.member_binding_id is not None):
        raise InvalidRequestError("成员坐或复核的席位要填成员绑定，匠人坐的不填")
    if needs_artisan != (seat.artisan_id is not None):
        raise InvalidRequestError("匠人坐或起草的席位要填匠人，成员坐的不填")
    if seat.artisan_id is not None and not seat.artisan_id.strip():
        raise InvalidRequestError("匠人标识不能为空")
    name = seat.name.strip()
    if not name or len(name) > MAX_SEAT_NAME:
        raise InvalidRequestError(f"席位名字不能为空且 ≤ {MAX_SEAT_NAME} 字")
    if len(seat.responsibility) > MAX_RESPONSIBILITY:
        raise InvalidRequestError(f"席位职责 ≤ {MAX_RESPONSIBILITY} 字")
    if not MIN_SLA_HOURS <= seat.sla_hours <= MAX_SLA_HOURS:
        raise InvalidRequestError(f"席位时限须在 {MIN_SLA_HOURS}–{MAX_SLA_HOURS} 小时之间")
    if not str(seat.seat_id).strip():
        raise InvalidRequestError("席位标识不能为空")


def apply_handover(seat: Seat, *, holder_kind: SeatHolderKind,
                   member_binding_id: BindingId | None, artisan_id: str | None) -> Seat:
    """生成换人/切换坐席形态后的新席位，并做完整领域校验（保留原 ``seat_id`` 与职责权限）。"""
    moved = replace(
        seat,
        holder_kind=holder_kind,
        member_binding_id=member_binding_id,
        artisan_id=artisan_id,
    )
    validate_seat(moved)
    return moved


def mark_seat_vacant(seat: Seat, *, reason: str = "member_left") -> SeatState:
    """成员退出组织时，将其所坐席位的成员绑定置空并标为待补人。"""
    cleared = replace(seat, member_binding_id=None)
    return SeatState(seat=cleared, vacant=True, vacant_reason=reason)


def seat_held_by_member(state: SeatState, binding_id: BindingId) -> bool:
    """判断席位当前是否由该成员（``member`` 或 ``assisted``）在坐。"""
    if state.vacant:
        return False
    return (
        state.seat.holder_kind in ("member", "assisted")
        and state.seat.member_binding_id == binding_id
    )


__all__ = [
    "MAX_RESPONSIBILITY",
    "MAX_SEAT_NAME",
    "MAX_SLA_HOURS",
    "MIN_SLA_HOURS",
    "SeatState",
    "apply_handover",
    "mark_seat_vacant",
    "seat_held_by_member",
    "validate_seat",
]
