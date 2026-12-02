"""包目录名册 ``PackageRoster``：名片、解析成可运行的包、入口技能与坏包报错。"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from server.contexts.workshop.adapters.roster import PackageRoster
from server.kernel.errors import NotFoundError, PackageInvalidError

ROOT = Path(__file__).resolve().parents[3]
ARTISANS = ROOT / "plugins" / "artisans"


def test_roster_infos() -> None:
    """三位匠人按 id 排序，收什么交什么与表一致，版本取清单。"""
    infos = PackageRoster(ARTISANS).artisans()
    assert [i.id for i in infos] == ["document", "report", "sheet"]
    by_id = {i.id: i for i in infos}
    assert by_id["document"].produces == ("docx", "md")
    assert by_id["sheet"].produces == ("xlsx", "png")
    assert by_id["report"].produces == ("docx", "html")
    assert by_id["document"].accepts == ("text", "docx", "pdf", "md")
    assert by_id["sheet"].accepts == ("text", "csv", "xlsx")
    assert by_id["report"].accepts == ("text", "docx", "xlsx", "png", "md")
    for info in infos:
        assert info.name and info.specialty
        assert info.version == "1.0.0"


def test_package_resolves() -> None:
    """``package`` 给出可运行的包：目录、技能目录、登记记录。"""
    roster = PackageRoster(ARTISANS)
    package = roster.package("sheet")
    assert package.root == ARTISANS / "sheet"
    assert package.skills_dir.is_dir()
    record = package.record
    assert record.tenant_id == "xuanpu"
    assert record.name == package.manifest.name
    assert record.version == "1.0.0"
    assert record.location == "builtin:artisans/sheet"
    assert record.published_by == "xuanpu"
    assert record.published_at == 0.0
    assert record.digest.startswith("sha256:") and len(record.digest) == len("sha256:") + 64
    assert record.manifest_yaml == (ARTISANS / "sheet" / "xuanpu.yaml").read_text(
        encoding="utf-8")
    assert roster.entry_skill("sheet") == "sheet-artisan"


def test_digest_tracks_content(tmp_path: Path) -> None:
    """目录内容一变，摘要就变；内容不变，摘要不变。"""
    shutil.copytree(ARTISANS / "document", tmp_path / "document")
    roster = PackageRoster(tmp_path)
    first = roster.package("document").record.digest
    assert PackageRoster(tmp_path).package("document").record.digest == first
    (tmp_path / "document" / "skills" / "doc-diff" / "SKILL.md").write_text(
        "---\nname: doc-diff\ndescription: 改过\nversion: 1.0.0\ntype: atomic\n---\n\n改过\n",
        encoding="utf-8")
    assert PackageRoster(tmp_path).package("document").record.digest != first


def test_unknown_artisan() -> None:
    """不在名册里的匠人报找不到。"""
    roster = PackageRoster(ARTISANS)
    with pytest.raises(NotFoundError):
        roster.package("slides")
    with pytest.raises(NotFoundError):
        roster.entry_skill("../sheet")


def test_invalid_manifest_raises(tmp_path: Path) -> None:
    """清单不过规范校验时抛 ``PackageInvalidError``，不跳过这位匠人。"""
    shutil.copytree(ARTISANS / "sheet", tmp_path / "sheet")
    (tmp_path / "sheet" / "xuanpu.yaml").write_text("apiVersion: xuanpu/v1\n", encoding="utf-8")
    roster = PackageRoster(tmp_path)
    with pytest.raises(PackageInvalidError):
        roster.package("sheet")
    with pytest.raises(PackageInvalidError):
        roster.artisans()


def test_artisan_yaml_id_must_match_dir(tmp_path: Path) -> None:
    """``artisan.yaml`` 的 id 必须等于目录名。"""
    shutil.copytree(ARTISANS / "report", tmp_path / "report")
    path = tmp_path / "report" / "artisan.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("id: report", "id: other"),
                    encoding="utf-8")
    with pytest.raises(PackageInvalidError):
        PackageRoster(tmp_path).artisans()


def test_artisan_yaml_unknown_kind(tmp_path: Path) -> None:
    """``produces`` 只能是工坊认得的成果种类。"""
    shutil.copytree(ARTISANS / "report", tmp_path / "report")
    path = tmp_path / "report" / "artisan.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("- html", "- pptx"),
                    encoding="utf-8")
    with pytest.raises(PackageInvalidError):
        PackageRoster(tmp_path).artisans()


def test_missing_artisan_yaml(tmp_path: Path) -> None:
    """包里少了 ``artisan.yaml`` 报包不合规，不悄悄跳过。"""
    shutil.copytree(ARTISANS / "document", tmp_path / "document")
    (tmp_path / "document" / "artisan.yaml").unlink()
    with pytest.raises(PackageInvalidError):
        PackageRoster(tmp_path).artisans()


def test_missing_root(tmp_path: Path) -> None:
    """名册目录不存在时报错。"""
    with pytest.raises(NotFoundError):
        PackageRoster(tmp_path / "nope").artisans()


def test_network_enabled_package_rejected(tmp_path: Path) -> None:
    """清单打开了沙盒网络：匠人一律断网，这个包不合规。"""
    shutil.copytree(ARTISANS / "sheet", tmp_path / "sheet")
    path = tmp_path / "sheet" / "xuanpu.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("network: false", "network: true"),
                    encoding="utf-8")
    with pytest.raises(PackageInvalidError, match="网络"):
        PackageRoster(tmp_path).artisans()
