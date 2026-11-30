"""旧审计只记外部内容的摘要与大小（规划总览第 1 节第 6 条）。"""

from __future__ import annotations

import json
from typing import Any

from server.kernel.audit import AuditLog, digest, for_record
from server.kernel.owner.tenancy import system_principal
from server.kernel.storage.controlplane import AuditQuery, AuditRecord, InMemoryControlPlane


def _make() -> tuple[AuditLog, InMemoryControlPlane]:
    """内存控制面加审计写入口。"""
    store = InMemoryControlPlane()
    return AuditLog(store), store


async def _read(store: InMemoryControlPlane, kind: str) -> dict[str, Any]:
    """读回某种记录的 data。"""
    rows = list(await store.query_audit("acme", AuditQuery(kind=kind, limit=10)))
    assert len(rows) == 1
    return dict(rows[0].data)


async def _engine(log: AuditLog, kind: str, data: dict[str, Any]) -> None:
    """写一条引擎记录。"""
    await log.engine([AuditRecord("acme", "engine", kind, 1.0, "engine", data=data)])


async def test_tool_output_digested() -> None:
    """工具输出只留摘要，原文片段找不到。"""
    log, store = _make()
    raw = "原文" * 5000
    await _engine(log, "tool_call_completed", {"output": raw})
    data = await _read(store, "tool_call_completed")
    assert data["output"]["chars"] == 10000
    assert set(data["output"]) == {"sha256", "chars"}
    assert raw[1000:1050] not in json.dumps(data, ensure_ascii=False)


async def test_gate_arguments_digested() -> None:
    """过闸记录的 arguments 是摘要。"""
    log, store = _make()
    await log.gate(
        "acme",
        "connector_call",
        {"transport": "mcp", "decision": "allow", "arguments": {"q": "x" * 3000}},
    )
    data = await _read(store, "connector_call")
    assert set(data["arguments"]) == {"sha256", "chars"}
    assert data["transport"] == "mcp"


async def test_long_plain_string_digested() -> None:
    """控制面记录超过 256 字的字符串换成摘要，256 字原样。"""
    log, store = _make()
    principal = system_principal("acme", "t")
    await log.control(principal, "acme", "k_long", {"note": "字" * 300})
    await log.control(principal, "acme", "k_edge", {"note": "字" * 256})
    assert set((await _read(store, "k_long"))["note"]) == {"sha256", "chars"}
    assert (await _read(store, "k_edge"))["note"] == "字" * 256


async def test_control_result_untouched() -> None:
    """控制面的 result 是平台状态，不是外部内容。"""
    log, store = _make()
    principal = system_principal("acme", "t")
    await log.control(principal, "acme", "identity_reconciled", {"result": "failed"})
    assert (await _read(store, "identity_reconciled"))["result"] == "failed"


async def test_nested_content_keys() -> None:
    """嵌套的内容键也换成摘要。"""
    log, store = _make()
    await _engine(log, "x", {"call": {"output": "短"}, "items": [{"result": "r"}]})
    data = await _read(store, "x")
    assert set(data["call"]["output"]) == {"sha256", "chars"}
    assert set(data["items"][0]["result"]) == {"sha256", "chars"}


async def test_conversation_kept() -> None:
    """对话文本与引用原样保留。"""
    log, store = _make()
    text = "话" * 3000
    cites = [{"url": "u", "snippet": "s"}]
    await _engine(log, "message_sent", {"text": text})
    await _engine(log, "turn_text", {"text": text})
    await _engine(log, "assistant_citations", {"citations": cites})
    assert (await _read(store, "message_sent"))["text"] == text
    assert (await _read(store, "turn_text"))["text"] == text
    assert (await _read(store, "assistant_citations"))["citations"] == cites


async def test_short_fields_untouched() -> None:
    """短字段原样。"""
    log, store = _make()
    d = {"decision": "allow", "transport": "mcp", "tokens": 12}
    await _engine(log, "y", d)
    assert await _read(store, "y") == d


async def test_turn_suspended_sanitize_only() -> None:
    """turn_suspended 是旧路径的运行状态，只做 sanitize。"""
    log, store = _make()
    d = {"pending": [{"detail": {"args": "a" * 1000}}]}
    await _engine(log, "turn_suspended", d)
    assert (await _read(store, "turn_suspended"))["pending"][0]["detail"]["args"] == "a" * 1000


async def test_long_sensitive_string_redacted_not_digested() -> None:
    """敏感键下的长字符串是 [已脱敏]，不是凭据的摘要。"""
    log, store = _make()
    await _engine(log, "e1", {"api_key": "k" * 300})
    await log.control(system_principal("acme", "t"), "acme", "c1", {"api_key": "k" * 300})
    await log.login("acme", "l1", {"password": "p" * 300}, user_id=None)
    for kind in ("e1", "c1"):
        assert (await _read(store, kind))["api_key"] == "[已脱敏]"
    assert (await _read(store, "l1"))["password"] == "[已脱敏]"


async def test_sensitive_inside_content_key_redacted_before_digest() -> None:
    """内容键里的敏感键先脱敏再算摘要；非字符串内容也只留摘要。"""
    log, store = _make()
    await _engine(log, "e2", {"arguments": {"token": "t" * 50, "q": "x"}, "output": [1, 2]})
    data = await _read(store, "e2")
    redacted = digest({"token": "[已脱敏]", "q": "x"})
    assert data["arguments"] == redacted
    assert data["arguments"] != digest({"token": "t" * 50, "q": "x"})
    assert data["output"] == digest([1, 2])


def test_container_under_sensitive_key_redacted() -> None:
    """敏感键下的列表与字典（含字符串）整个脱敏，不算摘要。"""
    out = for_record("tool_call_completed", {"token": ["x" * 300], "api_key": {"a": "b"}},
                     source="engine")
    assert out == {"token": "[已脱敏]", "api_key": "[已脱敏]"}


def test_reduce_depth_capped() -> None:
    """极深嵌套不会无限递归：超过深度上限的部分换成摘要。"""
    deep: Any = "x"
    for _ in range(50):
        deep = {"k": deep}
    out = for_record("tool_call_completed", {"data": deep}, source="engine")
    assert len(json.dumps(out)) < 400  # 深处被整体换成摘要或截断记号，没有一路展开 50 层
