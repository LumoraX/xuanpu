"""统一插件清单 ``plugin/1``（W4-0 契约稿第 7.1 节，冻结；ADR 0034）。

连接、匠人、技能、皮肤、预见检测器与业务包都用同一种清单（目标架构第 5.1 节）::

    id: example.search.web
    version: 1.4.0
    kind: connection
    isolation: process
    permissions:
      network: [api.search.example.com]
      memory.write: [observation]
      effects: []
    compat: {kernel: ">=1.0 <2", spec: plugin/1}

既有 ``xuanpu/v1`` 业务包经 ``PluginManifestV1.from_package_manifest`` 无损转来：包的全部内容原样
放在 ``package`` 里，``to_package_manifest`` 能逐字段转回去。本模块与 ``spec`` 其余部分一样不依赖
平台的任何组件（红线 9），只依赖 ``pydantic`` 与 ``pyyaml``。
"""

from __future__ import annotations

import io
import ipaddress
import re
import zipfile
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from spec.archive import MAX_ARCHIVE_BYTES
from spec.errors import ArchiveError, ManifestError
from spec.loader import parse_manifest
from spec.localization import DisplayNameValue  # noqa: TC001 —— Pydantic 运行时解析
from spec.manifest import (
    API_VERSION,
    MANIFEST_FILENAME,
    Metadata,
    PackageManifest,
    PackageSpec,
    Version,
)

PLUGIN_API = "plugin/1"
"""统一插件清单的规范版本（写在 ``compat.spec``）。"""

PLUGIN_MANIFEST_FILENAME = "plugin.yaml"
"""统一插件清单在归档根下的文件名；旧业务包仍是 ``xuanpu.yaml``。"""

MAX_PLUGIN_MANIFEST_BYTES = 256 * 1024
"""清单是人写的小文件；超过这个大小多半是传错了文件（与 ``xuanpu.yaml`` 同一上限）。"""

PluginKind = Literal["connection", "artisan", "skill", "skin", "detector", "package"]
"""插件贡献什么：连接、匠人、技能、皮肤、预见检测器，或整个旧形态业务包。"""

IsolationLevel = Literal["data", "process", "remote", "frontend"]
"""隔离级别（目标架构第 5.2 节）：只有声明 / 沙盒里的进程 / 远端服务 / iframe 沙盒。"""

# 插件标识：小写字母开头，点分段，每段小写字母、数字、连字符；旧包名（support-desk）也合这个形状
_PLUGIN_ID_PATTERN = r"^[a-z][a-z0-9-]{0,62}(\.[a-z0-9][a-z0-9-]{0,62}){0,7}$"
# 出口域名：小写、点分、每段 1–63 字符，不带协议、端口与路径
_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
_HOST_PATTERN = rf"^(?=.{{1,253}}$){_LABEL}(\.{_LABEL})*$"
# 效应名与贡献项：标识符形状
_ITEM_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"

PluginId = Annotated[str, StringConstraints(pattern=_PLUGIN_ID_PATTERN)]
Token = Annotated[str, StringConstraints(pattern=_ITEM_PATTERN)]


class _Strict(BaseModel):
    """清单模型的基类：禁止多余字段，实例不可变（与 ``spec.manifest`` 同一写法）。"""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


def _unique(values: tuple[str, ...], field: str) -> None:
    """列表里不能有重复项；有就抛 ``ValueError``。"""
    if len(set(values)) != len(values):
        raise ValueError(f"{field} 里有重复项")


def _is_ip_literal(host: str) -> bool:
    """``host`` 是不是 IP 字面量（IPv4、IPv6，可带方括号）；解析不了即不是（判定，不是吞错）。"""
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def _check_host(host: str) -> None:
    """一个出口域名：不许 ``*`` 通配、不许 IP 字面量，必须是小写域名；不合抛 ``ValueError``。"""
    if "*" in host:
        raise ValueError(f"permissions.network 不许通配：{host!r}")
    if _is_ip_literal(host):
        raise ValueError(f"permissions.network 只收域名，不收 IP：{host!r}")
    if re.fullmatch(_HOST_PATTERN, host) is None:
        raise ValueError(
            f"permissions.network 不是合法的小写域名（不带协议、端口与路径）：{host!r}")


class PluginPermissions(_Strict):
    """插件要的权限：主人安装时逐项看见、逐项授予（目标架构第 5.1 节）。

    Attributes:
        network: 出口域名白名单；不许 ``*`` 通配，不许 IP。
        memory_write: 能写进记忆的东西；插件只能写观测（``observation``），不能直接写断言。
        effects: 对外动作的种类；空表示没有对外动作。
    """

    network: tuple[str, ...] = ()
    memory_write: tuple[Literal["observation"], ...] = Field(default=(), alias="memory.write")
    effects: tuple[Token, ...] = ()

    @model_validator(mode="after")
    def _validate(self) -> PluginPermissions:
        """域名逐个核形状；三个列表都不能重复。"""
        for host in self.network:
            _check_host(host)
        _unique(self.network, "permissions.network")
        _unique(self.memory_write, "permissions.memory.write")
        _unique(self.effects, "permissions.effects")
        return self


class PluginCompat(_Strict):
    """兼容声明。

    Attributes:
        kernel: 要求的内核版本范围（如 ``>=1.0 <2``）。
        spec: 清单的规范版本；``xuanpu/v1`` 只出现在由旧业务包转来的清单上。
    """

    kernel: Annotated[str, StringConstraints(
        min_length=1, max_length=64, pattern=r"^[^\r\n]+$")] = ">=1.0 <2"
    spec: Literal["plugin/1", "xuanpu/v1"] = "plugin/1"


class ArtisanCardSpec(_Strict):
    """匠人名片里进规范的部分（原 ``artisan.yaml`` 的收发与联网工具）。

    Attributes:
        accepts: 收什么材料（如 ``text``、``docx``）。
        produces: 交什么成品；缺省 ``md``。
        tools: 经内核代理的联网工具（沙盒本身断网）。
    """

    accepts: tuple[Token, ...] = ()
    produces: tuple[Token, ...] = ("md",)
    tools: tuple[Literal["web_search", "web_read"], ...] = ()

    @model_validator(mode="after")
    def _validate(self) -> ArtisanCardSpec:
        """三个列表都不能重复；至少交一种成品。"""
        _unique(self.accepts, "artisan.accepts")
        _unique(self.produces, "artisan.produces")
        _unique(self.tools, "artisan.tools")
        if not self.produces:
            raise ValueError("artisan.produces 至少要有一种成品")
        return self


class PluginContributes(_Strict):
    """插件贡献的东西（目标架构第 5.1 节的 ``contributes``）。"""

    tools: tuple[Token, ...] = ()
    observations: tuple[Token, ...] = ()

    @model_validator(mode="after")
    def _validate(self) -> PluginContributes:
        """两个列表都不能重复。"""
        _unique(self.tools, "contributes.tools")
        _unique(self.observations, "contributes.observations")
        return self


class PluginLabels(_Strict):
    """插件产出的数据标签：第三方插件读来的一律是外来内容（ADR 0035）。"""

    trust: Literal["external"] = "external"


class PluginManifestV1(_Strict):
    """统一插件清单 ``plugin/1``。

    Attributes:
        id: 插件标识（点分小写，如 ``example.search.web``；旧包名也合）。
        version: 语义化版本。
        kind: 贡献什么。
        isolation: 隔离级别。
        description: 一句话说明（≤ 500 字）。
        display_name: 给主人看的名字；可按语言给多个。
        contributes: 贡献的工具与观测。
        activation: 什么时候启动（如 ``on_tool:web.search``），空表示按宿主缺省。
        permissions: 要的权限。
        labels: 产出数据的标签。
        compat: 兼容声明。
        artisan: 匠人名片；只在 ``kind == "artisan"`` 时可给。
        package: 旧形态业务包的全部内容；``kind == "package"`` 时必给，别的种类不许给。
    """

    id: PluginId
    version: Version
    kind: PluginKind
    isolation: IsolationLevel
    description: Annotated[str, StringConstraints(max_length=500)] = ""
    display_name: DisplayNameValue | None = Field(default=None, alias="displayName")
    contributes: PluginContributes = PluginContributes()
    activation: tuple[Token, ...] = ()
    permissions: PluginPermissions = PluginPermissions()
    labels: PluginLabels = PluginLabels()
    compat: PluginCompat = PluginCompat()
    artisan: ArtisanCardSpec | None = None
    package: PackageSpec | None = None

    @model_validator(mode="after")
    def _shape(self) -> PluginManifestV1:
        """``artisan``、``package`` 只跟对应的种类走；``xuanpu/v1`` 只用于业务包。"""
        _unique(self.activation, "activation")
        if self.artisan is not None and self.kind != "artisan":
            raise ValueError("artisan 名片只用于 kind: artisan")
        if (self.package is not None) != (self.kind == "package"):
            raise ValueError("kind: package 必须给 package，别的种类不许给")
        if self.compat.spec == API_VERSION and self.kind != "package":
            raise ValueError("compat.spec 为 xuanpu/v1 的只能是业务包（kind: package）")
        return self

    @classmethod
    def from_package_manifest(cls, pkg: PackageManifest) -> PluginManifestV1:
        """把既有 ``xuanpu/v1`` 业务包清单无损转成统一清单。

        包名、版本、说明、显示名搬到顶层，包的主体原样放进 ``package``；隔离级别定为
        ``process``（业务包的脚本与 MCP server 都跑在沙盒进程里），``compat.spec`` 记
        ``xuanpu/v1``。``permissions`` 留空：旧包的出网与副作用仍由 ``package`` 里的连接器与
        沙盒声明管，统一权限模型不替它们编造白名单。
        """
        meta = pkg.metadata
        return cls(id=meta.name, version=meta.version, kind="package", isolation="process",
                   description=meta.description, displayName=meta.display_name,
                   compat=PluginCompat(spec="xuanpu/v1"), package=pkg.spec)

    def to_package_manifest(self) -> PackageManifest:
        """转回 ``xuanpu/v1`` 业务包清单；不是业务包、或包名不合旧规范时抛 ``ManifestError``。"""
        if self.package is None:
            raise ManifestError(f"插件 {self.id!r} 不是业务包，转不回 {API_VERSION}")
        try:
            meta = Metadata(name=self.id, version=self.version, description=self.description,
                            displayName=self.display_name)
        except ValidationError as exc:
            raise ManifestError(f"插件 {self.id!r} 的标识不合 {API_VERSION} 的包名规范") from exc
        return PackageManifest(api_version="xuanpu/v1", metadata=meta, spec=self.package)


def _problems(error: ValidationError) -> tuple[str, ...]:
    """把校验错误整理成「字段路径：原因」。"""
    return tuple(f"{'.'.join(str(p) for p in item['loc']) or '<根>'}：{item['msg']}"
                 for item in error.errors())


def parse_plugin_manifest(text: str) -> PluginManifestV1:
    """从 YAML 文本解析统一清单；顶层 ``apiVersion: xuanpu/v1`` 的旧业务包清单先按旧规范解析再转。

    Raises:
        ManifestError: 不是合法 YAML、不是映射、超限或字段不合法。
    """
    if len(text.encode("utf-8")) > MAX_PLUGIN_MANIFEST_BYTES:
        raise ManifestError(f"清单超过 {MAX_PLUGIN_MANIFEST_BYTES} 字节")
    try:
        # safe_load：清单是不可信输入，不允许构造任意对象
        data: Any = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ManifestError(f"清单不是合法的 YAML：{exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError("清单的顶层必须是映射")
    if "apiVersion" in data:
        return PluginManifestV1.from_package_manifest(parse_manifest(text))
    try:
        return PluginManifestV1.model_validate(data)
    except ValidationError as exc:
        raise ManifestError("插件清单字段不合法", _problems(exc)) from exc


def _member_bytes(archive: zipfile.ZipFile, name: str) -> bytes:
    """读归档里的一个清单成员；超限或损坏抛 ``ArchiveError``。"""
    info = archive.getinfo(name)
    if info.file_size > MAX_PLUGIN_MANIFEST_BYTES:
        raise ArchiveError(f"{name} 超过 {MAX_PLUGIN_MANIFEST_BYTES} 字节")
    try:
        with archive.open(info) as source:
            raw = source.read(MAX_PLUGIN_MANIFEST_BYTES + 1)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchiveError(f"{name} 损坏：{exc}") from exc
    if len(raw) != info.file_size:
        raise ArchiveError(f"{name} 的实际大小与声明不符")
    return raw


def read_plugin_manifest(archive_bytes: bytes) -> tuple[PluginManifestV1, bytes]:
    """不解包，从归档根下读出清单：交回解析好的统一清单与清单原文字节（验签要用原文）。

    根下有 ``plugin.yaml`` 读它，否则读旧的 ``xuanpu.yaml``；两个都有说不清以谁为准，拒收。

    Raises:
        ArchiveError: 不是 zip、没有清单、两份清单都在或清单超限。
        ManifestError: 清单不是 UTF-8 或字段不合法。
    """
    if len(archive_bytes) > MAX_ARCHIVE_BYTES:
        raise ArchiveError("归档体积超过上限")
    try:
        archive = zipfile.ZipFile(io.BytesIO(archive_bytes))
    except zipfile.BadZipFile as exc:
        raise ArchiveError(f"不是合法的 zip 归档：{exc}") from exc
    with archive:
        names = set(archive.namelist())
        found = [n for n in (PLUGIN_MANIFEST_FILENAME, MANIFEST_FILENAME) if n in names]
        if not found:
            raise ArchiveError(f"归档根下没有 {PLUGIN_MANIFEST_FILENAME} 或 {MANIFEST_FILENAME}")
        if len(found) == 2:
            raise ArchiveError(f"归档根下同时有 {PLUGIN_MANIFEST_FILENAME} 与 {MANIFEST_FILENAME}")
        raw = _member_bytes(archive, found[0])
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ManifestError(f"{found[0]} 不是 UTF-8 编码") from exc
    return parse_plugin_manifest(text), raw


def dump_plugin_manifest(manifest: PluginManifestV1) -> str:
    """把统一清单写回 YAML（对外字段名，省略取默认值的字段；``kind``、``isolation`` 总写出）。"""
    data = manifest.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    head = {"id": manifest.id, "version": manifest.version, "kind": manifest.kind,
            "isolation": manifest.isolation}
    return yaml.safe_dump({**head, **data}, allow_unicode=True, sort_keys=False)


__all__ = [
    "MAX_PLUGIN_MANIFEST_BYTES",
    "PLUGIN_API",
    "PLUGIN_MANIFEST_FILENAME",
    "ArtisanCardSpec",
    "IsolationLevel",
    "PluginCompat",
    "PluginContributes",
    "PluginId",
    "PluginKind",
    "PluginLabels",
    "PluginManifestV1",
    "PluginPermissions",
    "dump_plugin_manifest",
    "parse_plugin_manifest",
    "read_plugin_manifest",
]
