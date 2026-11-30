"""管家造匠工作坊服务（Artisan Forge）：草稿编写 → L1/L2/L3 门禁 → 审核 → 回退（ADR 0025）。

第一版的底线（L14，设计稿 5.1–5.3）：

- 建草稿、改草稿、跑门禁、看 diff、审核都只给租户管理员；
- L2 一律不通过：草稿代码绝不在主机上执行，在沙盒里跑测试是第 4 波的事；
- L3 只检查评测声明，不是行为评测；审核不能批准自己写的草稿；
- 发布一律拒绝：造出来的包只能经进化流水线生效；
- 回退先查权限与目标状态再写账本，激活失败时把账本恢复到写之前。
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

import taifeng

from server.contexts.agenda.workspace.patch import make_unified_diff
from server.contexts.evolution.forge.content_tools import ContentPatchOutcome, ForgeContentEditor
from server.contexts.evolution.forge.control_tools import (
    ControlMutationResult,
    forge_add_entry,
    forge_bump_version,
    forge_register_ui_plugin,
    forge_remove_entry,
    forge_remove_ui_plugin,
    forge_set_connector_tools,
    forge_set_policy,
    forge_upsert_eval,
)
from server.contexts.evolution.forge.models import (
    FORGE_VERSION,
    SPEC_API_VERSION,
    BuiltByProvenance,
    ForgeDraftRecord,
    ForgeReviewReport,
    GateCheckReport,
    ReleaseNode,
)
from server.kernel.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
)
from server.kernel.ids import new_id
from server.kernel.owner.tenancy import tenant_directory
from spec import (
    MANIFEST_FILENAME,
    PackageManifest,
    dump_manifest,
    load_manifest,
    parse_manifest,
    validate_package,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from server.contexts.evolution.forge.releases import ReleaseLedgerService
    from server.kernel.owner.tenancy import Principal
    from server.platform import Platform


logger = logging.getLogger(__name__)


def verify_bidirectional_compatibility(package_dir: Path) -> bool:
    """L2 构造器双向契约回归检查：确认当前构造器能无损解析、校验并规范化回写存量业务包。"""
    manifest = load_manifest(package_dir / MANIFEST_FILENAME)
    dumped = dump_manifest(manifest)
    reparsed = parse_manifest(dumped)
    report = validate_package(package_dir)
    return report.ok and reparsed.metadata.name == manifest.metadata.name


def _collect_text_files(root: Path) -> dict[str, str]:
    """收集目录下全部 UTF-8 文本文件快照用于计算草稿 Diff。"""
    out: dict[str, str] = {}
    if not root.exists():
        return out
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        try:
            out[rel] = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            out[rel] = f"<binary:{path.stat().st_size} bytes>"
    return out


class ArtisanForgeService:
    """隔离沙盒内的管家造匠服务：严格执行三层修改边界、三级门禁与审核发版。"""

    def __init__(
        self,
        platform: Platform,
        releases: ReleaseLedgerService,
        *,
        data_dir: Path,
        now: Callable[[], float] = time.time,
    ) -> None:
        """依赖由平台注入。"""
        self._platform = platform
        self._releases = releases
        self._root = data_dir / "forge"
        self._now = now
        self._drafts: dict[tuple[str, str], ForgeDraftRecord] = {}
        self._baselines: dict[tuple[str, str], dict[str, str]] = {}

    def _at(self) -> datetime:
        """当前 UTC 时间。"""
        return datetime.fromtimestamp(self._now(), UTC)

    def _draft_dir(self, tenant_id: str, draft_id: str) -> Path:
        """返回指定草稿的隔离沙盒目录。"""
        return self._root / tenant_directory(tenant_id) / draft_id

    def _meta_path(self, tenant_id: str, draft_id: str) -> Path:
        """草稿持久化元数据路径（存放在草稿包目录之外，绝不混入打包归档）。"""
        return self._root / tenant_directory(tenant_id) / ".meta" / f"{draft_id}.json"

    def _load_persisted(self, tenant_id: str, draft_id: str) -> ForgeDraftRecord | None:
        """若内存中无记录，从磁盘持久化文件恢复草稿状态与基线快照（保障重启不丢草稿）。"""
        meta_path = self._meta_path(tenant_id, draft_id)
        if not meta_path.is_file():
            return None
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
        rec = ForgeDraftRecord.model_validate(payload["draft"])
        self._drafts[(tenant_id, draft_id)] = rec
        baselines = payload.get("baselines")
        if isinstance(baselines, dict):
            self._baselines[(tenant_id, draft_id)] = {str(k): str(v) for k, v in baselines.items()}
        return rec

    def _require_draft(self, who: Principal, draft_id: str) -> tuple[ForgeDraftRecord, Path]:
        """只给租户管理员：返回本租户的草稿记录与目录（内存未命中时自动从磁盘恢复）。"""
        tenant = who.require_tenant_admin()
        rec = self._drafts.get((tenant, draft_id)) or self._load_persisted(tenant, draft_id)
        if rec is None:
            raise NotFoundError("造匠草稿不存在")
        return rec, self._draft_dir(tenant, draft_id)

    def _save(self, rec: ForgeDraftRecord) -> ForgeDraftRecord:
        """内存缓存并原子落盘草稿元数据与基线快照，进程重启可无损续做。"""
        self._drafts[(rec.tenant_id, rec.draft_id)] = rec
        meta_path = self._meta_path(rec.tenant_id, rec.draft_id)
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "draft": rec.model_dump(mode="json"),
            "baselines": self._baselines.get((rec.tenant_id, rec.draft_id), {}),
        }
        tmp = meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(meta_path)
        return rec

    async def create_draft(
        self,
        who: Principal,
        *,
        package_name: str,
        description: str,
        entry: str = "main",
        display_name: str | None = None,
    ) -> ForgeDraftRecord:
        """从最小规范骨架初始化一个全新的隔离造匠草稿（记录 built_by 血缘；只给租户管理员）。"""
        tenant = who.require_tenant_admin()
        user_id = who.user_id or who.actor
        draft_id = new_id("frg")
        draft_dir = self._draft_dir(tenant, draft_id)
        raw_manifest: dict[str, Any] = {
            "apiVersion": SPEC_API_VERSION,
            "kind": "Package",
            "metadata": {
                "name": package_name,
                "version": "0.1.0",
                "description": description,
                **({"displayName": display_name} if display_name else {}),
            },
            "spec": {
                "skills": {"entries": [entry]},
                "model": {"tier": "balanced"},
                "policy": {"approval": "standard", "sandbox": {"network": False, "shell": False}},
            },
        }
        manifest = PackageManifest.model_validate(raw_manifest)
        yaml_text = dump_manifest(manifest)

        def _init_fs() -> None:
            (draft_dir / "skills" / entry).mkdir(parents=True, exist_ok=True)
            (draft_dir / MANIFEST_FILENAME).write_text(yaml_text, encoding="utf-8")
            title = display_name or package_name
            (draft_dir / "skills" / entry / "SKILL.md").write_text(
                f"---\nname: {entry}\ndisplay_name: {title}\ndescription: {description}\n"
                f"version: 1.0.0\ntype: composite\nentry: true\ntool_names: [file_read]\n---\n\n# {title}\n\n{description}\n",
                encoding="utf-8",
            )

        await asyncio.to_thread(_init_fs)
        now = self._at()
        rec = ForgeDraftRecord(
            draft_id=draft_id,
            tenant_id=tenant,
            user_id=user_id,
            package_name=package_name,
            base_version=None,
            status="editing",
            built_by=BuiltByProvenance(
                forge_version=FORGE_VERSION,
                spec_version=SPEC_API_VERSION,
                base_package_digest=None,
            ),
            created_at=now,
            updated_at=now,
        )
        self._baselines[(tenant, draft_id)] = {}
        return await self._save_and_mirror(who, rec)

    async def checkout_draft(
        self, who: Principal, *, package_name: str, version: str | None = None,
    ) -> ForgeDraftRecord:
        """从已发布的不可变版本检出到隔离草稿目录做安全迭代，绝不修改线上缓存目录（只给租户管理员）。"""
        tenant = who.require_tenant_admin()
        user_id = who.user_id or who.actor
        resolved = await self._platform.packages.resolve(tenant, package_name, version)
        draft_id = new_id("frg")
        draft_dir = self._draft_dir(tenant, draft_id)

        def _copy() -> dict[str, str]:
            draft_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(resolved.root, draft_dir)
            return _collect_text_files(draft_dir)

        baseline = await asyncio.to_thread(_copy)
        now = self._at()
        rec = ForgeDraftRecord(
            draft_id=draft_id,
            tenant_id=tenant,
            user_id=user_id,
            package_name=package_name,
            base_version=resolved.record.version,
            status="editing",
            built_by=BuiltByProvenance(
                forge_version=FORGE_VERSION,
                spec_version=SPEC_API_VERSION,
                base_package_digest=resolved.record.digest,
            ),
            created_at=now,
            updated_at=now,
        )
        self._baselines[(tenant, draft_id)] = baseline
        return await self._save_and_mirror(who, rec)

    async def _save_and_mirror(self, who: Principal, rec: ForgeDraftRecord) -> ForgeDraftRecord:
        """本地原子落盘草稿元数据，并同步镜像到控制面 PluginCollectionStore（保证跨节点状态始终一致）。"""
        saved = self._save(rec)
        await self._mirror_draft_to_controlplane(who, saved)
        return saved

    async def _mirror_draft_to_controlplane(self, who: Principal, rec: ForgeDraftRecord) -> None:
        """将造匠草稿元数据镜像写入共享 PluginCollectionStore（支撑多节点统一可见与查询）。"""
        await self._platform.plugins.collections.put(
            who,
            "kernel:forge",
            "drafts",
            rec.model_dump(mode="json"),
            record_id=rec.draft_id,
        )

    async def list_persisted_drafts(self, who: Principal, *, limit: int = 50) -> list[ForgeDraftRecord]:
        """从控制面统一集合列出本人/管理员造匠草稿清单（跨节点可见）。"""
        rows = await self._platform.plugins.collections.list(who, "kernel:forge", "drafts", limit=limit)
        return [ForgeDraftRecord.model_validate(r.data) for r in rows]

    async def apply_control(
        self, who: Principal, draft_id: str, action: str, params: dict[str, Any],
    ) -> ControlMutationResult:
        """L-Control 入口：调用强类型确定性代码工具修改 ``xuanpu.yaml`` 并重置门禁状态。"""
        rec, draft_dir = self._require_draft(who, draft_id)
        if rec.status == "published":
            raise ConflictError("已发布的草稿不可再修改，请重新 checkout 新草稿")

        def _exec() -> ControlMutationResult:
            if action == "add_entry":
                return forge_add_entry(
                    draft_dir,
                    skill_id=str(params["skill_id"]),
                    display_name=params.get("display_name"),
                    description=params.get("description"),
                )
            if action == "remove_entry":
                return forge_remove_entry(draft_dir, skill_id=str(params["skill_id"]))
            if action == "set_policy":
                return forge_set_policy(
                    draft_dir,
                    approval=params.get("approval"),
                    max_session_tokens=params.get("max_session_tokens"),
                    max_iterations=params.get("max_iterations"),
                    sandbox_network=params.get("sandbox_network"),
                    sandbox_shell=params.get("sandbox_shell"),
                    model_tier=params.get("model_tier"),
                )
            if action == "set_connector_tools":
                return forge_set_connector_tools(
                    draft_dir,
                    connector_name=str(params["connector_name"]),
                    tools=list(params["tools"]),
                )
            if action == "upsert_eval":
                return forge_upsert_eval(
                    draft_dir,
                    name=str(params["name"]),
                    entry=str(params["entry"]),
                    input_text=str(params["input"]),
                    contains=tuple(params.get("contains") or ()),
                    not_contains=tuple(params.get("not_contains") or ()),
                    max_tokens=params.get("max_tokens"),
                )
            if action == "bump_version":
                return forge_bump_version(draft_dir, bump=params.get("bump", "patch"))
            if action == "register_ui_plugin":
                return forge_register_ui_plugin(
                    draft_dir,
                    plugin_id=str(params["plugin_id"]),
                    title=str(params.get("title") or params["plugin_id"]),
                    slot=params.get("slot", "aux-tab"),
                    mode=params.get("mode", "sandbox_iframe"),
                    entry=params.get("entry"),
                    mime_types=tuple(params.get("mime_types") or ()),
                    bridge_permissions=tuple(params.get("bridge_permissions") or ()),
                )
            if action == "remove_ui_plugin":
                return forge_remove_ui_plugin(draft_dir, plugin_id=str(params["plugin_id"]))
            raise InvalidRequestError(f"不支持的 L-Control 动作：{action}")

        result = await asyncio.to_thread(_exec)
        await self._save_and_mirror(who, rec.model_copy(update={
            "status": "editing", "l1_report": None, "l2_report": None,
            "l3_report": None, "review": None, "updated_at": self._at(),
        }))
        return result

    async def apply_content_patches(
        self, who: Principal, draft_id: str, patches: list[dict[str, Any]],
    ) -> ContentPatchOutcome:
        """L-Content 入口：经 ``taifeng.HookRegistry`` + ``make_apply_patch_tool`` 编辑内容文件。"""
        rec, draft_dir = self._require_draft(who, draft_id)
        if rec.status == "published":
            raise ConflictError("已发布的草稿不可再修改")
        editor = ForgeContentEditor(draft_dir)
        outcome = await editor.apply_patches(patches)
        if outcome.ok:
            await self._save_and_mirror(who, rec.model_copy(update={
                "status": "editing", "l1_report": None, "l2_report": None,
                "l3_report": None, "review": None, "updated_at": self._at(),
            }))
        return outcome

    async def list_diff(self, who: Principal, draft_id: str) -> dict[str, str]:
        """计算草稿目录相对基线的全量文件 Unified Diff。"""
        rec, draft_dir = self._require_draft(who, draft_id)
        baseline = self._baselines.get((rec.tenant_id, rec.draft_id), {})
        current = await asyncio.to_thread(_collect_text_files, draft_dir)
        diffs: dict[str, str] = {}
        for rel in sorted(set(baseline) | set(current)):
            before, after = baseline.get(rel, ""), current.get(rel, "")
            if before != after:
                diffs[rel] = make_unified_diff(before, after, filename=rel)
        return diffs

    async def run_l1_validate(self, who: Principal, draft_id: str) -> GateCheckReport:
        """L1 门禁：运行 ``validate_package`` 与全部 Python 脚本语法检查。"""
        rec, draft_dir = self._require_draft(who, draft_id)

        def _check() -> tuple[bool, list[str]]:
            report = validate_package(draft_dir)
            errors = list(report.errors)
            for py_file in sorted(draft_dir.rglob("*.py")):
                rel = py_file.relative_to(draft_dir).as_posix()
                try:
                    compile(py_file.read_text(encoding="utf-8"), rel, "exec")
                except SyntaxError as exc:
                    errors.append(f"{rel} 第 {exc.lineno} 行语法错误：{exc.msg}")
            return not errors, errors

        passed, errors = await asyncio.to_thread(_check)
        gate = GateCheckReport(
            level="L1",
            passed=passed,
            summary="L1 静态规范与脚本语法校验通过" if passed else f"L1 校验发现 {len(errors)} 处错误",
            errors=tuple(errors),
            checked_at=self._at(),
        )
        await self._save_and_mirror(who, rec.model_copy(update={
            "l1_report": gate,
            "status": "validated" if passed else "editing",
            "updated_at": self._at(),
        }))
        return gate

    async def run_gates(self, who: Principal, draft_id: str) -> dict[str, Any]:
        """依次跑 L1、L2、L3，前一级不过就停：没跑的那一级在结果里是 ``None``。"""
        l1 = await self.run_l1_validate(who, draft_id)
        l2 = await self.run_l2_unit_tests(who, draft_id) if l1.passed else None
        l3 = await self.run_l3_eval_check(who, draft_id) if l2 is not None and l2.passed else None
        return {
            "passed": l3 is not None and l3.passed,
            "l1": l1.model_dump(mode="json"),
            "l2": None if l2 is None else l2.model_dump(mode="json"),
            "l3": None if l3 is None else l3.model_dump(mode="json"),
        }

    async def run_l2_unit_tests(self, who: Principal, draft_id: str) -> GateCheckReport:
        """L2 门禁：第一版一律不通过，草稿代码绝不在主机上执行。

        在沙盒里构建与跑测试要接沙盒的文件协议与断网策略，是第 4 波 M2 的事（设计稿 5.1）；
        在那之前，没有测试的草稿与有测试的草稿都不通过，只是理由不同。
        """
        rec, draft_dir = self._require_draft(who, draft_id)
        tests_dir = draft_dir / "tests"

        def _has_tests() -> bool:
            """草稿 ``tests/`` 下有没有 ``test_*.py``（只看文件名，不读也不执行）。"""
            return tests_dir.is_dir() and any(tests_dir.glob("test_*.py"))

        summary = (
            "L2 要在沙盒里跑，尚未接入" if await asyncio.to_thread(_has_tests)
            else "草稿没有测试，L2 不通过"
        )
        gate = GateCheckReport(level="L2", passed=False, summary=summary, checked_at=self._at())
        await self._save_and_mirror(who, rec.model_copy(update={
            "l2_report": gate,
            "status": "editing",
            "updated_at": self._at(),
        }))
        return gate

    async def run_l3_eval_check(self, who: Principal, draft_id: str) -> GateCheckReport:
        """L3 门禁：只检查评测声明（至少 1 条、入口有效）与内核能装载全部 Skill，不是行为评测。"""
        rec, draft_dir = self._require_draft(who, draft_id)
        manifest = await asyncio.to_thread(load_manifest, draft_dir / MANIFEST_FILENAME)
        errors: list[str] = []
        entries = set(manifest.spec.skills.entries)
        if not manifest.spec.evals:
            errors.append("L3 门禁要求至少声明 1 条有效评测用例（请使用 forge_upsert_eval 添加）")
        for case in manifest.spec.evals:
            if case.entry not in entries:
                errors.append(f"评测用例 {case.name} 引用了未知入口 {case.entry}")
        # 真实调用 taifeng 内核加载器检验所有 Skill frontmatter、脚本声明与入口合法性
        skills_dir = draft_dir / manifest.spec.skills.dir
        try:
            registry = await taifeng.FilesystemSkillRegistry.load(skills_dir)
            for entry in entries:
                if registry.get(entry) is None:
                    errors.append(f"内核未加载到入口技能：{entry}")
        except Exception as exc:
            errors.append(f"taifeng 内核装载草稿技能失败：{exc}")
        passed = not errors
        gate = GateCheckReport(
            level="L3",
            passed=passed,
            summary=(
                f"L3 只检查评测声明（{len(manifest.spec.evals)} 条用例），不是行为评测"
                if passed else "L3 评测声明检查未通过（只检查声明，不是行为评测）"
            ),
            errors=tuple(errors),
            checked_at=self._at(),
        )
        await self._save_and_mirror(who, rec.model_copy(update={"l3_report": gate, "updated_at": self._at()}))
        return gate

    async def review_draft(
        self, who: Principal, draft_id: str, *, summary: str, approved: bool,
    ) -> ForgeDraftRecord:
        """管家审核：作者本人不能批准；必须先通过 L1/L2/L3 才允许批准，自动记录变更文件清单与权限变化。"""
        rec, draft_dir = self._require_draft(who, draft_id)
        if approved and (who.user_id or who.actor) == rec.user_id:
            raise PermissionDeniedError("审核不能批准自己写的草稿")
        l1_ok = bool(rec.l1_report and rec.l1_report.passed)
        l2_ok = bool(rec.l2_report and rec.l2_report.passed)
        l3_ok = bool(rec.l3_report and rec.l3_report.passed)
        if approved and not (l1_ok and l2_ok and l3_ok):
            raise ConflictError("必须先全部通过 L1、L2、L3 门禁校验后才能批准发布")
        diffs = await self.list_diff(who, draft_id)
        manifest = await asyncio.to_thread(load_manifest, draft_dir / MANIFEST_FILENAME)
        perm_notes = (
            f"approval={manifest.spec.policy.approval}",
            f"sandbox.network={manifest.spec.policy.sandbox.network}",
            f"sandbox.shell={manifest.spec.policy.sandbox.shell}",
        )
        review = ForgeReviewReport(
            approved=approved,
            summary=summary,
            diff_files=tuple(sorted(diffs)),
            permission_changes=perm_notes,
            l1_passed=l1_ok,
            l2_passed=l2_ok,
            l3_passed=l3_ok,
            reviewer=who.user_id or who.actor,
            reviewed_at=self._at(),
        )
        return await self._save_and_mirror(who, rec.model_copy(update={
            "review": review,
            "status": "reviewed" if approved else "editing",
            "updated_at": self._at(),
        }))

    async def publish_draft(
        self, who: Principal, draft_id: str, *, activate: bool = True,
    ) -> tuple[ForgeDraftRecord, ReleaseNode]:
        """造匠发布一律拒绝：造出来的包只能经进化流水线按评测发布（第 4 波 E1，设计稿 5.2）。

        签名保留，调用方（HTTP 与管家工具）拿到的是明确的 403，而不是「接口不存在」。

        Raises:
            PermissionDeniedError: 总是抛出。
        """
        raise PermissionDeniedError("造匠发布要经进化流水线")

    async def rollback_artisan(
        self,
        who: Principal,
        package_name: str,
        *,
        to_release_id: str,
        mode: Literal["retired", "revoked"] = "retired",
    ) -> ReleaseNode:
        """L1 匠人安全回退：查权限 → 查目标（存在、不是吊销）→ 活性快检 → 写账本 → 激活。

        激活失败时把账本恢复到写之前（新节点吊销、原生效节点复原），再原样上抛。

        Raises:
            PermissionDeniedError: 调用者不是租户管理员（账本不动）。
            ConflictError: 目标已被吊销、与层或名字不符、或制品已失效（账本不动）。
        """
        tenant = who.require_tenant_admin()

        async def _check_alive(target: ReleaseNode) -> bool:
            try:
                await self._platform.packages.resolve(tenant, package_name, target.version)
                return True
            except Exception:
                return False

        node = await self._releases.rollback(
            tenant,
            layer="artisan",
            target_name=package_name,
            to_release_id=to_release_id,
            actor=who.user_id or who.actor,
            prior_state=mode,
            liveness_check=_check_alive,
        )
        try:
            await self._platform.packages.activate(who, package_name, node.version)
        except BaseException:
            # 账本已写、激活没成（含被取消）：恢复生效指针，不留指向未激活版本的 active
            await self._restore_ledger(tenant, node)
            raise
        return node

    async def _restore_ledger(self, tenant: str, node: ReleaseNode) -> None:
        """回退激活失败后恢复账本；恢复放在 ``shield`` 里，取消不会打断它。

        恢复本身失败时记一条带堆栈的错误日志再返回，由调用方原样抛出激活的原始异常——恢复的错误
        不能盖掉真正的原因；账本此时需要运维按日志处理。
        """
        try:
            await asyncio.shield(self._releases.restore_after_failed_rollback(tenant, node))
        except Exception:
            logger.exception(
                "匠人回退激活失败后恢复发布账本也失败：租户 %s，新节点 %s 需要人工处理",
                tenant, node.release_id,
            )
