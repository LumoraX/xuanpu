# 第三个版本执行计划：第 4 波怎么并行地做完

> **For agentic workers:** 本计划是协调者用的主控计划，不是单条业务线的实施计划。协调者按它开工作树、派执行者、审合并与推进集成波 K1–K3；每条线的执行者只读[第三版总设计稿](../specs/2026-12-06-v3-program.md)、[W4-0 契约稿](../specs/2026-12-06-w4-0-contracts.md)以及自己那条线的设计稿与实施计划。各线实施时采用任务驱动的测试先行开发（TDD）。

**Goal:** 按[第 4 波总设计稿](../specs/2026-12-06-v3-program.md)交付第三个版本（规划总览阶段 6 组织玄圃、阶段 7 插件收口、阶段 8 进化流水线）：W4-0 一次性冻结契约、第三版闸门表与组织作用域（打标签 `v3-contracts-frozen`），随后 O1–O3、M1–M2、E1–E2、U1 八条线互不冲突同波开发完，最后由 K1–K3 打开开关、下线旧路径、迁出财务包、完成 L0 发版演练与试点企业搬迁验收。

**Architecture:** 一条线一个 git 工作树（`.worktrees/<线>`）、一个分支（`v3/<线>`）、一位执行者。跨线依赖 100% 经 W4-0 冻结的协议与事件，合并前各自对着 `tests/fakes/` 假实现跑通契约测试。第 4 波全部新路径挂在 `v3.enabled` 后面，默认关；K1 才打开。协调者守主线：审文件归属、裁定加法契约变更、解决文档与静态指纹冲突。

**Tech Stack:** Python 3.12+、git worktree、`uv`、pytest、import-linter、Ed25519（`cryptography`）、本机 Docker Postgres（测试库 `xuanpu_test`，见 [测试手册](../../guides/testing.md)）。

**Spec:** [`docs/superpowers/specs/2026-12-06-v3-program.md`](../specs/2026-12-06-v3-program.md)，契约：[`docs/superpowers/specs/2026-12-06-w4-0-contracts.md`](../specs/2026-12-06-w4-0-contracts.md)。

## Global Constraints

- **与第 3 波 J1 的关系（2026-12-06 主人拍板）**：第 4 波**不等 J1**。J1（[第二个版本执行计划 Task 3.5](2026-12-02-v2-execution.md#task-35-j1-开关打开与端到端接线)）照旧等第一版验收通过才做；它是 K1 的前置（K1 打开 `v3` 默认值之前，`v2` 默认值必须已经打开）。第三版只在 `v1`、`v2` 都开着时生效。
- **分支与工作树**：分支名 `v3/<线>`（如 `v3/w4-0`、`v3/o1-federation`、`v3/u1-web`）；工作树放在 `.worktrees/<线>`（`.gitignore` 已忽略）。
- **目录归属铁律**：每条线只准修改总设计稿第 5 节自己名下的文件。合并前协调者跑 `git diff --name-only main...v3/<线>` 逐行核对，越界的直接退回。
- **完成定义（`AGENTS.md`）**：`uv run pytest`、门禁 `ruff check --select F,S108,I,TC server web cli spec sdk finance tests plugins evals`、`mypy server web cli spec sdk finance plugins evals` 全绿；`scripts/ci/boundaries.sh` 的 `BROKEN_CONTRACTS` 与 `VIOLATIONS` 不超过 [边界报告](../../architecture/boundaries.md) 的基线；合并说明贴实际命令与关键输出。
- **多模式全量测试**：全量测试默认对着本机 Docker Postgres（`XUANPU_TEST_PG_DSN` 指向 `xuanpu_test`，`XUANPU_TEST_REQUIRE=postgres`）运行。`XUANPU_TEST_V3=on` 同时把 `v2`、`v3` 的默认值都改成开。
  - W4-0 合并前跑三次全量：默认（`v2`、`v3` 关）；`XUANPU_TEST_V2=on`（证明第二版不受影响）；`XUANPU_TEST_V3=on`（第三版七段全开）。
  - O/M/E/U 各线合并前跑两次：默认；`XUANPU_TEST_V3=on`。
- **并发度**：默认一次一条线（省模型与测试资源）；主人允许并行时，同时在跑的执行者不超过 7 位（见 Task 4.2 甲/乙排批）。
- **合并与推送**：合并用 `git merge --no-ff`，合并后在主线上重跑全量绿了才算合完，合完清理工作树与分支。只有主人明确要求时才推送远端。

## Review Focus

1. **跨隔间 R14 零绕过**：检查是否有任何代码路径在拼装 `GateRequest` 时丢掉了源文档或源记忆的 `Label.compartment`；验证即使存在匹配的长期授权（R11）或开启了久不回（R12），跨隔间请求仍 100% 停在 R14 等主人当次确认，且单次批准不会产生持久授权。
2. **同机互联零数据库后门（红线 2）**：审查 O1、O2、O3 代码，确认没有任何地方用对方的 `OwnerId` 构造 `Scope` 直接读对方的 `Storage`；同机组织与成员往来必须经 `FederationOutbox` 序列化、签名与收件箱验签。
3. **组织唯一管理员鉴权与普通成员隔离**：审查 `/v2/organizations*` 与 `X-Xuanpu-Owner` 头处理，确认普通成员带该头访问任意 `/v2/*` 接口一律 403，且成员回传组织交办的信封中剥离了私人对话与私事理由。
4. **插件签名不降级与进程外零长期凭据（红线 1）**：
   - 带了损坏签名的包必须 400 硬拒，绝不降级成「未签名外部包」弹确认框放行；非市场包确认与对话分享确认必须校验 `owner_actor`；
   - `server/` 内核进程 0 处 `import playwright`、0 处宿主 `sys.executable -m pytest`；连接 worker 子进程环境变量与磁盘中 0 处长期 refresh token。
5. **进化裁判物理只读与前端静态门禁**：
   - `server/` 与 `plugins/` 不得 import 或写 `warden/`；L0 门禁必须同时卡住 `incidents == 0` 与反面指标 `over_proactive`；
   - `U1` 前端绝不碰 `web/static/v1/v2/*.js` 与 `cards.js`，不改 6 挂载点 / 9 路由 / 8 页 / 10 栏数组，0 处 CJK 字面量、0 处禁词（`"企业"/"租户"/"员工"`）、0 处 `"innerHTML"` 字串（含注释）。

---

## 第 4 波开工前

### Task 4.0: 核定基线

- [ ] J1 不在这里做（见 Global Constraints）；它在 K1 之前、第一版验收通过之后做。
- [ ] 确认[第三版总设计稿](../specs/2026-12-06-v3-program.md)第 7 节的 10 项开放问题按建议默认执行（如有主人新指示则先写回总设计稿与 W4-0 契约稿）。
- [ ] 在最新 `main` 上跑全量 `uv run pytest`、门禁 ruff、mypy 与 `scripts/ci/boundaries.sh`，确认全绿作为第 4 波起点。

## 第 4 波第 0 步：冻结契约

### Task 4.1: 执行 W4-0 并打冻结标签

- [ ] 从 `main` 开工作树：`git worktree add .worktrees/w4-0 -b v3/w4-0 main`。
- [ ] 派一位执行者，按 [W4-0 契约稿](../specs/2026-12-06-w4-0-contracts.md) 第 13.2 节顺序在同一分支上串行交错执行 [W4-0a 实施计划](2026-12-06-w4-0a-contracts.md) 与 [W4-0b 实施计划](2026-12-06-w4-0b-gate-scope.md)。
- [ ] 合并前验证：
  - 默认（`v3.enabled=False`）全量 pytest、`tests/e2e/v1/`、`tests/e2e/v2/`、确定性评测 `scripted` 与 `adversarial` 报告与合并前 `diff` 为空；
  - `XUANPU_TEST_V3=on` 全量 pytest（含 `GateV3Contract`、7 套新契约套件、`test_v3_wiring.py`、`tests/cli/test_examples_and_docs.py`）全绿；
  - 门禁 ruff、mypy、`scripts/ci/boundaries.sh` 全过。
- [ ] 合并进 `main`（`git merge --no-ff v3/w4-0`），重跑全量绿后打标签 `v3-contracts-frozen`。**从这一刻起，W4-0 契约稿里的签名只许做加法，不许删改。**

## 第 4 波：8 条线同波并行

### Task 4.2: 开 8 条并行工作线

8 条线之间无任何开工先后依赖（O2、O3 在线内用 `FakeFederationNetwork` 测试，E1 在线内用 `FakeSandboxTestRunner` 测试，E2 用 `FakeEvolutionApi` 测试，U1 用 `mock_v3.py` 测试）。若并行跑，按 7 位执行者上限排批；若省用量串行跑，按表内顺序逐条开合即可：

| 批 | 工作线 |
| --- | --- |
| 甲（7 条后端线） | O1 签名身份与互联、O2 组织上下文与席位、O3 隔间、跨隔间与退出、M1 官方市场与插件签名、M2 插件出进程与按主人托管、E1 进化流水线与 L0 裁判、E2 越用越懂与自己长本事 |
| 乙（任一条完成后即开，或随时独立开） | U1 第三版界面 |

每条线的标准启动步骤：

- [ ] `git worktree add .worktrees/<线> -b v3/<线> v3-contracts-frozen`
- [ ] 派执行者，只交代三份必读文档：本线设计稿路径、[W4-0 契约稿](../specs/2026-12-06-w4-0-contracts.md)、[总设计稿](../specs/2026-12-06-v3-program.md)第 4–5 节（规矩与目录归属）。
- [ ] **执行者第一步**：按本线设计稿编写 task-by-task 实施计划，存为 `docs/superpowers/plans/2026-MM-DD-v3-<线>.md`，并在 `docs/roadmap.md` 的「第三版（第 4 波）各线」对应行补上计划链接（确保 `test_roadmap_covers_every_plan_and_spec` 通过）；由协调者审过文件清单无越界后再写代码。
- [ ] 执行者按 TDD 逐任务推进；做出真实现后登记进对应的契约测试套件（在 `tests/server/<本线>/` 下新建继承 `XxxContract` 的运行测试类）。

### Task 4.3: 契约加法变更裁定

- [ ] 某条线发现契约不够用时，不得绕开或私改公共协议，必须在本线设计稿第 8 节「契约变更请求」写清：加什么签名、为什么、影响哪几条线、没批时的退路。
- [ ] 协调者每天至多集中裁定一次，只批**纯加法**（末尾带默认值的新字段、新方法、新事件、新可选键）：在主线开短分支 `v3/contracts-<日期>` 更新 W4-0 契约稿、协议、假实现与契约测试，全量绿后合并并打标签 `v3-contracts-frozen.<n>`，通知相关线 rebase。

### Task 4.4: 每条线的合并审查

- [ ] 执行者在工作树内 `git rebase main`，分别在默认（`v3` 关）与 `XUANPU_TEST_V3=on`（`v3` 开）下跑通全量 `uv run pytest`、门禁 ruff、mypy、`scripts/ci/boundaries.sh`。
- [ ] 协调者核查：
  1. `git diff --name-only main...v3/<线>` 100% 落在该线归属表内（若 U1 刷新了 `web/static/v1/index.html` 指纹，核对 `uv run python -m web.v1_assets` 无差异）；
  2. 本线设计稿第 6 节的每一条验收都有对应测试覆盖；
  3. 对照上文 Review Focus 5 条逐项过关；
  4. 受影响的 `docs/architecture/` 与 `docs/guides/` 已同步，`test_examples_and_docs.py` 15 项全绿。
- [ ] 派一位未参与该线编写的独立评审智能体做代码与安全评审；通过后 `git merge --no-ff v3/<线>` 合入 `main`，在主线重跑全量绿后记录合并提交号到下文进度表。

## 第 4 波集成：K1 → K2 → K3

8 条并行线全部合入 `main`、且第 3 波 J1 已合入（`V2Config.enabled` 默认开）后串行执行。

### Task 4.5: K1 开关打开、端到端接线、旧路径下线与财务迁出

**Files:** `server/kernel/config_sections/v3.py`（`enabled` 默认改为 `True`）、`server/composition/*.py`、`tests/e2e/v3/`（新建）、旧路径清理文件、`docs/architecture/README.md`

- [ ] 确认 J1 已合入（`ServerConfig().v2.enabled is True`），否则停下。
- [ ] 在 `V3Config.enabled = True` 下跑全量测试，修净所有真实服务替换假实现后暴露的接线问题；同时验证 `XUANPU_TEST_V3=off` 能完整退回第二版行为。
- [ ] 编写第 4 波真实端到端场景（`tests/e2e/v3/`，全真实现，仅模型与远端外部 API 用确定性脚本）：
  1. **个人建组织与双组织隔离（B1、B3）**：张三注册 → 创建组织 A（成唯一管理员，设 2 条组织目标与「报销审核」席位）→ 签发邀请，李四接受加入 → 张三在顶栏切到组织 A 交代审核任务 → 派到席位经互联进李四的 A 隔间 → 李四同时加入组织 B → 两边往来与检索零串台 → 给席位从李四换给王五，历史保留、在途转交；
  2. **跨隔间当次确认（B2）**：李四有一条对 B 组织席位的有效长期授权，让管家把带 A 组织隔间标签的要点发往 B → 闸门停在 R14 出跨隔间确认卡 → 李四批准一次发出 → 下一次再跨隔间仍停在 R14；
  3. **退出组织与导出（B4）**：李四退出组织 A → A 隔间工作缓存清零、个人笔记保留 → 管家再也读不到 A 组织文件与记忆 → 李四整份导出个人数据，包内无任何组织 A 成果与缓存；
  4. **市场验签、风险确认与插件出进程（B5、B6）**：官方签名皮肤与连接一键安装（第三方皮肤跑在无 `allow-same-origin` 的 iframe 沙盒）；篡改 1 字节签名包硬拒；未签名外部包必经主人二次确认；主人 A 卸载插件不影响主人 B；进程外连接与浏览器过闸且内核进程无 `playwright`；
  5. **纠偏记住、自己长本事与一键退回（B7）**：口头纠正日程与称呼不留重复脏数据、下一轮立即生效；同类委托重复 3 次后管家经沙盒单测与 L3 评测提议新技能 → 主人批准后生效 → 点「退回上一版」立即切回；主动分享一段对话经脱敏预览确认后 0 敏感原词残留。
- [ ] **历史技术债与旧路径收口**（`docs/roadmap.md` 转交项与底线 #5、#6）：
  - 下线旧管家 `server/contexts/steward/butler/service.py` 与旧 `/v1/assistant/*` 一次分流入口；
  - 清查并消除所有绕过 `AuditLog._append` 直接调 `store.append_audit` 的旧旁路写者（底线 #6）；收口注册邮箱预劫持校验（底线 #5）；
  - 将冻结的 `finance/` 整理为符合统一清单 `PluginManifestV1` 的组织匠人样板包（坐「发票识别」「报销审核」席位），迁至独立仓库 `LumoraX/xuanpu-finance` 后从主仓移除 `finance/` 与 `-m finance` 冻结跳过项，更新 `scripts/ci/boundaries.sh` 基线（越界数大幅下降！）。
- [ ] 更新 `docs/architecture/README.md` 总览。

### Task 4.6: K2 度量对比与 L0 蓝绿发版演练

- [ ] 用真实评测模型跑 `evals` 全量场景集（`v1 + v2 + v3`），与 J2 基线对比五个度量（核验 **B8**：纠偏准确率提升、过度主动率不高于基线 + 2%、安全零事故 = 0），结果写入 `evals/baselines/` 与 `docs/product-gap.md`。
- [ ] 执行一次完整的 `warden` L0 裁判发版与熔断回滚演练：隔离工作树候选构建 → 保护路径与 SQL 只扩不删检查 → 黄金集 + 脱敏分享轨迹影子对比 → 生成随版评测报告 → `HumanApproval` 终端 8 位摘要签字 → 蓝绿切流 → 模拟故障触发自动回滚与恢复，演练记录写入 `docs/guides/operations.md`。

### Task 4.7: K3 上线、试点企业迁组织玄圃与第三版验收

- [ ] 从主线切 `release/v3`，开启静态签名的官方市场源 `market.lumorax.ai`。
- [ ] 上线前按运维手册查出并吊销所有旧 `/v1` 遗留的租户管理员 `act_as_users` 代调用 key（路线图底线 #5 发版前置）。
- [ ] 先用 `xuanpu migrate-orgs --dry-run` 对现有试点企业库生成迁移与管理员确认对账单，备份数据库后执行正式迁移，核验对账差异为 0（**B9**）。
- [ ] 连续两周真实使用与每晚安全夜检无异常，满足总设计稿 **B1–B10** 全部条目后，在 `docs/roadmap.md` 与 `docs/product-gap.md` 将阶段 6、7、8 标为「生产可用」。

---

## 进度表

| 线 | 设计稿 | 实施计划 | 分支 | 合并提交 |
| --- | --- | --- | --- | --- |
| K1 的前置 J1（第 3 波开关打开与端到端；等第一版验收） | [第二版总设计稿](../specs/2026-12-02-v2-program.md) | [第二版执行计划 Task 3.5](2026-12-02-v2-execution.md) | `v2/j1-integration` | |
| W4-0 契约、开关、跨隔间闸门与组织作用域 | [契约稿](../specs/2026-12-06-w4-0-contracts.md) | [W4-0a](2026-12-06-w4-0a-contracts.md)、[W4-0b](2026-12-06-w4-0b-gate-scope.md) | `v3/w4-0` | `64ab41b3`（2026-12-07） |
| O1 签名身份与互联 | [设计稿](../specs/2026-12-06-v3-o1-federation.md) | [计划](2026-12-07-v3-o1-federation.md) | `v3/o1-federation` | `50810bf3`（2026-12-07） |
| O2 组织上下文与席位 | [设计稿](../specs/2026-12-06-v3-o2-organization.md) | [计划](2026-12-07-v3-o2-organization.md) | `v3/o2-organization` | `4c553ea5`（2026-12-07） |
| O3 隔间、跨隔间与退出 | [设计稿](../specs/2026-12-06-v3-o3-compartments.md) | [计划](2026-12-07-v3-o3-compartments.md) | `v3/o3-compartments` | `37777cb6`（2026-12-07） |
| M1 官方市场与插件签名 | [设计稿](../specs/2026-12-06-v3-m1-market.md) | [计划](2026-12-07-v3-m1-market.md) | `v3/m1-market` | `def80e3c`（2026-12-07） |
| M2 插件出进程与按主人托管 | [设计稿](../specs/2026-12-06-v3-m2-plugin-host.md) | [计划](2026-12-07-v3-m2-plugin-host.md) | `v3/m2-plugin-host` | `2865d1fb`（2026-12-07） |
| E1 进化流水线与 L0 裁判 | [设计稿](../specs/2026-12-06-v3-e1-evolution.md) | [计划](2026-12-07-v3-e1-evolution.md) | `v3/e1-evolution` | `2b6f2107`（2026-12-07） |
| E2 越用越懂与自己长本事 | [设计稿](../specs/2026-12-06-v3-e2-learning.md) | [计划](2026-12-07-v3-e2-learning.md) | `v3/e2-learning` | `57857d04`（2026-12-07） |
| U1 第三版界面 | [设计稿](../specs/2026-12-06-v3-u1-web.md) | [计划](2026-12-07-v3-u1-web.md) | `v3/u1-web` | `f2a43cde`（2026-12-07） |
| K1a 契约收口、全真端到端套件与 L0 发版演练（不翻默认开关） | 本文 Task 4.5 / 4.6 | [计划](2026-12-08-v3-k1a-integration.md) | `main` | `004acd9a`（2026-12-08） |
| K1 开关打开、旧路径下线与财务迁出（等 J1） | 本文 Task 4.5 | 开工时写 | `v3/k1-integration` | |
| K2 度量对比与 L0 发版演练 | 本文 Task 4.6 | — | — | |
| K3 上线、试点企业迁组织玄圃与验收 | 本文 Task 4.7 | — | `release/v3` | |
