"""市场、按主人插件宿主与沙盒测试的端口（W4-0 契约稿第 7.2 节，冻结；真实现：M1、M2）。

- ``MarketCatalogPort``：官方市场目录、拉取官方归档与风险预检（M1）；
- ``OwnerPluginHost``：按主人隔离的安装、开关、回退与卸载（M2）；主人 A 的任何操作不影响主人 B；
- ``SandboxTestRunner``：在断网、无宿主凭据的沙盒里跑插件或匠人草稿的单测（M2；E1 造匠 L2 消费）；
- ``BrowserSandboxPort``：进程外浏览器只读渲染（M2）。

行为细化（假实现 ``tests/fakes/plugins.py`` 与契约 ``tests/contracts/market_suite.py``、
``plugin_host_suite.py`` 锁定）：

- ``install``：签名给了就验（验不过抛 ``PluginSignatureInvalid``）；官方签名装成
  ``official_market``；第三方签名或无签名都算市场之外，``risk_accepted`` 为假抛
  ``PluginRiskNotAccepted``，为真装成 ``external_confirmed``。同一插件装新版本时旧版本记进
  ``previous_version``；同版本重装抛 ``ConflictError``。装好即启用，授予清单声明的全部权限。
- ``rollback_plugin``：退回 ``previous_version``（退一步，之后 ``previous_version`` 为空）；
  没有上一版抛 ``ConflictError``；没装抛 ``NotFoundError``（``set_enabled``、``uninstall`` 同）。
- ``uninstall`` 交回 ``{"plugin_id", "data_action", "data_items", "export_ref"}``：``keep``
  保留插件命名空间数据供重装恢复；``export`` 把数据导出进主人资料库（``export_ref`` 是导出件
  的引用）再删；``delete`` 删净。``data_items`` 是受影响的数据条数；不是 ``export`` 时
  ``export_ref`` 为 ``None``。
- ``SandboxTestRunner.run_pytest``：收集到 0 条测试时 ``passed`` 恒为假。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

from server.kernel.errors import InvalidRequestError, PermissionDeniedError

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from server.kernel.connectors.sources import Observation
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Scope
    from spec.plugin import IsolationLevel, PluginKind, PluginManifestV1, PluginPermissions
    from spec.signing import ArchiveSignature

UninstallDataAction = Literal["keep", "export", "delete"]
"""卸载时插件数据怎么处置：保留、导出后删、删净。"""

PluginSource = Literal["official_market", "external_confirmed", "builtin", "owner_forged"]
"""插件从哪儿来：官方市场 / 主人确认过风险的市场外包 / 随内核内置 / 主人的管家自造。"""

NOT_FROM_OFFICIAL_MARKET = "not_from_official_market"
"""风险提醒：没经过官方市场审核与签名。"""

REQUESTS_NETWORK = "requests_network:"
"""风险提醒前缀：后接要出网的域名。"""

REQUESTS_EFFECT = "requests_effect:"
"""风险提醒前缀：后接要做的对外动作种类。"""

REQUESTS_MEMORY_WRITE = "requests_memory_write:"
"""风险提醒前缀：后接要写进记忆的东西（只会是 ``observation``）。"""


class PluginSignatureInvalid(InvalidRequestError):  # noqa: N818 —— 与互联错误同一命名
    """归档签名验不过：摘要对不上、签名不符，或自称官方却不是官方根公钥签的。"""

    code = "plugin_signature_invalid"


class PluginRiskNotAccepted(PermissionDeniedError):  # noqa: N818 —— 同上
    """市场之外的包，主人还没确认风险，不装。"""

    code = "plugin_risk_not_accepted"


@dataclass(frozen=True)
class MarketListing:
    """官方市场上架的一个插件版本。"""

    plugin_id: str
    version: str
    kind: PluginKind
    isolation: IsolationLevel
    display_name: dict[str, str]
    """语言标签 → 名字。"""
    summary: dict[str, str]
    """语言标签 → 一句话说明。"""
    permissions: PluginPermissions
    eval_score: float | None
    signed_by_official: bool
    download_url: str
    archive_sha256: str


@dataclass(frozen=True)
class InstallRiskReport:
    """安装前的风险预检。"""

    plugin_id: str
    version: str
    signed_by_official: bool
    warnings: tuple[str, ...]
    """如 ``("not_from_official_market", "requests_network:api.foo.com")``。"""
    permissions: PluginPermissions
    requires_risk_acceptance: bool
    """非官方签名恒为真。"""


@dataclass(frozen=True)
class InstalledPlugin:
    """某位主人名下装着的一个插件。"""

    plugin_id: str
    version: str
    kind: PluginKind
    isolation: IsolationLevel
    enabled: bool
    source: PluginSource
    granted_permissions: PluginPermissions
    installed_at: datetime
    previous_version: str | None = None
    """供一键回退。"""


class MarketCatalogPort(Protocol):
    """官方市场目录、验签与风险预检（真实现：M1）。"""

    async def search(self, scope: Scope, *, kind: PluginKind | None = None,
                     query: str = "", locale: str = "zh-CN") -> list[MarketListing]:
        """按种类与关键词搜官方市场。"""
        ...

    async def inspect_archive(self, archive: bytes) -> tuple[PluginManifestV1, InstallRiskReport]:
        """读归档里的清单并做风险预检；归档或清单不合法抛 ``PackageInvalidError``。"""
        ...

    async def fetch_official(self, plugin_id: str, *,
                             version: str | None = None) -> tuple[bytes, ArchiveSignature]:
        """拉官方归档与签名；``version`` 缺省取最新；没有抛 ``NotFoundError``。"""
        ...


class OwnerPluginHost(Protocol):
    """按主人隔离的插件安装、开关、卸载与回退宿主（真实现：M2）。"""

    async def list_installed(self, scope: Scope, *,
                             kind: PluginKind | None = None) -> list[InstalledPlugin]:
        """本主人装着的插件，按 ``plugin_id`` 排序。"""
        ...

    async def install(self, scope: Scope, archive: bytes, *,
                      signature: ArchiveSignature | None,
                      risk_accepted: bool = False) -> InstalledPlugin:
        """验签并安装（见模块说明）。"""
        ...

    async def set_enabled(self, scope: Scope, plugin_id: str, *, enabled: bool) -> InstalledPlugin:
        """开或关一个插件。"""
        ...

    async def rollback_plugin(self, scope: Scope, plugin_id: str) -> InstalledPlugin:
        """一键退回上一版。"""
        ...

    async def uninstall(self, scope: Scope, plugin_id: str, *,
                        data_action: UninstallDataAction) -> dict[str, Any]:
        """卸载并按主人选的方式处置数据（见模块说明）。"""
        ...


@dataclass(frozen=True)
class SandboxTestResult:
    """沙盒里跑一遍单测的结果。"""

    passed: bool
    total: int
    failed: int
    duration_ms: int
    summary: str
    """≤ 400 字脱敏摘要；``total == 0`` 时 ``passed`` 恒为假。"""


class SandboxTestRunner(Protocol):
    """在断网、无宿主凭据的隔离沙盒内运行插件或匠人草稿单测（真实现：M2；消费方：E1 造匠 L2）。"""

    async def run_pytest(self, scope: Scope, package_dir: Path, *,
                         timeout_seconds: int = 30) -> SandboxTestResult:
        """跑 ``package_dir`` 里的单测。"""
        ...


class BrowserSandboxPort(Protocol):
    """进程外浏览器沙盒（真实现：M2）：读交回 ``trust=external`` 观测，写交互必先经闸门确认。"""

    async def read_rendered(self, scope: Scope, url: str, *,
                            purpose: UsagePurpose) -> Observation:
        """渲染并抽取一个网页。"""
        ...


__all__ = [
    "NOT_FROM_OFFICIAL_MARKET",
    "REQUESTS_EFFECT",
    "REQUESTS_MEMORY_WRITE",
    "REQUESTS_NETWORK",
    "BrowserSandboxPort",
    "InstallRiskReport",
    "InstalledPlugin",
    "MarketCatalogPort",
    "MarketListing",
    "OwnerPluginHost",
    "PluginRiskNotAccepted",
    "PluginSignatureInvalid",
    "PluginSource",
    "SandboxTestResult",
    "SandboxTestRunner",
    "UninstallDataAction",
]
