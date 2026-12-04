"""署名（N1 稿第 5.4 节；验收 #8）：依据 × 三种对外名义 × 中英，共 18 例逐字照表。"""

from __future__ import annotations

import pytest

from server.contexts.outbound.domain.signature import (
    DEFAULT_OUTWARD_MODE,
    OUTWARD_MODES,
    sign_as,
    signature_text,
)

NAME = "陈明"

# （依据，对外名义）→ 署名身份；逐字照稿第 5.4 节的表
TABLE = {
    ("owner_said", "owner_confirmed_as_owner;grant_as_butler"): "owner",
    ("owner_said", "always_as_owner"): "owner",
    ("owner_said", "always_as_butler"): "butler",
    ("grant", "owner_confirmed_as_owner;grant_as_butler"): "butler",
    ("grant", "always_as_owner"): "owner",
    ("grant", "always_as_butler"): "butler",
    ("silence_rule", "owner_confirmed_as_owner;grant_as_butler"): "butler_unconfirmed",
    ("silence_rule", "always_as_owner"): "butler_unconfirmed",
    ("silence_rule", "always_as_butler"): "butler_unconfirmed",
}

# 署名身份 × 语言 → 逐字的文案
TEXT = {
    ("owner", "zh"): "",
    ("owner", "en"): "",
    ("butler", "zh"): "——陈明的管家",
    ("butler", "en"): "— 陈明's butler",
    ("butler_unconfirmed", "zh"): "（陈明的管家代发，陈明还没有确认）",
    ("butler_unconfirmed", "en"): "(Sent by 陈明's butler; 陈明 hasn't confirmed yet)",
}

CASES = [(basis, mode, locale) for (basis, mode) in TABLE for locale in ("zh", "en")]


def test_eighteen_cases() -> None:
    """三种依据 × 三种名义 × 两种语言恰好 18 例，三种名义就是管家魂里的那三种。"""
    assert len(CASES) == 18
    assert set(OUTWARD_MODES) == {m for _, m in TABLE}
    assert DEFAULT_OUTWARD_MODE == "owner_confirmed_as_owner;grant_as_butler"


@pytest.mark.parametrize(("basis", "mode", "locale"), CASES)
def test_signature_table(basis: str, mode: str, locale: str) -> None:
    """每一例的署名身份与文案逐字等于稿第 5.4 节。"""
    signed = sign_as(basis, mode)  # type: ignore[arg-type]
    assert signed == TABLE[(basis, mode)]
    assert signature_text(signed, locale=locale, name=NAME) == TEXT[(signed, locale)]  # type: ignore[arg-type]


@pytest.mark.parametrize("mode", OUTWARD_MODES)
def test_silence_rule_always_unconfirmed(mode: str) -> None:
    """久不回办的，三种设置都署「主人还没确认」（裁定 N3-5）。"""
    assert sign_as("silence_rule", mode) == "butler_unconfirmed"  # type: ignore[arg-type]


def test_basis_none_raises() -> None:
    """没有依据不猜：抛错（稿第 8 节第 4 条）。"""
    with pytest.raises(ValueError, match="依据"):
        sign_as(None, DEFAULT_OUTWARD_MODE)


def test_unknown_mode_raises() -> None:
    """不认识的对外名义也不猜。"""
    with pytest.raises(ValueError, match="对外名义"):
        sign_as("owner_said", "as_whoever")  # type: ignore[arg-type]
