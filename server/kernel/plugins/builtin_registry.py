"""内置插件的登记：按 ``v1.baseline.builtin_plugins`` 的开关逐个登记，关着的不导入。

插件类都在函数里按需导入：关着的插件（如浏览器插件）连模块都不进进程，导入平台与应用
不会带进 playwright 之类的依赖。登记顺序与 ``BUILTIN_PLUGIN_DEFAULTS`` 一致。

登记前先删掉旧版 IM 外推留在数据目录里的签名密钥文件：签名密钥已改存 ``SecretVault``，
旧文件不再读取，留着只是一份落盘的明文密钥。这一步放在这里而不是 IM 外推插件里，是为了
IM 外推关着时也删、且不为此导入插件模块。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from server.kernel.config_sections.baseline import BUILTIN_PLUGIN_DEFAULTS
from server.kernel.errors import PermissionDeniedError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from server.kernel.plugins.builtin.channel_plugins import ChannelTransport
    from server.kernel.plugins.host import BackendPlugin
    from server.platform import Platform

logger = logging.getLogger(__name__)

# 旧版 IM 外推写在 ``<data_dir>/secrets/`` 下的进程级签名密钥与写入中途留下的临时文件
RESERVED_SECRET_NAMES: frozenset[str] = frozenset({"im-outreach-hmac"})
"""内置插件自管的租户密钥名：只由插件自己生成，租户接口不许写或删（改了就能伪造卡片回调）。"""


def refuse_reserved_secret(name: str) -> None:
    """租户经接口写、删密钥前调用：保留名一律拒绝。

    Raises:
        PermissionDeniedError: ``name`` 是平台自管的保留名。
    """
    if name in RESERVED_SECRET_NAMES:
        raise PermissionDeniedError(f"密钥 {name!r} 由平台自管，不能经接口写入或删除")


_LEGACY_SIGNING_KEY_FILES = ("im_outreach_hmac.key", "im_outreach_hmac.tmp")


def purge_legacy_signing_key(data_dir: Path) -> bool:
    """删掉旧版 IM 外推落在数据目录里的签名密钥文件，返回是否删了文件。"""
    removed = False
    for name in _LEGACY_SIGNING_KEY_FILES:
        legacy = data_dir / "secrets" / name
        if legacy.is_file():
            legacy.unlink()
            removed = True
    return removed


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

    登记前不论 IM 外推开没开，都删掉旧版留在 ``platform.data_dir`` 下的签名密钥文件。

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
    if purge_legacy_signing_key(platform.data_dir):
        logger.info("已删除旧版 IM 外推的签名密钥文件（签名密钥改存保管库）")
    registered: list[str] = []
    for plugin_id, default in BUILTIN_PLUGIN_DEFAULTS.items():
        if not enabled.get(plugin_id, default):
            continue
        platform.plugins.register(_build_plugin(plugin_id, platform, im_transport))
        registered.append(plugin_id)
    return tuple(registered)


__all__ = [
    "RESERVED_SECRET_NAMES",
    "purge_legacy_signing_key",
    "refuse_reserved_secret",
    "register_builtin_plugins",
]
