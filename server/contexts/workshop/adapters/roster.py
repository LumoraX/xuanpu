"""匠人名册：按目录读随内核发布的匠人包（``plugins/artisans/<id>/``）。

每个包根有两份文件：``xuanpu.yaml`` 是规范清单（严格模型，经 ``spec.validate_package``
校验），``artisan.yaml`` 是本线自己的名片（名字、专长、收什么、交什么、入口技能），不进规范。
包是一方数据，不经发布与对象存储，所以 ``package`` 直接把目录包成 ``ResolvedPackage``，
登记记录里的指纹是目录内容的 sha256。匠人一律断网，清单打开沙盒网络的算坏包。坏包一律抛 ``PackageInvalidError``，不跳过。

第 3 波（N7）：名片加 ``tools``（经内核代理的联网工具）与 ``since``。``research=False``（``v2.research`` 段不生效）
时跳过 ``since: v2`` 的包、名片的 ``tools`` 一律交回空——名册与第一版逐字相同。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from server.contexts.workshop.api import ArtisanInfo
from server.contexts.workshop.domain.kinds import Kind  # noqa: TC001 —— Pydantic 运行时解析
from server.kernel.errors import NotFoundError, PackageInvalidError
from server.kernel.plugins.packages import ResolvedPackage
from server.kernel.storage.controlplane.models import PackageVersionRecord
from spec import MANIFEST_FILENAME, validate_package

if TYPE_CHECKING:
    from pathlib import Path

    from spec import PackageManifest

__all__ = ["CARD_FILENAME", "PackageRoster"]

CARD_FILENAME = "artisan.yaml"
"""包根的匠人名片文件名。"""

_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_Token = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
_Text = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=r"\S")]


class _Card(BaseModel):
    """``artisan.yaml`` 的严格模型。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: _Token
    name: _Text
    specialty: _Text
    entry: _Token
    accepts: tuple[_Token, ...] = Field(min_length=1)
    produces: tuple[Kind, ...] = Field(min_length=1)
    tools: tuple[Literal["web_search", "web_read"], ...] = ()
    since: Literal["v1", "v2"] = "v1"


@dataclass(frozen=True)
class _Loaded:
    """一个读好、校验过的包。"""

    info: ArtisanInfo
    entry: str
    package: ResolvedPackage
    since: str


class PackageRoster:
    """目录名册：实现 ``ArtisanRoster``，并给执行器解析可运行的包。"""

    def __init__(self, root: Path, *, research: bool = False) -> None:
        """记下名册目录与 ``v2.research`` 段是否生效；读包推迟到第一次用，读成功后缓存。"""
        self._root = root
        self._research = research
        self._cache: dict[str, _Loaded] | None = None

    def artisans(self) -> list[ArtisanInfo]:
        """全部匠人的名片，按 id 排序；任何一个包不合规都抛 ``PackageInvalidError``。"""
        return [loaded.info for loaded in self._load().values()]

    def package(self, artisan_id: str) -> ResolvedPackage:
        """一位匠人的可运行包；不在名册里抛 ``NotFoundError``。"""
        return self._get(artisan_id).package

    def entry_skill(self, artisan_id: str) -> str:
        """一位匠人的入口技能 id。"""
        return self._get(artisan_id).entry

    def _get(self, artisan_id: str) -> _Loaded:
        """按 id 取一位读好的匠人。"""
        loaded = self._load().get(artisan_id) if _ID.fullmatch(artisan_id) else None
        if loaded is None:
            raise NotFoundError(f"没有这位匠人：{artisan_id!r}")
        return loaded

    def _load(self) -> dict[str, _Loaded]:
        """读名册目录下的全部包（按 id 排序）；失败不缓存，下次重读。"""
        if self._cache is not None:
            return self._cache
        if not self._root.is_dir():
            raise NotFoundError(f"匠人名册目录不存在：{self._root}")
        loaded: dict[str, _Loaded] = {}
        for child in sorted(self._root.iterdir(), key=lambda p: p.name):
            # 包目录：不是隐藏或私有目录（``__pycache__``、``.DS_Store`` 之类）
            if not child.is_dir() or child.name.startswith((".", "_")):
                continue
            package = _load_package(child)
            if package.since == "v2" and not self._research:
                continue  # 第二版的匠人：段不生效时名册里看不到
            if not self._research and package.info.tools:
                package = replace(package, info=replace(package.info, tools=()))
            loaded[child.name] = package
        self._cache = loaded
        return loaded


def _load_package(directory: Path) -> _Loaded:
    """读一个包目录：校验清单、读名片、核对二者一致，包成 ``ResolvedPackage``。"""
    artisan_id = directory.name
    if not _ID.fullmatch(artisan_id):
        raise PackageInvalidError(f"匠人包目录名不合法：{artisan_id!r}")
    report = validate_package(directory)
    if not report.ok or report.manifest is None:
        raise PackageInvalidError(f"匠人包 {artisan_id!r} 不符合规范", report.errors)
    manifest = report.manifest
    if manifest.spec.policy.sandbox.network:
        raise PackageInvalidError(f"匠人包 {artisan_id!r} 打开了沙盒网络：匠人一律断网")
    card = _read_card(directory)
    if card.id != artisan_id:
        raise PackageInvalidError(f"匠人包 {artisan_id!r} 的 {CARD_FILENAME} 里 id 是 {card.id!r}")
    if card.entry not in manifest.spec.skills.entries:
        raise PackageInvalidError(f"匠人包 {artisan_id!r} 的入口技能 {card.entry!r} 不在清单入口里")
    record = _record(directory, manifest)
    info = ArtisanInfo(id=artisan_id, name=card.name, specialty=card.specialty,
                       accepts=card.accepts, produces=card.produces, version=manifest.version,
                       tools=card.tools)
    return _Loaded(info=info, entry=card.entry,
                   package=ResolvedPackage(record=record, manifest=manifest, root=directory),
                   since=card.since)


def _read_card(directory: Path) -> _Card:
    """读并严格校验 ``artisan.yaml``。"""
    path = directory / CARD_FILENAME
    if not path.is_file():
        raise PackageInvalidError(f"匠人包 {directory.name!r} 缺少 {CARD_FILENAME}")
    try:
        raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        return _Card.model_validate(raw)
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise PackageInvalidError(f"匠人包 {directory.name!r} 的 {CARD_FILENAME} 读不懂") from exc
    except ValidationError as exc:
        problems = tuple(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise PackageInvalidError(
            f"匠人包 {directory.name!r} 的 {CARD_FILENAME} 字段无效", problems) from exc


def _record(directory: Path, manifest: PackageManifest) -> PackageVersionRecord:
    """把包目录登记成一条内置版本记录。"""
    return PackageVersionRecord(
        tenant_id="xuanpu",
        name=manifest.name,
        version=manifest.version,
        digest="sha256:" + _digest(directory),
        manifest_yaml=(directory / MANIFEST_FILENAME).read_text(encoding="utf-8"),
        location=f"builtin:artisans/{directory.name}",
        published_at=0.0,
        published_by="xuanpu",
    )


def _digest(directory: Path) -> str:
    """目录内容摘要：按相对路径排序，逐个文件把路径与内容喂进 sha256。

    跳过 ``__pycache__``；包里出现符号链接视为不合规（一方包不该有，也免得读到包外）。
    """
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*"), key=lambda p: p.relative_to(directory).as_posix()):
        rel = path.relative_to(directory)
        if "__pycache__" in rel.parts:
            continue
        if path.is_symlink():
            raise PackageInvalidError(f"匠人包 {directory.name!r} 里有符号链接：{rel.as_posix()}")
        if not path.is_file():
            continue
        name = rel.as_posix().encode("utf-8")
        data = path.read_bytes()
        digest.update(len(name).to_bytes(8, "big") + name)
        digest.update(len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()
