"""L0 内核切流人工批准测试：没批准、批准对不上、没配门禁都拒绝，账本不变（设计稿验收第 7 条）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from warden import l3_blue_green_release
from warden.approval import ApprovalError, HumanApproval, candidate_digest
from warden.l3_blue_green_release import KernelReleaseLedger
from warden.supervisor import L0Policy, L0PromotionOutcome, L0Supervisor

if TYPE_CHECKING:
    from pathlib import Path

_PLATFORM = "aaaa1111bbbb"
_KERNEL = "kkkk1111cccc"
_MIGRATION = 40


def _approval(
    *,
    platform_commit: str = _PLATFORM,
    kernel_commit: str = _KERNEL,
    migration_version: int = _MIGRATION,
) -> HumanApproval:
    """按给定候选版本构造一份人工批准。"""
    return HumanApproval(
        approver="ops-alice",
        candidate_digest=candidate_digest(platform_commit, kernel_commit, migration_version),
        approved_at=datetime.now(UTC),
    )


def _supervisor(ledger_path: Path) -> L0Supervisor:
    """构造观察窗不等待的 L0 监护器。"""
    return L0Supervisor(ledger_path, policy=L0Policy(watchdog_checks=2, watchdog_interval_seconds=0.0))


def _promote(sup: L0Supervisor, **overrides: Any) -> L0PromotionOutcome:
    """以默认候选版本调用 promote_with_watchdog，可覆盖任意参数。"""
    kwargs: dict[str, Any] = {
        "platform_commit": _PLATFORM,
        "kernel_commit": _KERNEL,
        "migration_version": _MIGRATION,
        "changed_files": ["server/kernel/plugins/host.py"],
        "gate_runner": lambda: [],
        "shadow_health_url": "http://127.0.0.1:18081/healthz",
        "health_probe": lambda _url: True,
        "approval": _approval(),
    }
    kwargs.update(overrides)
    return sup.promote_with_watchdog(**kwargs)


def test_promote_without_approval_rejected_ledger_unchanged(tmp_path: Path) -> None:
    """不带批准：拒绝切流，账本文件不生成。"""
    ledger_path = tmp_path / "l3_ledger.json"
    out = _promote(_supervisor(ledger_path), approval=None)
    assert out.promoted is False
    assert "内核切流需要人工批准" in out.reason
    assert not ledger_path.exists()


def test_promote_with_mismatched_digest_rejected(tmp_path: Path) -> None:
    """批准的是另一个候选版本：拒绝切流，已有账本逐字节不变。"""
    ledger_path = tmp_path / "l3_ledger.json"
    sup = _supervisor(ledger_path)
    first = _promote(sup)
    assert first.promoted is True
    before = ledger_path.read_bytes()

    wrong = _approval(platform_commit="ffff9999eeee", migration_version=41)
    out = _promote(sup, platform_commit="dddd2222eeee", migration_version=41, approval=wrong)
    assert out.promoted is False
    assert "批准与候选版本对不上" in out.reason
    assert ledger_path.read_bytes() == before


def test_promote_without_gate_runner_rejected(tmp_path: Path) -> None:
    """没配门禁：失败即关，不当作没有错误。"""
    ledger_path = tmp_path / "l3_ledger.json"
    out = _promote(_supervisor(ledger_path), gate_runner=None)
    assert out.promoted is False
    assert "没有配置门禁" in out.reason
    assert not ledger_path.exists()


def test_promote_with_matching_approval_records_approver(tmp_path: Path) -> None:
    """门禁通过且批准摘要对得上：切流成功，节点记下批准人。"""
    ledger_path = tmp_path / "l3_ledger.json"
    out = _promote(_supervisor(ledger_path))
    assert out.promoted is True
    active = KernelReleaseLedger(ledger_path).active()
    assert active is not None
    assert active.approved_by == "ops-alice"


def test_ledger_promote_requires_approval_directly(tmp_path: Path) -> None:
    """直接调账本 promote 也绕不过批准。"""
    ledger_path = tmp_path / "l3_ledger.json"
    ledger = KernelReleaseLedger(ledger_path)
    with pytest.raises(ApprovalError, match="内核切流需要人工批准"):
        ledger.promote(
            platform_commit=_PLATFORM,
            kernel_commit=_KERNEL,
            migration_version=_MIGRATION,
            approval=None,
        )
    assert not ledger_path.exists()


def test_ledger_promote_rejects_mismatched_digest_directly(tmp_path: Path) -> None:
    """直接调账本 promote，批准摘要对不上也拒绝，已有账本逐字节不变。"""
    ledger_path = tmp_path / "l3_ledger.json"
    ledger = KernelReleaseLedger(ledger_path)
    ledger.promote(
        platform_commit=_PLATFORM, kernel_commit=_KERNEL, migration_version=_MIGRATION,
        approval=_approval(),
    )
    before = ledger_path.read_bytes()
    with pytest.raises(ApprovalError, match="对不上"):
        ledger.promote(
            platform_commit="ffff9999eeee", kernel_commit=_KERNEL, migration_version=_MIGRATION + 1,
            approval=_approval(),
        )
    assert ledger_path.read_bytes() == before


def test_cli_promote_blank_approver_refused_before_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """批准人为空白时在要确认码之前就拒绝，账本不动。"""
    monkeypatch.setattr(l3_blue_green_release, "_git_rev", _fake_git_rev)
    ledger_path = tmp_path / "l3_ledger.json"

    def _never(prompt: str) -> str:
        raise AssertionError(f"不该要确认码：{prompt}")

    code = l3_blue_green_release.main(
        ["--ledger", str(ledger_path), "promote", "--migration", str(_MIGRATION), "--approved-by", "  "],
        input_fn=_never,
    )
    assert code == 2
    assert not ledger_path.exists()


def test_old_ledger_without_approved_by_still_loads(tmp_path: Path) -> None:
    """旧账本节点没有 approved_by 字段，照常读出为 None。"""
    ledger_path = tmp_path / "l3_ledger.json"
    ledger_path.write_text(
        '[{"release_id": "krel_old", "generation": 1, "slot": "blue", '
        '"platform_commit": "aaaa1111", "kernel_commit": "kkkk1111", "migration_version": 39, '
        '"state": "active", "created_at": "2026-01-01T00:00:00+00:00"}]',
        encoding="utf-8",
    )
    active = KernelReleaseLedger(ledger_path).active()
    assert active is not None and active.approved_by is None


def _fake_git_rev(repo: Path) -> str:
    """按仓库目录名返回固定提交号，替代真实 git。"""
    return _KERNEL if repo.name == "taifeng" else _PLATFORM


def test_cli_promote_requires_approved_by(tmp_path: Path) -> None:
    """命令行 promote 不带 --approved-by：argparse 直接拒绝。"""
    ledger_path = tmp_path / "l3_ledger.json"
    with pytest.raises(SystemExit):
        l3_blue_green_release.main(["--ledger", str(ledger_path), "promote", "--migration", "40"])
    assert not ledger_path.exists()


def test_cli_promote_wrong_confirmation_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """确认码输错：返回 2，账本不生成。"""
    monkeypatch.setattr(l3_blue_green_release, "_git_rev", _fake_git_rev)
    ledger_path = tmp_path / "l3_ledger.json"
    code = l3_blue_green_release.main(
        ["--ledger", str(ledger_path), "promote", "--migration", "40", "--approved-by", "ops-alice"],
        input_fn=lambda _prompt: "00000000",
    )
    assert code == 2
    assert "确认码不符，未切流" in capsys.readouterr().out
    assert not ledger_path.exists()


def test_cli_promote_right_confirmation_promotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """确认码为候选摘要前 8 位：切流成功，节点记下批准人。"""
    monkeypatch.setattr(l3_blue_green_release, "_git_rev", _fake_git_rev)
    ledger_path = tmp_path / "l3_ledger.json"
    digest = candidate_digest(_PLATFORM, _KERNEL, _MIGRATION)
    prompts: list[str] = []

    def _answer(prompt: str) -> str:
        prompts.append(prompt)
        return digest[:8]

    code = l3_blue_green_release.main(
        ["--ledger", str(ledger_path), "promote", "--migration", "40", "--approved-by", "ops-alice"],
        input_fn=_answer,
    )
    assert code == 0
    assert digest in capsys.readouterr().out
    assert len(prompts) == 1
    active = KernelReleaseLedger(ledger_path).active()
    assert active is not None and active.approved_by == "ops-alice"
