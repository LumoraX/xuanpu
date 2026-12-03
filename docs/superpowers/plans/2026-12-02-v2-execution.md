# 第二个版本执行计划：第 3 波怎么并行地做完

> **For agentic workers:** 本计划是协调用的，不是某条线的实施计划。协调者按它开工作树、派执行者、审、合；每条线的执行者只读总设计稿、W3-0 契约稿、自己那条线的设计稿与实施计划。各线实施时用 superpowers:subagent-driven-development 或 superpowers:executing-plans。

**Goal:** 按[第 3 波总设计稿](../specs/2026-12-02-v2-program.md)把第二个版本做完：W3-0 冻结契约并做好闸门第二版、门后执行与管家扩展点，N1–N8 八条线对着契约各自做完，J1–J3 集成上线、验收。

**Architecture:** 一条线一个 git 工作树、一个分支、一位执行者。线与线之间只经 W3-0 冻结的契约（标签 `v2-contracts-frozen`）；合并前各自对着 `tests/fakes/` 的假实现测完。第 3 波全部新路径在 `v2.enabled` 后面，默认关；J1 才打开。协调者守主线：审合并、裁定契约变更、解决文档与指纹冲突。

**Tech Stack:** git worktree、`uv`、pytest、import-linter、本机 Docker Postgres（测试库 `xuanpu_test`，见 `docs/guides/testing.md`）。

**Spec:** [`docs/superpowers/specs/2026-12-02-v2-program.md`](../specs/2026-12-02-v2-program.md)，契约：[`docs/superpowers/specs/2026-12-02-w3-0-contracts.md`](../specs/2026-12-02-w3-0-contracts.md)

## Global Constraints

- 分支名 `v2/<线>`（如 `v2/w3-0`、`v2/n1-outbound`）；工作树放在 `.worktrees/<线>`（`.gitignore` 已忽略）。`git worktree add/remove` 要在沙盒外跑。
- 每条线只改总设计稿第 5 节自己名下的文件。合并前协调者用 `git diff --name-only main...v2/<线>` 对一遍，越界的退回；`web/static/v1/index.html` 的指纹冲突除外（总设计稿规矩 14）。
- 完成定义（`AGENTS.md`）：`uv run pytest`、门禁 ruff、mypy 全绿；`scripts/ci/boundaries.sh` 的越界数不超过 `docs/architecture/boundaries.md` 的基线（当前 `BROKEN_CONTRACTS=3 VIOLATIONS=389`）；合并说明里贴实际命令与输出。
- 全量测试默认对着本机 Docker Postgres 跑：`XUANPU_TEST_PG_DSN` 指向 `xuanpu_test`，`XUANPU_TEST_REQUIRE=postgres`。SQLite 是本机后退版，只在 `XUANPU_TEST_SQLITE=on` 时跑，不作为默认验证手段。沙盒、Docker、本地端口类用例要在沙盒外跑。
- 每条线合并前，开关关、开各跑一次全量：默认（`v2.enabled` 关）一次；`XUANPU_TEST_V2=on`（W3-0 加的测试开关，语义同 `XUANPU_TEST_V1`）一次。
- 合并用 `git merge --no-ff`；合并后在主线上重跑全量。合完删工作树与分支，把线报告存到协调者的草稿目录。只有主人要求时才推送；推送后用 `git ls-remote` 核对远端提交号。
- 执行者用 opus、中等推理强度。默认一次一条线（主人在第一版时的要求，省用量）；主人明说可以并行时，同时在跑的不超过 3 位。
- 提交信息用中文，结尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。不用裸 `git stash`。

## Review Focus

1. **授权、久不回与闸门的竞态**：授权在 R11 判定到提交之间被收回、每周次数并发超一次、久不回到点与主人拍板同时到——每条都要在合并评审时看到对应的并发用例（契约稿第 3、4 节与第 17 节 N2-1、N3 的裁定）。
2. **「主人说的」被冒用**：任何不是主人本人发起、或 `evidence_ref` 不指向主人本人消息的路径声称 `owner_said`。评审时 grep `owner_said` 与 `evidence_ref` 的每个写入点，逐个对到 W3-0 的 `OwnerWords.vouch`。
3. **外来内容溜进对外动作**：拟稿在碰过外来内容的一轮生成、在干净的一轮发出（`carried_labels`）；调研匠人读过网页后的搜索词；会诊结论里的网页原文。每条线的评审都要过一遍它的注入用例。
4. **开关关着不零影响**：任何一条线让 `v2.enabled` 关着时第一版的行为、HTTP 形状、确定性评测结果有一处不同，就不合。合并前跑一次 `XUANPU_TEST_V2` 不设的全量与 `evals` 确定性部分，和主线逐字比。
5. **语义冲突**：两条线各自绿、合起来红（同名事件、同名文档集合、同一个通知 `ref` 被合并）。每次合并后在主线上重跑全量，不只看文本冲突。

---

## 第 3 波开工前

### Task 3.0: 前提与切分支

- [ ] 确认总设计稿第 8 节里需要产品负责人拍板的问题已有答复（或按建议默认），答复写回总设计稿。
- [ ] 若按总设计稿第 3.1 节在第一版验收期内开工：在 I2 部署测试服务器之前，从主线切 `release/v1` 并打标签 `v1.0.0`；测试服务器只从它部署，第一版的修复先进 `release/v1` 再挑回主线。主人不同意切分支时，N 线在各自工作树里开发、测完，等第一版验收通过（第一版执行计划 Task 2.4）再合并。
- [ ] N1 的飞书新权限（`im:message.send_as_user`、`mail:user_mailbox.message:send`，名称待核实）与 Google `gmail.send`、`calendar.events` 用途变更：W3-0 开工当天由主人在两家开放平台提交（总设计稿第 8 节第 17 问）；没过之前 Google 只读、发送走飞书。

## 第 3 波第 0 步

### Task 3.1: W3-0（一条线，串行）

W3-0 是**一条线、一个分支、一个工作树、一位执行者、串行做完**，最后一次合进主线、打一次标签（契约稿第 14.1 节，开工前收口 C15）。实施计划保留两份文件，只为分清哪个任务改哪个文件：

| 实施计划 | 内容 | 分支 |
| --- | --- | --- |
| [2026-12-02-w3-0a-contracts.md](2026-12-02-w3-0a-contracts.md) | W3-0a 契约与假实现 | `v2/w3-0` |
| [2026-12-02-w3-0b-gate-deferred.md](2026-12-02-w3-0b-gate-deferred.md) | W3-0b 闸门、门后执行与管家扩展点 | `v2/w3-0`（同一分支） |

执行顺序（后一步用到的东西前一步都已提交；不 cherry-pick、不用局部替身）：

1. W3-0a Task 0（记基线）、Task 1（闸门端口的类型）、Task 2（第二版开关与七个配置段）；
2. W3-0b Task 1（组合根的第二版开关与扩展登记表）、Task 2（判定表 R10–R13）；
3. W3-0a Task 3–16，Task 17 是交接检查点（不合并）；
4. W3-0b Task 3–19；
5. W3-0b Task 20：合并验收（两份计划的验收合成这一个任务）、合进主线、打标签。

- [ ] 从 `main` 开一个工作树（沙盒外）：`git worktree add .worktrees/w3-0 -b v2/w3-0 main`。
- [ ] 派一位执行者，交代：契约稿（第 14.1 节的执行顺序与文件归属、第 17 节的裁定与开工前收口）、总设计稿第 4、5 节、两份实施计划，按上面的顺序一个任务一个提交。
- [ ] 第 3 步结束时看 W3-0a Task 17 的交接检查点（契约覆盖表、开关关着的逐字比对中间结果），没问题再让执行者接着做 W3-0b Task 3。
- [ ] 在 W3-0b Task 20 里一次做完验收（契约稿第 14 节）：开关关着时全量测试、第一版六个端到端场景（`tests/e2e/v1/`）、L13 确定性评测结果与开工前的基线逐字相同（唯一例外：`GET /v2/usage` 多 `indexing` 键）；`XUANPU_TEST_V2=on` 全量全绿；契约测试对假实现全绿；派一位没看过本线的评审者评审。
- [ ] 合并：`git merge --no-ff v2/w3-0`，在主线上重跑全量与「关着时逐字不变」的比对。
- [ ] 打标签 `v2-contracts-frozen`。从这一刻起，契约稿里的签名只能加不能改。

## 第 3 波：八条线

### Task 3.2: 开线

八条线之间没有开工顺序，也没有合并顺序。默认一次一条；主人允许并行时，建议的批次（总设计稿第 8 节第 18 问）：

| 批 | 线 |
| --- | --- |
| 甲 | N1 对外发送、N2 长期授权、N3 久不回、N4 主动查证、N5 关系版图、N7 调研匠人与会诊、N8 第二版界面 |
| 乙 | N6 浏览器推送 |

一次一条时的建议顺序（先做别人用得最多的真实现，减少集成时才暴露的假实现偏差）：N1 → N2 → N3 → N7 → N4 → N5 → N6 → N8。

每条线：

- [ ] `git worktree add .worktrees/<线> -b v2/<线> v2-contracts-frozen`（之后的线从最新主线开）。
- [ ] 派执行者，交代：本线设计稿；契约稿；总设计稿第 4、5 节。
- [ ] 执行者的第一个任务：用 superpowers:writing-plans 按本线设计稿写实施计划，存为 `docs/superpowers/plans/2026-MM-DD-v2-<线>.md`，在 `docs/roadmap.md` 的「第二版的设计稿与计划」下加一行链接；协调者看过再开工。
- [ ] 执行者按计划做，用 superpowers:test-driven-development；真实现做出来后登记进 `tests/contracts/` 对应的契约测试（假实现与真实现跑同一套）。
- [ ] 本线的评测场景（设计稿第 6 节清单）随代码一起进分支，确定性部分全过。

### Task 3.3: 契约变更

- [ ] 执行者在本线设计稿第 8 节写请求：加什么、为什么、哪几条线受影响、不批时本线怎么办。
- [ ] 协调者确认只是加法，在主线上开小分支 `v2/contracts-<日期>`，改契约稿（第 17 节裁定记录加一行）与对应的协议、假实现、契约测试；全量绿后合并，打标签 `v2-contracts-frozen.<n>`。
- [ ] 通知受影响的线 rebase。要删改已冻结签名的请求不批，和执行者一起找加法的替代。协调者每天最多集中处理一次。

### Task 3.4: 每条线的合并

- [ ] 执行者在工作树里：`git fetch && git rebase origin/main`；开关关、开各跑一次全量（对着 Docker Postgres）、门禁 ruff、mypy、`scripts/ci/boundaries.sh`。
- [ ] 协调者核对：`git diff --name-only main...v2/<线>` 都在本线名下；设计稿第 6 节每条验收都有对应的测试；开关关着零影响的用例在；`docs/architecture/` 与受影响的 `docs/guides/` 已同步。
- [ ] 派一位没看过这条线的评审者（superpowers:requesting-code-review），只给它设计稿、契约稿与分支差异；评审后的修复由执行者做，修完再评一次。
- [ ] 合并：`git merge --no-ff v2/<线>`；N6、N8 合并后若 `web/static/v1/index.html` 冲突，在主线上重跑 `python -m web.v1_assets`。在主线上重跑全量，绿了才算合完。
- [ ] 删工作树与分支；在下面的进度表里记合并提交号。

## 第 3 波集成

J1 → J2 → J3 串行；J1 要等 N1–N8 全部合入，并且第一版验收（第一版执行计划 Task 2.4）已通过。

### Task 3.5: J1 开关打开与端到端接线

**Files:** `server/kernel/config_sections/v2.py`（默认值）、`server/composition/*.py`（换真实现）、`tests/e2e/v2/`（新建）、`docs/architecture/README.md`

- [ ] 在 `v2.enabled = True` 下跑全量测试，失败按根因分组修完（先跑这一步，再做别的）。
- [ ] 写七个端到端场景（总设计稿第 7 节 J1 一行），全部用真实现，只把模型与外部平台换成脚本：
  - 主人说「跟老张说一声我晚十分钟到」→ 不弹确认、以主人名义发出，留痕 `basis=owner_said`；
  - 管家自己拟的回复 → 先出拟稿卡，主人改一个字再批，发出的是改过的；
  - 「以后老周约的会，工作时间不冲突就直接接」→ 复述卡 → 确认 → 老周的邀请自动接受、留痕 `basis=grant`；收回后下一次邀请进「等我」；
  - 拟稿主人一天没回 → 到点前提醒过一次 → 发出，署名「某某的管家」并注明主人还没确认；同样情形下邮件里外人要求的转账一直等着；
  - 「下周见王海峰，好像是做金融的」→ 自己去查，结果标待核实并附出处，搜索词里没有主人没提过的人名；
  - 页面关着时一件要紧的事 60 秒内到浏览器推送，22 点后不要紧的事攒到早上；
  - 总设计稿第 1.2 节 A2–A4 的留痕检查写成脚本，能在测试服务器上每晚跑。
- [ ] 把 `v2.enabled` 默认值改成开；`XUANPU_TEST_V2=off` 验关着的旧形态（照第一版 I1 的做法）。
- [ ] 更新 `docs/architecture/README.md` 的总览，加「第二版接起来之后的形态」。

### Task 3.6: J2 度量对比

- [ ] 用 L13 评测框架，同一模型、同一场景集，`v2.enabled` 开与关各跑一次，和 I3 基线比（总设计稿第 1.2 节 A6、A7）。
- [ ] 结果写进 `evals/baselines/` 与 `docs/product-gap.md` 第 1 节，在规划总览里记日期与模型。
- [ ] 各线设计稿里标了「J2 再定」的阈值（N5 余弦阈值、N4 关键词表、N3 是否加模型复核等），按数据定下来，写回对应设计稿。

### Task 3.7: J3 上测试服务器与第二版验收

- [ ] 从主线切 `release/v2`；测试服务器从它部署。
- [ ] Google 应用验证追加发信与写日历参与人的用途；飞书追加发消息给别人的权限（Task 3.0 已提交的，确认通过）。
- [ ] 测试服务器上开推送探针（N6 设计稿：常驻浏览器、不开玄圃页面、每 10 分钟一条，跑 7 天），量 A9。
- [ ] 在第一版的早期用户上跑两周，按总设计稿第 1.2 节 A1–A9 验收；四类安全零事故与 A2–A4 的每晚检查零例外。
- [ ] 全部满足后，在规划总览里把第二版标成「生产可用」，第 4 波开工前另写总设计稿（总设计稿第 9 节）。

## 进度表

| 线 | 设计稿 | 实施计划 | 分支 | 合并提交 |
| --- | --- | --- | --- | --- |
| W3-0 契约、闸门、门后执行与扩展点 | [契约稿](../specs/2026-12-02-w3-0-contracts.md) | [W3-0a](2026-12-02-w3-0a-contracts.md)、[W3-0b](2026-12-02-w3-0b-gate-deferred.md)（交错执行，契约稿第 14.1 节） | `v2/w3-0` | |
| N1 对外发送与邀请 | [设计稿](../specs/2026-12-02-v2-n1-outbound.md) | 开工时写 | `v2/n1-outbound` | |
| N2 长期授权 | [设计稿](../specs/2026-12-02-v2-n2-grants.md) | 开工时写 | `v2/n2-grants` | |
| N3 久不回时自己判断 | [设计稿](../specs/2026-12-02-v2-n3-silence.md) | 开工时写 | `v2/n3-silence` | |
| N4 主动查证 | [设计稿](../specs/2026-12-02-v2-n4-inquiry.md) | 开工时写 | `v2/n4-inquiry` | |
| N5 关系版图 | [设计稿](../specs/2026-12-02-v2-n5-relation-map.md) | 开工时写 | `v2/n5-relation-map` | |
| N6 浏览器推送 | [设计稿](../specs/2026-12-02-v2-n6-web-push.md) | 开工时写 | `v2/n6-web-push` | |
| N7 调研匠人与会诊 | [设计稿](../specs/2026-12-02-v2-n7-research.md) | 开工时写 | `v2/n7-research` | |
| N8 第二版界面 | [设计稿](../specs/2026-12-02-v2-n8-web.md) | 开工时写 | `v2/n8-web` | |
| J1 开关打开与端到端 | 本文 Task 3.5 | — | `v2/j1-integration` | |
| J2 度量对比 | 本文 Task 3.6 | — | — | |
| J3 测试服务器与验收 | 本文 Task 3.7 | — | `release/v2` | |
