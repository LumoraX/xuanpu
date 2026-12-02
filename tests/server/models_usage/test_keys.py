"""密钥与供应商配置测试：脱敏、隔离、撤回、删除、本地模型。"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from server.kernel.errors import InvalidRequestError, SecretMissingError
from server.kernel.models.keys import (
    KEY_NAME,
    PREV_KEY_NAME,
    UsageExportable,
    key_digest,
    key_hint,
)
from server.kernel.models.ports import ModelNotConfigured
from server.kernel.models.providers import load_presets, provider_config
from tests.fakes.scope import scope_for

A = scope_for("own_a")
B = scope_for("own_b")
PRESETS = load_presets()


def _openai(**models: str):  # type: ignore[no-untyped-def]
    """OpenAI 预设配置。"""
    return provider_config("openai", base_url=None, models=models or None, presets=PRESETS)


def test_key_hint_shapes() -> None:
    """提示的形状。"""
    assert key_hint("sk-proj-abcdef1234") == "sk-…1234"
    assert key_hint("abcdefghij1234") == "abc…1234"
    assert key_hint("short12") == "…12"


async def test_save_then_info_shows_only_hint(settings, storage) -> None:  # type: ignore[no-untyped-def]
    """info 只有提示；文档里没有密钥明文。"""
    await settings.save(A, _openai(), "sk-proj-abcdef1234")
    info = await settings.info(A, supports_web_search=lambda _k: True)
    assert info.configured and info.key_hint == "sk-…1234" and info.provider == "openai"
    assert set(info.models) == {"fast", "balanced", "deep"}
    doc = await storage.documents.get(A, "models.provider", "current")
    assert "abcdef1234" not in json.dumps(doc.body)  # type: ignore[union-attr]


async def test_unconfigured_info(settings) -> None:  # type: ignore[no-untyped-def]
    """没配时 configured=False。"""
    info = await settings.info(A, supports_web_search=lambda _k: True)
    assert not info.configured and info.models == {}


async def test_owner_isolation_of_keys(settings, vault) -> None:  # type: ignore[no-untyped-def]
    """两位主人各用各的密钥，保管库租户就是主人。"""
    await settings.save(A, _openai(), "sk-aaaa-11111111")
    await settings.save(B, _openai(), "sk-bbbb-22222222")
    sa, sb = await settings.current(A), await settings.current(B)
    assert await settings.api_key(A, sa) == "sk-aaaa-11111111"  # type: ignore[arg-type]
    assert await settings.api_key(B, sb) == "sk-bbbb-22222222"  # type: ignore[arg-type]
    assert await vault.get("own_a", KEY_NAME) == "sk-aaaa-11111111"


async def test_restore_previous_and_first_time(settings, vault, storage) -> None:  # type: ignore[no-untyped-def]
    """第一次保存可撤回到没配；有旧配置时撤回旧密钥与旧模型。"""
    token = await settings.save(A, _openai(), "sk-one-11111111")
    assert await settings.restore(A, token) is True
    assert await settings.current(A) is None
    assert await storage.documents.get(A, "models.provider_prev", "previous") is None
    assert await vault.names("own_a") == []

    await settings.save(A, _openai(balanced="gpt-old"), "sk-one-11111111")
    token = await settings.save(A, _openai(balanced="gpt-new"), "sk-two-22222222")
    assert PREV_KEY_NAME in await vault.names("own_a")
    assert await settings.restore(A, token) is True
    cur = await settings.current(A)
    assert cur is not None and cur.models["balanced"] == "gpt-old"
    assert await settings.api_key(A, cur) == "sk-one-11111111"
    assert PREV_KEY_NAME not in await vault.names("own_a")


async def test_stale_restore_refused(settings) -> None:  # type: ignore[no-untyped-def]
    """旧令牌撤回被拒，当前密钥不变。"""
    t1 = await settings.save(A, _openai(), "sk-one-11111111")
    await settings.save(A, _openai(), "sk-two-22222222")
    assert await settings.restore(A, t1) is False
    cur = await settings.current(A)
    assert await settings.api_key(A, cur) == "sk-two-22222222"  # type: ignore[arg-type]


async def test_remove_deletes_both_keys(settings, vault, storage) -> None:  # type: ignore[no-untyped-def]
    """remove 删光，事件里有 KeyRemoved。"""
    await settings.save(A, _openai(), "sk-one-11111111")
    await settings.save(A, _openai(), "sk-two-22222222")
    assert await settings.remove(A) is True
    names = await vault.names("own_a")
    assert KEY_NAME not in names and PREV_KEY_NAME not in names
    assert await settings.current(A) is None
    assert await settings.remove(A) is False
    assert await storage.read(A, types=["models.KeyRemoved"])


async def test_purge_after_undo_window(settings, vault, clock) -> None:  # type: ignore[no-untyped-def]
    """撤回窗口过后清掉上一把密钥。"""
    await settings.save(A, _openai(), "sk-one-11111111")
    await settings.save(A, _openai(), "sk-two-22222222")
    await settings.purge_expired(A)
    assert PREV_KEY_NAME in await vault.names("own_a")
    await clock.advance(timedelta(days=30, seconds=1).total_seconds())
    await settings.purge_expired(A)
    assert PREV_KEY_NAME not in await vault.names("own_a")
    assert KEY_NAME in await vault.names("own_a")


async def test_local_model_without_key(settings, vault) -> None:  # type: ignore[no-untyped-def]
    """本地模型不需要密钥。"""
    cfg = provider_config("openai_compatible", base_url="http://127.0.0.1:11434/v1",
                          models={"balanced": "llama3"}, presets=PRESETS)
    await settings.save(A, cfg, None)
    cur = await settings.current(A)
    assert cur is not None and cur.key_state == "none"
    assert await settings.api_key(A, cur) == ""
    assert KEY_NAME not in await vault.names("own_a")


async def test_set_models_and_rejected(settings) -> None:  # type: ignore[no-untyped-def]
    """改档位模型、标记密钥被拒。"""
    with pytest.raises(ModelNotConfigured):
        await settings.set_models(A, {"fast": "x"})
    await settings.save(A, _openai(), "sk-one-11111111")
    with pytest.raises(InvalidRequestError):
        await settings.set_models(A, {"huge": "x"})
    old = await settings.set_models(A, {"fast": "gpt-tiny"})
    assert old["fast"] != "gpt-tiny"
    await settings.mark_rejected(A)
    cur = await settings.current(A)
    assert cur is not None and cur.models["fast"] == "gpt-tiny" and cur.key_state == "rejected"


async def test_vault_failure_leaves_no_half_state(settings, vault, storage) -> None:  # type: ignore[no-untyped-def]
    """保管库写失败时文档、两把密钥与上一份文档都原样，事件日志有补偿事件。"""
    await settings.save(A, _openai(balanced="gpt-a"), "sk-one-11111111")
    await settings.save(A, _openai(balanced="gpt-b"), "sk-two-22222222")
    prev_before = await storage.documents.get(A, "models.provider_prev", "previous")
    real = vault.put
    failed = []

    async def boom(tenant_id, name, value, *, actor):  # type: ignore[no-untyped-def]
        if name == KEY_NAME and not failed:
            failed.append(1)
            raise RuntimeError("vault down")
        await real(tenant_id, name, value, actor=actor)

    vault.put = boom  # type: ignore[method-assign]
    n_before = len(await storage.read(A, types=["models.ProviderChanged"]))
    with pytest.raises(RuntimeError):
        await settings.save(A, _openai(balanced="gpt-c"), "sk-three-3333333")
    cur = await settings.current(A)
    assert cur is not None and cur.key_hint == "sk-…2222" and cur.models["balanced"] == "gpt-b"
    assert await vault.get("own_a", KEY_NAME) == "sk-two-22222222"
    assert await vault.get("own_a", PREV_KEY_NAME) == "sk-one-11111111"
    prev_after = await storage.documents.get(A, "models.provider_prev", "previous")
    assert prev_after is not None and prev_before is not None
    assert prev_after.body == prev_before.body
    events = await storage.read(A, types=["models.ProviderChanged"])
    assert len(events) == n_before + 2  # 失败那次一条，补偿一条
    assert events[-1].payload["models"]["balanced"] == "gpt-b"


async def test_sustained_vault_outage_still_rolls_back_documents(  # type: ignore[no-untyped-def]
        settings, vault, storage) -> None:
    """保管库持续故障（回退也失败）时，文档仍回到旧的，原异常带备注。"""
    await settings.save(A, _openai(balanced="gpt-a"), "sk-one-11111111")
    old = await storage.documents.get(A, "models.provider", "current")

    async def down(*_a, **_k):  # type: ignore[no-untyped-def]
        raise RuntimeError("vault down")

    vault.put = down  # type: ignore[method-assign]
    vault.delete = down  # type: ignore[method-assign]
    with pytest.raises(RuntimeError) as info:
        await settings.save(A, _openai(balanced="gpt-z"), "sk-two-22222222")
    cur = await storage.documents.get(A, "models.provider", "current")
    assert cur is not None and old is not None and cur.body == old.body
    assert any("保管库回退失败" in n for n in info.value.__notes__)
    assert "sk-two" not in str(info.value)


async def test_failed_first_save_compensates_with_key_removed(  # type: ignore[no-untyped-def]
        settings, vault, storage) -> None:
    """第一次保存保管库失败：回到没配，补偿事件是 KeyRemoved。"""
    async def down(*_a, **_k):  # type: ignore[no-untyped-def]
        raise RuntimeError("vault down")

    vault.put = down  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await settings.save(A, _openai(), "sk-one-11111111")
    assert await settings.current(A) is None
    assert await storage.documents.get(A, "models.provider_prev", "previous") is None
    assert await storage.read(A, types=["models.KeyRemoved"])


async def test_erase_removes_vault_entries(settings, vault) -> None:  # type: ignore[no-untyped-def]
    """erase 删两个名字。"""
    await settings.save(A, _openai(), "sk-one-11111111")
    await settings.save(A, _openai(), "sk-two-22222222")
    exp = UsageExportable(lambda: vault)
    await exp.erase(A)
    assert await vault.names("own_a") == []
    with pytest.raises(SecretMissingError):
        await vault.get("own_a", KEY_NAME)


async def test_purge_keeps_current_and_newer_previous(settings, vault, storage, clock) -> None:  # type: ignore[no-untyped-def]
    """清理只删过期的那一份上一配置：不改当前文档；上一配置已被更新的保存换掉时不删。"""
    await settings.save(A, _openai(), "sk-one-11111111")
    await settings.save(A, _openai(), "sk-two-22222222")
    current = await storage.documents.get(A, "models.provider", "current")
    await clock.advance(timedelta(days=30, seconds=1).total_seconds())
    await settings.purge_expired(A)
    after = await storage.documents.get(A, "models.provider", "current")
    assert after.version == current.version
    assert await storage.documents.get(A, "models.provider_prev", "previous") is None

    await settings.save(A, _openai(), "sk-three-3333333")
    await settings.purge_expired(A)
    assert PREV_KEY_NAME in await vault.names("own_a")


async def test_key_digest_in_document(settings, storage) -> None:  # type: ignore[no-untyped-def]
    """文档里存密钥的 sha256 指纹（不是密钥）；本地模型为空串。"""
    await settings.save(A, _openai(), "sk-proj-abcdef1234")
    doc = await storage.documents.get(A, "models.provider", "current")
    assert doc.body["key_digest"] == key_digest("sk-proj-abcdef1234")
    assert len(doc.body["key_digest"]) == 64 and "abcdef1234" not in doc.body["key_digest"]
    local = provider_config("openai_compatible", base_url="http://127.0.0.1:11434/v1",
                            models={"balanced": "llama3"}, presets=PRESETS)
    await settings.save(A, local, None)
    doc = await storage.documents.get(A, "models.provider", "current")
    assert doc.body["key_digest"] == ""
