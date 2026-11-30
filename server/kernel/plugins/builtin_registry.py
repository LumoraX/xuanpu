"""内置插件的登记：按 ``v1.baseline.builtin_plugins`` 的开关逐个登记，关着的不导入。

插件类都在函数里按需导入：关着的插件（如浏览器插件）连模块都不进进程，导入平台与应用
不会带进 playwright 之类的依赖。登记顺序与 ``BUILTIN_PLUGIN_DEFAULTS`` 一致。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.config_sections.baseline import BUILTIN_PLUGIN_DEFAULTS

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.plugins.builtin.channel_plugins import ChannelTransport
    from server.kernel.plugins.host import BackendPlugin
    from server.platform import Platform


def _build_plugin(
    plugin_id: str, platform: Platform, im_transport: ChannelTransport | None
) -> BackendPlugin:
    """按插件 id 导入对应的类并构造一个实例。"""
    if plugin_id == "custom-records":
        from server.kernel.plugins.builtins import CustomRecordsPlugin

        return CustomRecordsPlugin()
    if plugin_id == "topic-watch":
        from server.kernel.plugins.domain_plugins import TopicWatchBackendPlugin

        return TopicWatchBackendPlugin()
    if plugin_id == "proactive-briefing":
        from server.kernel.plugins.domain_plugins import ProactiveBriefingBackendPlugin

        return ProactiveBriefingBackendPlugin()
    if plugin_id == "people-graph":
        from server.kernel.plugins.domain_plugins import PeopleGraphBackendPlugin

        return PeopleGraphBackendPlugin()
    if plugin_id == "doc-taxonomy":
        from server.kernel.plugins.taxonomy_plugin import DocTaxonomyBackendPlugin

        return DocTaxonomyBackendPlugin()
    if plugin_id == "browser-sandbox":
        from server.kernel.plugins.builtin.browser_plugin import BrowserSandboxBackendPlugin

        return BrowserSandboxBackendPlugin(artifacts=platform.trace_artifacts)
    if plugin_id == "im-outreach":
        from server.kernel.plugins.builtin.channel_plugins import ImOutreachChannelPlugin

        return ImOutreachChannelPlugin(transport=im_transport)
    # 名单由配置段校验过，走到这里说明默认表与这里的分支没对齐
    raise ValueError(f"内置插件 {plugin_id} 没有登记方式")


def register_builtin_plugins(
    platform: Platform,
    enabled: Mapping[str, bool],
    *,
    im_transport: ChannelTransport | None,
) -> tuple[str, ...]:
    """按开关登记内置插件，返回登记了的插件 id（按默认表的顺序）。

    Args:
        platform: 已建好 ``plugins`` 与 ``trace_artifacts`` 的平台。
        enabled: 插件 id 到开关；没写的取 ``BUILTIN_PLUGIN_DEFAULTS`` 的默认值。
        im_transport: IM 外推的发送器；只在 IM 外推打开时用到。

    Raises:
        ValueError: ``enabled`` 里有未知的插件 id。
    """
    unknown = sorted(set(enabled) - set(BUILTIN_PLUGIN_DEFAULTS))
    if unknown:
        raise ValueError(f"未知的内置插件：{', '.join(unknown)}")
    registered: list[str] = []
    for plugin_id, default in BUILTIN_PLUGIN_DEFAULTS.items():
        if not enabled.get(plugin_id, default):
            continue
        platform.plugins.register(_build_plugin(plugin_id, platform, im_transport))
        registered.append(plugin_id)
    return tuple(registered)


__all__ = ["register_builtin_plugins"]
