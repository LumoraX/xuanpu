"""平台自管的保留密钥（``im-outreach-hmac``）不许被业务包的连接器引用。

发布时就拒（``PackageInvalidError``）；运行时每个按清单里的密钥名从保管库取值的地方再拒一次
（``PermissionDeniedError``），保管库一次都不读。内置 IM 外推自己读自己的密钥，不受影响。
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from server.kernel.connectors.http_api import HttpApiClient, auth_header
from server.kernel.connectors.mcp_connectors import stdio_environment
from server.kernel.connectors.package_secrets import package_secret
from server.kernel.connectors.remote_mcp import VaultAuthTransport
from server.kernel.errors import PackageInvalidError, PermissionDeniedError
from server.kernel.plugins.packages import _unpack_and_validate
from spec import pack_package
from spec.manifest import ConnectorSpec, HttpAuth

REPO = Path(__file__).resolve().parents[2]
RESERVED = "im-outreach-hmac"


class RecordingVault:
    """记下每次取值的保管库；什么名字都给一个值。"""

    def __init__(self) -> None:
        """空记录。"""
        self.reads: list[str] = []

    async def get(self, tenant_id: str, name: str) -> str:
        """取值并记下名字。"""
        self.reads.append(name)
        return "value"


async def test_helper_refuses_reserved_and_reads_others() -> None:
    """统一入口：保留名拒绝且不读保管库；别的名字照常取。"""
    vault = RecordingVault()
    with pytest.raises(PermissionDeniedError):
        await package_secret(vault, "t1", RESERVED)
    assert await package_secret(vault, "t1", "tickets-token") == "value"
    assert vault.reads == ["tickets-token"]


async def test_auth_header_refuses_reserved() -> None:
    """http / remote 连接器的请求头凭据：保留名拒绝。"""
    vault = RecordingVault()
    with pytest.raises(PermissionDeniedError):
        await auth_header(HttpAuth(type="bearer", secret=RESERVED), tenant_id="t1", vault=vault)
    assert vault.reads == []


async def test_http_query_credentials_refuse_reserved() -> None:
    """http 连接器的查询参数凭据：保留名拒绝。"""
    vault = RecordingVault()
    client = HttpApiClient(base_url="https://api.example.com",
                           auth=HttpAuth(type="query", secret=RESERVED, name="key"),
                           tenant_id="t1", vault=vault, timeout_seconds=5)
    try:
        with pytest.raises(PermissionDeniedError):
            await client._credentials()
    finally:
        await client.close()
    assert vault.reads == []


async def test_stdio_env_refuses_reserved() -> None:
    """stdio 连接器 env 里的密钥：保留名拒绝。"""
    vault = RecordingVault()
    spec = ConnectorSpec.model_validate(
        {"name": "svc", "command": ["svc"], "env": {"TOKEN": {"secret": RESERVED}}})
    with pytest.raises(PermissionDeniedError):
        await stdio_environment(spec, base_env={}, tenant_id="t1", vault=vault)
    assert vault.reads == []


async def test_remote_transport_refuses_reserved() -> None:
    """remote 连接器的凭据传输：保留名拒绝（经 ``auth_header``）。"""
    import httpx

    vault = RecordingVault()
    transport = VaultAuthTransport(httpx.MockTransport(lambda r: httpx.Response(200)),
                                   url="https://mcp.example.com/mcp",
                                   auth=HttpAuth(type="bearer", secret=RESERVED),
                                   tenant_id="t1", vault=vault)
    with pytest.raises(PermissionDeniedError):
        await transport.handle_async_request(httpx.Request("POST", "https://mcp.example.com/mcp"))
    assert vault.reads == []


def test_no_direct_vault_reads_in_connectors() -> None:
    """kernel/connectors 里按清单取密钥只走 ``package_secret``，没有绕过它直接读保管库的地方。"""
    root = REPO / "server" / "kernel" / "connectors"
    pattern = re.compile(r"vault\.get\(")
    offenders = [f"{p.name}:{n}" for p in sorted(root.glob("*.py")) if p.name != "package_secrets.py"
                 for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
                 if pattern.search(line)]
    assert offenders == []


async def test_publish_refuses_package_binding_reserved_secret(tmp_path: Path) -> None:
    """发布：清单里的连接器引用保留密钥名，整包不合规。"""
    package = tmp_path / "pkg"
    shutil.copytree(REPO / "examples" / "support-desk", package)
    manifest = package / "xuanpu.yaml"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace("tickets-token", RESERVED),
                        encoding="utf-8")
    staging = tmp_path / "staging"
    staging.mkdir()
    with pytest.raises(PackageInvalidError, match=RESERVED):
        _unpack_and_validate(pack_package(package), staging)
