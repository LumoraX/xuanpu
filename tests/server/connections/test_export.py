"""导出与注销的测试：导出没有令牌；注销撤销各家一次、删光文档与密钥、不碰别人。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from server.contexts.connections.adapters.documents import (
    ATTEMPTS,
    CONNECTIONS,
    PRIMARY,
    SEARCH,
    SLOTS,
)
from server.contexts.connections.application.export import ConnectionsExportable
from server.kernel.gate.ports import Origin
from tests.fakes.export import ZipExportSink, read_package
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from tests.server.connections.conftest import Env

A, B = scope_for("own_a"), scope_for("own_b")


def _exportable(env: Env) -> ConnectionsExportable:
    """接在测试环境上的导出器。"""
    w = env.world
    return ConnectionsExportable(storage=lambda: w.storage, tokens=w.tokens,
                                 gate=lambda: env.gate, settings=env.settings)


async def _populate(env: Env) -> None:
    """A 连 Google 与飞书、填搜索密钥，再起一次未完成的授权；B 连 Google。"""
    w = env.world
    await w.connect(A, "google")
    await w.connect(A, "feishu")
    await env.settings.set_search(A, enabled=True, provider=None, api_key="brave-secret-1")
    await w.flow.start(A, "google", None, browser_hash=None)
    await w.connect(B, "google")


async def test_export_has_no_tokens(env: Env) -> None:
    """导出包里有连接清单与设置，没有令牌、密钥名或 API 密钥。"""
    await _populate(env)
    sink = ZipExportSink(owner_id="own_a", exported_at=env.world.clock())
    await _exportable(env).export(A, sink)
    pkg = read_package(sink.finish())
    assert {"connections/connections.jsonl", "connections/settings.jsonl"} <= set(pkg)
    text = b"".join(pkg.values()).decode()
    for needle in ("access", "refresh", "conn-", "brave-secret-1", "secret_refs",
                   "google-app-secret-value"):
        assert needle not in text, needle
    rows = [json.loads(x) for x in pkg["connections/connections.jsonl"].splitlines()]
    assert {r["provider"] for r in rows} == {"google", "feishu", "search-key"}
    settings = [json.loads(x) for x in pkg["connections/settings.jsonl"].splitlines()]
    assert {r["kind"] for r in settings} == {"primary", "search"}


async def test_erase_zero_docs_and_secrets_revoke_each_once(env: Env) -> None:
    """验收 14：A 注销后五个集合零文档、A 名下零 conn- 密钥、Google 撤销 1 次、B 原样。"""
    await _populate(env)
    w = env.world
    b_before = (await env.settings.overview(B), await w.vault.names("own_b"))
    await _exportable(env).erase(A)
    for collection in (CONNECTIONS, PRIMARY, SEARCH, ATTEMPTS, SLOTS):
        assert (await w.storage.documents.query(A, collection)).items == []
    assert [n for n in await w.vault.names("own_a") if n.startswith("conn-")] == []
    assert len(w.google.revoked) == 1  # B 的没撤
    assert len(w.feishu.revoked) == 1
    assert (await env.settings.overview(B), await w.vault.names("own_b")) == b_before
    assert len((await env.settings.overview(B))["connections"]) == 1
    # 每次撤销都过了闸、留了结果
    erased = [d for d in env.gate.decisions.values()
              if d.request.action.endswith(".erase")]
    assert sorted(d.request.action for d in erased) == [
        "connections.feishu.erase", "connections.google.erase"]
    assert all(d.outcome == "done" and d.request.origin is Origin.OWNER_SAID for d in erased)
    # 可以重跑
    await _exportable(env).erase(A)
    assert len(w.google.revoked) == 1


async def test_erase_denied_gate_still_erases_locally(env: Env) -> None:
    """闸门不放行就不撤销，但本地照删。"""
    await _populate(env)
    w = env.world

    async def deny(request: object) -> object:
        """一律拒绝。"""
        from server.kernel.gate.ports import GateDecision
        return GateDecision("deny", "测试拒绝", "dec_x")

    env.gate.decide = deny  # type: ignore[method-assign,assignment]
    await _exportable(env).erase(A)
    assert w.google.revoked == [] and w.feishu.revoked == []
    assert (await w.storage.documents.query(A, CONNECTIONS)).items == []
    assert [n for n in await w.vault.names("own_a") if n.startswith("conn-")] == []
