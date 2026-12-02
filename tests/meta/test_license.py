"""许可证与法律材料的元测试：LICENSE、NOTICE、pyproject 元数据与隐私政策草稿。"""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(rel: str) -> str:
    """读取仓库内的文本文件。"""
    return (ROOT / rel).read_text(encoding="utf-8")


def test_license_has_apache_text_and_additional_terms() -> None:
    """LICENSE 含 Apache 2.0 全文与两条附加条款，条款正文不带「待律师审」。"""
    text = _read("LICENSE")
    for needle in (
        "Apache License",
        "Version 2.0, January 2004",
        "END OF TERMS AND CONDITIONS",
        "Additional Terms",
        "Marks.",
        "Hosted service.",
        "Copyright 2026 LumoraX",
    ):
        assert needle in text
    assert "待律师审" not in text


def test_notice_exists_and_flags_lawyer_review() -> None:
    """NOTICE 存在，写明附加条款待律师审，并交代第三方许可。"""
    text = _read("NOTICE")
    assert "待律师审" in text
    assert "Apache-2.0" in text
    assert "SIL OFL 1.1" in text


def test_pyproject_license_metadata() -> None:
    """pyproject 的许可证元数据指向 LicenseRef-Xuanpu 与两个许可证文件。"""
    project = tomllib.loads(_read("pyproject.toml"))["project"]
    assert project["license"] == "LicenseRef-Xuanpu"
    requires = tomllib.loads(_read("pyproject.toml"))["build-system"]["requires"]
    assert "hatchling>=1.27" in requires  # PEP 639 需要
    assert project["license-files"] == ["LICENSE", "NOTICE"]


def test_privacy_policy_has_limited_use_disclosure() -> None:
    """隐私政策是草稿，且含 Google 有限使用披露。"""
    text = _read("deploy/legal/privacy.md")
    assert "Limited Use" in text
    assert "草稿，待律师审" in text
    assert "草稿，待律师审" in _read("deploy/legal/terms.md")
