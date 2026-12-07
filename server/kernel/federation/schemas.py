"""互联协议 JSON Schema 加载与校验（``spec/federation/v1/*.schema.json``，Draft 2020-12）。

启动或首次校验时加载并缓存 6 份规范 Schema；信封、邀请与 10 个主题载荷都按规范校验，
不合规范一律抛 ``InvalidRequestError``。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from server.kernel.errors import InvalidRequestError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.federation.ports import FederationTopic

SCHEMA_DIR = Path(__file__).resolve().parents[3] / "spec" / "federation" / "v1"
"""互联协议 v1 规范目录（6 份 Draft 2020-12 Schema）。"""

SCHEMA_FILES: tuple[str, ...] = (
    "envelope.schema.json",
    "invite.schema.json",
    "directory.schema.json",
    "assignment.schema.json",
    "approval.schema.json",
    "receipt.schema.json",
)
"""必须齐备的 6 份规范文件名。"""

_INVITE_ID = "https://xuanpu.dev/spec/federation/v1/invite.schema.json"

_TOPIC_REFS: dict[str, str] = {
    "invite.accept": f"{_INVITE_ID}#/$defs/invite_accept_payload",
    "member.leave": f"{_INVITE_ID}#/$defs/member_leave_payload",
    "cache.purge_request": f"{_INVITE_ID}#/$defs/cache_purge_request_payload",
    "directory.sync": "https://xuanpu.dev/spec/federation/v1/directory.schema.json",
    "assignment.dispatch": "https://xuanpu.dev/spec/federation/v1/assignment.schema.json",
    "assignment.update": "https://xuanpu.dev/spec/federation/v1/assignment.schema.json",
    "assignment.deliver": "https://xuanpu.dev/spec/federation/v1/assignment.schema.json",
    "approval.request": "https://xuanpu.dev/spec/federation/v1/approval.schema.json",
    "approval.decision": "https://xuanpu.dev/spec/federation/v1/approval.schema.json",
    "receipt.ack": "https://xuanpu.dev/spec/federation/v1/receipt.schema.json",
}
"""各互联主题对应的载荷 JSON Schema 引用。"""


@lru_cache(maxsize=1)
def _schema_registry() -> tuple[Registry[Any], dict[str, dict[str, Any]]]:
    """读取全部 6 份 Schema 并装进本地引用注册表（绝不发网络请求）。"""
    raw_by_name: dict[str, dict[str, Any]] = {}
    resources: list[tuple[str, Resource[Any]]] = []
    for filename in SCHEMA_FILES:
        data = json.loads((SCHEMA_DIR / filename).read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(data)
        raw_by_name[filename] = data
        schema_id = str(data["$id"])
        resources.append((schema_id, Resource.from_contents(data)))
    return Registry().with_resources(resources), raw_by_name


@lru_cache(maxsize=32)
def _validator_for_ref(ref: str) -> Draft202012Validator:
    """按 ``$id`` 或 ``$id#/$defs/...`` 缓存一个 Draft 2020-12 校验器。"""
    registry, _ = _schema_registry()
    schema: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$ref": ref,
    }
    return Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())


def _run_validator(validator: Draft202012Validator, data: Mapping[str, Any], *, kind: str) -> None:
    """执行校验；不通过时抛出带字段路径的 ``InvalidRequestError``。"""
    errors = sorted(validator.iter_errors(dict(data)), key=lambda err: list(err.absolute_path))
    if not errors:
        return
    first = errors[0]
    path = ".".join(str(part) for part in first.absolute_path) or "<root>"
    raise InvalidRequestError(f"{kind}不符合规范（{path}）：{first.message}")


def validate_envelope_wire(data: Mapping[str, Any]) -> None:
    """校验信封的线上字典是否符合 ``envelope.schema.json``。"""
    _run_validator(
        _validator_for_ref("https://xuanpu.dev/spec/federation/v1/envelope.schema.json"),
        data,
        kind="互联信封",
    )


def validate_invite_wire(data: Mapping[str, Any]) -> None:
    """校验邀请的线上字典是否符合 ``invite.schema.json``。"""
    _run_validator(_validator_for_ref(_INVITE_ID), data, kind="组织邀请")


def validate_payload(topic: FederationTopic, payload: Mapping[str, Any]) -> None:
    """按主题校验信封载荷是否符合 ``spec/federation/v1/`` 规范。"""
    ref = _TOPIC_REFS.get(topic)
    if ref is None:
        raise InvalidRequestError(f"不认得的互联主题：{topic!r}")
    _run_validator(_validator_for_ref(ref), payload, kind=f"主题 {topic} 载荷")


__all__ = [
    "SCHEMA_DIR",
    "SCHEMA_FILES",
    "validate_envelope_wire",
    "validate_invite_wire",
    "validate_payload",
]
