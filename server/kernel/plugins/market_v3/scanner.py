"""插件归档静态安全硬门禁（M1 设计稿第 2、5.2 节）。

无论官方市场包还是第三方非市场包，安装与预检前都必须先通过本模块的静态硬门禁；任何一条不过
一律抛出 ``PluginUnsafeError``（400 ``plugin_unsafe``），**绝不允许接受风险强装**。

检查项：
1. 归档体积、条目数（≤ 500）与解压后实际总大小（≤ ``max_archive_bytes``，防 Zip Bomb）；
2. 禁止符号链接、``..`` 路径穿越、绝对路径、反斜杠、NUL、重复条目（防 Zip-Slip / Confusion）；
3. 禁止请求进程内隔离（只允许 ``data`` / ``process`` / ``remote`` / ``frontend``）；
4. 禁止环境变量注入劫持（``LD_*``、``DYLD_*``、``PYTHONPATH``、
   ``PYTHONSTARTUP``、``PYTHONHOME``）；
5. 前端皮肤或 UI 资产必须过 ``spec.scan_ui_asset_security`` 且禁止 ``allow-same-origin``；
6. 核对 ``compat.kernel`` 与当前内核插件兼容版本兼容。
"""

from __future__ import annotations

import io
import json
import re
import stat
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

import yaml

from server.kernel.errors import PackageInvalidError
from server.kernel.plugins.market_v3.errors import PluginUnsafeError
from spec.errors import SpecError
from spec.manifest import MANIFEST_FILENAME
from spec.plugin import (
    PLUGIN_MANIFEST_FILENAME,
    PluginManifestV1,
    parse_plugin_manifest,
)
from spec.signing import sha256_hex
from spec.validate import scan_ui_asset_security

DEFAULT_KERNEL_VERSION = "1.0.0"
"""当前玄圃内核的插件兼容 API 版本（对应 ``PluginCompat.kernel`` 缺省范围 ``>=1.0 <2``）。"""

DEFAULT_MAX_ARCHIVE_BYTES = 20_000_000
"""归档压缩与解压体积的默认硬上限（20 MB）。"""

MAX_ARCHIVE_ENTRIES = 500
"""归档条目数硬上限（防 Zip Bomb）。"""

_ALLOWED_ISOLATIONS = frozenset({"data", "process", "remote", "frontend"})
_IN_PROCESS_KEYWORDS = frozenset({
    "in_process", "in_process_verified", "in-process", "inprocess", "kernel", "host", "native",
})
_UI_EXTENSIONS = frozenset({".html", ".htm", ".js", ".mjs", ".css", ".svg"})
_CONFIG_EXTENSIONS = frozenset({".yaml", ".yml", ".json"})
_ENV_CONTAINER_KEYS = frozenset({"env", "environment", "docker_env", "dockerEnv"})
_FORBIDDEN_ENV_PREFIXES = ("LD_", "DYLD_")
_FORBIDDEN_ENV_NAMES = frozenset({"PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME"})
_ALLOW_SAME_ORIGIN = re.compile(r"allow-same-origin", re.IGNORECASE)
_CLAUSE = re.compile(r"^(>=|<=|==|!=|~=|!=|>|<)\s*(\d+(?:\.\d+){0,2})$")
_SEMVER = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?")
_EMBEDDED_SIG_NAMES = frozenset({"signature.json", ".sig.json"})


@dataclass(frozen=True)
class ScannedArchive:
    """通过静态硬门禁的归档扫描结果。"""

    manifest: PluginManifestV1
    manifest_raw: bytes
    manifest_filename: str
    archive_sha256: str
    entry_names: tuple[str, ...]
    embedded_signature: dict[str, Any] | None = None


def _parse_version_tuple(raw: str) -> tuple[int, int, int]:
    """把 ``1.2`` / ``1.2.3`` / ``2`` 规范成三元整数元组；格式不对抛 ``PluginUnsafeError``。"""
    match = _SEMVER.match(raw.strip())
    if match is None:
        raise PluginUnsafeError(f"非法的版本号格式：{raw!r}", (f"版本号不合法：{raw!r}",))
    return (int(match.group(1)), int(match.group(2) or 0), int(match.group(3) or 0))


def _clause_satisfied(current: tuple[int, int, int], op: str,
                      target: tuple[int, int, int], parts: int) -> bool:
    """核对单条版本约束子句。"""
    if op == ">=":
        return current >= target
    if op == "<=":
        return current <= target
    if op == ">":
        return current > target
    if op == "<":
        return current < target
    if op == "==":
        return current == target
    if op == "!=":
        return current != target
    # ~= 兼容发布：>= target 且主版本（或次版本）上界匹配
    upper = (target[0] + 1, 0, 0) if parts <= 2 else (target[0], target[1] + 1, 0)
    return target <= current < upper


def is_kernel_compatible(spec_expr: str, kernel_version: str = DEFAULT_KERNEL_VERSION) -> bool:
    """判断清单的 ``compat.kernel`` 约束是否与当前内核兼容；表达式非法抛 ``PluginUnsafeError``。"""
    current = _parse_version_tuple(kernel_version)
    tokens = [tok for tok in re.split(r"[\s,]+", spec_expr.strip()) if tok]
    if not tokens:
        raise PluginUnsafeError("compat.kernel 不能为空", ("compat.kernel 不能为空",))
    for token in tokens:
        match = _CLAUSE.fullmatch(token)
        if match is None:
            raise PluginUnsafeError(
                f"无法解析 compat.kernel 约束：{token!r}",
                (f"compat.kernel 表达式不合法：{token!r}",),
            )
        op, ver_str = match.group(1), match.group(2)
        target = _parse_version_tuple(ver_str)
        if not _clause_satisfied(current, op, target, ver_str.count(".") + 1):
            return False
    return True


def _is_forbidden_env_name(name: str) -> bool:
    """环境变量名是否属于动态链接库或 Python 路径劫持项。"""
    upper = name.strip().upper()
    return upper in _FORBIDDEN_ENV_NAMES or upper.startswith(_FORBIDDEN_ENV_PREFIXES)


def _scan_env_mapping(mapping: dict[Any, Any], location: str, problems: list[str]) -> None:
    """检查环境变量映射里是否出现高危劫持项。"""
    for key in mapping:
        if isinstance(key, str) and _is_forbidden_env_name(key):
            problems.append(f"{location} 禁止声明高危环境变量：{key}")


def _scan_env_list(items: list[Any], location: str, problems: list[str]) -> None:
    """检查 ``['KEY=VAL', ...]`` 形式的环境变量列表。"""
    for item in items:
        if isinstance(item, str):
            env_name = item.split("=", 1)[0]
            if _is_forbidden_env_name(env_name):
                problems.append(f"{location} 禁止声明高危环境变量：{env_name}")


def _scan_object_for_unsafe_fields(obj: Any, location: str, problems: list[str]) -> None:
    """递归检查配置对象中的环境变量劫持与禁止选项。"""
    if isinstance(obj, dict):
        for key, value in obj.items():
            key_str = str(key)
            if _is_forbidden_env_name(key_str):
                problems.append(f"{location} 禁止声明高危环境变量：{key_str}")
            if key_str in _ENV_CONTAINER_KEYS:
                if isinstance(value, dict):
                    _scan_env_mapping(value, f"{location}.{key_str}", problems)
                elif isinstance(value, list):
                    _scan_env_list(value, f"{location}.{key_str}", problems)
            _scan_object_for_unsafe_fields(value, f"{location}.{key_str}", problems)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _scan_object_for_unsafe_fields(item, f"{location}[{idx}]", problems)


def _normalize_entry_name(name: str) -> str:
    """把 zip 条目名规范成 POSIX 相对路径；检测路径穿越、绝对路径、反斜杠与 NUL。"""
    if not name or "\x00" in name or "\\" in name or ":" in name:
        raise PluginUnsafeError(f"归档包含不安全路径：{name!r}", (f"不安全路径：{name!r}",))
    stripped = name.rstrip("/")
    pure = PurePosixPath(stripped)
    if name.startswith("/") or pure.is_absolute() or ".." in pure.parts:
        raise PluginUnsafeError(f"归档包含路径穿越或绝对路径：{name!r}", (f"路径穿越：{name!r}",))
    # 拒绝包含空段或 '.' 的歧义路径（如 ./plugin.yaml 与 plugin.yaml 混用）
    raw_parts = stripped.split("/") if stripped else []
    if any(part in ("", ".", "..") for part in raw_parts):
        raise PluginUnsafeError(f"归档包含歧义路径：{name!r}", (f"歧义路径：{name!r}",))
    return pure.as_posix()


def find_duplicate_entries(archive_bytes: bytes) -> list[str]:
    """检查 zip 是否存在重复条目（Zip-Confusion）；非合法 zip 抛 ``PackageInvalidError``。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(archive_bytes))
    except zipfile.BadZipFile as exc:
        raise PackageInvalidError(f"不是合法的 zip 归档：{exc}") from exc
    seen: set[str] = set()
    duplicates: list[str] = []
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            key = PurePosixPath(info.filename.rstrip("/")).as_posix()
            if key in seen:
                duplicates.append(info.filename)
            seen.add(key)
    return duplicates


def _read_and_check_entries(
    zf: zipfile.ZipFile,
    *,
    max_archive_bytes: int,
    max_entries: int,
) -> dict[str, bytes]:
    """逐项核验 zip 条目安全性并读出普通文件字节（防 Zip-Slip / Symlink / Bomb / Confusion）。"""
    infos = zf.infolist()
    if len(infos) > max_entries:
        raise PluginUnsafeError(
            f"归档条目数 {len(infos)} 超过上限 {max_entries}",
            (f"条目数超过上限 {max_entries}",),
        )
    files: dict[str, bytes] = {}
    seen_dirs: set[str] = set()
    total_unpacked = 0
    for info in infos:
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise PluginUnsafeError(
                f"归档禁止包含符号链接：{info.filename!r}",
                (f"包含符号链接：{info.filename!r}",),
            )
        norm = _normalize_entry_name(info.filename)
        if info.is_dir():
            seen_dirs.add(norm)
            continue
        if norm in files:
            raise PluginUnsafeError(
                f"归档包含重复条目（Zip-Confusion）：{info.filename!r}",
                (f"重复条目：{info.filename!r}",),
            )
        if info.file_size > max_archive_bytes:
            raise PluginUnsafeError(
                f"条目 {norm!r} 解压大小超过上限 {max_archive_bytes} 字节",
                (f"条目过大：{norm!r}",),
            )
        remaining = max_archive_bytes - total_unpacked
        try:
            with zf.open(info) as stream:
                raw = stream.read(remaining + 1)
        except (zipfile.BadZipFile, zlib.error, OSError) as exc:
            raise PackageInvalidError(f"归档条目 {norm!r} 损坏：{exc}") from exc
        if len(raw) > remaining or len(raw) != info.file_size:
            raise PluginUnsafeError(
                f"归档解压后超过大小上限或与声明不符（疑似 Zip Bomb）：{norm!r}",
                (f"解压体积异常：{norm!r}",),
            )
        total_unpacked += len(raw)
        files[norm] = raw
    return files


def _precheck_raw_manifest(raw_text: str, filename: str) -> None:
    """清单解析前先拦下进程内隔离、高危环境变量与 ``allow-same-origin``，报 ``plugin_unsafe``。"""
    problems: list[str] = []
    if _ALLOW_SAME_ORIGIN.search(raw_text):
        problems.append(f"{filename} 禁止请求 allow-same-origin")
    try:
        parsed = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise PackageInvalidError(f"清单 {filename} 不是合法 YAML：{exc}") from exc
    if not isinstance(parsed, dict):
        raise PackageInvalidError(f"清单 {filename} 顶层必须是映射")
    isolation = parsed.get("isolation")
    if isinstance(isolation, str):
        norm_iso = isolation.strip().lower()
        if norm_iso in _IN_PROCESS_KEYWORDS or (norm_iso not in _ALLOWED_ISOLATIONS
                                                and "process" in norm_iso):
            problems.append(f"外部插件禁止请求进程内隔离级别：{isolation!r}")
    labels = parsed.get("labels")
    if isinstance(labels, dict):
        trust = labels.get("trust")
        if isinstance(trust, str) and trust.strip().lower() in _IN_PROCESS_KEYWORDS:
            problems.append(f"外部插件禁止请求进程内信任级别：{trust!r}")
    trust_top = parsed.get("trust") or parsed.get("trust_level")
    if isinstance(trust_top, str) and trust_top.strip().lower() in _IN_PROCESS_KEYWORDS:
        problems.append(f"外部插件禁止请求进程内信任级别：{trust_top!r}")
    _scan_object_for_unsafe_fields(parsed, filename, problems)
    if problems:
        raise PluginUnsafeError("插件清单触及静态安全红线", tuple(problems))


def _scan_archive_assets(
    files: dict[str, bytes],
    manifest: PluginManifestV1,
    manifest_filename: str,
) -> dict[str, Any] | None:
    """扫描归档内前端资产、附加配置文件与可选内嵌签名。"""
    problems: list[str] = []
    embedded_sig: dict[str, Any] | None = None
    is_frontend = manifest.kind == "skin" or manifest.isolation == "frontend"
    has_ui_spec = manifest.package is not None and manifest.package.ui is not None
    for path, content in sorted(files.items()):
        if path == manifest_filename:
            continue
        suffix = PurePosixPath(path).suffix.lower()
        if path in _EMBEDDED_SIG_NAMES or path.endswith(".sig.json"):
            try:
                loaded = json.loads(content.decode("utf-8"))
                if isinstance(loaded, dict):
                    embedded_sig = loaded
            except (UnicodeDecodeError, json.JSONDecodeError):
                embedded_sig = {"_corrupted": True}
            continue
        if suffix in _UI_EXTENSIONS:
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError:
                problems.append(f"前端资产 {path!r} 必须是 UTF-8 编码")
                continue
            if _ALLOW_SAME_ORIGIN.search(text):
                problems.append(f"前端资产 {path!r} 禁止使用 allow-same-origin")
            problems.extend(scan_ui_asset_security(path, text))
        if suffix in _CONFIG_EXTENSIONS:
            _scan_extra_config(path, content, problems)
    if (is_frontend or has_ui_spec) and problems:
        raise PluginUnsafeError("前端插件资产触及安全红线", tuple(problems))
    if problems:
        raise PluginUnsafeError("插件包资产触及静态安全红线", tuple(problems))
    return embedded_sig


def _scan_extra_config(path: str, content: bytes, problems: list[str]) -> None:
    """检查包内附加 YAML/JSON 配置文件中的高危环境变量与 ``allow-same-origin``。"""
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return
    if _ALLOW_SAME_ORIGIN.search(text):
        problems.append(f"配置文件 {path!r} 禁止请求 allow-same-origin")
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError:
        return
    if isinstance(parsed, (dict, list)):
        _scan_object_for_unsafe_fields(parsed, path, problems)


def scan_archive(
    archive_bytes: bytes,
    *,
    max_archive_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES,
    max_entries: int = MAX_ARCHIVE_ENTRIES,
    kernel_version: str = DEFAULT_KERNEL_VERSION,
) -> ScannedArchive:
    """对插件 zip 归档执行完整的静态安全硬门禁检查。

    Raises:
        PluginUnsafeError: 违反任何安全红线（不可强装）。
        PackageInvalidError: 不是合法 zip、缺少/重复清单或清单格式不合规范。
    """
    if len(archive_bytes) > max_archive_bytes:
        raise PluginUnsafeError(
            f"归档体积 {len(archive_bytes)} 字节超过上限 {max_archive_bytes}",
            (f"归档超过上限 {max_archive_bytes} 字节",),
        )
    try:
        zf = zipfile.ZipFile(io.BytesIO(archive_bytes))
    except zipfile.BadZipFile as exc:
        raise PackageInvalidError(f"不是合法的 zip 归档：{exc}") from exc
    with zf:
        files = _read_and_check_entries(
            zf, max_archive_bytes=max_archive_bytes, max_entries=max_entries
        )
    found = [n for n in (PLUGIN_MANIFEST_FILENAME, MANIFEST_FILENAME) if n in files]
    if not found:
        raise PackageInvalidError(
            f"归档根下没有 {PLUGIN_MANIFEST_FILENAME} 或 {MANIFEST_FILENAME}"
        )
    if len(found) == 2:
        raise PackageInvalidError(
            f"归档根下同时有 {PLUGIN_MANIFEST_FILENAME} 与 {MANIFEST_FILENAME}"
        )
    manifest_name = found[0]
    manifest_raw = files[manifest_name]
    try:
        manifest_text = manifest_raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PackageInvalidError(f"{manifest_name} 不是 UTF-8 编码") from exc
    _precheck_raw_manifest(manifest_text, manifest_name)
    try:
        manifest = parse_plugin_manifest(manifest_text)
    except SpecError as exc:
        raise PackageInvalidError(f"插件包清单不合规范：{exc}") from exc
    if not is_kernel_compatible(manifest.compat.kernel, kernel_version):
        raise PluginUnsafeError(
            f"插件要求内核版本 {manifest.compat.kernel!r}，与当前版本 {kernel_version!r} 不兼容",
            (f"内核版本不兼容：要求 {manifest.compat.kernel}，当前 {kernel_version}",),
        )
    embedded_sig = _scan_archive_assets(files, manifest, manifest_name)
    return ScannedArchive(
        manifest=manifest,
        manifest_raw=manifest_raw,
        manifest_filename=manifest_name,
        archive_sha256=sha256_hex(archive_bytes),
        entry_names=tuple(sorted(files)),
        embedded_signature=embedded_sig,
    )


__all__ = [
    "DEFAULT_KERNEL_VERSION",
    "DEFAULT_MAX_ARCHIVE_BYTES",
    "MAX_ARCHIVE_ENTRIES",
    "ScannedArchive",
    "find_duplicate_entries",
    "is_kernel_compatible",
    "scan_archive",
]
