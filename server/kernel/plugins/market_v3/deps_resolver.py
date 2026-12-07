"""技能/插件 ``uses`` 依赖图提取、拓扑排序与环检测（纯函数，零 IO）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.errors import NotFoundError
from server.kernel.plugins.market_v3.errors import PluginUnsafeError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from spec.plugin import PluginManifestV1


def extract_uses(manifest: PluginManifestV1) -> tuple[str, ...]:
    """从统一插件清单提取声明的技能库依赖（去重、保序）。

    ``xuanpu/v1`` 业务包读取 ``package.skills.uses``；其余 ``plugin/1`` 清单若未内嵌业务包，
    返回空元组（其依赖可在市场索引条目的 ``uses`` 字段中声明）。
    """
    if manifest.package is None:
        return ()
    return tuple(dict.fromkeys(use.package for use in manifest.package.skills.uses))


def resolve_install_order(
    root_id: str,
    deps_of: Mapping[str, Sequence[str]],
    *,
    require_known: bool = True,
) -> list[str]:
    """对 ``root_id`` 及其传递 ``uses`` 依赖做后序拓扑排序，并检测循环依赖。

    被依赖项总排在依赖它的插件之前；检测到环抛 ``PluginUnsafeError``；
    ``require_known=True`` 且某依赖不在 ``deps_of`` 中时抛 ``NotFoundError``。
    """
    if require_known and root_id not in deps_of:
        raise NotFoundError(f"官方市场中找不到插件 {root_id!r}")
    order: list[str] = []
    visiting: list[str] = []
    visiting_set: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        """深度优先遍历，后序输出安装顺序。"""
        if node in visited:
            return
        if node in visiting_set:
            cycle_start = visiting.index(node)
            cycle = " -> ".join([*visiting[cycle_start:], node])
            raise PluginUnsafeError(
                f"插件依赖存在循环引用：{cycle}",
                (f"循环依赖：{cycle}",),
            )
        if node not in deps_of:
            if require_known:
                raise NotFoundError(f"缺少依赖插件 {node!r}")
            return
        visiting.append(node)
        visiting_set.add(node)
        for dep in deps_of[node]:
            visit(dep)
        visiting.pop()
        visiting_set.remove(node)
        visited.add(node)
        order.append(node)

    visit(root_id)
    return order


__all__ = [
    "extract_uses",
    "resolve_install_order",
]
