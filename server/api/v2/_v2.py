"""``/v2/`` 路由的第二版段开关判断（W3-0 契约稿第 13.1 节）。

各线的路由模块在本段不生效时交回空的 ``APIRouter()``，由第一版的兜底一律 404；
判断一律经这里转调 ``Composer.v2_active``，不各自读配置字段。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["v2_active"]


def v2_active(composer: Composer, segment: str) -> bool:
    """第二版的某一段生效没有：转调 ``composer.v2_active(segment)``。

    Raises:
        KeyError: 不认识的段名（开关关着也一样）。
    """
    return composer.v2_active(segment)
