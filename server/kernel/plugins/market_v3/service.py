"""官方市场目录、双轨验签与非官方风险令牌服务（M1 核心服务）。

实现 ``MarketCatalogPort``，并提供：
- 静态硬门禁 + Ed25519 双轨安全校验（带坏签名绝不降级成未签名包）；
- 非市场包的 15 分钟风险令牌签发（存 ``plugins.risk_token``，发 ``plugins.MarketRiskPending``）；
- 主人双重校验（``owner_actor(allow_org_admin=True)``）的官方依赖拓扑安装与非市场确认安装；
- 签名吊销列表自动核对、停用已装恶意版本并发 ``interrupt`` 安全通知。
"""

from __future__ import annotations

import contextlib
import hmac
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from server.kernel.errors import InvalidRequestError, NotFoundError, PermissionDeniedError
from server.kernel.ids import new_id
from server.kernel.notify.ports import Notification, Notifier
from server.kernel.plugins.market_v3.crypto import (
    signature_from_dict,
    verify_archive_strict,
)
from server.kernel.plugins.market_v3.deps_resolver import resolve_install_order
from server.kernel.plugins.market_v3.errors import (
    RiskAcceptanceRequiredError,
    SignatureTamperedError,
)
from server.kernel.plugins.market_v3.index_client import (
    CatalogSnapshot,
    HostResolver,
    MarketHttpClient,
    MarketIndexClient,
)
from server.kernel.plugins.market_v3.scanner import DEFAULT_KERNEL_VERSION, scan_archive
from server.kernel.plugins.trust import install_risk_report
from server.kernel.scope import OWNER_LABEL, Scope
from server.kernel.storage.ports import BlobRef, NotFound
from spec.localization import display_name_for
from spec.manifest import version_key
from spec.signing import ArchiveSignature, sha256_hex

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.kernel.config_sections.v3_market import MarketSection
    from server.kernel.gate.ports import Gate
    from server.kernel.plugins.ports import (
        InstalledPlugin,
        InstallRiskReport,
        MarketListing,
        OwnerPluginHost,
    )
    from server.kernel.storage.ports import Storage
    from spec.plugin import PluginKind, PluginManifestV1

RISK_TOKEN_COLLECTION = "plugins.risk_token"  # noqa: S105 —— 文档集合名，非口令
"""非市场包风险确认令牌的文档存储集合名（W4-0 契约稿第 10.3 节）。"""

RISK_TOKEN_TTL = timedelta(minutes=15)
"""风险确认令牌有效期：15 分钟，绑定归档 SHA-256 与当前主人且一次性消费。"""


@dataclass(frozen=True)
class InspectedArchive:
    """面向主人的归档预检结果（含风险报告、可选风险令牌与对话 ``market_risk`` 卡片）。"""

    manifest: PluginManifestV1
    report: InstallRiskReport
    archive_sha256: str
    risk_token: str | None = None
    card: dict[str, Any] | None = None


def is_owner_actor(scope: Scope) -> bool:
    """第三版主人执行者判据（与 ``gate.seal.owner_actor(allow_org_admin=True)`` 一致）。

    ``Scope.as_actor`` 严禁构造 ``kind == "owner"``，因此该判据只认 ``ScopeIssuer.owner`` 或
    ``ScopeIssuer.org_admin`` 签发的主人/组织唯一管理员作用域；管家、匠人、连接一律为假。
    """
    return scope.actor.kind == "owner" and bool(scope.actor.id)


def require_owner_actor(scope: Scope) -> None:
    """服务层二次防线：非主人或组织管理员调用安装命令直接抛 403。"""
    if not is_owner_actor(scope):
        raise PermissionDeniedError("只有主人本人或组织管理员才能安装插件")


def _matches_query(listing: MarketListing, query: str) -> bool:
    """在本地已验签索引条目上按关键词匹配标识、多语言名称与简介。"""
    needle = query.strip().lower()
    if not needle:
        return True
    haystack = [listing.plugin_id, *listing.display_name.values(), *listing.summary.values()]
    return any(needle in text.lower() for text in haystack)


class MarketCatalogService:
    """官方市场目录与双轨验签服务（实现 ``MarketCatalogPort``）。"""

    def __init__(
        self,
        config: MarketSection,
        *,
        storage: Callable[[], Storage],
        clock: Callable[[], datetime],
        host: Callable[[], OwnerPluginHost] | None = None,
        gate: Callable[[], Gate] | None = None,
        notifier: Callable[[], Notifier] | None = None,
        http_client: MarketHttpClient | None = None,
        resolver: HostResolver | None = None,
        allowed_hosts: Sequence[str] | None = None,
        kernel_version: str = DEFAULT_KERNEL_VERSION,
        risk_token_ttl: timedelta = RISK_TOKEN_TTL,
    ) -> None:
        """注入配置段、存储、时钟与可选端口；零环境变量读取。"""
        self._config = config
        self._storage = storage
        self._clock = clock
        self._host = host
        self._notifier = notifier
        self._kernel_version = kernel_version
        self._risk_token_ttl = risk_token_ttl
        self._client = MarketIndexClient(
            index_url=config.index_url,
            official_public_keys=config.official_public_keys,
            mirror_dirs=config.mirror_dirs,
            fetch_timeout_seconds=config.fetch_timeout_seconds,
            max_archive_bytes=config.max_archive_bytes,
            kernel_version=kernel_version,
            storage=storage,
            clock=clock,
            gate=gate,
            http_client=http_client,
            resolver=resolver,
            allowed_hosts=allowed_hosts,
        )

    def _require_host(self) -> OwnerPluginHost:
        """取出按主人插件宿主端口；未接入时报错。"""
        if self._host is None:
            raise InvalidRequestError("插件宿主端口尚未接入")
        return self._host()

    async def search(
        self,
        scope: Scope,
        *,
        kind: PluginKind | None = None,
        query: str = "",
        locale: str = "zh-CN",
    ) -> list[MarketListing]:
        """按种类与关键词在本地已验签索引上检索官方市场（每个插件返回最新版本）。"""
        del locale  # 返回全部多语言字典由前端按需展示，不向市场外发 locale
        snapshot = await self._client.load_snapshot(scope)
        return [
            item
            for item in snapshot.latest_listings()
            if (kind is None or item.kind == kind) and _matches_query(item, query)
        ]

    async def inspect_archive(self, archive: bytes) -> tuple[PluginManifestV1, InstallRiskReport]:
        """静态硬门禁 + 官方目录哈希核对 + 风险报告（满足 ``MarketCatalogPort`` 契约）。"""
        scanned = scan_archive(
            archive,
            max_archive_bytes=self._config.max_archive_bytes,
            kernel_version=self._kernel_version,
        )
        # 若归档内嵌了签名文件，必须严格验签，坏签名绝不降级成未签名包
        if scanned.embedded_signature is not None:
            sig = signature_from_dict(scanned.embedded_signature)
            _, _, is_official = verify_archive_strict(
                archive, sig, official_keys=self._config.official_public_keys
            )
            return scanned.manifest, install_risk_report(scanned.manifest, official=is_official)
        snapshot = await self._client.load_snapshot(None)
        key = (scanned.manifest.id, scanned.manifest.version)
        known = snapshot.active_releases().get(key)
        official = (
            known is not None
            and hmac.compare_digest(known.listing.archive_sha256, scanned.archive_sha256)
        )
        return scanned.manifest, install_risk_report(scanned.manifest, official=official)

    async def fetch_official(
        self,
        plugin_id: str,
        *,
        version: str | None = None,
    ) -> tuple[bytes, ArchiveSignature]:
        """拉取官方插件归档与签名，逐字节严苛验签并通过静态硬门禁后才返回。"""
        snapshot = await self._client.load_snapshot(None)
        if version is None:
            latest_map = {item.plugin_id: item.version for item in snapshot.latest_listings()}
            version = latest_map.get(plugin_id)
        if version is None:
            raise NotFoundError(f"官方市场里没有 {plugin_id}")
        raw_entry = snapshot.releases.get((plugin_id, version))
        if raw_entry is None:
            raise NotFoundError(f"官方市场里没有 {plugin_id} {version}")
        if snapshot.is_revoked(plugin_id, version, raw_entry.listing.archive_sha256):
            raise SignatureTamperedError(f"插件 {plugin_id} {version} 已被官方市场吊销，禁止安装")
        archive = await self._client.download_archive(raw_entry)
        _, _, is_official = verify_archive_strict(
            archive,
            raw_entry.signature,
            official_keys=self._config.official_public_keys,
            expected_sha256=raw_entry.listing.archive_sha256,
        )
        if not is_official:
            raise SignatureTamperedError(f"插件 {plugin_id} {version} 不是官方信任根签名")
        scan_archive(
            archive,
            max_archive_bytes=self._config.max_archive_bytes,
            kernel_version=self._kernel_version,
        )
        return archive, raw_entry.signature

    async def inspect_for_owner(
        self,
        scope: Scope,
        archive: bytes,
        *,
        signature: ArchiveSignature | None = None,
    ) -> InspectedArchive:
        """面向当前主人的预检：带坏签名直接 400 拒；合法非官方包签发 15 分钟 ``risk_token``。"""
        if signature is not None:
            # 带了签名就必须先严苛验签，篡改绝不降级成未签名包
            manifest, _, is_official = verify_archive_strict(
                archive, signature, official_keys=self._config.official_public_keys
            )
            scanned = scan_archive(
                archive,
                max_archive_bytes=self._config.max_archive_bytes,
                kernel_version=self._kernel_version,
            )
            report = install_risk_report(manifest, official=is_official)
            archive_sha = scanned.archive_sha256
        else:
            manifest, report = await self.inspect_archive(archive)
            archive_sha = sha256_hex(archive)
        if not report.requires_risk_acceptance:
            return InspectedArchive(
                manifest=manifest,
                report=report,
                archive_sha256=archive_sha,
            )
        token = await self._issue_risk_token(scope, archive, manifest, report, archive_sha)
        label = display_name_for(manifest.display_name, "zh-CN") or manifest.id
        card: dict[str, Any] = {
            "kind": "market_risk",
            "install_token": token,
            "plugin_id": manifest.id,
            "display_name": label,
            "version": manifest.version,
            "warnings": list(report.warnings),
            "network_hosts": list(report.permissions.network),
            "state": "pending",
        }
        return InspectedArchive(
            manifest=manifest,
            report=report,
            archive_sha256=archive_sha,
            risk_token=token,
            card=card,
        )

    async def _issue_risk_token(
        self,
        scope: Scope,
        archive: bytes,
        manifest: PluginManifestV1,
        report: InstallRiskReport,
        archive_sha256: str,
    ) -> str:
        """将待确认归档暂存至主人对象存储，写 ``plugins.risk_token`` 并发 ``MarketRiskPending``。"""
        token = new_id("mrk")
        now = self._clock()
        expires_at = now + self._risk_token_ttl
        storage = self._storage()
        blob_key = f"market/pending/{token}.zip"
        blob_ref = await storage.blobs.put(
            scope,
            blob_key,
            archive,
            content_type="application/zip",
            label=OWNER_LABEL,
        )
        body: dict[str, Any] = {
            "owner_id": str(scope.owner_id),
            "plugin_id": manifest.id,
            "version": manifest.version,
            "archive_sha256": archive_sha256,
            "blob_key": blob_ref.key,
            "blob_size": blob_ref.size,
            "blob_content_type": blob_ref.content_type,
            "warnings": list(report.warnings),
            "issued_at": now.isoformat(),
            "expires_at": expires_at.isoformat(),
            "consumed": False,
        }
        async with storage.unit_of_work(scope) as uow:
            await uow.documents.put(
                scope,
                RISK_TOKEN_COLLECTION,
                token,
                body,
                label=OWNER_LABEL,
                expected_version=None,
            )
            uow.events.append(
                "plugins.MarketRiskPending",
                {
                    "install_token": token,
                    "plugin_id": manifest.id,
                    "version": manifest.version,
                    "warnings": list(report.warnings),
                },
                label=OWNER_LABEL,
            )
        return token

    async def install_official(
        self,
        scope: Scope,
        plugin_id: str,
        *,
        version: str | None = None,
    ) -> list[InstalledPlugin]:
        """按 ``uses`` 拓扑序验签并安装官方插件及其依赖；只许主人/组织管理员调用。"""
        require_owner_actor(scope)
        host = self._require_host()
        snapshot = await self._client.load_snapshot(scope)
        deps_map = self._build_dependency_map(snapshot, target_id=plugin_id, target_version=version)
        order = resolve_install_order(plugin_id, deps_map, require_known=True)
        already = {item.plugin_id: item for item in await host.list_installed(scope)}
        installed: list[InstalledPlugin] = []
        for pid in order:
            want_ver = version if pid == plugin_id else None
            archive, signature = await self.fetch_official(pid, version=want_ver)
            scanned = scan_archive(
                archive,
                max_archive_bytes=self._config.max_archive_bytes,
                kernel_version=self._kernel_version,
            )
            # 依赖库若已装好相同或更新版本，直接复用，避免阻塞主包安装
            if pid != plugin_id and pid in already:
                existing = already[pid]
                if version_key(existing.version) >= version_key(scanned.manifest.version):
                    continue
            record = await host.install(scope, archive, signature=signature, risk_accepted=False)
            installed.append(record)
        return installed

    def _build_dependency_map(
        self,
        snapshot: CatalogSnapshot,
        *,
        target_id: str,
        target_version: str | None,
    ) -> dict[str, tuple[str, ...]]:
        """基于当前可用官方快照构建 ``plugin_id -> uses`` 依赖图。"""
        active = snapshot.active_releases()
        latest_rel: dict[str, tuple[str, tuple[str, ...]]] = {}
        for rel in active.values():
            pid, ver = rel.listing.plugin_id, rel.listing.version
            prev = latest_rel.get(pid)
            if prev is None or version_key(ver) > version_key(prev[0]):
                latest_rel[pid] = (ver, rel.uses)
        deps_map: dict[str, tuple[str, ...]] = {pid: uses for pid, (_, uses) in latest_rel.items()}
        if target_version is not None:
            specific = active.get((target_id, target_version))
            if specific is None:
                raise NotFoundError(f"官方市场里没有 {target_id} {target_version}")
            deps_map[target_id] = specific.uses
        return deps_map

    async def install_external(
        self,
        scope: Scope,
        *,
        risk_token: str | None = None,
        archive: bytes | None = None,
        signature: ArchiveSignature | None = None,
        risk_accepted: bool = False,
    ) -> InstalledPlugin:
        """安装外部包：坏签名绝不降级；未签名包必须带本人 ``risk_token`` 且确认风险。"""
        require_owner_actor(scope)
        host = self._require_host()
        if risk_token:
            return await self._install_via_risk_token(
                scope,
                host=host,
                risk_token=risk_token,
                archive=archive,
                signature=signature,
                risk_accepted=risk_accepted,
            )
        if archive is None:
            raise InvalidRequestError("安装外部插件必须提供 risk_token 或归档文件")
        if signature is not None:
            # 带签名的包先严苛验签；篡改或假官方签名必报 400 signature_tampered，绝不降级
            _, _, is_official = verify_archive_strict(
                archive, signature, official_keys=self._config.official_public_keys
            )
            scan_archive(
                archive,
                max_archive_bytes=self._config.max_archive_bytes,
                kernel_version=self._kernel_version,
            )
            if is_official:
                return await host.install(scope, archive, signature=signature, risk_accepted=False)
            raise RiskAcceptanceRequiredError(
                "第三方签名包同样需要先经风险预检取得 risk_token 并由主人确认风险"
            )
        # 未带签名：先跑静态硬门禁，若不安全抛 400 plugin_unsafe；合法未签名包缺令牌抛 409
        scanned = scan_archive(
            archive,
            max_archive_bytes=self._config.max_archive_bytes,
            kernel_version=self._kernel_version,
        )
        if scanned.embedded_signature is not None:
            embedded = signature_from_dict(scanned.embedded_signature)
            verify_archive_strict(
                archive, embedded, official_keys=self._config.official_public_keys
            )
        raise RiskAcceptanceRequiredError(
            "市场之外的插件必须先完成风险预检，并由主人本人持有效 risk_token 显式确认风险"
        )

    async def _install_via_risk_token(
        self,
        scope: Scope,
        *,
        host: OwnerPluginHost,
        risk_token: str,
        archive: bytes | None,
        signature: ArchiveSignature | None,
        risk_accepted: bool,
    ) -> InstalledPlugin:
        """核验归属、有效期、一次性消费与 SHA-256 绑定后完成非市场包安装。"""
        if not risk_accepted:
            raise RiskAcceptanceRequiredError("安装市场之外的插件必须显式传入 risk_accepted=True")
        storage = self._storage()
        doc = await storage.documents.get(scope, RISK_TOKEN_COLLECTION, risk_token)
        if doc is None or doc.body.get("owner_id") != str(scope.owner_id):
            raise PermissionDeniedError("风险确认令牌无效或不属于当前主人")
        if doc.body.get("consumed"):
            raise PermissionDeniedError("风险确认令牌已使用，不能重复提交")
        expires_raw = doc.body.get("expires_at")
        if not isinstance(expires_raw, str) or self._clock() > datetime.fromisoformat(expires_raw):
            raise PermissionDeniedError("风险确认令牌已过期，请重新预检")
        expected_sha = str(doc.body["archive_sha256"])
        blob_ref = BlobRef(
            key=str(doc.body["blob_key"]),
            size=int(doc.body["blob_size"]),
            content_type=str(doc.body["blob_content_type"]),
        )
        if archive is not None:
            archive_bytes = archive
        else:
            try:
                archive_bytes = await storage.blobs.get(scope, blob_ref)
            except NotFound as exc:
                raise PermissionDeniedError("风险确认令牌关联的归档已失效，请重新预检") from exc
        if not hmac.compare_digest(sha256_hex(archive_bytes), expected_sha):
            raise SignatureTamperedError("待安装归档与风险预检时的哈希不一致，拒绝安装")
        if signature is not None:
            verify_archive_strict(
                archive_bytes, signature, official_keys=self._config.official_public_keys
            )
        scan_archive(
            archive_bytes,
            max_archive_bytes=self._config.max_archive_bytes,
            kernel_version=self._kernel_version,
        )
        # 在同一事务里消费令牌，防止并发重放
        updated_body = {**doc.body, "consumed": True, "consumed_at": self._clock().isoformat()}
        async with storage.unit_of_work(scope) as uow:
            await uow.documents.put(
                scope,
                RISK_TOKEN_COLLECTION,
                risk_token,
                updated_body,
                label=OWNER_LABEL,
                expected_version=doc.version,
            )
        installed = await host.install(
            scope, archive_bytes, signature=signature, risk_accepted=True
        )
        with contextlib.suppress(NotFound):
            await storage.blobs.delete(scope, blob_ref)
        return installed

    async def enforce_revocations(self, scope: Scope) -> list[str]:
        """核对已装插件是否命中官方签名吊销列表：命中立即停用并发 ``interrupt`` 安全通知。"""
        host = self._require_host()
        snapshot = await self._client.load_snapshot(scope)
        if not snapshot.revoked:
            return []
        installed = await host.list_installed(scope)
        disabled: list[str] = []
        for plugin in installed:
            if not plugin.enabled:
                continue
            matched = next(
                (
                    r
                    for r in snapshot.revoked
                    if r.plugin_id == plugin.plugin_id and r.version == plugin.version
                ),
                None,
            )
            if matched is None:
                continue
            await host.set_enabled(scope, plugin.plugin_id, enabled=False)
            disabled.append(plugin.plugin_id)
            if self._notifier is not None:
                await self._notifier().notify(
                    scope,
                    Notification(
                        kind="concern",
                        urgency="interrupt",
                        title=f"已停用被官方吊销的插件：{plugin.plugin_id}",
                        body=(
                            f"版本 {plugin.version} 已进入官方市场吊销名单"
                            f"（原因：{matched.reason}），系统已自动停用该插件。"
                        ),
                        ref=f"plugin:{plugin.plugin_id}:{plugin.version}",
                        proactive=True,
                        merge=False,
                    ),
                )
        return disabled


__all__ = [
    "RISK_TOKEN_COLLECTION",
    "RISK_TOKEN_TTL",
    "InspectedArchive",
    "MarketCatalogService",
    "is_owner_actor",
    "require_owner_actor",
]
