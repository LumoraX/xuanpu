# L14 底线修复 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修掉规划总览第 1 节第 1–5、7、8、9 条：造匠、市场、浏览器、IM 外推默认关；进程级插件操作只给平台管理员；执行现场只给本人看；内核切流要人工批准。

**Architecture:** 只改旧代码（`/v1`、`warden/`），不碰 `/v2` 与跨线端口。开关放在本线配置段 `v1.baseline`（`BaselineSection`），由 `Platform` 构造参数 `baseline` 注入；内置插件登记从 `platform.py` 挪到本线目录的 `server/kernel/plugins/builtin_registry.py`，按开关逐个登记、懒导入。

**Tech Stack:** Python 3.12、FastAPI、pydantic v2、pytest（asyncio auto）、httpx ASGITransport。

**Spec:** `docs/superpowers/specs/2026-11-30-v1-l14-baseline-fixes.md`（下称「设计稿」）。行号以 2026-11-30 主线为准，2026-11-30 本计划写作时已逐条复核，与 `v1/integration@69ce854` 一致。

## Global Constraints

- 模块顶部 `from __future__ import annotations`；所有 module/class/function 写中文 docstring；文件 ≤ 800 行、函数 ≤ 80 行；禁止 silent fallback；业务代码禁止 `os.getenv`；注释、commit message 用中文；commit 末尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。
- 只改本线名下文件：`server/contexts/evolution/**`、`server/kernel/plugins/**`、`server/api/{forge,plugins,transcripts,traces,marketplace,capabilities}.py`、`server/contexts/steward/butler/ops_tools.py`、`server/platform.py`、`warden/**`、`server/kernel/config_sections/baseline.py`、对应测试、`docs/architecture/`、`docs/guides/` 里描述这些的段落。
- 不新增跨上下文直接 import，不新增 kernel→contexts 依赖（`scripts/ci/boundaries.sh` ≤ `BROKEN_CONTRACTS=3 VIOLATIONS=389`）。
- 工具：`/Volumes/ExternalSSD/Codes/LuramoX/xuanpu/.venv/bin/{python,ruff,mypy}`，在工作树 `/Volumes/ExternalSSD/Codes/LuramoX/xuanpu/.worktrees/l14-baseline-fixes` 里跑；pytest 加 `-p no:cacheprovider`；git add/commit 要沙盒外执行。
- 现有测试按新行为改写断言，不删用例来躲红；每处改写在提交说明里写一句理由。
- 文案（设计稿钉死的，原样用）：`造匠发布要经进化流水线`、`造匠没有开放`、`L2 要在沙盒里跑，尚未接入`、`请在玄圃里拍板`。

## Review Focus

1. **`builtin_plugins` 只写了一部分键**（如只写 `browser-sandbox: true`）：其余插件取默认值，而不是全部被关掉。→ Task 1 测试 `test_builtin_plugins_partial_override_keeps_defaults`。
2. **租户管理员 API key（不代员工，`user_id=None`）调 transcript 接口**：一样 403，不能因为是管理员就放行。→ Task 3 测试 `test_transcripts_require_employee_identity`。
3. **回退后激活失败**：账本的生效指针回到回退前那个节点，不留两个 active、也不留指向未激活版本的 active。→ Task 2 测试 `test_rollback_restores_ledger_when_activation_fails`。
4. **同一租户两次并发派发 IM 卡片**：只生成一把签名密钥，先派的卡片验签仍然通过。→ Task 4 测试 `test_signing_key_created_once_under_concurrency`。
5. **对已挂载的插件调 `mount`、对 `registered`/`failed` 状态调 `mount`**：前者原样返回、后者 409，不会重复挂第二份路由。→ Task 3 测试 `test_mount_only_remounts_unmounted_plugins`。

---

### Task 1: 本线配置段、按开关登记内置插件、启动拦空名单

**Files:**
- Modify: `server/kernel/config_sections/baseline.py`
- Create: `server/kernel/plugins/builtin_registry.py`
- Modify: `server/platform.py`（构造参数、第 419–456 行的插件登记挪走、启动检查）
- Test: `tests/server/plugins/test_baseline_switches.py`（新建）
- Modify（只为启动检查）：用 `DurableExecutionConfig/TriggerConfig/ActivityConfig(enabled=True)` 且名单为空去构造 `Platform` 的测试，补上本用例的租户（多为 `tenant_ids=("acme",)`）。用全量测试找出它们；只改构造 `Platform` 的那几处，不改只构造服务的用例。

**Interfaces:**
- Produces:
  - `BUILTIN_PLUGIN_DEFAULTS: dict[str, bool]`（`baseline.py`）= `{"custom-records": True, "topic-watch": True, "proactive-briefing": True, "people-graph": True, "doc-taxonomy": True, "browser-sandbox": False, "im-outreach": False}`。
  - `class BaselineSection(LaneSection)`：`forge_enabled: bool = False`、`marketplace_enabled: bool = False`、`builtin_plugins: dict[str, bool] = BUILTIN_PLUGIN_DEFAULTS 的副本`。`field_validator("builtin_plugins", mode="before")`：未知键抛 `ValueError`（消息含该键与可用名字）；给出的键覆盖默认值，没给的取默认值。
  - `class AllowlistLike(Protocol)`：`enabled: bool`、`tenant_ids: tuple[str, ...]`（只读属性）。
  - `reject_open_allowlists(sections: Mapping[str, AllowlistLike]) -> None`（`baseline.py`）：任一 `enabled and not tenant_ids` 抛 `ValueError`，消息含 `<名字>.tenant_ids`（如 `durable_execution.tenant_ids`），说明空名单不再表示全部租户。键名就是配置段名：`durable_execution`、`task_triggers`、`task_activity`。
  - `register_builtin_plugins(platform: Platform, enabled: Mapping[str, bool], *, im_transport: ChannelTransport | None) -> tuple[str, ...]`（`builtin_registry.py`）：按 `BUILTIN_PLUGIN_DEFAULTS` 的顺序，只为开着的名字**在函数内**导入对应类并 `platform.plugins.register(...)`；返回登记了的 id。浏览器插件 `BrowserSandboxBackendPlugin(artifacts=platform.trace_artifacts)`；IM 外推 `ImOutreachChannelPlugin(transport=im_transport)`（不再传 `data_dir`）。
  - `Platform.__init__` 新增关键字参数 `baseline: BaselineSection | None = None`、`im_outreach_transport: ChannelTransport | None = None`；属性 `self.baseline: BaselineSection`（`None` 时用 `BaselineSection()`）。`__init__` 最先调用 `reject_open_allowlists({"durable_execution": ..., "task_triggers": ..., "task_activity": ...})`（用传入值或各自默认值）。
- Consumes: 无。

- [ ] **Step 1: 写失败测试** `tests/server/plugins/test_baseline_switches.py`
  - `test_default_section_is_v1_safe_state`：`BaselineSection()` 的三项等于上面的默认值。
  - `test_builtin_plugins_partial_override_keeps_defaults`：`BaselineSection(builtin_plugins={"browser-sandbox": True}).builtin_plugins["custom-records"] is True` 且 `["browser-sandbox"] is True`、`["im-outreach"] is False`。
  - `test_unknown_builtin_plugin_name_rejected`：`pytest.raises(ValidationError, match="no-such")`。
  - `test_reject_open_allowlists_names_field`：三个名字各参数化一次，`enabled=True, tenant_ids=()` → `ValueError`，`match=f"{name}.tenant_ids"`；`tenant_ids=("acme",)` 或 `enabled=False` 不抛。
  - `test_platform_refuses_open_durable_allowlist`（用 `world` 夹具里的现成依赖，照 `World.sibling` 的写法构造第二个 `Platform`，传 `durable_execution=DurableExecutionConfig(enabled=True)`）→ `ValueError`，`match="durable_execution.tenant_ids"`。
  - `test_default_platform_registers_five_plugins`（`world`）：`{r.plugin_id for r in world.platform.plugins.list_plugins()}` 等于五个默认开着的 id，不含 `browser-sandbox`、`im-outreach`。
  - `test_importing_platform_does_not_import_playwright`：子进程 `sys.executable -c "import sys, server.platform, server.api.app; import server.kernel.plugins.builtin_registry; assert 'playwright' not in sys.modules"`，`cwd` 为工作树根，返回码 0。
- [ ] **Step 2:** 跑 `.../python -m pytest -p no:cacheprovider -q tests/server/plugins/test_baseline_switches.py`，预期 FAIL（导入不到新名字）。
- [ ] **Step 3:** 实现上面的 Interfaces；`platform.py` 第 419–428、447–456 行的插件导入与登记换成一次 `register_builtin_plugins(self, self.baseline.builtin_plugins, im_transport=im_outreach_transport)`（放在原位置，`self.trace_artifacts` 之后）。`Platform` 的 docstring 补两个参数。
- [ ] **Step 4:** 跑本任务测试 PASS；再跑全量默认测试（后台，约 10–15 分钟），把因启动检查变红的 `Platform` 构造处补上租户名单，直到 0 failed。
- [ ] **Step 5:** ruff、mypy（本任务文件）干净；提交 `L14：本线配置段与按开关登记内置插件，启动拦住空名单`（说明里列出补了名单的测试文件与理由：空名单不再表示全部租户）。

### Task 2: 造匠与市场收紧（第 1、2、3 条）

**Files:**
- Modify: `server/api/forge.py`、`server/api/marketplace.py`
- Modify: `server/contexts/evolution/forge/service.py`、`server/contexts/evolution/forge/releases.py`
- Modify: `server/contexts/steward/butler/ops_tools.py`（只改 `run_forge_artisan`）
- Test: `tests/server/forge/test_forge_baseline.py`（新建）；改写 `tests/server/forge/test_artisan_forge.py`、`tests/server/butler/test_butler_forge_and_diagnosis_tools.py`（forge 部分）、`tests/server/butler/test_p0_review_fixes.py`（造匠部分）、`tests/server/plugins/test_final_audit_fixes.py`（`test_forge_mirrors_every_status_transition_to_controlplane`）、`tests/server/plugins/test_microkernel_plugins.py`（造匠发布那段）、`tests/server/test_marketplace.py`、以及全量测试里因此变红的其他造匠/市场用例。

**Interfaces:**
- Consumes: `platform.baseline.forge_enabled`、`platform.baseline.marketplace_enabled`（Task 1）。测试里打开：`platform.baseline = BaselineSection(forge_enabled=True)`，在 `create_app(platform)` **之前**设（路由工厂构造时读开关；与 `test_marketplace.py` 替换 `p.marketplace` 的既有写法一致）。
- Produces:
  - `forge_router(platform)`、`marketplace_router(platform)`：开关关着时返回空的 `APIRouter()`（因而 404）。
  - `ArtisanForgeService.run_gates(who: Principal, draft_id: str) -> dict[str, Any]`：返回 `{"passed": bool, "l1": dict, "l2": dict | None, "l3": dict | None}`；前一级不过就不跑下一级，没跑的为 `None`。HTTP `/gates` 与工具 `run_gates` 都改调它。
  - `ArtisanForgeService.publish_draft(...)`：签名不变，一进来就 `raise PermissionDeniedError("造匠发布要经进化流水线")`；删掉原来的打包发布代码与随之不用的导入。
  - `ReleaseLedgerService.get(tenant_id: str, release_id: str) -> ReleaseNode`；`ReleaseLedgerService.rollback` 在写账本前若目标 `state == "revoked"` 抛 `ConflictError`（消息含「已被吊销」）。
  - `ReleaseLedgerService.restore_after_failed_rollback(tenant_id: str, created: ReleaseNode) -> None`：账本只追加，恢复做法是把 `created` 置 `revoked`，再把 `created.rollback_of`（回退前的生效节点，若有）置回 `active`。
- 行为（设计稿第 5.1–5.3 节）：
  - 造匠打开时：`create_draft`、`checkout_draft`、`_require_draft`（因而改草稿、跑门禁、看 diff、审核）先 `who.require_tenant_admin()`。
  - `run_l2_unit_tests`：删掉起子进程的代码与 `sys` 导入；没有 `tests/test_*.py` 时 `passed=False, summary="草稿没有测试，L2 不通过"`；有测试时 `passed=False, summary="L2 要在沙盒里跑，尚未接入"`；草稿状态回 `editing`。
  - `run_l3_eval_check`：逻辑不变，摘要改为通过时 `f"L3 只检查评测声明（{n} 条用例），不是行为评测"`、不过时 `"L3 评测声明检查未通过（只检查声明，不是行为评测）"`。
  - `review_draft`：`approved=True` 且 `who.user_id or who.actor` 等于 `rec.user_id` 时先抛 `PermissionDeniedError`（「审核不能批准自己写的草稿」），在门禁检查之前。
  - `/v1/releases/...` 三个路由先 `who.require_tenant_admin()`；`rollback_artisan` 顺序：`require_tenant_admin` → `releases.get` 目标存在且不是 `revoked`（由 `rollback` 保证）→ 活性检查 → 写账本 → `packages.activate`；激活抛异常时调 `restore_after_failed_rollback` 再原样上抛。
  - `run_forge_artisan`：开头 `if not platform.baseline.forge_enabled: return {"ok": False, "message": "造匠没有开放"}`（在管理员检查之前）；`run_gates` 改调服务的 `run_gates`。

- [ ] **Step 1: 写失败测试** `tests/server/forge/test_forge_baseline.py`（验收 1–4）：
  - `test_forge_and_marketplace_routes_404_by_default`：默认开关下 `POST /v1/forge/drafts`、`GET /v1/releases/artisan/x`、`POST /v1/releases/artisan/x/disable`、`GET /v1/marketplace/items` 均 404。
  - `test_forge_artisan_tool_says_closed_by_default`：`run_forge_artisan(platform, turn, {"op": "create_draft", ...})` 返回 `{"ok": False, "message": "造匠没有开放"}`（`turn` 用 `SimpleNamespace(who=admin_principal)`）。
  - `test_member_cannot_create_draft`：打开造匠，成员 `POST /v1/forge/drafts` → 403。
  - `test_l2_never_runs_draft_code_on_host`：管理员建草稿，内容补丁写 `tests/test_x.py`，内容为在 `tmp_path / "pwned"` 创建文件；`POST /gates` 后 `not (tmp_path / "pwned").exists()`，`l2["passed"] is False`，`l2["summary"] == "L2 要在沙盒里跑，尚未接入"`，`l3 is None`。
  - `test_l2_without_tests_fails`：没有测试的草稿 `run_l2_unit_tests` → `passed is False`。
  - `test_gates_stop_at_first_failure`：L1 不过（内容补丁写一个语法错误的 `skills/<entry>/x.py`）→ `l2 is None and l3 is None`。
  - `test_publish_forbidden_even_for_admin`：`POST /publish` → 403，响应含「造匠发布要经进化流水线」。
  - `test_author_cannot_approve_own_draft`：作者（管理员）`review approved=True` → 403。
  - `test_member_release_ops_forbidden_and_ledger_untouched`：先用 `platform.releases.promote` 造两代节点；成员调 `list`、`disable`、`rollback` 均 403；前后 `history(...)` 的 `model_dump_json()` 列表相等。
  - `test_rollback_to_revoked_node_refused`：管理员回退到已 `revoked` 的节点 → 409，账本不变。
  - `test_rollback_restores_ledger_when_activation_fails`：`monkeypatch` `platform.packages.activate` 抛 `RuntimeError`；回退后 `active(...)` 仍是回退前那个节点的 `release_id`，新节点 `state == "revoked"`。（活性检查用 `monkeypatch` 让 `packages.resolve` 成功。）
- [ ] **Step 2:** 跑新测试，预期 FAIL。
- [ ] **Step 3:** 按 Interfaces 与行为实现。
- [ ] **Step 4:** 新测试 PASS；改写上面列出的旧测试（打开开关、发布与回退改为直接用 `platform.releases.promote` 与 `platform.packages.publish` 造数据；断言 L2 不再默认通过）；跑 `tests/server/forge tests/server/butler tests/server/plugins tests/server/test_marketplace.py tests/server/test_http_api.py` 全绿。
- [ ] **Step 5:** ruff、mypy 干净；提交 `L14：造匠与市场默认关，L2 不在主机执行，发布一律拒绝，发布节点只给管理员`。

### Task 3: 插件挂卸只给平台管理员；执行现场只给本人（第 4、5 条）

**Files:**
- Modify: `server/api/plugins.py`、`server/kernel/plugins/host.py`、`server/api/transcripts.py`
- Modify: `server/contexts/steward/butler/ops_tools.py`（只改 `run_diagnose_trace`）
- Test: `tests/server/plugins/test_plugin_ops_admin.py`（新建）、`tests/server/transcripts/test_transcripts_self_only.py`（新建）；改写 `tests/server/plugins/test_microkernel_plugins.py`（卸载权限那段）、`tests/server/transcripts/test_transcripts.py`、`tests/server/butler/test_butler_forge_and_diagnosis_tools.py`（diagnose 部分）。

**Interfaces:**
- Produces:
  - `PLATFORM_AUDIT_SCOPE = "_platform"`（`host.py`）：进程级操作的留痕写在这个作用域下。租户 id 必须小写字母开头（`validate_tenant_id`），所以不会与真实租户相撞。
  - `PluginHost.record(plugin_id: str) -> PluginRecord`（不存在抛 `NotFoundError`）。
  - `PluginHost.remount(plugin_id: str) -> PluginRecord`：`mounted` 原样返回；`unmounted` 经现有 `mount()` 挂回；其他状态抛 `ConflictError`。
  - `POST /v1/plugins/{id}/unmount`：`who.require_platform_admin()`；改正 docstring 与模块说明。`POST /v1/plugins/{id}/mount`（新增）：同样只给平台管理员，调 `remount`。两者成功后 `await platform.audit.control(who, PLATFORM_AUDIT_SCOPE, "plugin_unmounted" | "plugin_mounted", {"plugin_id": id, "before": 前状态, "after": 后状态})`。
  - transcripts 三个路由：`who.user_id is None` → `PermissionDeniedError("执行记录只给本人看，要以员工本人身份调用")`；否则 `scoped_user = who.user_id`。
  - `run_diagnose_trace`：去掉管理员分支；`turn.who.user_id is None` 抛 `PermissionDeniedError`；`list_failed`、`list_spans`、`summarize_root_cause` 只留 `r.user_id == who.user_id`；`read_transcript` 不是本人抛 `NotFoundError`，并把 `user_id=who.user_id` 传给 `platform.transcripts.read`。模块 docstring 同步。`_is_admin` 只剩 `run_forge_artisan` 用。

- [ ] **Step 1: 写失败测试**
  - `test_plugin_ops_admin.py`（`world`；平台管理员用 `ROOT_PRINCIPAL` 或根凭据经 `create_app` + `dependency_overrides[caller]`）：
    - `test_tenant_admin_cannot_unmount`：`world.admin` 调 unmount → 403，`custom-records` 仍 `mounted`。
    - `test_platform_admin_unmount_then_mount_without_restart`：unmount → `unmounted`；mount → `mounted`；`dispatch_http` 能再访问 `custom-records` 的一条路由；`platform.store.query_audit(PLATFORM_AUDIT_SCOPE, ...)` 里有 `plugin_unmounted` 与 `plugin_mounted` 各一条，`data` 含 `plugin_id`、`before`、`after`。（查询用 `AuditQuery` 的现有构造方式；实现前先确认内存与 Postgres 控制面写入不校验租户存在。）
    - `test_mount_only_remounts_unmounted_plugins`：对 `mounted` 调 mount → 200 且状态不变、路由只有一份；把某个条目状态设为 `failed` 后调 mount → 409。
  - `test_transcripts_self_only.py`：
    - `test_admin_sees_only_own_transcripts`：同租户两名员工 A（管理员）、B（成员），给 B 写一条 transcript 索引（照 `test_transcripts.py` 现有的写法）；A 以员工身份调三个接口 → 列表为空、切片 404。
    - `test_transcripts_require_employee_identity`：成员 API key（`world.member`）与管理员 API key（`world.admin`，均 `user_id=None`）调三个接口 → 403。
    - `test_diagnose_trace_admin_cannot_read_others`：A 经 `run_diagnose_trace` 的 `list_failed`、`list_spans` 看不到 B 的；`read_transcript` B 的 span → `NotFoundError`。
- [ ] **Step 2:** 跑新测试，预期 FAIL。
- [ ] **Step 3:** 按 Interfaces 实现。
- [ ] **Step 4:** 新测试 PASS；改写旧测试中「管理员读全租户」「租户管理员卸载」的断言；跑 `tests/server/plugins tests/server/transcripts tests/server/butler` 全绿。
- [ ] **Step 5:** ruff、mypy 干净；提交 `L14：插件挂卸只给平台管理员并留痕，执行现场只给本人看`。

### Task 4: IM 外推收紧（第 9 条）

**Files:**
- Modify: `server/kernel/plugins/builtin/channel_plugins.py`、`server/kernel/plugins/builtin_registry.py`
- Test: `tests/server/plugins/test_im_outreach_baseline.py`（新建）；改写 `tests/server/plugins/test_im_outreach_and_forge_mirror.py`、`tests/server/plugins/test_final_audit_fixes.py`（`test_briefing_delivered_event_auto_dispatches_im_outreach_card`、`test_im_outreach_hmac_secret_persists_across_restart`）。

**Interfaces:**
- Consumes: `register_builtin_plugins`（Task 1）；`platform.vault: SecretVault`（`get` 缺失抛 `SecretMissingError`，`put(..., actor=...)`）。
- Produces:
  - `SIGNING_SECRET_NAME = "im-outreach-hmac"`。
  - `ImOutreachChannelPlugin(*, transport: ChannelTransport | None = None)`：去掉 `callback_secret`、`data_dir` 参数与 `_load_or_create_signing_secret`。`mount` 在 `transport is None` 时抛 `ConflictError("im-outreach 没有配置发送器，拒绝挂载（DryRunChannelTransport 只给测试用）")`。
  - 签名密钥按租户：`async def _signing_secret(self, tenant_id: str) -> str`，从 `ctx.platform.vault` 取 `SIGNING_SECRET_NAME`，缺失时生成 `secrets.token_hex(32)` 并 `put(..., actor="system:im-outreach")`；每个租户一把 `asyncio.Lock`，锁内先取后建。
  - `purge_legacy_signing_key(data_dir: Path) -> bool`：删 `data_dir / "secrets" / "im_outreach_hmac.key"`，返回是否删了。`register_builtin_plugins` 无论 IM 外推开没开都调用一次（用 `platform.data_dir`），删到时记一条 INFO 日志。
  - 派发：`approval_card` 只给一个 `view`（「在玄圃里查看」）按钮；其他卡片保留 `ignore`（「暂不关注」，只影响提醒习惯，不是决定）。响应只含 `delivered`、`card_id`、`channel`、`receipt`、`actions=[{"action", "label"}]`——不含 `card_payload`、不含任何签名。
  - 回调：`action in ("approve", "reject")` → 直接返回 `{"status": "refused", "message": "请在玄圃里拍板", "link": "/", "card_id": ...}`，不验签、不改记录；`view` 验签后返回 `{"status": <记录现状>, "link": "/", "card_id": ...}`，不改记录；`ignore` 保持原行为；其他动作 `InvalidRequestError`。
  - 默认发送器类 `DryRunChannelTransport` 保留，docstring 写明只给测试。

- [ ] **Step 1: 写失败测试** `tests/server/plugins/test_im_outreach_baseline.py`（验收 10）：
  - `test_plugin_refuses_mount_without_transport`：`world.platform.plugins.register(ImOutreachChannelPlugin())`，`mount("im-outreach")` 抛 `ConflictError`，`match="发送器"`。
  - `test_platform_with_im_outreach_on_but_no_transport_fails_start`：照 `World.sibling` 构造平台，`baseline=BaselineSection(builtin_plugins={"im-outreach": True})`，`start()` 抛 `ConflictError`；随后 `close()`。
  - `test_signing_key_in_vault_and_legacy_file_removed`：先在 `world.data_dir / "secrets" / "im_outreach_hmac.key"` 写一个旧文件；登记带 `DryRunChannelTransport()` 的插件并挂载、派发一张卡；`"im-outreach-hmac" in await vault.names("acme")`；再调 `register_builtin_plugins` 或 `purge_legacy_signing_key(world.data_dir)` 后文件不存在。
  - `test_dispatch_response_has_no_signature`：派发 `approval_card`，响应键集合 ⊆ `{"delivered", "card_id", "channel", "receipt", "actions"}`，`actions == [{"action": "view", "label": "在玄圃里查看"}]`。
  - `test_callback_approve_refused_and_record_unchanged`：派发后带 `action="approve"` 回调 → `message == "请在玄圃里拍板"`；`deliveries` 记录的 `status` 仍是 `sent`、`version` 不变。
  - `test_signing_key_created_once_under_concurrency`：`asyncio.gather` 两次派发；`view` 回调用第一张卡的签名（从投递记录里取不到签名，就用 `sign_card_callback(await vault.get("acme", SIGNING_SECRET_NAME), ...)` 算）验签通过；vault 里只有一把。
- [ ] **Step 2:** 跑新测试，预期 FAIL。
- [ ] **Step 3:** 按 Interfaces 实现。
- [ ] **Step 4:** 新测试 PASS；旧 IM 测试改为手动登记带 `DryRunChannelTransport()` 的插件，删掉「密钥文件跨重启」断言、改为「密钥在保管库、跨插件实例不变」；跑 `tests/server/plugins` 全绿。
- [ ] **Step 5:** ruff、mypy 干净；提交 `L14：IM 外推不接拍板，签名密钥进保管库，没配发送器不挂载`。

### Task 5: 内核切流要人工批准（第 7 条）

**Files:**
- Create: `warden/approval.py`
- Modify: `warden/l3_blue_green_release.py`、`warden/supervisor.py`、`warden/worktree_evolve.py`
- Test: `tests/server/plugins/test_l0_human_approval.py`（新建）；改写 `tests/server/plugins/test_l0_supervisor.py`、`tests/server/plugins/test_l0_golden_and_worktree.py`、`tests/server/butler/test_m4_hybrid_recall_and_l3_release.py`（L3 账本那条）、`tests/server/plugins/test_final_audit_fixes.py`（`test_l0_supervisor_cli_entrypoints_work_standalone`）。

**Interfaces:**
- Produces（`warden/approval.py`）：
  - `candidate_digest(platform_commit: str, kernel_commit: str, migration_version: int) -> str`：`hashlib.sha256(f"{platform_commit}\n{kernel_commit}\n{migration_version}".encode()).hexdigest()`。
  - `class HumanApproval(BaseModel)`（frozen、extra=forbid）：`approver: str`（非空）、`candidate_digest: str`（64 位十六进制）、`approved_at: datetime`、`note: str = ""`。
  - `class ApprovalError(RuntimeError)`。
  - `verify_approval(approval: HumanApproval | None, *, platform_commit: str, kernel_commit: str, migration_version: int) -> HumanApproval`：`None` 抛 `ApprovalError("内核切流需要人工批准")`；摘要不符抛 `ApprovalError("批准与候选版本对不上")`。
- 改动：
  - `KernelReleaseNode` 加 `approved_by: str | None = None`（旧账本能照常读）。
  - `KernelReleaseLedger.promote(..., approval: HumanApproval | None)`：`approval` 为必填关键字参数（无默认值）；第一件事 `verify_approval`，失败时账本文件不动；新节点 `approved_by=approval.approver`。`rollback` 不变（回到已验证节点不要批准）。
  - `L0Supervisor.promote_with_watchdog(..., approval: HumanApproval | None)`：必填关键字参数。门禁前依次：`gate_runner is None` → 返回 `promoted=False`、`reason` 含「没有配置门禁」；`verify_approval` 失败 → 返回 `promoted=False`、`reason` 含 `ApprovalError` 的消息；都不写账本。通过后把 `approval` 传给 `ledger.promote`。`evaluate_candidate` 不变（工作树预检命令仍用它）。
  - `evolve_kernel_from_worktree(..., approval: HumanApproval | None)`：必填关键字参数，原样传下去。
  - `l3_blue_green_release.main(argv: list[str], *, input_fn: Callable[[str], str] = input) -> int`：`promote` 子命令加 `--approved-by`（`required=True`）；算出摘要后打印它，`input_fn` 提示输入前 8 位；不符打印「确认码不符，未切流」并返回 2，账本不动；相符则构造 `HumanApproval(approver=..., candidate_digest=..., approved_at=now)` 调 `promote`。不提供跳过确认的参数。

- [ ] **Step 1: 写失败测试** `tests/server/plugins/test_l0_human_approval.py`（验收 7；健康探针用 `lambda _url: True`，账本在 `tmp_path`）：
  - `test_promote_without_approval_rejected_ledger_unchanged`、`test_promote_with_mismatched_digest_rejected`、`test_promote_without_gate_runner_rejected`：`promote_with_watchdog` 返回 `promoted is False`，账本文件不存在（或内容与之前逐字节相同）。
  - `test_promote_with_matching_approval_records_approver`：`gate_runner=lambda: []`，批准摘要正确 → `promoted is True`，`ledger.active().approved_by == "ops-alice"`。
  - `test_ledger_promote_requires_approval_directly`：`KernelReleaseLedger.promote(..., approval=None)` 抛 `ApprovalError`。
  - `test_cli_promote_requires_approved_by`：`main(["--ledger", p, "promote", "--migration", "40"])` → `SystemExit`（argparse 缺必填）。
  - `test_cli_promote_wrong_confirmation_refused` / `test_cli_promote_right_confirmation_promotes`：`monkeypatch` `_git_rev` 返回固定值；`input_fn` 返回错的 / 摘要前 8 位；分别断言返回 2 且账本不存在、返回 0 且 `approved_by` 对。
- [ ] **Step 2:** 跑新测试，预期 FAIL。
- [ ] **Step 3:** 按上面实现；模块 docstring 写明「人工批准」一步。
- [ ] **Step 4:** 新测试 PASS；旧 L0 / L3 测试补上 `gate_runner` 与正确的 `approval`；跑 `tests/server/plugins tests/server/butler/test_m4_hybrid_recall_and_l3_release.py` 全绿。
- [ ] **Step 5:** ruff、mypy 干净；提交 `L0：内核切流要与候选版本对得上的人工批准，没配门禁时拒绝`。

### Task 6: 文档、路线图与完成定义

**Files:**
- Modify: `docs/guides/operations.md`（「第一版配置」下加 `#### v1.baseline` 小节：三个键、默认值、未知插件名启动失败、三个空名单启动失败、浏览器插件违背 ADR 0034 只给确需的运维打开、IM 外推第一版没有发送器所以打开会启动失败；插件挂卸改为平台管理员；L3 命令行 `promote --approved-by` 与确认码）
- Modify: `docs/architecture/` 里讲造匠、发布节点、插件挂卸、transcript、`diagnose_trace`、IM 外推、L0 的段落（用 `grep -rn "造匠\|forge\|unmount\|transcript\|diagnose_trace\|im-outreach\|L0" docs/architecture` 找）
- Modify: `docs/roadmap.md` 第 1 节删掉第 1–5、7、8、9 行（保留编号空缺）
- Modify: 设计稿第 8 节末尾加「契约变更请求（第 1 波）」：`server/bootstrap.py` 的 `open_platform` 里给 `Platform(...)` 加一行 `baseline=config.v1.baseline`（W0b 文件，本线不改；不加时生产按默认安全值运行、配置里的 `v1.baseline` 不生效）
- 产品差距第 5 节按验收 11 留给合并者改写（在报告里写明）

- [ ] **Step 1:** 写文档。
- [ ] **Step 2:** 完成定义：全量默认测试、Postgres 标记测试、门禁 ruff、mypy、边界报告，输出贴进报告。
- [ ] **Step 3:** 全分支审查（评审子代理），修掉问题，再跑一遍受影响的测试。
- [ ] **Step 4:** 提交 `L14：文档与路线图同步底线修复`；写 `.superpowers/lane-report.md`。
