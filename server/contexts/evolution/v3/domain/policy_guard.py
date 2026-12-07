"""L1 造匠草稿安全硬约束：路径白名单、清单校验、禁开网络、禁进程内执行与 UI 安全扫描（纯函数，无 IO）。

修补第一版 L14 记录的草稿自行放宽沙盒网络策略风险：
- 自造技能/匠人草稿硬性禁止声明 ``sandbox.network: true``；
- 硬性禁止申请出口域名白名单（``permissions.network``）或对外副作用（``permissions.effects``）；
- 硬性禁止声明进程内执行或远端执行；
- 对所有草稿内的前端文本资源调用 ``spec.scan_ui_asset_security`` 静态拦截高危越权代码。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import yaml

from spec.errors import SpecError
from spec.manifest import MANIFEST_FILENAME
from spec.plugin import PLUGIN_MANIFEST_FILENAME, PluginManifestV1, parse_plugin_manifest
from spec.validate import is_safe_relative, scan_ui_asset_security

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.contexts.evolution.api import CapabilityKind

_UI_EXTENSIONS = frozenset({".html", ".htm", ".js", ".mjs", ".css", ".svg"})
_ALLOWED_ISOLATION: Mapping[str, frozenset[str]] = {
    "skill": frozenset({"data"}),
    "artisan": frozenset({"data", "process"}),
}
_FORBIDDEN_PATH_PREFIXES = ("warden/", ".git/", ".env")


def check_draft_files(files: Mapping[str, str]) -> list[str]:
    """校验草稿文件映射的路径合法性：非空、相对安全路径、不触碰 ``warden/`` 或敏感路径。"""
    if not files:
        return ["L1：草稿文件集不能为空"]
    errors: list[str] = []
    for raw_path in sorted(files):
        norm = raw_path.replace("\\", "/")
        if not is_safe_relative(norm) or norm.startswith("/"):
            errors.append(f"L1：非法相对路径 {raw_path!r}")
            continue
        if any(norm == p.rstrip("/") or norm.startswith(p) for p in _FORBIDDEN_PATH_PREFIXES):
            errors.append(f"L1：草稿禁止包含受保护路径 {raw_path!r}")
    return errors


def _raw_sandbox_network_enabled(raw_yaml: Any) -> bool:
    """检查原始 YAML 中任意位置是否显式开启了 ``sandbox.network: true``。"""
    if not isinstance(raw_yaml, dict):
        return False
    top_sandbox = raw_yaml.get("sandbox")
    if isinstance(top_sandbox, dict) and top_sandbox.get("network") is True:
        return True
    spec_node = raw_yaml.get("spec")
    if isinstance(spec_node, dict):
        policy = spec_node.get("policy")
        if isinstance(policy, dict):
            sandbox = policy.get("sandbox")
            if isinstance(sandbox, dict) and sandbox.get("network") is True:
                return True
    return False


def _raw_in_process_requested(raw_yaml: Any) -> bool:
    """检查原始 YAML 是否声明了进程内执行（如 ``isolation: in_process`` 或 ``in_process: true``）。"""
    if not isinstance(raw_yaml, dict):
        return False
    iso = raw_yaml.get("isolation")
    if isinstance(iso, str) and iso.strip().lower() in {"in_process", "inprocess", "kernel"}:
        return True
    return raw_yaml.get("in_process") is True


def _pick_manifest_text(files: Mapping[str, str]) -> tuple[str | None, str | None, list[str]]:
    """从草稿文件里选出唯一清单文件名与正文；缺清单或两份并存时返回错误。"""
    has_plugin = PLUGIN_MANIFEST_FILENAME in files
    has_legacy = MANIFEST_FILENAME in files
    if has_plugin and has_legacy:
        return None, None, ["L1：草稿不能同时包含 plugin.yaml 与 xuanpu.yaml"]
    if has_plugin:
        return PLUGIN_MANIFEST_FILENAME, files[PLUGIN_MANIFEST_FILENAME], []
    if has_legacy:
        return MANIFEST_FILENAME, files[MANIFEST_FILENAME], []
    return None, None, ["L1：草稿里没有 plugin.yaml 或 xuanpu.yaml"]


def _check_policy_restrictions(
    manifest: PluginManifestV1,
    *,
    plugin_id: str,
    kind: CapabilityKind,
) -> list[str]:
    """核对清单标识、种类、隔离级别及自造草稿禁止出网/对外副作用的硬约束。"""
    errors: list[str] = []
    if manifest.id != plugin_id:
        errors.append(f"L1：清单标识 {manifest.id!r} 与草稿 {plugin_id!r} 不符")
    if manifest.kind != kind:
        errors.append(f"L1：清单种类 {manifest.kind!r} 与草稿 {kind!r} 不符")
    allowed_iso = _ALLOWED_ISOLATION[kind]
    if manifest.isolation not in allowed_iso:
        errors.append(f"L1：自造 {kind} 不允许隔离级别 {manifest.isolation!r}")
    if manifest.permissions.network:
        errors.append("L1：自造草稿禁止申请出网域名权限（permissions.network 必须为空）")
    if manifest.permissions.effects:
        errors.append("L1：自造草稿禁止申请对外副作用权限（permissions.effects 必须为空）")
    if manifest.package is not None and manifest.package.policy.sandbox.network:
        errors.append("L1：自造草稿禁止开启 sandbox.network=true")
    return errors


def check_ui_assets(files: Mapping[str, str]) -> list[str]:
    """静态扫描草稿中所有前端文本资源的安全红线。"""
    errors: list[str] = []
    for relpath in sorted(files):
        dot = relpath.rfind(".")
        ext = relpath[dot:].lower() if dot != -1 else ""
        if ext in _UI_EXTENSIONS:
            for issue in scan_ui_asset_security(relpath, files[relpath]):
                errors.append(f"L1：{issue}")
    return errors


def check_manifest_and_policy(
    files: Mapping[str, str],
    *,
    plugin_id: str,
    kind: CapabilityKind,
) -> tuple[PluginManifestV1 | None, list[str]]:
    """执行 L1 清单解析与安全策略硬校验；返回 ``(清单或 None, 错误列表)``。"""
    errors = check_draft_files(files)
    filename, text, pick_errors = _pick_manifest_text(files)
    errors.extend(pick_errors)
    if text is None or filename is None:
        errors.extend(check_ui_assets(files))
        return None, errors

    # 先按原始 YAML 拦截高危开关，避免被 Pydantic 报错掩盖真正安全原因
    try:
        raw_yaml = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        errors.append(f"L1：{filename} 不是合法 YAML：{exc}"[:200])
        errors.extend(check_ui_assets(files))
        return None, errors

    if _raw_sandbox_network_enabled(raw_yaml):
        errors.append("L1：自造草稿禁止开启 sandbox.network=true")
    if _raw_in_process_requested(raw_yaml):
        errors.append("L1：自造草稿禁止声明进程内执行（外来代码不进内核进程）")

    manifest: PluginManifestV1 | None = None
    try:
        manifest = parse_plugin_manifest(text)
    except SpecError as exc:
        errors.append(f"L1：清单不合规范：{exc}"[:200])
    else:
        errors.extend(_check_policy_restrictions(manifest, plugin_id=plugin_id, kind=kind))

    errors.extend(check_ui_assets(files))
    if errors:
        return None, errors
    return manifest, []
