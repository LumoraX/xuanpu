# W4-0b 第三版闸门、组织作用域与卡片舞台扩展 实施计划

> **For agentic workers:** 按任务顺序采用测试驱动开发（先写失败测试 → 确认失败 → 实现 → 门禁全绿 → 提交）逐项勾选（`- [ ]`）。

**Goal:** 在 `v3/w4-0` 分支上交付第 4 波第 0 步的核心内核机制接线：组合根 `Composer.v3_active`、第三版闸门判定表 `table="v3"`（新增 **R14** 跨隔间当次确认、**R15** 组织审批 `APPROVAL`、R1 新受保护域 `plugin/federation/org_policy`、R13 仅拒 `MONEY`）、门后执行对 R14/R15 的暂存支持、HTTP 鉴权 `require_scope` 对 `X-Xuanpu-Owner` / `X-Xuanpu-Compartment` 的签发、`GET /v2/me` 第三版字段、对话新卡片模型与舞台短句、`http-api.md` 第三版路由预登记、以及全开接线守门测试 `test_v3_wiring.py`；并保证 `v3.enabled=False` 时行为与合并前逐字相同。

**Architecture:** `policy.judge` 继续保持零 IO 纯函数，按 `PolicyContext.table ∈ {"v1", "v2", "v3"}` 选表；`GovernedGate` 在 `v3_active()` 时切到 `table="v3"`，`InMemoryCommandBus` 在跨隔间或 `APPROVAL` 命令过闸前写 `DeferredCommand` 暂存；`require_scope` 只在 `v3_active()` 时解析 `X-Xuanpu-Owner`（经 `OrgAdminVerifier`）与 `X-Xuanpu-Compartment`（经 `CompartmentAccess`）。

**Tech Stack:** Python 3.12+、pydantic v2、anyio、FastAPI、pytest-asyncio。

**Spec:** [`docs/superpowers/specs/2026-12-06-w4-0-contracts.md`](../specs/2026-12-06-w4-0-contracts.md)（第 3、4、9、10、11、12、13 节）；与 [`2026-12-06-w4-0a-contracts.md`](2026-12-06-w4-0a-contracts.md) 在同一分支 `v3/w4-0` 交错执行：W4-0a Task 0–2 → **本计划 Task 1–2** → W4-0a Task 3–10 → **本计划 Task 3–9（最终合并与打标签）**。

## Global Constraints

- 所有模块顶部 `from __future__ import annotations`；全部 module / class / function 写中文 docstring；文件 ≤ 800 行（警戒 500）、函数 ≤ 80 行、圈复杂度 ≤ 10。
- `server/kernel/commands.py` 与 `server/kernel/gate/policy.py` 若因新增第三版分支接近行数上限，将第三版纯函数拆入新建的 `server/kernel/commands_v3.py` 与 `server/kernel/gate/policy_v3.py`。
- **关着时零影响硬约束**：`v3.enabled = False` 时，判定表仍是 `table="v2"`、`require_scope` 不读两个新请求头、`GET /v2/me` 不出三个新键、`STAGE_RULES` 与合并前一致。
- 新增错误码（`not_org_admin`、`compartment_closed`、`federation_signature_invalid` 等）与第 4 波冻结路由表必须在 Task 7 一次性写入 `docs/architecture/http-api.md`，确保 `test_every_error_code_is_documented` 与各线后续路由测试恒绿。

---

### Task 1: 组合根 `Composer` 支持第三版开关

**Files:**
- Modify: `server/composition/__init__.py`
- Test: `tests/server/v3/__init__.py`（新建）、`tests/server/v3/test_composer_v3.py`（新建）

**Interfaces（契约稿第 10.1 节）：**
- Consumes（来自 W4-0a Task 2）：`V3Config`、`v3_active`、`ServerConfig.v3`。
- Produces：`Composer.__init__(..., v3: V3Config | None = None)`；`Composer.v3_active(segment: str | None = None) -> bool`（转调 `v3_active(self.v1, self.v2, self.v3, segment)`）；`Composer.v3_section(name: str) -> LaneSection`；`compose_all` 与 `declared_migration_sets` 透传 `config.v3`。

- [ ] **Step 1:** 写失败测试 `test_composer_v3.py`（`v3` 默认关、`v1` 或 `v2` 关时 `v3_active()` 为假、单段关闭矩阵、未知段名抛 `KeyError`、`compose_all` 透传 `config.v3`）。
- [ ] **Step 2:** 实现并跑通 `test_composer_v3.py` 及既有 `tests/server/v2/test_composer_v2.py`；门禁全绿。
- [ ] **Step 3:** 提交 `W4-0b：组合根 Composer 新增第三版开关 v3_active 与 v3_section`。

### Task 2: 第三版闸门判定表 `table="v3"`（R14 跨隔间、R15 组织审批、新受保护域）

**Files:**
- Modify: `server/kernel/gate/ports.py`、`server/kernel/gate/seal.py`、`server/kernel/gate/policy.py`
- Create: `server/kernel/gate/policy_v3.py`（第三版纯判定与跨隔间辅助，保持 `policy.py` 短小低圈复杂度）
- Test: `tests/server/governance/test_policy_v3.py`（新建）

**Interfaces（契约稿第 4.1、4.2 节）：**
- `Protected` 扩充 `"plugin" | "federation" | "org_policy"`；`Basis` 扩充 `"seat_accepted"`；
- `GateRequest` 末尾加 `target_compartment: Compartment | None = None`、`cross_compartment_confirmed: bool = False`、`seat_seal: OwnerSaidSeal | None = None`；
- `PolicyContext`：`table: Literal["v1", "v2", "v3"] = "v1"`，`owner_kind: OwnerKind = "person"`，`seat_vouched: bool = False`；
- `is_cross_compartment(request: GateRequest) -> tuple[bool, tuple[Compartment, ...]]`；
- `owner_actor(request: GateRequest, *, allow_org_admin: bool = False) -> bool`；
- `judge(request, ctx)` 在 `table="v3"` 下按 `R0 → R1 → R2 → R14 → R3 → R4 → R10 → R11 → R12 → R15 → R13(仅 MONEY) → R8 → R7 → R9` 求值。

- [ ] **Step 1:** 写失败测试 `test_policy_v3.py`：
  - `test_v2_table_unchanged`：`table="v2"` 下 `APPROVAL` 仍命中 `R13 deny` 且理由逐字不变；
  - `test_r1_blocks_tainted_plugin_federation_org_policy_even_on_create`：`change="create"`、`touches=frozenset({"plugin"})` 且带 `EXTERNAL_LABEL` → `R1 deny`；
  - `test_r14_beats_r3_and_r11_without_wait_until`：带 `Compartment("realm", "org_a")` 输入标签写私人隔间（R3）或带有效 `grant` 发往 `org_b`（R11），有 `deferral_ref` → 均命中 `R14 confirm` 且 `wait_until is None`；无 `deferral_ref` 直调 `SEARCH` → `R14 deny`；
  - `test_r14_passes_when_owner_confirmed_once`：`owner_actor(allow_org_admin=True)` 且 `cross_compartment_confirmed=True` → 放过 R14 进入后续规则；
  - `test_r15_approval_denied_for_person_confirmed_for_org`：`owner_kind="person"` 下 `APPROVAL` → `R15 deny`；`owner_kind="organization"` 下管家发起 → `R15 confirm`（`wait_until is None`）；组织管理员 `Actor("owner", "own_admin")` 非 `T` → `R15 allow`（`basis="owner_said"`）；`seat_vouched=True` 非 `T` → `R15 allow`（`basis="seat_accepted"`）；
  - `test_r13_still_denies_money_in_v3`：`MONEY` 在组织管理员下仍 `R13 deny`。
- [ ] **Step 2:** 实现并跑通 `test_policy_v3.py` 及既有 `test_policy.py`、`test_policy_v2.py`；门禁全绿。
- [ ] **Step 3:** 提交 `W4-0b：第三版闸门判定表 R14 跨隔间当次确认、R15 组织审批与新受保护域`。
- [ ] **Step 4（交接）:** 转回执行 [W4-0a 计划](2026-12-06-w4-0a-contracts.md) 的 **Task 3–10**；全部提交后回到本计划 Task 3。

### Task 3: 真闸门 `GovernedGate`、假闸门 `TableGate` 与 `GateV3Contract` 接线

**Files:**
- Modify: `server/contexts/governance/api.py`（`CounterpartyRule` 在 `v3` 下允许 `kind="peer"`）、`server/contexts/governance/domain/models.py`、`server/contexts/governance/application/{gate_service,gate_v2}.py`、`server/composition/gate.py`
- Modify: `tests/fakes/gate_v2.py`
- Create: `tests/contracts/gate_v3_suite.py`、`tests/contracts/test_fake_gate_v3.py`、`tests/server/governance/test_governed_gate_v3.py`

- [ ] **Step 1:** 编写 `GateV3Contract`（含 R14 并发出 `CrossCompartmentRequested`、`Gate.settle` 对 R14 跨隔间与 R15 `APPROVAL` 判定一律抛 `SilenceNotDue`、组织管理员 `Actor("owner", admin_id)` 调 `Gate.resolve(approved=True)` 在 `v3` 下允许而在非本人 `v2` 下拒绝）。
- [ ] **Step 2:** 在 `GovernedGate`（通过 `OwnerProfiles` 读取 `owner.kind`）与 `TableGate` 实现 `table="v3"`，并在 `server/composition/gate.py` 中当 `composer.v3_active()` 为真时传 `table="v3"`。
- [ ] **Step 3:** 跑 `test_fake_gate_v3.py`、`test_governed_gate_v3.py` 及全部既有闸门测试全绿；门禁全绿。
- [ ] **Step 4:** 提交 `W4-0b：真闸门与假闸门接入第三版判定表并通过 GateV3Contract`。

### Task 4: 命令总线与门后执行支持跨隔间 R14 与组织审批 R15 暂存

**Files:**
- Modify: `server/kernel/commands.py`、`server/kernel/commands_deferred.py`、`server/composition/__init__.py`
- Create: `server/kernel/commands_v3.py`
- Test: `tests/server/v3/test_commands_v3_deferred.py`（新建）

- [ ] **Step 1:** 写失败测试：① 携带跨隔间标签的 `OWNER_DOMAIN` 命令在 `v3=True` 下命中 R14 返回 `waiting=True, decision_id=...`，主人调 `resolve(approved=True)` 后 `DeferredRunner` 以 `cross_compartment_confirmed` 语义恰好执行 1 次，第二次同跨隔间新请求照样停在 R14；② 组织下的 `APPROVAL` 命令停在 R15，管理员批准后恰好执行 1 次，拒绝则 `void`。
- [ ] **Step 2:** 实现 `commands_v3.py` 并在 `InMemoryCommandBus(..., v3=composer.v3_active())` 接入；`v3=False` 时路径完全不触发。
- [ ] **Step 3:** 跑新旧总线与 `DeferredContract` 测试全绿；门禁全绿。
- [ ] **Step 4:** 提交 `W4-0b：命令总线与门后执行支持跨隔间当次确认与组织审批暂存`。

### Task 5: HTTP `require_scope` 组织/隔间签发与 `GET /v2/me` 第三版字段

**Files:**
- Modify: `server/api/v2/deps.py`、`server/api/v2/owner.py`、`server/kernel/errors.py`（登记错误码 `not_org_admin`、`compartment_closed`）
- Test: `tests/server/v3/test_scope_headers_and_me.py`（新建）

- [ ] **Step 1:** 写失败测试：
  - `v3=False` 时带 `X-Xuanpu-Owner` 被忽略，`/v2/me` 不含 `kind`/`actor_owner_id`/`managed_organizations`；
  - `v3=True` 时：管理员带 `X-Xuanpu-Owner: own_org` 访问 `/v2/me` 返回 `owner_id == own_org, kind == "organization", actor_owner_id == own_admin`；非管理员带该头回 `403 not_org_admin`；同时带组织头与 `realm` 隔间头回 `400`；带已退出隔间的 `X-Xuanpu-Compartment` 发写请求回 `403 compartment_closed`。
- [ ] **Step 2:** 实现 `deps.py` 与 `owner.py` 扩展。
- [ ] **Step 3:** 跑 `test_scope_headers_and_me.py` 与第一版 `tests/server/owner/` 测试全绿；门禁全绿。
- [ ] **Step 4:** 提交 `W4-0b：require_scope 支持显式组织切换与隔间准入头，扩充 GET /v2/me`。

### Task 6: 管家新卡片类型、舞台 `_V3_RULES` 映射与管家拒绝清单

**Files:**
- Modify: `server/contexts/steward/domain/messages.py`、`server/contexts/experience/stage/mapping.py`、`server/kernel/config_sections/steward.py`
- Test: `tests/server/v3/test_cards_stage_and_denied.py`（新建）

- [ ] **Step 1:** 写失败测试验证：4 种新卡片 dataclass 序列化后全部通过 `conversation-message.schema.json`；契约稿第 9.2 节要求上舞台的新事件在中英文 locale 下生成精确 `stage_event` 短句与 `waiting_for_owner` 布尔值；`federation.*`、`market.*`、`plugins.*`、`evolution.*` 及组织管理命令放入 `StewardSection.butler_commands` 时抛 `ValidationError`。
- [ ] **Step 2:** 实现并跑通测试与门禁。
- [ ] **Step 3:** 提交 `W4-0b：冻结第三版四张对话卡片、舞台事件短句与管家拒绝清单`。

### Task 7: 预登记 `http-api.md` 第三版接口与错误码、评测 `--v3` 开关

**Files:**
- Modify: `docs/architecture/http-api.md`、`docs/architecture/README.md`
- Modify: `evals/scenario.py`、`evals/scenario.schema.json`、`evals/cli.py`（或对应 `--v3` 参数入口，支持 `since: "v3"` 场景在 `--v3` 下进集，默认不进第一/二版分母）
- Test: `tests/server/v3/test_evals_v3_flag.py`（新建）

- [ ] **Step 1:** 在 `docs/architecture/http-api.md` 新增「第三版接口（第 4 波，`v3.enabled`）」专节，逐条写入契约稿第 12.1 节全部 `METHOD /v2/...` 路径（路径参数用小写加下划线，匹配 `test_every_v2_route_is_documented` 归一化规则）以及本波全部新增错误码（`not_org_admin`、`compartment_closed`、`federation_signature_invalid`、`replay_detected`、`invite_expired`、`invite_consumed`、`binding_inactive`、`plugin_unsafe`、`signature_tampered`、`risk_acceptance_required`）。
- [ ] **Step 2:** 为 `evals` 增加 `since: Literal["v1", "v2", "v3"]` 与 `--v3` 运行标志，写测试确认不传 `--v3` 时评测集与报告逐字不变。
- [ ] **Step 3:** 跑 `uv run pytest tests/cli/test_examples_and_docs.py tests/server/v3/test_evals_v3_flag.py -v` 全绿；门禁全绿。
- [ ] **Step 4:** 提交 `W4-0b：预登记第三版 HTTP 接口与错误码文档，评测框架支持 since v3 与 --v3`。

### Task 8: 第三版全开接线守门测试 `tests/server/test_v3_wiring.py`

**Files:**
- Create: `tests/server/test_v3_wiring.py`

- [ ] **Step 1:** 参照 `tests/server/test_v2_wiring.py` 编写 `test_v3_wiring.py`：
  1. `test_v3_all_on_composes`：`v1/v2/v3` 与全部段全开，配合 `composition_filler` 调用 `compose_all` 成功；
  2. `test_v3_off_registers_nothing_new`：`v3=False` 时跑全量 `lane_modules()` 与剔除 7 个 `V3_MODULES` 后的 `commands()`、`queries()`、`handler_names`、`ports()` 集合完全相等；
  3. `test_owner_only_v3_commands_denied`：契约稿第 10.2 节全部只许主人/管理员的命令均被管家拒绝清单拦截；
  4. `test_no_cross_owner_storage_backdoor`：AST 扫描 `server/contexts/` 与 `plugins/`，禁止跨上下文绕过 `ScopeIssuer` 伪造他人 `Scope`。
- [ ] **Step 2:** 跑 `uv run pytest tests/server/test_v3_wiring.py -v` 全绿；门禁全绿。
- [ ] **Step 3:** 提交 `W4-0b：新增 test_v3_wiring 全开组合、关闭零登记与边界 AST 守门测试`。

### Task 9: 最终回归对账与合并打标签

- [ ] **Step 1（关着零差异对账）:** 在默认配置（`v3.enabled=False`）下重跑 W4-0a Task 0 的四条基线命令，与 `$TMPDIR/w4-0-baseline/` 做 `diff`，确认 `tests/e2e/v1`、`tests/e2e/v2` 与两条确定性评测输出**逐字零差异**。
- [ ] **Step 2（开着全量验证）:** `XUANPU_TEST_V3=on uv run pytest` 全绿。
- [ ] **Step 3（门禁与边界）:** 跑门禁 `ruff`、`mypy` 与 `scripts/ci/boundaries.sh`（确认 `BROKEN_CONTRACTS` 与 `VIOLATIONS` 不高于基线）。
- [ ] **Step 4:** 交协调者审阅后 `git merge --no-ff v3/w4-0` 合入 `main`，在 `main` 重跑全量通过后打标签 `git tag v3-contracts-frozen`。
