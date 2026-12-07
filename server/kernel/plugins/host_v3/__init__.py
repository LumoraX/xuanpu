"""第三版按主人隔离的插件生命周期宿主（M2）。"""

from __future__ import annotations

from server.kernel.plugins.host_v3.commands import command_specs, query_specs
from server.kernel.plugins.host_v3.data_store import (
    BlobExportArchiver,
    OwnerWorkerStopper,
    PluginDataExportable,
    PluginExportArchiver,
    ScopedPluginDataStore,
)
from server.kernel.plugins.host_v3.lifecycle import OwnerPluginService, PluginHealthProbe
from server.kernel.plugins.host_v3.registry import (
    DATA_COLLECTION,
    INSTALLED_COLLECTION,
    OwnerPluginRegistry,
    StoredPluginRecord,
)
from server.kernel.plugins.host_v3.ui_assets import (
    SANDBOX_CSP,
    SANDBOX_IFRAME_ATTR,
    list_ui_descriptors,
    read_ui_asset,
)

__all__ = [
    "DATA_COLLECTION",
    "INSTALLED_COLLECTION",
    "SANDBOX_CSP",
    "SANDBOX_IFRAME_ATTR",
    "BlobExportArchiver",
    "OwnerPluginRegistry",
    "OwnerPluginService",
    "OwnerWorkerStopper",
    "PluginDataExportable",
    "PluginExportArchiver",
    "PluginHealthProbe",
    "ScopedPluginDataStore",
    "StoredPluginRecord",
    "command_specs",
    "list_ui_descriptors",
    "query_specs",
    "read_ui_asset",
]
