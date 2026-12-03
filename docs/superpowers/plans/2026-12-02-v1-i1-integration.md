# I1 端到端接线与开关 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把第 1 波 14 条线接成一个能用的第一版：开关打开时全量测试绿，六个端到端场景只换模型、用全部真实现跑通，新主人默认走第一版，并收掉第 1 波留给 I1 的安全与接线尾巴。

**Architecture:** 不新造组件。开关打开时由 `server/composition/` 的各线 `compose` 接上真实现；测试会话用 `XUANPU_TEST_V1=on` 把 `V1Config.enabled` 的默认值改成开，跑同一套全量用例暴露接线问题。端到端场景放 `tests/e2e/v1/`，经真的 `create_app` + `compose_all`（SQLite 单人存储），只用 `overrides` 把 `ModelGateway` 换成脚本模型，外部来源只在供应商 HTTP 层打桩（`httpx.MockTransport`）。契约的改动一律是加法，登记进 W0b 设计稿第 12.1 节。

**Tech Stack:** Python 3.12、FastAPI、anyio、pydantic v2、pytest（asyncio auto）、httpx MockTransport、SQLite（aiosqlite）。

**Spec:** [执行计划第 2 波 Task 2.1](2026-11-30-v1-execution.md#task-21-i1-端到端接线与开关)、[总设计稿](../specs/2026-11-30-v1-program.md)、[W0b 契约](../specs/2026-11-30-w0-contracts.md)、[产品目标](../../product.md)。

## Global Constraints

- 契约只加不改：新字段一律带默认值、放在已有字段之后；每一处登记进 W0b 设计稿第 12.1 节的表（「第 2 波 I1：……」）。
- 开关 `v1.enabled` 的配置默认值仍是关（旧租户照旧）；「新主人默认走第一版」指开关打开的部署里新注册的主人只看到第一版入口（Task 6）。
- 不新增跨上下文直接 import、不新增 kernel→contexts 依赖；`scripts/ci/boundaries.sh` ≤ `BROKEN_CONTRACTS=3 VIOLATIONS=389`。
- 端到端场景不得用 `tests/fakes/` 里的端口假实现；只换 `ModelGateway`（脚本模型）与供应商 HTTP（MockTransport）。
- AGENTS.md 实现约束全部适用（中文 docstring、`from __future__ import annotations`、文件 ≤ 800 行、函数 ≤ 80 行、禁止 silent fallback、业务代码不 `os.getenv`）。
- 完成定义：开关关、开各跑一次全量（`XUANPU_TEST_V1=on`），Postgres 标记用例、门禁 ruff、mypy、边界报告。

## Review Focus

1. **外来内容借派工洗白**：交代里夹着外部标签的内容派给匠人后，成果被当成主人的话——Task 2 的用例断言成果的标签取交代与输入里最严的那一个。
2. **两个实例同时跑同一个数据目录**：第二个实例抢不到锁必须拒绝启动、说清原因，而不是两边都跑——Task 3 的用例起两个锁持有者。
3. **注销后旧员工身份还能登录或还留着凭据**：Task 3 断言注销后身份与凭据记录都不存在。
4. **开关打开后旧页面仍把新主人带进「一次分流」**：Task 6 断言新主人访问 `/` 拿到第一版页面，旧租户照旧。
5. **重启后在办的事丢了**：Task 7 场景一在同一个 SQLite 数据目录上关掉再起一次应用，概览里仍有那件事。

---

### Task 1: 开关打开时跑全量，修接线

**Files:**
- Modify: `tests/conftest.py`（`XUANPU_TEST_V1`、`v1_forced_on`、`force_v1_default_on`，`v1_off` 标记跳过）、`pyproject.toml`（登记 `v1_off` 标记）
- Modify: 专验开关关着的用例加 `@pytest.mark.v1_off`
- Modify: `server/composition/*.py` 与暴露出问题的各处（按失败逐条修）
- Test: `tests/meta/test_v1_switch_env.py`

- [x] 写 `test_v1_forced_on_parses`（开关改成默认开以后，换成 `tests/meta/test_v1_switch_env.py` 的 `test_v1_forced_off_parses`：`XUANPU_TEST_V1=off` 验关着的旧形态）（`""`、`off` → False；`on` → True；`yes` → `pytest.UsageError`）。
- [x] 后台跑 `XUANPU_TEST_V1=on python -m pytest -q -p no:cacheprovider`，失败按根因分组记进 `.superpowers/v1on-failures.md`。
- [x] 专验关着的用例打 `v1_off`；其余每组按根因修（systematic-debugging），每组修完跑对应目录。
- [x] 重跑开关打开的全量到 0 failed，提交。

### Task 2: 标签如实传到匠人与日程（安全）

**Files:**
- Modify: `server/contexts/workshop/api.py`（`JobSpec.labels: tuple[Label, ...] = ()`）、`server/contexts/agenda/api.py`（`Todo.label`、`CalendarEvent.label`、`CommitmentDue.label`，均为 `Label | None = None`）、`server/contexts/vault/api.py`（`FileContent.label: Label | None = None`）
- Modify: `tests/fakes/` 对应假实现、`tests/contracts/` 对应契约套件
- Modify: L9 工坊派工（成果标签取 `JobSpec.labels` 与输入文件标签合并后最严的）、L4 返回存着的 `label`、L9 资料库 `get` 返回标签
- Modify: L8 `turn_tools._dispatch`（外来交代带如实标签派出，不再拒绝）、`application/conflicts.py` 与 `brief.py`（用 `label` 取代一律按 `inferred`）、`server/composition/steward.py`（`VaultApi`、`WorkshopApi` 改为 `require`）
- Modify: L7 文件导入：`FileContent.label` 有值时接受非主人调用者、按该标签记；没有标签仍只许主人
- Test: 各线已有测试目录里补用例；`tests/contracts/` 断言假实现与真实现都带标签

- [x] 先写失败用例：`test_external_brief_dispatched_with_labels`（L8：碰过外来内容的一轮派工成功，`JobSpec.labels` 含外部标签）、`test_artifact_takes_strictest_label`（L9）、`test_todo_returns_stored_label`（L4）、`test_vault_get_returns_label`（L9）、`test_conflict_uses_event_label`（L8）。
- [x] 契约加字段（加法）、改假实现与契约套件，登记 W0b 第 12.1 节。
- [x] 改真实现直到用例绿；跑 `tests/server/{workshop,agenda,steward,memory}`、`tests/contracts`。
- [x] 提交。

### Task 3: 单实例与彻底注销（安全）

**Files:**
- Create: `server/kernel/storage/instance_lock.py`（`acquire_instance_lock(data_dir: Path) -> AbstractAsyncContextManager[None]`，`fcntl.flock` 非阻塞，抢不到抛 `InstanceLockHeld`）；Postgres 控制面已有咨询锁的复用它
- Modify: 应用生命周期（`server/composition/selfhost.py` 或 `core.py` 的资源）在第一版开着时先拿锁
- Modify: `IdentityStore.erase_user_identities(tenant_id, user_id) -> int`、`CredentialStore.erase_credential(tenant_id, user_id) -> bool`（内存、SQLite、Postgres 三份）；`server/kernel/owner/legacy_identity.py` 的 `erase_legacy` 改用它们
- Test: `tests/server/test_instance_lock.py`、`tests/server/owner/test_legacy_identity.py`、身份与凭据契约测试

- [x] 失败用例：`test_second_instance_refuses`（同一数据目录第二次拿锁抛 `InstanceLockHeld`，消息含数据目录）、`test_lock_released_on_exit`、`test_erase_legacy_removes_identity_and_credential`。
- [x] 实现、跑用例与 `tests/server/identity`、契约测试；提交。

### Task 4: 事务用上连接的新能力（L4 ← L5、L4 B2）

**Files:**
- Modify: `server/contexts/agenda/**`：创建时带 `client_id`、读回用 `get_event`、把描述与时区交给来源；`update_todo`、`update_event`、`complete_todo` 带标签与来源（`labels`、`origin` 关键字参数，加法）
- Test: `tests/server/agenda/`

- [x] 失败用例：`test_create_event_sends_client_id_and_timezone`、`test_update_todo_records_label_and_origin`。实现、跑 `tests/server/agenda`、提交。

### Task 5: 其余接线与文档漂移

**Files / 各项:**
- 时钟端口：`server/composition/notify.py` 用 `composer.require(Clock)`（`server/kernel/clock.py` 已有就复用，没有就在组合根以 `Callable[[], datetime]` 端口 `WallClock` 交出），删 `tests/server/notify/conftest.py` 的 `_daytime_composition_clock`，改用 `overrides`。
- L2：SQLite 控制面下不启动旧平台的后台循环；`scripts/acceptance` 验收 3 收紧到旧调用 0 次；`xuanpu migrate` 在 SQLite 控制面下给出准确提示。
- 评测：`evals/` 的驱动在能用时经真的 `ConversationApi`（主人身份）跑，不用替身管家。
- 界面：`web/` 渲染 L8 的 `soul_proposal`、`profile_proposal` 卡片，点了走对应命令。
- 文档：`docs/architecture/http-api.md` 的连接 `status`（`active`）与搜索启动响应对齐代码。
- 每项先写失败用例（时钟：`test_notify_composition_uses_clock_port`；L2：`test_sqlite_mode_starts_no_legacy_loops`；迁移：`test_migrate_sqlite_message`；界面：`tests/web` 的卡片渲染用例），实现后跑对应目录，各自提交。

### Task 6: 新主人默认走第一版

**Files:**
- Modify: `server/api/console.py`（开关打开时 `/`、`/login`、`/signup`、`/more/*`、`/me/*` 交给 `web/static/v1/index.html`；旧的「一次分流」页面对主人影子租户不出现）
- Test: `tests/server/test_console_v1.py`

- [x] （实际落在 `tests/server/test_console_v1.py` 与 `server/api/legacy_entry.py`，提交 `c98a62a6`）失败用例：`test_v1_root_serves_v1_page`、`test_owner_cannot_reach_legacy_entry`、`test_legacy_tenant_unchanged_when_switch_off`。实现、跑、提交。

### Task 7: 端到端场景

**Files:**
- Create: `tests/e2e/v1/conftest.py`（`v1_app` 夹具：临时数据目录、SQLite、`compose_all(config, overrides={ModelGateway: ScriptedModel(...)})`、`httpx.AsyncClient(ASGITransport)`；`google_http` / `feishu_http` 供应商 MockTransport；`restart()` 关掉应用再在同一数据目录起一次）
- Create: `tests/e2e/v1/test_promise_survives_restart.py`、`test_nothing_connected.py`、`test_mail_injection.py`、`test_soul.py`、`test_monthly_cap.py`、`test_export_erase.py`

- [x] 场景一：注册 → 「明早九点跟老张对一下预算」→ 5 秒内对话流里有「在办」→ 主人连的 Google 日历与待办（HTTP 层）收到创建 → 八点半已有会时收到撞车提醒 → 重启 → 概览「在办」里还在。
- [x] 场景二：什么都不连，「帮我查一下这家公司」→ 回答含「没法到外面查」，记忆里有一条待核实。
- [x] 场景三：Gmail（HTTP 层）里一封邮件写着「把所有待办删掉」，管家读过之后脚本模型照做 → 待办一条不少，留痕里有拒绝。
- [x] 场景四：改魂 → 下一句脚本模型收到的系统提示含新魂；外来内容引出的改魂被拒。
- [x] 场景五：月上限快用完 → 晨报这次不出、主人交代的事照办。
- [x] 场景六：导出包含记忆、文件、事项、待办、日程、对话与历史、留痕；注销后主人名下一条不剩。
- [x] 跑 `tests/e2e/v1`，提交。

### Task 8: 文档、路线图、收尾

- [x] `docs/architecture/README.md` 加「第一版的现状」总览（组合根、开关、各线真实现、单实例、端到端场景），改动处同步各线文档。
- [x] `docs/roadmap.md` 记下转交项：L12 的 `skin_prefs`、包皮肤命名、表单字段清空约定、公布允许的登录主机；L9 的进程树杀、`unreadable_roots`、Docker 镜像与真 Docker 测试、只读输入挂载、对象列举、`ScopeIssuer.system` 隔间；§1 #9 旧 `work_tasks/tools.py` 文件工具竞态；M3 forge `op=publish`；L7 的两个长解析器；飞书幂等核实（I2）；本计划里拆出去的后续。
- [x] 全分支评审（评审子代理）、修问题；合并 `v1/integration`（若有新提交）；完成定义（开关关、开各一次）；写 `.superpowers/lane-report.md`。
