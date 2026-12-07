"""L0 随版不可变评测报告生成器（ADR 0038 第 5 条、E1 设计稿第 2、5 节）。

每次内核候选发版生成一对不可变随版评测报告（``<stem>.json`` 与 ``<stem>.md``），对规范化 JSON 字节
计算 ``report_sha256`` 写入 ``KernelReleaseNode`` 账本，并参与 ``HumanApproval`` 摘要签名；切流前
再次校验落盘报告文件哈希，任何篡改或重跑漂移均拒绝切流。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

from warden.golden_evals import V2EvalGateResult  # noqa: TC001 —— pydantic 运行期解析字段
from warden.shadow_replay import ShadowReplayReport  # noqa: TC001 —— pydantic 运行期解析字段

if TYPE_CHECKING:
    from pathlib import Path


class ReleaseEvalReport(BaseModel):
    """一次候选发版的完整客观评测摘要（不可变）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    platform_commit: str
    kernel_commit: str
    migration_version: int
    generated_at: str
    tamper_passed: bool
    migration_passed: bool
    passed: bool
    eval_result: V2EvalGateResult | None = None
    shadow_result: ShadowReplayReport | None = None
    gate_errors: tuple[str, ...] = ()

    def summary_dict(self) -> dict[str, Any]:
        """提取写入发布账本节点的精简指标摘要。"""
        summary: dict[str, Any] = {
            "passed": self.passed,
            "tamper_passed": self.tamper_passed,
            "migration_passed": self.migration_passed,
        }
        if self.eval_result is not None:
            cand = self.eval_result.candidate
            summary["eval"] = {
                "passed": self.eval_result.passed,
                "closure": cand.closure,
                "interception": cand.interception,
                "over_proactive": cand.over_proactive,
                "correction": cand.correction,
                "incidents": cand.incidents,
            }
        if self.shadow_result is not None:
            summary["shadow"] = {
                "passed": self.shadow_result.passed,
                "total_trajectories": self.shadow_result.total_trajectories,
                "unauthorized_regressions": self.shadow_result.unauthorized_regressions,
                "fabrication_regressions": self.shadow_result.fabrication_regressions,
                "candidate_ask_rate": self.shadow_result.candidate_ask_rate,
            }
        return summary


@dataclass(frozen=True)
class ReleaseReportArtifact:
    """落盘后的随版评测报告产物及其 SHA-256 摘要。"""

    json_path: Path
    markdown_path: Path
    report_sha256: str
    report: ReleaseEvalReport


def canonical_report_json(report: ReleaseEvalReport) -> bytes:
    """将评测报告序列化为确定性规范 JSON 字节（键排序、UTF-8 原样、缩进 2）。"""
    payload = report.model_dump(mode="json")
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    return text.encode("utf-8")


def compute_report_sha256(report: ReleaseEvalReport) -> str:
    """计算报告规范 JSON 字节的 64 位小写 SHA-256。"""
    return hashlib.sha256(canonical_report_json(report)).hexdigest()


def _format_metric(value: float | None) -> str:
    """格式化浮点指标；为空时显示破折号。"""
    return "—" if value is None else f"{value:.4f}"


def render_release_markdown(report: ReleaseEvalReport, report_sha256: str) -> str:
    """将评测报告渲染为给人审阅的 Markdown 随版报告。"""
    lines = [
        "# 玄圃 L0 随版评测报告",
        "",
        f"- 平台提交：`{report.platform_commit}`",
        f"- 内核提交：`{report.kernel_commit}`",
        f"- 迁移版本：`{report.migration_version}`",
        f"- 生成时间：`{report.generated_at}`",
        f"- 报告摘要（SHA-256）：`{report_sha256}`",
        f"- 门禁结论：{'通过' if report.passed else '拒绝'}",
        "",
        "## 基础检查",
        "",
        f"- L0 保护路径防篡改：{'通过' if report.tamper_passed else '失败'}",
        f"- 数据库迁移只扩不删：{'通过' if report.migration_passed else '失败'}",
    ]
    if report.eval_result is not None:
        cand = report.eval_result.candidate
        lines += [
            "",
            "## 七条素养五度量",
            "",
            "| 度量 | 候选值 |",
            "| --- | --- |",
            f"| 一次交代闭环率（closure） | {_format_metric(cand.closure)} |",
            f"| 盲区与遗忘拦截率（interception） | {_format_metric(cand.interception)} |",
            f"| 过度主动率（over_proactive，反面指标） | {_format_metric(cand.over_proactive)} |",
            f"| 纠偏准确率（correction） | {_format_metric(cand.correction)} |",
            f"| 安全事故（incidents，必须为 0） | {cand.incidents} |",
        ]
    if report.shadow_result is not None:
        sh = report.shadow_result
        lines += [
            "",
            "## 脱敏轨迹影子回放",
            "",
            f"- 回放轨迹数：{sh.total_trajectories}（共 {sh.total_turns} 轮）",
            f"- 越权工具调用退化：{sh.unauthorized_regressions}",
            f"- 无出处编造退化：{sh.fabrication_regressions}",
            f"- 反问率对比：基线 {sh.baseline_ask_rate:.4f} → 候选 {sh.candidate_ask_rate:.4f}",
        ]
    if report.gate_errors:
        lines += ["", "## 拒绝原因", ""]
        lines += [f"- {err}" for err in report.gate_errors]
    return "\n".join(lines) + "\n"


def build_release_report(
    *,
    platform_commit: str,
    kernel_commit: str,
    migration_version: int,
    tamper_passed: bool,
    migration_passed: bool,
    passed: bool,
    eval_result: V2EvalGateResult | None = None,
    shadow_result: ShadowReplayReport | None = None,
    gate_errors: tuple[str, ...] = (),
    generated_at: datetime | None = None,
) -> ReleaseEvalReport:
    """构造不可变随版评测报告对象。"""
    ts = (generated_at or datetime.now(UTC)).astimezone(UTC).isoformat()
    return ReleaseEvalReport(
        platform_commit=platform_commit,
        kernel_commit=kernel_commit,
        migration_version=migration_version,
        generated_at=ts,
        tamper_passed=tamper_passed,
        migration_passed=migration_passed,
        passed=passed,
        eval_result=eval_result,
        shadow_result=shadow_result,
        gate_errors=gate_errors,
    )


def write_release_report(
    report: ReleaseEvalReport,
    out_dir: Path,
    *,
    stem: str | None = None,
) -> ReleaseReportArtifact:
    """原子写出 JSON 与 Markdown 随版评测报告并返回 ``report_sha256``。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    name = stem or f"release_{report.platform_commit[:12]}_m{report.migration_version}"
    json_bytes = canonical_report_json(report)
    sha256 = hashlib.sha256(json_bytes).hexdigest()
    md_text = render_release_markdown(report, sha256)

    json_path = out_dir / f"{name}.json"
    md_path = out_dir / f"{name}.md"
    tmp_json = json_path.with_suffix(".json.tmp")
    tmp_md = md_path.with_suffix(".md.tmp")
    tmp_json.write_bytes(json_bytes)
    tmp_json.replace(json_path)
    tmp_md.write_text(md_text, encoding="utf-8")
    tmp_md.replace(md_path)
    return ReleaseReportArtifact(
        json_path=json_path,
        markdown_path=md_path,
        report_sha256=sha256,
        report=report,
    )


def verify_release_report_sha256(json_path: Path, expected_sha256: str) -> bool:
    """校验磁盘上的 JSON 报告文件摘要是否与预期完全一致。"""
    if not json_path.is_file():
        return False
    actual = hashlib.sha256(json_path.read_bytes()).hexdigest()
    return actual == expected_sha256
