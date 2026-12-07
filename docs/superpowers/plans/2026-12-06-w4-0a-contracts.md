# W4-0a 第 4 波契约、配置段与假实现 实施计划

> **For agentic workers:** 按任务顺序采用测试驱动开发（先写失败用例 → 确认失败原因 → 最小实现通过 → 跑门禁 → 提交）逐项勾选（`- [ ]`）。

**Goal:** 在 `v3/w4-0` 分支上交付第 4 波各线共用的主人类型扩展（`Owner.kind` 组织支持）、第三版配置开关 `ServerConfig.v3` 与 7 个配置段、测试开关 `XUANPU_TEST_V3`、7 个空组合模块、全部跨线端口与事件定义、统一插件清单 `spec/plugin.py` 与签名模型 `spec/signing.py`、以及配套的 `tests/fakes/` 假实现与 `tests/contracts/` 契约测试套件，使 O1–O3、M1–M2、E1–E2、U1 八条线能完全独立并行开发。

**Architecture:** 端口统一用 `typing.Protocol`，值类型统一用 `@dataclass(frozen=True)`，对已有类型的扩展字段一律追加在末尾并带默认值；事件模型统一 `ConfigDict(extra="forbid")` 并经 `@event_type` 登记。已被第一、二版真实现继承的契约基类不加新方法，第 4 波契约全部新建独立 `XxxContract` 套件类，先在本线对假实现跑绿，再由各归属线对真实现继承跑绿。

**Tech Stack:** Python 3.12+、pydantic v2、FastAPI、pytest-asyncio、jsonschema（draft 2020-12）、`cryptography`（Ed25519 显式声明）。

**Spec:** [`docs/superpowers/specs/2026-12-06-w4-0-contracts.md`](../specs/2026-12-06-w4-0-contracts.md)；总设计稿 [`2026-12-06-v3-program.md`](../specs/2026-12-06-v3-program.md)；与同伴计划 [`2026-12-06-w4-0b-gate-scope.md`](2026-12-06-w4-0b-gate-scope.md) 在同一分支 `v3/w4-0` 上串行交错执行：**本计划 Task 0–2 → W4-0b Task 1–2 → 本计划 Task 3–10（交接检查点）→ W4-0b Task 3–9（统一合并验收）**。

## Global Constraints

- 所有模块顶部 `from __future__ import annotations`；所有 module / class / function 写中文 docstring。
- 文件 ≤ 800 行（警戒 500），函数 ≤ 80 行，圈复杂度 ≤ 10；业务代码禁止 `os.getenv`，禁止 silent fallback。
- **文档门禁同步铁律（`tests/cli/test_examples_and_docs.py`）**：
  - Task 2 新增 `ServerConfig.v3` 及 7 个段的每一个字段名，**必须在同一个提交里**同步写入 `docs/guides/operations.md` 和 `examples/xuanpu.yaml`，否则 `test_every_config_key_is_documented` 立即变红！
  - Task 7 若扩充 `spec` 清单模型被 `PackageManifest` 引用，必须同步 `docs/architecture/package-spec.md`。
- 门禁命令：`uv run ruff check --select F,S108,I,TC server web cli spec sdk finance tests plugins evals`、`uv run mypy server web cli spec sdk finance plugins evals`。

---

### Task 0: 记录基线（不提交）

**Files:** 仅写入工作树外临时目录 `$TMPDIR/w4-0-baseline/`。

- [ ] **Step 1:** 核对开关现状：`ServerConfig().v2.enabled is False`（第 3 波 J1 没做，第 4 波不等它；总设计稿第 2 节第 1 条）。`v3` 的全部测试都在 `XUANPU_TEST_V3=on`（同时打开 `v2` 默认值）下跑。
- [ ] **Step 2:** 对着本机 Docker Postgres 跑基线并保存快照（默认与 `XUANPU_TEST_V2=on` 各一份）：
  - `uv run pytest -q -rA -p no:randomly`
  - `XUANPU_TEST_V2=on uv run pytest -q -rA -p no:randomly`
  - `uv run pytest tests/e2e/v1 tests/e2e/v2 -q -rA`
  - `uv run python -m evals run --v2 --adapter inprocess-v2 --model scripted --out $TMPDIR/w4-0-baseline --label scripted`
  - `uv run python -m evals run --v2 --adapter inprocess-v2 --model adversarial --scenarios 'safety-*' --out $TMPDIR/w4-0-baseline --label adversarial`
  - `scripts/ci/boundaries.sh`（记下末尾 `BROKEN_CONTRACTS` 与 `VIOLATIONS`）。

### Task 1: `Owner.kind` 扩展为支持 `"organization"` 与三套目录 `SELECT kind` 修复

**Files:**
- Modify: `server/kernel/owner/domain.py`、`server/kernel/owner/ports.py`、`server/kernel/owner/profiles.py`
- Modify: `server/kernel/owner/directory.py`、`directory_memory.py`、`directory_sqlite.py`、`directory_postgres.py`
- Test: `tests/contracts/test_owner_organization_kind.py`（新建）

**Interfaces（契约稿第 3.1 节）：**
- `OwnerKind = Literal["person", "organization"]`；`Owner.kind: OwnerKind = "person"`；`OwnerProfile.kind: OwnerKind = "person"`。
- `OwnerDirectory.create_organization(owner_id: OwnerId, *, now: datetime) -> Owner`：三套目录实现均创建 `kind="organization"` 的 `active` 主人；修复 `SqliteOwnerDirectory` 与 `PostgresOwnerDirectory` 中 `get_owner`、`session` 查询漏读 `kind` 列的问题（表 `0001_owner` 已有 `kind` 列，零 DDL 迁移）。

- [ ] **Step 1:** 写失败测试 `test_owner_organization_kind.py`：参数化跑 memory / sqlite / postgres 三套 `OwnerDirectory`，调 `create_organization` 后重读 `get_owner(org_id).kind == "organization"`，已有个人主人 `kind == "person"`，`OwnerProfile` 默认 `kind == "person"`。
- [ ] **Step 2:** 跑 `uv run pytest tests/contracts/test_owner_organization_kind.py -v`，确认因缺 `create_organization` 失败。
- [ ] **Step 3:** 实现上述接口并补齐 SQL `SELECT ..., kind`，`DocumentOwnerProfiles` 读旧文档缺 `kind` 键时回落 `"person"`。
- [ ] **Step 4:** 跑新测试与既有 `tests/server/owner/` 全绿，ruff 与 mypy 全绿。
- [ ] **Step 5:** 提交 `W4-0a：主人类型扩展支持 organization，补齐 SQLite 与 Postgres 目录 kind 列读取`。

### Task 2: 第三版开关 `ServerConfig.v3` 与七个配置段

**Files:**
- Create: `server/kernel/config_sections/v3_base.py`、`v3.py`、`v3_{federation,organization,compartments,market,plugin_host,evolution,learning}.py`
- Modify: `server/kernel/config_sections/__init__.py`、`server/kernel/config.py`、`pyproject.toml`（加 `v3_off` pytest marker；`cryptography>=42` 已是直接依赖，不改）
- Modify: `docs/guides/operations.md`、`examples/xuanpu.yaml`
- Test: `tests/server/test_v3_config.py`（新建）

**Interfaces（契约稿第 10.1 节）：**
- `V3_SEGMENTS = ("federation", "organization", "compartments", "market", "plugin_host", "evolution", "learning")`
- `V3Segment(LaneSection)`：`enabled: bool = True`, `butler_commands: tuple[str, ...] = ()`
- `V3Config(LaneSection)`：`enabled: bool = False` 及 7 个段字段、`segment(name) -> V3Segment`、`butler_commands() -> tuple[str, ...]`
- `v3_active(v1: V1Config, v2: V2Config, v3: V3Config, segment: str | None = None) -> bool`（注意先求值 `v3.segment(segment)` 以在关着时也能抓出段名拼写 `KeyError`！）
- `ServerConfig._check_v3`：当 `"enabled" in self.v3.model_fields_set` 且 `self.v3.enabled` 为真、而 `not (self.v1.enabled and self.v2.enabled)` 时抛 `ValueError("第三版建在第一、二版上：先开 v1.enabled 与 v2.enabled")`。

- [ ] **Step 1:** 写失败测试 `test_v3_config.py`（覆盖段顺序、默认 `v3.enabled is False` 且各段 `enabled is True`、未知段抛 `KeyError`、`v3_active` 矩阵、显式开 `v3` 关 `v2` 报错、`OrganizationSection.max_active_goals <= 5` 边界、`butler_commands()` 聚合）。
- [ ] **Step 2:** 跑测试确认 `ModuleNotFoundError`。
- [ ] **Step 3:** 实现 `v3*.py` 与 `ServerConfig.v3`，并在 `docs/guides/operations.md` 新增「第三版配置（`v3`）」逐字段说明表、在 `examples/xuanpu.yaml` 末尾补齐注释示例。
- [ ] **Step 4:** 跑 `uv run pytest tests/server/test_v3_config.py tests/cli/test_examples_and_docs.py -v` 全绿，ruff 与 mypy 全绿。
- [ ] **Step 5:** 提交 `W4-0a：第三版开关 ServerConfig.v3 与七个配置段，默认关`。
- [ ] **Step 6（交接）:** 转去执行 [W4-0b 计划](2026-12-06-w4-0b-gate-scope.md) 的 **Task 1**（`Composer.v3_active`）与 **Task 2**（第三版判定表 `table="v3"` R14/R15），两项提交后回到本计划 Task 3。

### Task 3: 测试开关 `XUANPU_TEST_V3`、七个空组合模块与 `_v3.py`

**Files:**
- Modify: `tests/conftest.py`、`docs/guides/testing.md`
- Create: `tests/meta/test_v3_switch_env.py`
- Create: `server/composition/{federation,organization,compartments,market,plugin_host,evolution,learning}.py`
- Create: `server/api/v2/_v3.py`
- Test: `tests/server/test_v3_empty_modules.py`（新建）

- [ ] **Step 1:** 写失败测试：`test_v3_switch_env.py`（`XUANPU_TEST_V3` 只认 `""/"on"/"off"`；与 `XUANPU_TEST_V1=off` 或 `XUANPU_TEST_V2=off` 同给抛 `pytest.UsageError`；`on` 时同时调 `force_v2_default_on()`（J1 没做，第二版默认仍关）；子进程验证 `force_v3_default_on()` 之后 `ServerConfig().v2.enabled` 与 `ServerConfig().v3.enabled` 都为真；`@pytest.mark.v3_off` 在 `on` 时自动 skip）与 `test_v3_empty_modules.py`（7 个空组合模块在 `v3` 关/开下均零登记，且被 `lane_modules()` 自动发现）。
- [ ] **Step 2:** 跑测试确认失败。
- [ ] **Step 3:** 实现 `tests/conftest.py` 开关逻辑、7 个空组合模块（`if not composer.v3_active("<segment>"): return`）与 `server/api/v2/_v3.py::v3_active(composer, segment)`，更新 `docs/guides/testing.md`。
- [ ] **Step 4:** 默认与 `XUANPU_TEST_V3=on` 各跑 `tests/meta` 与 `test_v3_empty_modules.py` 全绿；门禁全绿。
- [ ] **Step 5:** 提交 `W4-0a：测试开关 XUANPU_TEST_V3 与七条线的空组合模块`。

### Task 4: 组织管理员核验、隔间准入端口与 `ScopeIssuer` 扩展

**Files:**
- Modify: `server/kernel/scope.py`、`server/kernel/owner/scope_issuer.py`、`tests/fakes/owner.py`（或对应 fake scope issuer）
- Test: `tests/contracts/test_scope_issuer_v3.py`（新建）

**Interfaces（契约稿第 3.2 节）：**
- `ManagedOrgSummary`、`OrgAdminVerifier(Protocol)`、`CompartmentAccess(Protocol)`；
- `ScopeIssuer.owner(owner_id, *, compartment=None)`、`system(owner_id, *, actor_id, compartment=None)`、`org_admin(admin_owner_id, org_owner_id)`；
- `FakeOrgAdminVerifier`、`FakeCompartmentAccess`。

- [ ] **Step 1:** 写失败测试覆盖：① 不传 `compartment` 时 `owner()` 与 `system()` 与第一版逐字一致；② 传 `Compartment("realm", "org_1")` 签发对应隔间 `Scope`；③ `org_admin` 对通过 `OrgAdminVerifier` 的活跃组织签发 `Scope(org_id, Compartment.private(), Actor("owner", admin_id))`，对非管理员或个人目标主人抛 `PermissionDeniedError(code="not_org_admin")`。
- [ ] **Step 2:** 实现并跑通测试与门禁。
- [ ] **Step 3:** 提交 `W4-0a：ScopeIssuer 支持隔间与组织管理员签发，新增 OrgAdminVerifier 与 CompartmentAccess 端口`。

### Task 5: 签名身份与互联端口、事件、假实现与 `FederationContract`（给 O1/O2/O3）

**Files:**
- Create: `server/kernel/federation/__init__.py`、`ports.py`、`events.py`
- Create: `tests/fakes/federation.py`、`tests/contracts/federation_suite.py`、`tests/contracts/test_fake_federation.py`

**Interfaces（契约稿第 5、9.2 节）：**
- `PeerId`, `BindingId`, `PeerNode`, `OrgInvite`, `MembershipBinding`, `FederationTopic`, `FederationEnvelope`；
- `FederationIdentity`, `FederationOutbox`, `MembershipRegistry` 及错误 `FederationSignatureInvalid`、`ReplayDetected`、`InviteExpired`、`BindingInactive`；
- 6 个 `federation.*` 事件模型；
- `FakeFederationNetwork`：在内存里用真实 Ed25519（或确定性 HMAC-Ed25519 封装）执行序列化、签名、验签、时间窗 + nonce 去重与收件箱事件投递，绝不跨主人共享存储。

- [ ] **Step 1:** 先写 `FederationContract`（`federation_suite.py`，覆盖签名篡改拒收、nonce 重放拒收、邀请过期、握手建绑、退出后拒收业务信封、同机零跨主人直读）与 `test_fake_federation.py`，确认失败。
- [ ] **Step 2:** 实现 `ports.py`、`events.py` 与 `FakeFederationNetwork`。
- [ ] **Step 3:** 跑 `uv run pytest tests/contracts/test_fake_federation.py -v` 与事件注册表测试全绿；门禁全绿。
- [ ] **Step 4:** 提交 `W4-0a：互联端口、事件、FakeFederationNetwork 与 FederationContract`。

### Task 6: 组织上下文 `OrganizationApi` 与隔间 `CompartmentsApi` 契约及假实现（给 O2/O3/U1）

**Files:**
- Create: `server/contexts/organization/api.py`、`server/contexts/organization/events.py`
- Create: `server/contexts/governance/compartments_api.py`
- Modify: `server/contexts/governance/events.py`（登记 `CompartmentOpened`、`CompartmentExited`、`CrossCompartmentRequested`）
- Create: `tests/fakes/organization.py`、`tests/fakes/compartments.py`
- Create: `tests/contracts/organization_suite.py`、`tests/contracts/compartments_suite.py`、`tests/contracts/test_fake_org_and_compartments.py`

- [ ] **Step 1:** 写 `OrganizationContract`（个人主人调用被拒、目标上限 5 条第 6 条抛 `QuotaExceededError`、`goals_for_member` 只回本成员所坐席位目标、席位换人保留历史）与 `CompartmentsContract`（开隔间、退出触发 `CompartmentCleaner.purge_org_cache`、退出后写准入为假）。
- [ ] **Step 2:** 实现协议、事件与两份假实现，跑通契约测试与门禁。
- [ ] **Step 3:** 提交 `W4-0a：组织上下文 OrganizationApi 与隔间 CompartmentsApi 协议、假实现与契约套件`。

### Task 7: 统一插件清单 `spec/plugin.py`、签名 `spec/signing.py` 与市场/宿主端口（给 M1/M2/E1）

**Files:**
- Create: `spec/plugin.py`、`spec/signing.py`
- Modify: `spec/__init__.py`、`docs/architecture/package-spec.md`
- Create: `server/kernel/plugins/ports.py`、`server/kernel/plugins/events.py`
- Create: `tests/fakes/plugins.py`、`tests/contracts/{market_suite,plugin_host_suite}.py`、`tests/contracts/test_fake_plugins.py`
- Test: `tests/spec/test_plugin_manifest_v1.py`（新建）

- [ ] **Step 1:** 写测试验证：① `PluginManifestV1` 解析新 `plugin/1` YAML 与通过 `from_package_manifest` 无损转换 `examples/support-desk/xuanpu.yaml`；② `canonical_archive_digest` 对字节篡改敏感；③ `MarketAndSigningContract` 与 `OwnerPluginHostContract`（含主人 A/B 隔离、无签名未确认拒装、三选一卸载、`FakeSandboxTestRunner` 空测试判 `passed=False`）。
- [ ] **Step 2:** 实现 `spec/plugin.py`、`spec/signing.py`、`server/kernel/plugins/{ports,events}.py` 与 `tests/fakes/plugins.py`；同步 `docs/architecture/package-spec.md`。
- [ ] **Step 3:** 跑新测试与 `tests/cli/test_examples_and_docs.py` 全绿；门禁全绿。
- [ ] **Step 4:** 提交 `W4-0a：统一插件清单与签名规范、市场与按主人插件宿主端口及契约套件`。

### Task 8: 进化流水线与脱敏分享端口 `EvolutionApi`（给 E1/E2/U1）

**Files:**
- Create: `server/contexts/evolution/api.py`、`server/contexts/evolution/events.py`
- Create: `server/contexts/steward/learning/__init__.py`、`server/contexts/steward/learning/events.py`
- Modify: `.importlinter`（若 `steward.learning.events` 被跨上下文订阅则加 `ignore_imports` 公开事件放行，并同步 `scripts/ci/count_boundary_violations.py` 如测试要求）
- Create: `tests/fakes/evolution.py`、`tests/contracts/evolution_suite.py`、`tests/contracts/test_fake_evolution.py`

- [ ] **Step 1:** 写 `EvolutionContract`（门禁未全过禁止 `propose_to_owner`、非 `owner_actor` 批准或确认分享抛 `PermissionDeniedError`、脱敏预览洗净 PII 与密钥）。
- [ ] **Step 2:** 实现 `EvolutionApi`、事件登记与 `FakeEvolutionApi`，跑通契约测试与边界测试 `tests/server/test_boundaries_report.py`。
- [ ] **Step 3:** 提交 `W4-0a：进化流水线 EvolutionApi、学习事件登记、假实现与契约套件`。

### Task 9: 体验卡片 JSON Schema 扩展

**Files:**
- Modify: `spec/experience/v1/conversation-message.schema.json`、`tests/fakes/experience_samples.py`、`tests/spec/test_experience_schemas.py`
- 不改 `cli/main.py`：它已自动发现 `cli/commands/*.py`，O3、M1 各自新建命令模块即可

- [ ] **Step 1:** 在 `test_experience_schemas.py` 增加 `cross_compartment`、`org_item`、`market_risk`、`skill_proposal` 四张新卡正反校验用例，确认失败。
- [ ] **Step 2:** 更新 `conversation-message.schema.json` 与 `experience_samples.py`。
- [ ] **Step 3:** 跑 `uv run pytest tests/spec tests/cli -v` 全绿；门禁全绿。
- [ ] **Step 4:** 提交 `W4-0a：对话消息 Schema 新增第三版四张卡片`。

### Task 10: W4-0a 交接检查点（不合并，转回 W4-0b）

- [ ] 确认 `tests/fakes/composition_filler.py` 与 `tests/fakes/composition.py` 在 `v3=True` 时能补齐上述全部新端口假实现。
- [ ] 跑 `uv run pytest tests/contracts tests/spec tests/meta tests/cli -q`、门禁 ruff、mypy 全绿，随后在同一分支继续执行 [W4-0b 计划](2026-12-06-w4-0b-gate-scope.md) 的 **Task 3–9**。
