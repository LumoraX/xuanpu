"""统一插件清单 ``plugin/1`` 与归档签名数据结构（W4-0 契约稿第 7.1 节）。"""

from __future__ import annotations

import base64
import hashlib
import io
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from spec import (
    ArchiveSignature,
    ManifestError,
    PluginManifestV1,
    canonical_archive_digest,
    dump_plugin_manifest,
    key_id_for,
    load_manifest,
    parse_plugin_manifest,
    read_plugin_manifest,
    signing_bytes,
)
from spec.errors import ArchiveError
from spec.plugin import PluginPermissions
from spec.signing import digest_of_signature, sha256_hex

ROOT = Path(__file__).resolve().parents[2]
SUPPORT_DESK = ROOT / "examples" / "support-desk" / "xuanpu.yaml"
PUBLIC = "ed25519:" + base64.urlsafe_b64encode(bytes(32)).rstrip(b"=").decode()

TARGET_EXAMPLE = """\
id: example.search.web
version: 1.4.0
kind: connection
isolation: process
contributes:
  tools: [web.search, web.read]
  observations: [web.page]
activation: [on_tool:web.search]
permissions:
  network: [api.search.example.com]
  memory.write: [observation]
  effects: []
labels:
  trust: external
compat:
  kernel: ">=1.0 <2"
  spec: plugin/1
"""


def _zip(files: dict[str, str]) -> bytes:
    """造一个 zip 归档。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def test_parses_target_architecture_example() -> None:
    """目标架构第 5.1 节的样例清单原样能解析。"""
    m = parse_plugin_manifest(TARGET_EXAMPLE)
    assert (m.id, m.version, m.kind, m.isolation) == (
        "example.search.web", "1.4.0", "connection", "process")
    assert m.permissions.network == ("api.search.example.com",)
    assert m.permissions.memory_write == ("observation",)
    assert m.contributes.tools == ("web.search", "web.read")
    assert m.compat.spec == "plugin/1"
    assert parse_plugin_manifest(dump_plugin_manifest(m)) == m


def test_support_desk_converts_losslessly() -> None:
    """``examples/support-desk`` 的旧清单转成统一清单再转回来，与原清单逐字段相同。"""
    pkg = load_manifest(SUPPORT_DESK)
    plugin = PluginManifestV1.from_package_manifest(pkg)
    assert (plugin.id, plugin.version, plugin.kind, plugin.isolation) == (
        "support-desk", "1.0.0", "package", "process")
    assert plugin.compat.spec == "xuanpu/v1"
    assert plugin.display_name == pkg.metadata.display_name
    assert plugin.permissions == PluginPermissions()
    assert plugin.to_package_manifest() == pkg
    assert parse_plugin_manifest(SUPPORT_DESK.read_text(encoding="utf-8")) == plugin
    assert parse_plugin_manifest(dump_plugin_manifest(plugin)) == plugin


def test_artisan_card_and_kind_rules() -> None:
    """匠人名片只跟匠人；业务包必带 ``package``；``xuanpu/v1`` 只给业务包。"""
    base = "id: x.docs\nversion: 1.0.0\nisolation: process\n"
    m = parse_plugin_manifest(base + "kind: artisan\nartisan:\n  accepts: [text, docx]\n"
                              "  tools: [web_search]\n")
    assert m.artisan is not None
    assert (m.artisan.accepts, m.artisan.produces, m.artisan.tools) == (
        ("text", "docx"), ("md",), ("web_search",))
    bad = [base + "kind: skill\nartisan: {accepts: [text]}\n",
           base + "kind: package\n",
           base + "kind: skill\ncompat: {spec: xuanpu/v1}\n",
           base + "kind: artisan\nartisan: {tools: [shell]}\n",
           base + "kind: artisan\nartisan: {produces: []}\n",
           base + "kind: skill\nunknown: 1\n",
           base + "kind: skill\nlabels: {trust: owner}\n"]
    for text in bad:
        with pytest.raises(ManifestError):
            parse_plugin_manifest(text)
    with pytest.raises(ManifestError):
        parse_plugin_manifest(base + "kind: skill\n").to_package_manifest()


@pytest.mark.parametrize("host", ["*", "*.example.com", "1.2.3.4", "[::1]", "::1",
                                  "https://a.example.com", "a.example.com:443", "A.example.com",
                                  "a.example.com/path", ""])
def test_network_whitelist_rejects_wildcards_ips_and_urls(host: str) -> None:
    """出口白名单只收小写域名：不许通配、IP、协议、端口、路径。"""
    with pytest.raises(ValidationError):
        PluginPermissions(network=(host,))


def test_permissions_reject_duplicates_and_assertions() -> None:
    """权限列表不许重复；记忆只许写观测。"""
    with pytest.raises(ValidationError):
        PluginPermissions(network=("a.example.com", "a.example.com"))
    with pytest.raises(ValidationError):
        PluginPermissions.model_validate({"memory.write": ["assertion"]})
    assert PluginPermissions.model_validate({"memory.write": ["observation"]}).memory_write == (
        "observation",)


def test_read_plugin_manifest_from_archive() -> None:
    """不解包从归档读清单：新清单、旧清单都认；两份都在、都没有、不是 zip 都拒。"""
    m, raw = read_plugin_manifest(_zip({"plugin.yaml": TARGET_EXAMPLE, "w.py": ""}))
    assert m.id == "example.search.web" and raw == TARGET_EXAMPLE.encode()
    legacy = SUPPORT_DESK.read_text(encoding="utf-8")
    assert read_plugin_manifest(_zip({"xuanpu.yaml": legacy}))[0].kind == "package"
    for archive in (_zip({"plugin.yaml": TARGET_EXAMPLE, "xuanpu.yaml": legacy}),
                    _zip({"w.py": ""}), b"nope"):
        with pytest.raises(ArchiveError):
            read_plugin_manifest(archive)
    with pytest.raises(ManifestError):
        read_plugin_manifest(_zip({"plugin.yaml": "id: [1]\n"}))


def test_canonical_digest_is_sensitive_to_every_byte() -> None:
    """规范摘要 32 字节、确定；归档或清单改 1 字节就变；两边交换也变。"""
    archive, manifest = b"archive-bytes", b"manifest-bytes"
    digest = canonical_archive_digest(archive, manifest)
    assert len(digest) == 32 and digest == canonical_archive_digest(archive, manifest)
    assert canonical_archive_digest(b"archive-bytez", manifest) != digest
    assert canonical_archive_digest(archive, b"manifest-bytez") != digest
    assert canonical_archive_digest(manifest, archive) != digest


def _signature(**overrides: object) -> ArchiveSignature:
    """一份字段合法的签名（未签）。"""
    fields: dict[str, object] = {
        "key_id": key_id_for(PUBLIC), "public_key": PUBLIC,
        "archive_sha256": sha256_hex(b"a"), "manifest_sha256": sha256_hex(b"m"),
        "signed_at": "2026-12-07T09:00:00+00:00", "issuer": "lumorax_market",
        "eval_score": 0.9}
    fields.update(overrides)
    return ArchiveSignature(**fields)  # type: ignore[arg-type]


def test_archive_signature_fields_are_checked() -> None:
    """指纹对得上公钥、摘要是小写 hex、时间是 UTC、分数 0..1、签发方认得。"""
    sig = _signature()
    assert sig.key_id == hashlib.sha256(bytes(32)).hexdigest()
    assert digest_of_signature(sig) == canonical_archive_digest(b"a", b"m")
    bad: list[dict[str, object]] = [
        {"key_id": "0" * 64}, {"public_key": "ed25519:abc"}, {"archive_sha256": "A" * 64},
        {"manifest_sha256": "0" * 63}, {"signed_at": "2026-12-07T09:00:00"},
        {"signed_at": "2026-12-07T09:00:00+08:00"}, {"eval_score": 1.5}, {"issuer": "anyone"}]
    for overrides in bad:
        with pytest.raises(ValueError):
            _signature(**overrides)


def test_signing_bytes_cover_everything_but_the_signature() -> None:
    """被签字节带域前缀；改任何字段都变，只改 ``signature`` 不变。"""
    sig = _signature()
    data = signing_bytes(sig)
    assert data.startswith(b"xuanpu/plugin-signature/1\n")
    assert signing_bytes(replace(sig, signature="xyz")) == data
    for changed in (replace(sig, eval_score=0.8), replace(sig, issuer="third_party"),
                    replace(sig, signed_at="2026-12-07T09:00:01+00:00"),
                    replace(sig, archive_sha256=sha256_hex(b"b"))):
        assert signing_bytes(changed) != data
