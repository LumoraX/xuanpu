"""``/v2/`` 路由的第三版段开关判断（W4-0 契约稿第 12.1 节）。

第 4 波各线的路由模块在本段不生效时交回空的 ``APIRouter()``，由第一版的兜底一律 404；
判断一律经这里转调 ``Composer.v3_active``，不各自读配置字段。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["v3_active"]


def v3_active(composer: Composer, segment: str) -> bool:
    """第三版的某一段生效没有：转调 ``composer.v3_active(segment)``。

    Raises:
        KeyError: 不认识的段名（开关关着也一样）。
    """
    return composer.v3_active(segment)
