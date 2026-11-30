"""第一版配置段 ``v1.baseline``：底线修复（L14）的开关与启动时的严格名单检查。

W0b 只建空段落；字段由这条线自己加，每个字段都要带默认值，并写进运维手册「第一版配置」一节。
默认值就是第一版的安全状态：造匠、市场关着；内置插件里浏览器与 IM 外推关着，其余五个开着。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from pydantic import Field, field_validator

from server.kernel.config_sections._base import LaneSection

if TYPE_CHECKING:
    from collections.abc import Mapping

BUILTIN_PLUGIN_DEFAULTS: dict[str, bool] = {
    "custom-records": True,
    "topic-watch": True,
    "proactive-briefing": True,
    "people-graph": True,
    "doc-taxonomy": True,
    "browser-sandbox": False,
    "im-outreach": False,
}
"""内置插件的默认开关，顺序即登记顺序。浏览器插件在进程里跑第三方浏览器、IM 外推没有真发送器，第一版关着。"""


class BaselineSection(LaneSection):
    """``v1.baseline`` 段：造匠、市场与内置插件的开关。

    只在构造 ``Platform`` 时读一次：插件在构造时登记、路由在建应用时决定挂不挂，运行中改这些值不起
    作用。``builtin_plugins`` 是普通字典（YAML 里写映射最自然），所以本段与 ``V1Config`` 不可哈希；
    目前没有代码拿配置当字典键或缓存键，以后要这样用时先把它换成不可变映射。
    """

    forge_enabled: bool = False
    marketplace_enabled: bool = False
    builtin_plugins: dict[str, bool] = Field(
        default_factory=lambda: dict(BUILTIN_PLUGIN_DEFAULTS)
    )

    @field_validator("builtin_plugins", mode="before")
    @classmethod
    def merge_with_defaults(cls, value: Any) -> Any:
        """只写了一部分键时其余取默认值；未知插件名直接报错，不悄悄忽略。"""
        if not isinstance(value, dict):
            # 类型不对交给 pydantic 按字段类型报错
            return value
        unknown = sorted(str(k) for k in value if k not in BUILTIN_PLUGIN_DEFAULTS)
        if unknown:
            known = ", ".join(BUILTIN_PLUGIN_DEFAULTS)
            raise ValueError(f"未知的内置插件：{', '.join(unknown)}；可用的有：{known}")
        return {**BUILTIN_PLUGIN_DEFAULTS, **value}


class AllowlistLike(Protocol):
    """按租户名单放开的开关：打开与否、放给哪些租户。"""

    @property
    def enabled(self) -> bool:
        """开关是否打开。"""
        ...

    @property
    def tenant_ids(self) -> tuple[str, ...]:
        """放开的租户名单。"""
        ...


def reject_open_allowlists(sections: Mapping[str, AllowlistLike]) -> None:
    """打开而名单为空的开关一律拒绝启动：空名单不再表示对全部租户开放。

    Args:
        sections: 配置段名到开关的映射，键名会出现在错误里（如 ``durable_execution``）。

    Raises:
        ValueError: 任一开关打开而名单为空，消息写出 ``<名字>.tenant_ids``。
    """
    for name, section in sections.items():
        if section.enabled and not section.tenant_ids:
            raise ValueError(
                f"{name}.enabled 打开了但 {name}.tenant_ids 为空：空名单不再表示全部租户，"
                f"请在 {name}.tenant_ids 里写明要放开的租户"
            )


__all__ = [
    "BUILTIN_PLUGIN_DEFAULTS",
    "AllowlistLike",
    "BaselineSection",
    "reject_open_allowlists",
]
