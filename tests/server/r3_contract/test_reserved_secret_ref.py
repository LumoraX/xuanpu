"""企业连接不许引用平台自管的保留密钥（如 IM 外推的签名密钥）：安装时拒，用时再拒。"""
from __future__ import annotations

import httpx
import pytest

from server.kernel.errors import PermissionDeniedError
from server.kernel.plugins.builtin_registry import RESERVED_SECRET_NAMES

RESERVED = sorted(RESERVED_SECRET_NAMES)[0]


async def test_install_refuses_reserved_secret_ref(r3_http, r3_world) -> None:
    """管理员安装时引用保留名：403，不落安装记录。"""
    result = await r3_http['tenant_admin'].post('/v1/admin/connections', json={
        'request_id': 'reserved-install', 'name': '企微', 'corp_id': 'corp-a', 'agent_id': '1',
        'secret_ref': RESERVED, 'operations': ['self_profile.read']})
    assert result.status_code == 403, result.text
    async with r3_world.platform.store.connection_store.transaction('acme') as state:
        assert all(r.get('secret_ref') != RESERVED for r in state.records.values())


async def test_token_broker_refuses_stored_reserved_ref(r3_http, r3_world) -> None:
    """库里已有引用保留名的安装（旧数据）：取令牌时拒绝，密钥不发给企微。"""
    from server.contexts.connections.providers.wecom import WeComClient
    from server.contexts.connections.tokens import TokenBroker
    calls: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        """记下请求；不该被调到。"""
        calls.append(request)
        return httpx.Response(200, json={'errcode': 0, 'access_token': 't', 'expires_in': 7200})

    platform = r3_world.platform
    await platform.vault.put('acme', RESERVED, 'platform-signing-key', actor='test')
    response = await r3_http['tenant_admin'].post('/v1/admin/connections', json={
        'request_id': 'ok-install', 'name': '企微', 'corp_id': 'corp-a', 'agent_id': '1',
        'secret_ref': 'wecom-secret', 'operations': ['self_profile.read']})
    cid = response.json()['id']
    await r3_http['tenant_admin'].patch(f'/v1/admin/connections/{cid}', json={
        'request_id': 'enable', 'expected_version': 1, 'status': 'active',
        'capability_evidence': 'test-only'})
    async with platform.store.connection_store.transaction('acme') as state:
        state.records[cid]['secret_ref'] = RESERVED  # 模拟修复前存下的旧安装
    provider = WeComClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(PermissionDeniedError):
            await TokenBroker(platform.connections, platform.vault, provider).get('acme', cid)
    finally:
        await provider.close()
    assert calls == []
