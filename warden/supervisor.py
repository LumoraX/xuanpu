"""L0 不可变监护根：裁判隔离、门禁裁决、随版评测报告、蓝绿切流与自动健康熔断回滚（ADR 0027、0038）。

铁律：
1. 裁判与选手物理分离：拒绝任何修改 ``protected_paths``（L0 自身脚本与红线配置）的候选内核变更；
2. 迁移向后兼容：对候选新增 SQL 与按集合迁移目录强制执行 Expand-and-Contract 静态检查；
3. 失败即关：切流时没有配置门禁（``gate_runner`` 或 ``eval_gate``）直接拒绝，不当作没有错误；
4. 反面指标与影子回放：串联七条素养五度量（含过度主动率反面指标）与脱敏分享轨迹影子对比；
5. 人工批准与随版报告：切流必须带与候选版本（及可选 ``report_sha256``）对得上的 ``HumanApproval``，
   缺失、对不上或报告文件被篡改一律拒绝，账本不动；
6. 自动熔断回滚：切流进入观察窗后，健康探针一旦失活立即回退到 ``last_known_good`` 节点并标 ``revoked``。
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from warden.approval import ApprovalError, HumanApproval, verify_approval, verify_report_file
from warden.l3_blue_green_release import KernelReleaseLedger, KernelReleaseNode
from warden.migration_linter import lint_migration_directory, lint_migration_sql
from warden.release_report import build_release_report, write_release_report

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from warden.golden_evals import V2EvalGateResult, V2EvalSuiteGateRunner
    from warden.shadow_replay import ShadowReplayGateRunner, ShadowReplayReport


class L0Policy(BaseModel):
    """L0 不可变监护策略（运行期只读）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    protected_prefixes: tuple[str, ...] = (
        "warden/",
        "warden/l3_blue_green_release.py",
    )
    watchdog_checks: int = Field(default=3, ge=1, le=60)
    watchdog_interval_seconds: float = Field(default=0.05, ge=0.0, le=60.0)


class L0GateReport(BaseModel):
    """L0 独立门禁裁决报告。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    passed: bool
    tamper_errors: tuple[str, ...] = ()
    migration_errors: tuple[str, ...] = ()
    gate_errors: tuple[str, ...] = ()
    shadow_replay_errors: tuple[str, ...] = ()
    shadow_ok: bool = True
    report_path: str | None = None
    report_sha256: str | None = None


class L0PromotionOutcome(BaseModel):
    """L0 蓝绿切流与观察窗巡检最终结果。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    promoted: bool
    auto_rolled_back: bool
    active_node: KernelReleaseNode | None
    candidate_node: KernelReleaseNode | None
    reason: str
    report_path: str | None = None
    report_sha256: str | None = None


class L0Supervisor:
    """独立于业务服务进程之外的 L0 监护控制器。"""

    def __init__(
        self,
        ledger_path: Path,
        *,
        policy: L0Policy | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        """绑定 L3 发布账本路径与只读监护策略。"""
        self._ledger = KernelReleaseLedger(ledger_path)
        self.policy = policy or L0Policy()
        self._sleep = sleep_fn

    def check_protected_paths(self, changed_files: list[str]) -> list[str]:
        """校验候选变更是否触碰 L0 不可变监护根；任何触碰一律硬拒。"""
        errors: list[str] = []
        for raw in changed_files:
            norm = raw.strip().lstrip("./").replace("\\", "/")
            for prefix in self.policy.protected_prefixes:
                if norm == prefix.rstrip("/") or norm.startswith(prefix):
                    errors.append(f"候选自进化变更禁止修改 L0 不可变监护路径：{norm}")
                    break
        return errors

    def _run_migration_checks(
        self,
        candidate_migrations: dict[str, str] | None,
        migration_dirs: list[Path] | None,
    ) -> list[str]:
        """执行候选 SQL 与迁移目录的只扩不删检查。"""
        errors: list[str] = []
        for name, sql in (candidate_migrations or {}).items():
            errors.extend(lint_migration_sql(name, sql))
        for directory in migration_dirs or []:
            errors.extend(lint_migration_directory(directory))
        return errors

    def evaluate_candidate(
        self,
        *,
        changed_files: list[str],
        candidate_migrations: dict[str, str] | None = None,
        migration_dirs: list[Path] | None = None,
        gate_runner: Callable[[], list[str]] | None = None,
        eval_gate: V2EvalSuiteGateRunner | None = None,
        shadow_replay: ShadowReplayGateRunner | None = None,
        shadow_health_url: str | None = None,
        health_probe: Callable[[str], bool] | None = None,
    ) -> L0GateReport:
        """执行 L0 独立门禁：防篡改 → 迁移兼容 → 黄金集/门禁 → 影子回放 → 影子实例探活。"""
        tamper_errors = self.check_protected_paths(changed_files)
        migration_errors = self._run_migration_checks(candidate_migrations, migration_dirs)
        gate_errors = list(gate_runner()) if gate_runner is not None else []
        if eval_gate is not None:
            gate_errors.extend(eval_gate())
        shadow_replay_errors = list(shadow_replay()) if shadow_replay is not None else []
        shadow_ok = True
        if shadow_health_url is not None and health_probe is not None:
            shadow_ok = bool(health_probe(shadow_health_url))
            if not shadow_ok:
                gate_errors.append(f"影子实例健康探针失败：{shadow_health_url}")
        passed = not (tamper_errors or migration_errors or gate_errors or shadow_replay_errors) and shadow_ok
        return L0GateReport(
            passed=passed,
            tamper_errors=tuple(tamper_errors),
            migration_errors=tuple(migration_errors),
            gate_errors=tuple(gate_errors),
            shadow_replay_errors=tuple(shadow_replay_errors),
            shadow_ok=shadow_ok,
        )

    def prepare_release_report(
        self,
        *,
        platform_commit: str,
        kernel_commit: str,
        migration_version: int,
        changed_files: list[str],
        report_dir: Path,
        candidate_migrations: dict[str, str] | None = None,
        migration_dirs: list[Path] | None = None,
        gate_runner: Callable[[], list[str]] | None = None,
        eval_gate: V2EvalSuiteGateRunner | None = None,
        shadow_replay: ShadowReplayGateRunner | None = None,
        shadow_health_url: str | None = None,
        health_probe: Callable[[str], bool] | None = None,
    ) -> tuple[L0GateReport, Path, str]:
        """先跑全套 L0 门禁并写出不可变随版报告，返回 ``(门禁报告, JSON 路径, report_sha256)`` 供人审签字。"""
        gate_report = self.evaluate_candidate(
            changed_files=changed_files,
            candidate_migrations=candidate_migrations,
            migration_dirs=migration_dirs,
            gate_runner=gate_runner,
            eval_gate=eval_gate,
            shadow_replay=shadow_replay,
            shadow_health_url=shadow_health_url,
            health_probe=health_probe,
        )
        all_errs = (
            *gate_report.tamper_errors,
            *gate_report.migration_errors,
            *gate_report.gate_errors,
            *gate_report.shadow_replay_errors,
        )
        eval_res: V2EvalGateResult | None = eval_gate.last_result if eval_gate is not None else None
        shadow_res: ShadowReplayReport | None = shadow_replay.last_report if shadow_replay is not None else None
        release_report = build_release_report(
            platform_commit=platform_commit,
            kernel_commit=kernel_commit,
            migration_version=migration_version,
            tamper_passed=not gate_report.tamper_errors,
            migration_passed=not gate_report.migration_errors,
            passed=gate_report.passed,
            eval_result=eval_res,
            shadow_result=shadow_res,
            gate_errors=all_errs,
        )
        artifact = write_release_report(release_report, report_dir)
        enriched = gate_report.model_copy(update={
            "report_path": str(artifact.json_path),
            "report_sha256": artifact.report_sha256,
        })
        return enriched, artifact.json_path, artifact.report_sha256

    @staticmethod
    def _precheck(
        *,
        approval: HumanApproval | None,
        has_gate: bool,
        platform_commit: str,
        kernel_commit: str,
        migration_version: int,
        report_path: Path | None = None,
        report_sha256: str | None = None,
    ) -> str | None:
        """切流前置检查：没配门禁、批准不成立或随版报告被篡改时返回拒绝理由，都通过时返回 ``None``。"""
        if not has_gate:
            return "L0 拒绝切流：没有配置门禁（gate_runner），失败即关"
        try:
            verify_approval(
                approval,
                platform_commit=platform_commit,
                kernel_commit=kernel_commit,
                migration_version=migration_version,
                report_sha256=report_sha256,
            )
            if report_path is not None and report_sha256 is not None:
                verify_report_file(report_path, report_sha256)
        except ApprovalError as exc:
            return f"L0 拒绝切流：{exc}"
        return None

    @staticmethod
    def _rejected(
        previous: KernelReleaseNode | None,
        reason: str,
        *,
        report_path: Path | None,
        report_sha256: str | None,
    ) -> L0PromotionOutcome:
        """构造未切流的拒绝结果对象。"""
        return L0PromotionOutcome(
            promoted=False,
            auto_rolled_back=False,
            active_node=previous,
            candidate_node=None,
            reason=reason,
            report_path=str(report_path) if report_path is not None else None,
            report_sha256=report_sha256,
        )

    @staticmethod
    def _resolve_eval_summary(
        *,
        eval_summary: dict[str, Any] | None,
        platform_commit: str,
        kernel_commit: str,
        migration_version: int,
        eval_gate: V2EvalSuiteGateRunner | None,
        shadow_replay: ShadowReplayGateRunner | None,
    ) -> dict[str, Any] | None:
        """按调用方给定值或最新门禁结果构造写入账本节点的指标摘要。"""
        if eval_summary is not None:
            return eval_summary
        if eval_gate is None and shadow_replay is None:
            return None
        rel = build_release_report(
            platform_commit=platform_commit,
            kernel_commit=kernel_commit,
            migration_version=migration_version,
            tamper_passed=True,
            migration_passed=True,
            passed=True,
            eval_result=eval_gate.last_result if eval_gate is not None else None,
            shadow_result=shadow_replay.last_report if shadow_replay is not None else None,
        )
        return rel.summary_dict()

    def promote_with_watchdog(
        self,
        *,
        platform_commit: str,
        kernel_commit: str,
        migration_version: int,
        changed_files: list[str],
        approval: HumanApproval | None,
        candidate_migrations: dict[str, str] | None = None,
        migration_dirs: list[Path] | None = None,
        gate_runner: Callable[[], list[str]] | None = None,
        eval_gate: V2EvalSuiteGateRunner | None = None,
        shadow_replay: ShadowReplayGateRunner | None = None,
        shadow_health_url: str | None = None,
        active_health_url: str | None = None,
        health_probe: Callable[[str], bool] | None = None,
        report_path: Path | None = None,
        report_sha256: str | None = None,
        eval_summary: dict[str, Any] | None = None,
    ) -> L0PromotionOutcome:
        """核对门禁与人工批准、经 L0 独立门禁后切流至新槽位，并在观察窗内持续探活；失活立即自动回滚。"""
        previous = self._ledger.active()
        refusal = self._precheck(
            approval=approval, has_gate=(gate_runner is not None or eval_gate is not None),
            platform_commit=platform_commit, kernel_commit=kernel_commit,
            migration_version=migration_version, report_path=report_path, report_sha256=report_sha256,
        )
        if refusal is not None:
            return self._rejected(previous, refusal, report_path=report_path, report_sha256=report_sha256)
        report = self.evaluate_candidate(
            changed_files=changed_files, candidate_migrations=candidate_migrations,
            migration_dirs=migration_dirs, gate_runner=gate_runner, eval_gate=eval_gate,
            shadow_replay=shadow_replay, shadow_health_url=shadow_health_url, health_probe=health_probe,
        )
        if not report.passed:
            all_errs = [
                *report.tamper_errors, *report.migration_errors,
                *report.gate_errors, *report.shadow_replay_errors,
            ]
            return self._rejected(
                previous, "L0 门禁未通过：" + "；".join(all_errs),
                report_path=report_path, report_sha256=report_sha256,
            )
        summary = self._resolve_eval_summary(
            eval_summary=eval_summary, platform_commit=platform_commit, kernel_commit=kernel_commit,
            migration_version=migration_version, eval_gate=eval_gate, shadow_replay=shadow_replay,
        )
        candidate = self._ledger.promote(
            platform_commit=platform_commit, kernel_commit=kernel_commit,
            migration_version=migration_version, approval=approval,
            shadow_health_url=shadow_health_url, health_probe=health_probe,
            report_path=report_path, report_sha256=report_sha256, eval_summary=summary,
        )
        probe_target = active_health_url or shadow_health_url
        if probe_target is not None and health_probe is not None:
            failed = self._watch(previous, candidate, probe_target, health_probe)
            if failed is not None:
                return failed
        return L0PromotionOutcome(
            promoted=True, auto_rolled_back=False, active_node=candidate, candidate_node=candidate,
            reason=f"L0 蓝绿切流稳定通过观察窗，当前生效节点 {candidate.release_id}（slot={candidate.slot}）",
            report_path=candidate.report_path, report_sha256=candidate.report_sha256,
        )

    def _watch(
        self,
        previous: KernelReleaseNode | None,
        candidate: KernelReleaseNode,
        probe_target: str,
        health_probe: Callable[[str], bool],
    ) -> L0PromotionOutcome | None:
        """观察窗巡检：探活全部通过返回 ``None``；任一次失活即回滚到上一节点并标 ``revoked``。"""
        for idx in range(self.policy.watchdog_checks):
            if idx > 0 and self.policy.watchdog_interval_seconds > 0:
                self._sleep(self.policy.watchdog_interval_seconds)
            if health_probe(probe_target):
                continue
            if previous is not None:
                restored = self._ledger.rollback(
                    previous.release_id,
                    mode="revoked",
                    liveness_check=lambda _node: True,
                )
                return L0PromotionOutcome(
                    promoted=False,
                    auto_rolled_back=True,
                    active_node=restored,
                    candidate_node=candidate,
                    reason=f"观察窗第 {idx + 1} 次健康探活失败，已自动熔断回滚至 {previous.release_id}",
                    report_path=candidate.report_path,
                    report_sha256=candidate.report_sha256,
                )
            return L0PromotionOutcome(
                promoted=False,
                auto_rolled_back=False,
                active_node=candidate,
                candidate_node=candidate,
                reason=f"观察窗第 {idx + 1} 次健康探活失败，但无历史基线节点可回滚",
                report_path=candidate.report_path,
                report_sha256=candidate.report_sha256,
            )
        return None
