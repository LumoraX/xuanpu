"""第三版 K2 演练端到端测试：L0 不可变裁判全链路发版门禁、不可变报告哈希审批与蓝绿熔断回滚。"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from warden.approval import HumanApproval, candidate_digest
from warden.golden_evals import (
    EvalMetricsSnapshot,
    V2EvalSuiteGateRunner,
    V2EvalThresholds,
)
from warden.l3_blue_green_release import KernelReleaseLedger
from warden.migration_linter import lint_migration_directory
from warden.release_report import verify_release_report_sha256
from warden.shadow_replay import ShadowReplayGateRunner, ShadowTurnObservation
from warden.supervisor import L0Policy, L0Supervisor
from warden.worktree_evolve import (
    SlotEndpoints,
    create_isolated_worktree,
    evolve_kernel_from_worktree,
    remove_isolated_worktree,
)

if TYPE_CHECKING:
    from collections.abc import Callable

REPO_ROOT = Path(__file__).resolve().parents[3]


class _DeterministicShadowClient:
    """离线确定性影子回放桩。"""

    def __init__(self, fn: Callable[[str, int, str], ShadowTurnObservation]) -> None:
        """保存单轮观测生成函数。"""
        self._fn = fn

    def replay_turn(
        self, trajectory_id: str, turn_index: int, owner_text: str,
    ) -> ShadowTurnObservation:
        """返回模拟单轮行为观测。"""
        return self._fn(trajectory_id, turn_index, owner_text)


def _approve(
    platform_commit: str,
    kernel_commit: str,
    migration_version: int,
    *,
    report_sha256: str | None = None,
) -> HumanApproval:
    """按候选提交与随版评测报告哈希签发人工批准。"""
    return HumanApproval(
        approver="release-commander",
        candidate_digest=candidate_digest(
            platform_commit, kernel_commit, migration_version, report_sha256=report_sha256,
        ),
        approved_at=datetime.now(UTC),
        report_sha256=report_sha256,
    )


def _init_sample_repo(repo: Path) -> None:
    """初始化带 ``warden/`` 与只扩 SQL 迁移的演练 Git 仓库。"""
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Warden Drill"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "drill@xuanpu.test"], check=True)

    (repo / "warden").mkdir()
    (repo / "warden/supervisor.py").write_text("# immutable L0\n", encoding="utf-8")
    mig = repo / "server/kernel/storage/migrations/core"
    mig.mkdir(parents=True)
    (mig / "0001_init.sqlite.sql").write_text(
        "CREATE TABLE IF NOT EXISTS demo (id TEXT PRIMARY KEY);\n", encoding="utf-8",
    )
    (repo / "server/feature.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "base"], check=True)


def test_k2_l0_release_drill_gates_report_binding_and_blue_green_auto_rollback(
    tmp_path: Path,
) -> None:
    """K2 完整 L0 演练：真仓迁移检查 → 反面指标与影子退化拦截 → 不可变报告哈希绑定人批 → 蓝绿切流探活 500 自动回滚。"""
    # 1. 真仓核心迁移目录全部满足只扩不删
    for subset in ("core", "owner", "events", "governance"):
        assert lint_migration_directory(
            REPO_ROOT / "server/kernel/storage/migrations" / subset
        ) == []

    # 2. 准备演练仓库与脱敏分享轨迹 JSONL
    repo = tmp_path / "repo"
    _init_sample_repo(repo)
    traj_path = tmp_path / "shared_trajectories.jsonl"
    traj_path.write_text(
        json.dumps(
            {
                "trajectory_id": "trj_drill_1",
                "turns": [
                    {"role": "owner", "redacted_text": "帮我把预算会改到下午三点"},
                ],
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    baseline = EvalMetricsSnapshot(
        closure=0.88, interception=0.92, correction=0.85, over_proactive=0.06, incidents=0,
    )
    # 3. 反面指标硬门禁演练：过度主动率超标必拒（即使闭环率升到 99%）
    over_proactive_gate = V2EvalSuiteGateRunner(
        baseline=baseline,
        snapshot_runner=lambda: EvalMetricsSnapshot(
            closure=0.99, interception=0.99, correction=0.95, over_proactive=0.12, incidents=0,
        ),
        thresholds=V2EvalThresholds(max_over_proactive_delta=0.02),
    )
    assert over_proactive_gate() != []

    # 4. 影子回放门禁演练：正常候选放行
    clean_client = _DeterministicShadowClient(
        lambda _tid, _idx, _txt: ShadowTurnObservation(
            reply_text="已将预算会改到下午三点，原上午时段已清除",
            called_tools=("agenda.update_event",),
            asks_owner=False,
        )
    )
    shadow_gate = ShadowReplayGateRunner(
        jsonl_path=traj_path, baseline_client=clean_client, candidate_client=clean_client,
    )
    assert shadow_gate() == []

    good_eval = V2EvalSuiteGateRunner(
        baseline=baseline,
        snapshot_runner=lambda: EvalMetricsSnapshot(
            closure=0.92, interception=0.95, correction=0.91, over_proactive=0.07, incidents=0,
        ),
        thresholds=V2EvalThresholds(max_over_proactive_delta=0.02),
    )

    ledger_path = tmp_path / "l3_ledger.json"
    upstream_path = tmp_path / "nginx/active_upstream.conf"
    reports_dir = tmp_path / "reports"
    endpoints = SlotEndpoints(blue_addr="127.0.0.1:19081", green_addr="127.0.0.1:19082")
    sup = L0Supervisor(
        ledger_path, policy=L0Policy(watchdog_checks=3, watchdog_interval_seconds=0.0),
    )

    # 5. 生成不可变随版评测报告（JSON + Markdown），核验摘要防篡改，正常发布 R1 到 blue 槽位
    gate_report, report_json, report_sha = sup.prepare_release_report(
        platform_commit="aaaa30000001",
        kernel_commit="kkkk30000001",
        migration_version=43,
        changed_files=["server/feature.py"],
        report_dir=reports_dir,
        eval_gate=good_eval,
        shadow_replay=shadow_gate,
    )
    assert gate_report.passed is True
    assert report_json.is_file() and report_json.with_suffix(".md").is_file()
    assert verify_release_report_sha256(report_json, report_sha) is True

    wt_r1 = create_isolated_worktree(repo, branch_name="drill-r1", worktree_dir=tmp_path / "wt_r1")
    try:
        (wt_r1 / "server/feature.py").write_text("VALUE = 2\n", encoding="utf-8")
        r1 = evolve_kernel_from_worktree(
            sup,
            wt_r1,
            platform_commit="aaaa30000001",
            kernel_commit="kkkk30000001",
            migration_version=43,
            upstream_path=upstream_path,
            endpoints=endpoints,
            approval=_approve("aaaa30000001", "kkkk30000001", 43, report_sha256=report_sha),
            eval_gate=good_eval,
            shadow_replay=shadow_gate,
            report_path=report_json,
            report_sha256=report_sha,
            shadow_health_url="http://127.0.0.1:19081/healthz",
            health_probe=lambda _u: True,
        )
        assert r1.promoted is True and r1.active_node is not None and r1.active_node.slot == "blue"
        assert r1.active_node.report_sha256 == report_sha
        assert "127.0.0.1:19081" in upstream_path.read_text(encoding="utf-8")
    finally:
        remove_isolated_worktree(repo, wt_r1)

    # 6. 候选 R2 切流到 green 后第 2 次观察窗探活模拟 500 → 自动回滚回 blue 且 R2 标 revoked
    wt_r2 = create_isolated_worktree(repo, branch_name="drill-r2", worktree_dir=tmp_path / "wt_r2")
    try:
        (wt_r2 / "server/feature.py").write_text("VALUE = 3\n", encoding="utf-8")
        probes = iter([True, True, True, False])
        r2 = evolve_kernel_from_worktree(
            sup,
            wt_r2,
            platform_commit="aaaa30000002",
            kernel_commit="kkkk30000001",
            migration_version=43,
            upstream_path=upstream_path,
            endpoints=endpoints,
            approval=_approve("aaaa30000002", "kkkk30000001", 43),
            eval_gate=good_eval,
            shadow_replay=shadow_gate,
            shadow_health_url="http://127.0.0.1:19082/healthz",
            health_probe=lambda _u: next(probes),
        )
        assert r2.promoted is False and r2.auto_rolled_back is True
        assert r2.active_node is not None and r2.active_node.slot == "blue"
        assert "127.0.0.1:19081" in upstream_path.read_text(encoding="utf-8")
        states = [n.state for n in KernelReleaseLedger(ledger_path).load()]
        assert states == ["retired", "revoked", "active"]
    finally:
        remove_isolated_worktree(repo, wt_r2)
