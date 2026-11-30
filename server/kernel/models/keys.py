"""主人自己的模型密钥与供应商配置（规范第 5.3 节）。

存储：集合 ``models.provider``（id ``current``）放当前配置，集合 ``models.provider_prev``
（id ``previous``）放上一份（``{token, body|null, expires_at}``），供 30 天内一键撤回；
密钥明文只在平台保管库里（名字 ``model-key``、``model-key-prev``），不进文档、事件、日志、
异常信息与导出包。

写入顺序（``save`` / ``restore`` / ``remove`` 共用）：先在一个 ``UnitOfWork`` 里改文档并追加
事件，再写保管库；保管库任何一步失败，就把保管库与文档都改回事务前的样子再抛出原异常，不留
半截状态：先回退文档（不依赖保管库），并追加一条补偿事件（按回退后的配置给
``ProviderChanged``，没配则 ``KeyRemoved``）更正事件日志；再回退保管库；两步各自尝试，失败只记
日志并作为备注挂在原异常上。

密钥指纹：文档里存 ``key_digest``（密钥的 sha256 十六进制；本地模型为空串），不是密钥。文档
先于保管库提交，中间有一小段文档已换、保管库还是旧密钥的窗口；取密钥时比对指纹，对不上就
拒绝（``ModelProviderUnavailable``），旧密钥绝不发往新地址。回退与撤回恢复的是整份旧文档，
指纹随之一起回去。
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta  # noqa: TC003 —— 运行时解析构造签名与解析时间戳
from typing import TYPE_CHECKING, Any, Literal

import server.kernel.models.events  # noqa: F401 —— 导入即登记事件模型
from server.kernel.errors import InvalidRequestError, SecretMissingError
from server.kernel.ids import new_id
from server.kernel.models.ports import ModelNotConfigured, ModelProviderUnavailable, ProviderInfo
from server.kernel.models.providers import TIERS, ProviderConfig, ProviderKind
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.kernel.export import ExportSink
    from server.kernel.models.providers import ProviderPreset
    from server.kernel.scope import Scope
    from server.kernel.secrets import SecretVault
    from server.kernel.storage.ports import Storage, UnitOfWork

logger = logging.getLogger(__name__)

KEY_NAME = "model-key"
PREV_KEY_NAME = "model-key-prev"
UNDO_WINDOW = timedelta(days=30)

KeyState = Literal["valid", "rejected", "none"]

_CURRENT = ("models.provider", "current")
_PREVIOUS = ("models.provider_prev", "previous")


@dataclass(frozen=True)
class StoredProvider:
    """存在 ``models.provider/current`` 里的配置；``key_hint`` 是脱敏提示，不是密钥。"""

    kind: ProviderKind
    base_url: str
    models: Mapping[str, str]
    key_hint: str | None
    verified_at: datetime
    key_state: KeyState
    key_digest: str
    """密钥的 sha256 十六进制指纹；本地模型（没有密钥）为空串。"""

    @property
    def config(self) -> ProviderConfig:
        """给出供应商配置。"""
        return ProviderConfig(kind=self.kind, base_url=self.base_url, models=dict(self.models))

    @property
    def base_url_host(self) -> str:
        """接口地址的主机名。"""
        return self.config.host

    def to_body(self) -> dict[str, Any]:
        """存进文档的内容（时间用带时区的 ISO 串）。"""
        return {"kind": self.kind, "base_url": self.base_url, "base_url_host": self.base_url_host,
                "models": dict(self.models), "key_hint": self.key_hint,
                "verified_at": self.verified_at.isoformat(), "key_state": self.key_state,
                "key_digest": self.key_digest}

    @classmethod
    def from_body(cls, body: Mapping[str, Any]) -> StoredProvider:
        """从文档内容还原。"""
        return cls(kind=body["kind"], base_url=body["base_url"], models=dict(body["models"]),
                   key_hint=body["key_hint"],
                   verified_at=datetime.fromisoformat(body["verified_at"]),
                   key_state=body["key_state"], key_digest=body["key_digest"])


def key_hint(api_key: str) -> str:
    """脱敏提示：``sk-…a1b2``。

    前缀取到第一个 ``-``（含）为止、最多 3 个字符，加 ``…`` 加末 4 位；不足 8 位的只给 ``…``
    加末 2 位。
    """
    if len(api_key) < 8:
        return "…" + api_key[-2:]
    head = api_key[:3]
    dash = head.find("-")
    if dash >= 0:
        head = head[: dash + 1]
    return f"{head}…{api_key[-4:]}"


def key_digest(api_key: str) -> str:
    """密钥的 sha256 十六进制指纹（高熵的 API 密钥，指纹不能反推出密钥）。"""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


class ProviderSettings:
    """主人的供应商配置：存取、撤回、删除；密钥进保管库，文档里只有提示。"""

    def __init__(self, storage: Storage, vault: SecretVault,
                 presets: Mapping[ProviderKind, ProviderPreset], *,
                 clock: Callable[[], datetime]) -> None:
        """存储、保管库、预设与时钟（须返回带时区的时间）。"""
        self._storage = storage
        self._vault = vault
        self._presets = presets
        self._clock = clock

    # ---- 读 ----

    async def _body(self, scope: Scope, ref: tuple[str, str]) -> dict[str, Any] | None:
        """读一份文档的内容；没有返回 None。"""
        doc = await self._storage.documents.get(scope, *ref)
        return None if doc is None else doc.body

    async def current(self, scope: Scope) -> StoredProvider | None:
        """当前配置；没配返回 None。"""
        body = await self._body(scope, _CURRENT)
        return None if body is None else StoredProvider.from_body(body)

    async def _secret(self, scope: Scope, name: str) -> str | None:
        """取保管库里的密钥；不存在返回 None。"""
        try:
            return await self._vault.get(scope.owner_id, name)
        except SecretMissingError:
            return None

    async def api_key(self, scope: Scope, stored: StoredProvider) -> str:
        """取明文密钥；本地模型（``key_state="none"``）返回 ``""``。

        保管库里没有抛 ``ModelNotConfigured``；指纹与 ``stored.key_digest`` 对不上（文档与
        保管库正在更换的中间）抛 ``ModelProviderUnavailable``，不交出这把密钥。
        """
        if stored.key_state == "none":
            return ""
        key = await self._secret(scope, KEY_NAME)
        if key is None:
            raise ModelNotConfigured("模型密钥不在保管库里，请重新配置")
        if not hmac.compare_digest(key_digest(key), stored.key_digest):
            logger.warning("保管库里的密钥与配置的指纹对不上（正在更换）：owner=%s",
                           scope.owner_id)
            raise ModelProviderUnavailable("模型密钥正在更换，请稍后再试")
        return key

    async def info(self, scope: Scope, *,
                   supports_web_search: Callable[[ProviderKind], bool]) -> ProviderInfo:
        """给界面与管家看的配置摘要；不含密钥，只含提示。"""
        stored = await self.current(scope)
        if stored is None:
            return ProviderInfo(configured=False, provider=None, display_name=None, models={},
                                supports_web_search=False, key_hint=None, base_url_host=None)
        return ProviderInfo(configured=True, provider=stored.kind,
                            display_name=self._presets[stored.kind].display_name,
                            models=dict(stored.models),
                            supports_web_search=supports_web_search(stored.kind),
                            key_hint=stored.key_hint, base_url_host=stored.base_url_host)

    # ---- 写 ----

    async def _set_doc(self, uow: UnitOfWork, scope: Scope, ref: tuple[str, str],
                       body: dict[str, Any] | None) -> None:
        """把一份文档设成 ``body``（None 表示删掉）；乐观锁。"""
        doc = await uow.documents.get(scope, *ref)
        if body is None:
            if doc is not None:
                await uow.documents.delete(scope, *ref, expected_version=doc.version)
            return
        await uow.documents.put(scope, *ref, body, label=OWNER_LABEL,
                                expected_version=None if doc is None else doc.version)

    async def _apply_vault(self, scope: Scope, values: Mapping[str, str | None]) -> None:
        """把保管库里的名字设成给定值（None 表示删掉）。"""
        for name, value in values.items():
            if value is None:
                await self._vault.delete(scope.owner_id, name)
            else:
                await self._vault.put(scope.owner_id, name, value, actor=scope.actor.id)

    async def _commit(self, scope: Scope, *, current: dict[str, Any] | None,
                      previous: dict[str, Any] | None, vault: Mapping[str, str | None],
                      event: tuple[str, dict[str, Any]] | None) -> None:
        """先事务改文档并追加事件，再写保管库；保管库失败则文档与保管库都改回，再抛出原异常。"""
        old_current = await self._body(scope, _CURRENT)
        old_previous = await self._body(scope, _PREVIOUS)
        old_vault = {name: await self._secret(scope, name) for name in vault}
        async with self._storage.unit_of_work(scope) as uow:
            await self._set_doc(uow, scope, _CURRENT, current)
            await self._set_doc(uow, scope, _PREVIOUS, previous)
            if event is not None:
                uow.events.append(event[0], event[1], label=OWNER_LABEL)
        try:
            await self._apply_vault(scope, vault)
        except Exception as exc:
            logger.error("保管库写入失败，回退文档与保管库：owner=%s", scope.owner_id)
            await self._rollback(scope, exc, old_current, old_previous, old_vault,
                                 compensate=event is not None)
            raise

    async def _rollback(self, scope: Scope, original: Exception, old_current: dict[str, Any] | None,
                        old_previous: dict[str, Any] | None, old_vault: Mapping[str, str | None],
                        *, compensate: bool) -> None:
        """先回退文档（只涉存储）并追加补偿事件，再回退保管库；两步各自尝试，互不牵连。

        回退失败只记日志（仅主人 id）并作为备注挂到原异常上，由调用方重新抛出原异常。
        """
        try:
            async with self._storage.unit_of_work(scope) as uow:
                await self._set_doc(uow, scope, _CURRENT, old_current)
                await self._set_doc(uow, scope, _PREVIOUS, old_previous)
                if compensate:
                    if old_current is None:
                        uow.events.append("models.KeyRemoved", {}, label=OWNER_LABEL)
                    else:
                        uow.events.append("models.ProviderChanged",
                                          {"provider": old_current["kind"],
                                           "models": dict(old_current["models"])},
                                          label=OWNER_LABEL)
        except Exception as exc:
            logger.error("文档回退失败：owner=%s", scope.owner_id)
            original.add_note(f"文档回退失败：{type(exc).__name__}")
        try:
            await self._apply_vault(scope, old_vault)
        except Exception as exc:
            logger.error("保管库回退失败：owner=%s", scope.owner_id)
            original.add_note(f"保管库回退失败：{type(exc).__name__}")

    async def save(self, scope: Scope, config: ProviderConfig, api_key: str | None) -> str:
        """保存新配置，返回撤回令牌。

        旧密钥复制到 ``model-key-prev``、旧文档放进 ``models.provider_prev/previous``
        （30 天内可 ``restore``）；``api_key`` 为空时删 ``model-key``、``key_state="none"``
        （本地模型）。顺序见模块说明：文档与事件一个事务，之后写保管库，失败即回退。
        """
        now = self._clock()
        old_key = await self._secret(scope, KEY_NAME)
        token = new_id("mkundo")
        stored = StoredProvider(
            kind=config.kind, base_url=config.base_url, models=dict(config.models),
            key_hint=key_hint(api_key) if api_key else None, verified_at=now,
            key_state="valid" if api_key else "none",
            key_digest=key_digest(api_key) if api_key else "")
        previous = {"token": token, "body": await self._body(scope, _CURRENT),
                    "expires_at": (now + UNDO_WINDOW).isoformat()}
        await self._commit(
            scope, current=stored.to_body(), previous=previous,
            vault={PREV_KEY_NAME: old_key, KEY_NAME: api_key or None},
            event=("models.ProviderChanged",
                   {"provider": config.kind, "models": dict(config.models)}))
        return token

    async def _previous_for(self, scope: Scope, token: str) -> dict[str, Any] | None:
        """``token`` 对得上且没过期时给出 ``previous`` 文档的内容，否则 None。"""
        prev = await self._body(scope, _PREVIOUS)
        if prev is None or prev["token"] != token:
            return None
        if datetime.fromisoformat(prev["expires_at"]) <= self._clock():
            return None
        return prev

    async def restorable(self, scope: Scope, token: str) -> tuple[bool, StoredProvider | None]:
        """不改任何东西，看这个令牌能否撤回，以及撤回后会是哪份配置（回到没配为 None）。"""
        prev = await self._previous_for(scope, token)
        if prev is None:
            return False, None
        body = prev["body"]
        return True, None if body is None else StoredProvider.from_body(body)

    async def restore(self, scope: Scope, token: str) -> bool:
        """撤回到上一份配置；令牌不是 ``previous`` 里的（或已过期）返回 ``False``。

        旧的是 ``null``（第一次配置）就删光密钥与文档并追加 ``KeyRemoved``；否则恢复旧密钥
        与旧文档（连同其中的密钥指纹）、删 ``model-key-prev`` 与 ``previous``、追加
        ``ProviderChanged``。顺序同模块说明。
        """
        prev = await self._previous_for(scope, token)
        if prev is None:
            return False
        old_key = await self._secret(scope, PREV_KEY_NAME)
        body = prev["body"]
        if body is None:
            event: tuple[str, dict[str, Any]] = ("models.KeyRemoved", {})
            old_key = None
        else:
            event = ("models.ProviderChanged",
                     {"provider": body["kind"], "models": dict(body["models"])})
        await self._commit(scope, current=body, previous=None,
                           vault={KEY_NAME: old_key, PREV_KEY_NAME: None}, event=event)
        return True

    async def set_models(self, scope: Scope, models: Mapping[str, str]) -> Mapping[str, str]:
        """改档位对应的模型（只覆盖给出的档位），返回旧的；没配抛 ``ModelNotConfigured``。"""
        if not set(models) <= set(TIERS) or any(not name for name in models.values()):
            raise InvalidRequestError(f"档位只能是 {TIERS}，模型名不能为空")
        async with self._storage.unit_of_work(scope) as uow:
            doc = await uow.documents.get(scope, *_CURRENT)
            if doc is None:
                raise ModelNotConfigured("还没配模型")
            old = dict(doc.body["models"])
            body = {**doc.body, "models": {**old, **models}}
            await uow.documents.put(scope, *_CURRENT, body, label=OWNER_LABEL,
                                    expected_version=doc.version)
            uow.events.append("models.ProviderChanged",
                              {"provider": body["kind"], "models": body["models"]},
                              label=OWNER_LABEL)
        return old

    async def mark_rejected(self, scope: Scope) -> None:
        """服务商拒了这把密钥：``key_state="rejected"`` 并追加 ``KeyRejected``。

        没配或已标记则不做事。
        """
        async with self._storage.unit_of_work(scope) as uow:
            doc = await uow.documents.get(scope, *_CURRENT)
            if doc is None or doc.body["key_state"] == "rejected":
                return
            await uow.documents.put(scope, *_CURRENT, {**doc.body, "key_state": "rejected"},
                                    label=OWNER_LABEL, expected_version=doc.version)
            uow.events.append("models.KeyRejected", {"provider": doc.body["kind"]},
                              label=OWNER_LABEL)

    async def remove(self, scope: Scope) -> bool:
        """删掉两把密钥与两份文档并追加 ``KeyRemoved``；本来就什么都没有返回 ``False``。"""
        names = await self._vault.names(scope.owner_id)
        had = (await self._body(scope, _CURRENT) is not None
               or await self._body(scope, _PREVIOUS) is not None
               or KEY_NAME in names or PREV_KEY_NAME in names)
        if not had:
            return False
        await self._commit(scope, current=None, previous=None,
                           vault={KEY_NAME: None, PREV_KEY_NAME: None},
                           event=("models.KeyRemoved", {}))
        return True

    async def purge_expired(self, scope: Scope) -> None:
        """撤回窗口（30 天）过了就删 ``model-key-prev`` 与 ``previous``；不追加事件。

        不碰当前配置。先删保管库里的上一把密钥（失败就原样抛出，什么都没改，下次再清），
        再在事务里删 ``previous``，且只删读到的那一份：令牌变了说明刚有新的保存，留着不删。
        """
        prev = await self._body(scope, _PREVIOUS)
        if prev is None or datetime.fromisoformat(prev["expires_at"]) > self._clock():
            return
        await self._vault.delete(scope.owner_id, PREV_KEY_NAME)
        async with self._storage.unit_of_work(scope) as uow:
            doc = await uow.documents.get(scope, *_PREVIOUS)
            if doc is not None and doc.body["token"] == prev["token"]:
                await uow.documents.delete(scope, *_PREVIOUS, expected_version=doc.version)


class UsageExportable:
    """本线的导出与清除：密钥不导出，注销时从保管库删掉。"""

    name = "usage"

    def __init__(self, vault: Callable[[], SecretVault]) -> None:
        """``vault`` 是取保管库的函数（延迟取，装配时保管库可能还没建好）。"""
        self._vault = vault

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """什么都不写：用量与配置文档、事件由 W0b 通用导出覆盖，密钥明文永不导出。"""
        return

    async def erase(self, scope: Scope) -> None:
        """删本主人的 ``model-key`` 与 ``model-key-prev``（本来没有也行）。"""
        vault = self._vault()
        await vault.delete(scope.owner_id, KEY_NAME)
        await vault.delete(scope.owner_id, PREV_KEY_NAME)
