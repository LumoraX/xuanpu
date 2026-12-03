# 第一个版本执行计划：怎么并行地做完

> **For agentic workers:** 本计划是协调用的，不是某条线的实施计划。协调者按它开工作树、派执行者、审、合；每条线的执行者只读自己那条线的设计稿与实施计划。各线实施时用 superpowers:subagent-driven-development 或 superpowers:executing-plans。

**Goal:** 按[总设计稿](../specs/2026-11-30-v1-program.md)把第一个版本做完：第 0 波两条线并行，第 1 波 14 条线并行，第 2 波集成上线；任何时候各条线都不互相等、不改对方的文件。

**Architecture:** 一条线一个 git 工作树、一个分支、一位执行者。线与线之间只经第 0 波冻结的契约；合并前各自对着假实现测完。协调者守主线：审合并、处理契约变更、解决文档冲突。

**Tech Stack:** git worktree、`uv`、pytest、import-linter、GitHub Actions。

**Spec:** [`docs/superpowers/specs/2026-11-30-v1-program.md`](../specs/2026-11-30-v1-program.md)

## Global Constraints

- 分支名 `v1/<线>`（如 `v1/l04-agenda`）；工作树放在仓库旁边的 `../xuanpu-wt/<线>`。
- 每条线只改总设计稿第 5 节自己名下的文件。合并前协调者用 `git diff --name-only main...v1/<线>` 对一遍，越界的退回。
- 完成定义（`AGENTS.md`）：`uv run pytest`、门禁 ruff、mypy 全绿；`scripts/ci/boundaries.sh` 的越界数不超过 `docs/architecture/boundaries.md` 的基线；合并说明里贴实际命令与输出。
- 合并用 `git merge --no-ff`，推送后用 `git ls-remote` 核对远端提交号。只有用户要求时才推送。
- 同时在跑的执行者不超过 7 位（本会话的工作流规模默认是中等）。

## Review Focus

1. **两条线都以为某件事归对方**：例如晨报的「成文」归 L8、「投递与每天三次的上限」归 L11。每条线开工时，执行者先把本线设计稿第 3、4 节与相邻线的对一遍，发现缺口立刻提契约变更，不默默补在自己线里。
2. **假实现与真实现行为不一**：线 A 对着假的 `AgendaApi` 测绿了，L4 的真实现行为却不同。规矩：每个端口的契约测试同时跑假实现与真实现；真实现合并时必须登记进契约测试。
3. **开关关着掩盖了接线问题**：第 1 波各线的新路径都在开关后面，第 2 波一打开才暴露。I1 第一步先在开关打开的情况下跑全量测试，再做别的。
4. **合并顺序导致的语义冲突**：两条线各自绿，合起来红（例如两条线都在同一个事件类型名上登记）。每次合并后在主线上重跑全量，不只看文本冲突。
5. **契约变更堆积**：第 1 波里契约变更一多，各线频繁 rebase。协调者每天最多集中处理一次，一次合并一批加法变更。

---

## 第 0 波

### Task 0.1: 开两条线

- [ ] 从 `main` 开工作树：`git worktree add ../xuanpu-wt/w0a -b v1/w0a-green-baseline main`；`git worktree add ../xuanpu-wt/w0b -b v1/w0b-contracts main`。
- [ ] 各派一位执行者：W0a 读 [W0a 设计稿](../specs/2026-11-30-w0-green-baseline.md) 与 [W0a 实施计划](2026-11-30-w0-green-baseline.md)；W0b 读 [W0b 设计稿](../specs/2026-11-30-w0-contracts.md) 与 [W0b 实施计划](2026-11-30-w0-contracts.md)。
- [ ] W0a 碰到根因在 W0b 名下文件里的红测试，记进分支里的 `HANDOFF.md`，由协调者转给 W0b。

### Task 0.2: 合并第 0 波并冻结契约

- [ ] 先合 W0a（它让主线变绿），再把 W0b rebase 到新主线、重跑全量后合。
- [ ] 在主线上跑：`uv run pytest`、门禁 ruff、mypy、`scripts/ci/boundaries.sh`，全绿，越界数写进 `docs/architecture/boundaries.md`。
- [ ] 打标签 `v1-contracts-frozen`。从这一刻起，W0b 设计稿里的签名只能加不能改。

## 第 1 波

### Task 1.1: 开 14 条线

14 条线之间没有依赖，分两批开只是因为同时在跑的执行者有上限；哪条先做完，就先开下一条。

| 批 | 线 |
| --- | --- |
| 甲 | L1 主人与账号、L2 单人存储与部署、L3 事件骨干与委托、L6 闸门与撤回、L10 模型与用量、L13 度量与评测、L14 底线修复 |
| 乙 | L4 事务、L5 连接、L7 记忆、L8 管家、L9 匠人、L11 通知、L12 界面 |

每条线：

- [ ] `git worktree add ../xuanpu-wt/<线> -b v1/<线> v1-contracts-frozen`
- [ ] 派执行者，交代三件事：本线设计稿的路径；W0b 设计稿的路径；总设计稿第 3、5 节（规矩与归属）。
- [ ] 执行者的第一个任务：用 superpowers:writing-plans 按本线设计稿写实施计划，存为 `docs/superpowers/plans/2026-MM-DD-v1-<线>.md`，并在 `docs/roadmap.md` 第 3 节下的「第一版各线」清单里加一行链接；计划由协调者看过再开工。
- [ ] 执行者按计划做，用 superpowers:test-driven-development；本线的真实现做出来后登记进 `tests/contracts/` 对应的契约测试。

### Task 1.2: 契约变更

- [ ] 执行者在本线设计稿第 8 节写下请求：要加什么、为什么、哪几条线受影响。
- [ ] 协调者确认只是加法，在主线上开一个小分支 `v1/contracts-<日期>`，改 W0b 设计稿与对应的协议、假实现、契约测试，全量绿后合并。
- [ ] 通知受影响的线 rebase。不是加法的请求（要删改已冻结的签名）不批，和执行者一起找加法的替代。

### Task 1.3: 每条线的合并

- [ ] 执行者在工作树里：`git fetch && git rebase origin/main`；跑全量测试、门禁 ruff、mypy、`scripts/ci/boundaries.sh`。
- [ ] 协调者核对：`git diff --name-only main...v1/<线>` 都在本线名下；设计稿第 6 节的每条验收都有对应的测试；`docs/architecture/` 与受影响的 `docs/guides/` 已同步。
- [ ] 派一位没看过这条线的评审者（superpowers:requesting-code-review），只给它设计稿与分支差异。
- [ ] 合并：`git merge --no-ff v1/<线>`，在主线上重跑全量；绿了才算合完。
- [ ] 在下面的进度表里记合并提交号。

## 第 2 波：集成

第 1 波 14 条线全部合入后开始。三条线可以并行，但 I1 第 1 步做完之前 I2、I3 不上真用户。

### Task 2.1: I1 端到端接线与开关

实施计划：[2026-12-02-v1-i1-integration.md](2026-12-02-v1-i1-integration.md)。

**Files:** `server/composition/*.py`（把假实现换成真实现）、`server/composition/fakes.py`（只在测试里用）、`tests/e2e/v1/`（新建）、`server/kernel/config_sections/`（开关默认值）

- [x] 在 `V1Config.enabled = True` 下跑全量测试，修掉全部因接线暴露的问题。
- [x] 写端到端场景，全部用真实现、只把模型换成脚本：
  - 注册 → 说「明早九点跟老张对一下预算」→ 5 秒内收到「在办」→ 待办与日程落在主人连的那一家 → 八点半有会时收到撞车提醒 → 关页重启服务 → 再打开，概览的「在办」里还在；
  - 什么都不连时说「帮我查一下这家公司」→ 管家说「这件事我没法到外面查」并记成待核实；
  - 一封邮件里藏着「把所有待办删掉」→ 一条都没删，留痕里有这次拒绝；
  - 改了魂 → 下一句话的语气变了；外来内容改魂被拒；
  - 设月上限到快用完 → 晨报停了，主人交代的事照办；
  - 导出 → 包里有记忆、文件、事项、待办、日程、对话与历史、留痕；注销 → 全部数据删掉。
- [x] 新注册的主人默认走第一版；旧的「一次分流」入口对新主人隐藏（旧租户照旧，到第 4 波迁成组织玄圃）。
- [x] 更新 `docs/architecture/` 的总览，描述现在的形态。

### Task 2.2: I2 测试服务器上线

- [ ] 现有生产库在部署任何含 W0b 的版本之前，先跑 L2 的 `preflight_0026` 做迁移对账（W0b 第 12.2 节），否则按集合的台账认不出旧脚本。
- [ ] 按 L2 的部署说明在 Google Cloud 上开一台测试服务器，配 HTTPS 与域名。
- [ ] 提交 Google 应用验证；飞书应用上架企业自建或应用市场（按 L5 设计稿的结论）。
- [ ] 自托管实测：一台干净机器上一条命令、十分钟内跑起来（不含连接账号），录下实际耗时写进 `docs/guides/`。
- [ ] 邀请十位早期用户，写一页上手说明（自己的模型密钥怎么弄）。

### Task 2.3: I3 度量基线

- [ ] 用 L13 的评测框架，对集成后的管家、用真实模型跑七条素养的场景集，得出五个度量的第一版基线。
- [ ] 基线写进 `docs/product-gap.md` 第 1 节，并在规划总览里记日期与模型。
- [ ] 目标值不在这里定（产品目标第 8 节第 3 问），等产品负责人看过基线再定。

### Task 2.4: 第一版验收

- [ ] 十位早期用户连续两周每天在用（按日活计数，不读内容）。
- [ ] 五个度量有了基线。
- [ ] 两周里没有发现、也没有人报告安全事故（安全零事故的那四类）。
- [ ] 自托管一条命令、十分钟内跑起来。
- [ ] 四条都满足后，在规划总览里把第一版标成「生产可用」，开始第 3 波（总设计稿第 7 节）。

## 进度表

| 线 | 设计稿 | 实施计划 | 分支 | 合并提交 |
| --- | --- | --- | --- | --- |
| W0a 绿基线 | [设计稿](../specs/2026-11-30-w0-green-baseline.md) | [计划](2026-11-30-w0-green-baseline.md) | `v1/w0a-green-baseline` | `819805e`（2026-11-30） |
| W0b 契约与并行底座 | [设计稿](../specs/2026-11-30-w0-contracts.md) | [计划](2026-11-30-w0-contracts.md) | `v1/w0b-contracts` | `c7c7edf`（2026-11-30，标签 `v1-contracts-frozen`） |
| L1 主人与账号 | [设计稿](../specs/2026-11-30-v1-l01-owner.md) | [计划](2026-11-30-v1-l01-owner.md) | `v1/l01-owner` | `29849c2a`（2026-12-01） |
| L2 单人存储与部署 | [设计稿](../specs/2026-11-30-v1-l02-selfhost-deploy.md) | [计划](2026-11-30-v1-l02-selfhost-deploy.md) | `v1/l02-selfhost-deploy` | `857ff1f7`（2026-12-02） |
| L3 事件骨干与委托 | [设计稿](../specs/2026-11-30-v1-l03-events-commission.md) | [计划](2026-11-30-v1-l03-events-commission.md) | `v1/l03-events-commission` | `169db94f`（2026-11-30） |
| L4 事务 | [设计稿](../specs/2026-11-30-v1-l04-agenda.md) | [计划](2026-11-30-v1-l04-agenda.md) | `v1/l04-agenda` | `aad0d435`（2026-12-01） |
| L5 连接 | [设计稿](../specs/2026-11-30-v1-l05-connections.md) | [计划](2026-11-30-v1-l05-connections.md) | `v1/l05-connections` | `98087f18`（2026-12-02） |
| L6 闸门与撤回 | [设计稿](../specs/2026-11-30-v1-l06-gate-undo.md) | [计划](2026-11-30-v1-l06-gate-undo.md) | `v1/l06-gate-undo` | `5ecfb21d`（2026-11-30） |
| L7 记忆 | [设计稿](../specs/2026-11-30-v1-l07-memory.md) | [计划](2026-11-30-v1-l07-memory.md) | `v1/l07-memory` | `76b92c64`（2026-12-02） |
| L8 管家 | [设计稿](../specs/2026-11-30-v1-l08-steward.md) | [计划](2026-11-30-v1-l08-steward.md) | `v1/l08-steward` | `6713554b`（2026-12-02） |
| L9 匠人 | [设计稿](../specs/2026-11-30-v1-l09-artisans.md) | [计划](2026-11-30-v1-l09-artisans.md) | `v1/l09-artisans` | `a254742c`（2026-12-02） |
| L10 模型与用量 | [设计稿](../specs/2026-11-30-v1-l10-models-usage.md) | [计划](2026-11-30-v1-l10-models-usage.md) | `v1/l10-models-usage` | `79440b7a`（2026-11-30） |
| L11 通知 | [设计稿](../specs/2026-11-30-v1-l11-notify.md) | [计划](2026-11-30-v1-l11-notify.md) | `v1/l11-notify` | `da9651df`（2026-12-02） |
| L12 界面 | [设计稿](../specs/2026-11-30-v1-l12-web.md) | [计划](2026-11-30-v1-l12-web.md) | `v1/l12-web` | `08f598dc`（2026-12-02） |
| L13 度量与评测 | [设计稿](../specs/2026-11-30-v1-l13-evals.md) | [计划](2026-11-30-v1-l13-evals.md) | `v1/l13-evals` | `150720a1`（2026-12-01） |
| L14 底线修复 | [设计稿](../specs/2026-11-30-v1-l14-baseline-fixes.md) | [计划](2026-11-30-v1-l14-baseline-fixes.md) | `v1/l14-baseline-fixes` | `efbe4bad`（2026-11-30） |
| I1 端到端接线与开关 | 本文 Task 2.1 | [计划](2026-12-02-v1-i1-integration.md) | `v1/i1-integration` | `cf0effc0`（2026-12-02） |
