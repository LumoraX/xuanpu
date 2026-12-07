"""xuanpu-spec —— xuanpu 业务包规范。

定义业务方提交给平台的业务包清单（skills、连接器声明、策略、评测用例）及其版本规则。
它是业务方与平台之间的对外契约，因此不依赖平台的任何其他组件。
"""

from __future__ import annotations

from importlib.metadata import version

from spec.archive import archive_digest, pack_package, unpack_package
from spec.call_context import request_fingerprint
from spec.errors import ArchiveError, ManifestError, SpecError
from spec.loader import (
    dump_manifest,
    load_manifest,
    manifest_json_schema,
    parse_manifest,
)
from spec.localization import display_name_for
from spec.manifest import (
    API_VERSION,
    MANIFEST_FILENAME,
    ConnectorSpec,
    EvalCase,
    PackageManifest,
    PackageSpec,
    PolicySpec,
    SkillLibraryUse,
    SkillRecallSpec,
    UiBridgePermission,
    UiMode,
    UiPluginSpec,
    UiSlot,
    UiSpec,
    WebSearchSpec,
    version_key,
)
from spec.openapi import ApiDocument, OpenApiError, Operation, load_openapi, parse_openapi
from spec.plugin import (
    PLUGIN_API,
    PLUGIN_MANIFEST_FILENAME,
    ArtisanCardSpec,
    IsolationLevel,
    PluginCompat,
    PluginKind,
    PluginManifestV1,
    PluginPermissions,
    dump_plugin_manifest,
    parse_plugin_manifest,
    read_plugin_manifest,
)
from spec.signing import ArchiveSignature, canonical_archive_digest, key_id_for, signing_bytes
from spec.validate import (
    ValidationReport,
    connector_tool_name,
    scan_ui_asset_security,
    split_tool_name,
    validate_package,
)

__all__ = [
    "API_VERSION",
    "MANIFEST_FILENAME",
    "PLUGIN_API",
    "PLUGIN_MANIFEST_FILENAME",
    "ApiDocument",
    "ArchiveError",
    "ArchiveSignature",
    "ArtisanCardSpec",
    "ConnectorSpec",
    "EvalCase",
    "IsolationLevel",
    "ManifestError",
    "OpenApiError",
    "Operation",
    "PackageManifest",
    "PackageSpec",
    "PluginCompat",
    "PluginKind",
    "PluginManifestV1",
    "PluginPermissions",
    "PolicySpec",
    "SkillLibraryUse",
    "SkillRecallSpec",
    "SpecError",
    "UiBridgePermission",
    "UiMode",
    "UiPluginSpec",
    "UiSlot",
    "UiSpec",
    "ValidationReport",
    "WebSearchSpec",
    "__version__",
    "archive_digest",
    "canonical_archive_digest",
    "connector_tool_name",
    "dump_manifest",
    "dump_plugin_manifest",
    "display_name_for",
    "key_id_for",
    "load_manifest",
    "load_openapi",
    "manifest_json_schema",
    "pack_package",
    "parse_manifest",
    "parse_plugin_manifest",
    "read_plugin_manifest",
    "request_fingerprint",
    "parse_openapi",
    "scan_ui_asset_security",
    "signing_bytes",
    "split_tool_name",
    "unpack_package",
    "validate_package",
    "version_key",
]

# 版本单一来源是 pyproject.toml：从发行元数据读取，避免两处手改漂移
__version__ = version("xuanpu")
