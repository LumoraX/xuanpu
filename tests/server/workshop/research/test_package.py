"""调研匠人包（N7 设计稿第 5.2 节）：名册读得到、段开关、出处自检脚本。"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import TYPE_CHECKING

from server.composition.workshop import ARTISANS_DIR
from server.contexts.workshop.adapters.roster import PackageRoster

if TYPE_CHECKING:
    from pathlib import Path

SCRIPT = ARTISANS_DIR / "researcher" / "skills" / "source-notes" / "scripts" / "check_sources.py"
GOOD_REPORT = "# 结论\n营收 12.3 亿\n# 发现\n- 2025 年营收 12.3 亿 [1]\n# 出处\n[1] https://a.example/ir\n"
FINDINGS = {"version": 1, "question": "营收", "not_found": [],
            "findings": [{"statement": "营收 12.3 亿", "value_key": None, "url": "https://a.example/ir",
                          "host": "a.example", "title": "IR", "fetched_at": "2026-12-03T08:00:00+00:00",
                          "trust": "external"}]}


def test_roster_on_has_four_with_researcher_tools() -> None:
    """段生效：四位，调研匠人带两件联网工具、交 json；段不生效：三位，与第一版相同。"""
    on = {a.id: a for a in PackageRoster(ARTISANS_DIR, research=True).artisans()}
    assert sorted(on) == ["document", "report", "researcher", "sheet"]
    researcher = on["researcher"]
    assert researcher.tools == ("web_search", "web_read") and "json" in researcher.produces
    roster = PackageRoster(ARTISANS_DIR, research=True)
    assert roster.package("researcher").manifest.spec.policy.sandbox.network is False
    assert roster.entry_skill("researcher") == "researcher-artisan"
    assert [a.id for a in PackageRoster(ARTISANS_DIR).artisans()] == ["document", "report", "sheet"]


def _check(tmp_path: Path, report: str, findings: dict[str, object]) -> tuple[int, dict[str, object]]:
    """跑自检脚本。"""
    (tmp_path / "r.md").write_text(report, encoding="utf-8")
    (tmp_path / "f.json").write_text(json.dumps(findings, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run([sys.executable, "-I", str(SCRIPT), str(tmp_path / "r.md"),
                           str(tmp_path / "f.json")], capture_output=True, text=True, check=False)
    return done.returncode, json.loads(done.stdout)


def test_check_sources_script(tmp_path: Path) -> None:
    """合格的报告退出 0；缺出处标号、host 不符的退出 1 并列出问题。"""
    assert _check(tmp_path, GOOD_REPORT, FINDINGS) == (0, {"ok": True, "problems": []})
    bad = GOOD_REPORT.replace("[1] https://a.example/ir", "")
    item = {**FINDINGS["findings"][0], "host": "b.example"}  # type: ignore[index]
    code, out = _check(tmp_path, bad, {**FINDINGS, "findings": [item]})
    assert code == 1 and len(out["problems"]) == 2  # type: ignore[arg-type]
