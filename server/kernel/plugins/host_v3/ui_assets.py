"""按主人隔离的前端插件/皮肤描述符发现与沙盒静态资产输出（M2）。

严格执行红线 1 与红线 2：
- 只返回本主人已安装且 ``enabled=True`` 的前端/皮肤插件；
- 挂载模式一律为 ``sandbox_iframe``，``sandbox`` 属性固定 ``allow-scripts``，绝不带 ``allow-same-origin``；
- 静态资源响应头强制带 ``SANDBOX_CSP`` 与 ``X-Content-Type-Options: nosniff``，并拦截任何路径穿越。
"""

from __future__ import annotations

import io
import mimetypes
import zipfile
from typing import TYPE_CHECKING, Any

from server.kernel.errors import InvalidRequestError, NotFoundError
from spec.plugin import parse_plugin_manifest
from spec.validate import is_safe_relative

if TYPE_CHECKING:
    from server.kernel.plugins.host_v3.registry import OwnerPluginRegistry, StoredPluginRecord
    from server.kernel.scope import Scope

SANDBOX_CSP = (
    "default-src 'none'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src data: blob:; "
    "font-src data:; "
    "connect-src 'none'; "
    "frame-ancestors 'self'"
)
"""第三方 UI 插件与皮肤资产的强制内容安全策略（禁用网络与越权）。"""

SANDBOX_IFRAME_ATTR = "allow-scripts"
"""前端挂载第三方皮肤/插件的 iframe ``sandbox`` 属性值：绝不带 ``allow-same-origin``。"""

_MAX_ASSET_BYTES = 5 * 1024 * 1024
"""单个静态资源读取上限（5 MiB）。"""


def _display_title(raw_name: Any, fallback: str) -> str:
    """从清单 ``displayName``（字符串或双语映射）抽取默认展示名。"""
    if isinstance(raw_name, str) and raw_name.strip():
        return raw_name.strip()
    if isinstance(raw_name, dict):
        for key in ("zh-CN", "zh", "en", "en-US"):
            val = raw_name.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        for val in raw_name.values():
            if isinstance(val, str) and val.strip():
                return val.strip()
    return fallback


def _default_ui_entry(archive_bytes: bytes) -> str | None:
    """在归档 zip 里探测标准前端入口文件（``ui/index.html`` 或 ``index.html``）。"""
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            names = set(zf.namelist())
    except zipfile.BadZipFile:
        return None
    for candidate in ("ui/index.html", "index.html"):
        if candidate in names:
            return candidate
    return None


def _descriptors_for_record(record: StoredPluginRecord, archive_bytes: bytes) -> list[dict[str, Any]]:
    """从单条已启用插件记录提取前端槽位描述符列表。"""
    plugin = record.plugin
    if not plugin.enabled:
        return []
    manifest = parse_plugin_manifest(record.manifest_raw)
    title = _display_title(manifest.display_name, plugin.plugin_id)
    items: list[dict[str, Any]] = []

    if manifest.package is not None and manifest.package.ui is not None:
        ui_dir = manifest.package.ui.dir.strip("/")
        for ui_plugin in manifest.package.ui.plugins:
            entry = ui_plugin.entry.lstrip("/")
            full_entry = f"{ui_dir}/{entry}" if ui_dir else entry
            items.append({
                "plugin_id": plugin.plugin_id,
                "ui_id": ui_plugin.id,
                "version": plugin.version,
                "kind": plugin.kind,
                "title": ui_plugin.title or title,
                "slot": ui_plugin.slot,
                "mode": "sandbox_iframe",
                "sandbox": SANDBOX_IFRAME_ATTR,
                "entry_url": f"/v2/plugins/ui/{plugin.plugin_id}/assets/{full_entry}",
            })
        return items

    if plugin.kind == "skin" or plugin.isolation == "frontend":
        default_entry = _default_ui_entry(archive_bytes)
        if default_entry is None:
            return []
        slot = "stage-skin" if plugin.kind == "skin" else "panel"
        items.append({
            "plugin_id": plugin.plugin_id,
            "ui_id": plugin.plugin_id,
            "version": plugin.version,
            "kind": plugin.kind,
            "title": title,
            "slot": slot,
            "mode": "sandbox_iframe",
            "sandbox": SANDBOX_IFRAME_ATTR,
            "entry_url": f"/v2/plugins/ui/{plugin.plugin_id}/assets/{default_entry}",
        })
    return items


async def list_ui_descriptors(scope: Scope, registry: OwnerPluginRegistry) -> list[dict[str, Any]]:
    """返回本主人已启用且含前端槽位或皮肤的描述符列表。"""
    descriptors: list[dict[str, Any]] = []
    for record in await registry.list_all(scope):
        if not record.plugin.enabled:
            continue
        if record.plugin.kind not in ("skin", "package") and record.plugin.isolation != "frontend":
            continue
        archive_bytes = await registry.load_archive(scope, record.archive_blob)
        descriptors.extend(_descriptors_for_record(record, archive_bytes))
    return descriptors


async def read_ui_asset(
    scope: Scope, registry: OwnerPluginRegistry, plugin_id: str, asset_path: str
) -> tuple[bytes, str]:
    """按主人授权从已启用插件归档中安全读取静态资源，返回 ``(字节, media_type)``。"""
    norm = asset_path.strip().lstrip("/")
    if not norm or not is_safe_relative(norm) or "\\" in norm:
        raise InvalidRequestError("非法前端插件资源路径")
    found = await registry.get(scope, plugin_id)
    if found is None or not found[0].plugin.enabled:
        raise NotFoundError(f"前端插件未安装或已停用：{plugin_id}")
    record = found[0]
    if record.plugin.kind not in ("skin", "package") and record.plugin.isolation != "frontend":
        raise NotFoundError(f"插件 {plugin_id} 不含前端资产")

    archive_bytes = await registry.load_archive(scope, record.archive_blob)
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            names = set(zf.namelist())
            candidate = norm if norm in names else (f"ui/{norm}" if f"ui/{norm}" in names else None)
            if candidate is None:
                raise NotFoundError("前端插件资源不存在")
            info = zf.getinfo(candidate)
            if info.is_dir():
                raise NotFoundError("前端插件资源不存在")
            if info.file_size > _MAX_ASSET_BYTES:
                raise InvalidRequestError("前端插件资源超过大小上限")
            data = zf.read(info)
    except zipfile.BadZipFile as exc:
        raise NotFoundError("插件归档损坏") from exc

    media_type, _ = mimetypes.guess_type(norm)
    return data, media_type or "application/octet-stream"
