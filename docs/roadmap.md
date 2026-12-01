# 规划总览

> 本文是从现在的代码走到[产品目标](product.md)的路线：先修什么、按什么顺序做、做到什么算完。差距逐条见[产品差距](product-gap.md)，形态见[目标架构](target-architecture.md)，依据见[决策记录](decisions/README.md)。核对日期 2026-11-29。
>
> 2026-11-29 起，以企业为根的旧设计稿、旧计划与旧决策已全部删除（历史在 git 里）。旧的工作线编号（R0–R8、F0–F15、P0–P11）只在发布记录与代码注释里还会出现，不再是规划单位。

状态只用这几种说法：**生产可用** · **写好未上线** · **在做** · **没做**。

## 1. 先修底线

这些问题不等任何新功能，先修。每一条都已用代码复核。

| # | 问题 | 证据 | 违背 |
| --- | --- | --- | --- |
| 1 | **任何用户都能让主机运行任意 Python**：造匠草稿的创建、修改与跑门禁都不要求管理员；L2 门禁用平台自己的解释器、身份与环境变量运行草稿里的 `tests/test_*.py`，不断网、不进沙盒；草稿没有测试时「默认通过」 | `server/api/forge.py`；`server/contexts/evolution/forge/service.py::run_l2_unit_tests`；`server/contexts/evolution/forge/content_tools.py` | [0034](decisions/0034-unified-plugins.md) 第 2 条、[0038](decisions/0038-self-evolution.md) 第 4 条 |
| 2 | **造匠 L3 不是行为评测，发布绕过治理**：只检查是否声明评测、skill 能否装载；审核通过后直接发布并生效 | `server/contexts/evolution/forge/service.py`（`run_l3_eval_check`、`publish_draft`） | [0038](decisions/0038-self-evolution.md) 第 2、4 条 |
| 3 | **发布节点接口授权不全**：任何用户都能吊销本租户三层的生效节点；匠人回退先写账本、后查管理员，非管理员调用会留下不一致 | `server/api/forge.py`（`disable_release`）；`server/contexts/evolution/forge/service.py::rollback_artisan` | 越权；状态不一致 |
| 4 | **插件卸载影响所有租户**：卸的是进程级插件，只要求租户管理员；没有重新挂载接口，只能重启 | `server/api/plugins.py`；`server/kernel/plugins/host.py`；`server/platform.py` | [0030](decisions/0030-owner-compartments-and-accounts.md) 第 1 条 |
| 5 | **管理员能读任一成员的完整执行现场**（模型交互、工具入参与输出），入口有三个：trace 的 Transcript 列表与切片、`GET /v1/diagnostics/failed-transcripts`、管家工具 `diagnose_trace` | `server/api/transcripts.py`；`server/contexts/steward/butler/ops_tools.py` | [0030](decisions/0030-owner-compartments-and-accounts.md) 第 3 条 |
| 6 | **留痕存外部内容原文**，只截到 8000 字符；企业微信只读已在一家试点灰度，是实际的隐私风险 | `server/kernel/audit.py`（`_MAX_STRING`） | [0035](decisions/0035-gates-labels-and-records.md) 第 5 条 |
| 7 | **内核进化没有人工审批**：L0 门禁一过就切流 | `warden/worktree_evolve.py`、`supervisor.py` | [0038](decisions/0038-self-evolution.md) 第 1、3 条 |
| 8 | **多项能力不能逐个开放**：平台无条件挂载 7 个插件（含在进程内 import playwright 的浏览器插件、IM 外推）；人物、造匠、能力市场没有开关；持久执行等三个开关在名单为空时对全部租户开放 | `server/platform.py`；`server/kernel/config.py`；`server/contexts/workshop/work_tasks/config.py`（`allows`） | [0034](decisions/0034-unified-plugins.md) 第 2、4 条 |
| 9 | **IM 拍板卡不接真正的确认**：一键批准只改插件内状态；回调签名密钥存在数据目录文件里，不进 `SecretVault`；默认发送器是空转 | `server/kernel/plugins/builtin/channel_plugins.py` | [0035](decisions/0035-gates-labels-and-records.md) 第 4、6 条 |
| 10 | **发不了版（脚本已修，待有 Docker 的机器真实构建）**：工程扁平化后 `docker/deploy.sh`、财务镜像与验收工具仍指向已删除的 `packages/`；财务测试默认不选后，`scripts/acceptance/finance_runner.py` 调 pytest 时还要加 `-m finance`，否则一项都选不中。L2 已把 `docker/deploy.sh` 与财务镜像改为根轮子，还没有在有 Docker 的机器上真实构建；`scripts/acceptance/finance_runner.py` 的完整集改为 `tests/finance`，并以 `-m "finance or not finance"` 盖掉默认的反选 | `docker/deploy.sh`；`docker/finance/`；`scripts/acceptance/finance_*.py` | 完成定义 |
| 13 | **生产迁移要先对账（脚本已写，待在真实生产库上演练）**：生产曾单独执行旧号 `0026_desktop_handoff`，主线改为 `0027_desktop_handoff`、`0026_local_credential`；L2 已写 `deploy/prod/preflight_0026.py`（只读检查、带备份的 `--apply`），用法见[部署与运维](guides/operations.md)「桌面接力迁移改号」 | [部署与运维](guides/operations.md) | 发版前置 |

## 2. 生产现状

- **最近一次有记录的生产发布**：2026-11-15，`main@735698d`，内核 taifeng 2026.11.14.1，迁移到 0025。之后桌面浏览器接力以旧号 `0026_desktop_handoff` 单独上过生产。
- **主线与生产的差距**：主线迁移已到 0040，内核子模块到 taifeng `v2026.11.26.0`。管家、四样界面、舞台皮肤、人物与关系、长文档、造匠、财务全部阶段都是写好未上线；管家与四样界面对所有租户关闭，用户实际在用的是旧的「一次分流 + 功能页」。
- **部署约束**：只支持单实例；办公执行需要生产 rootless 容器；迁移前进后不能直接运行旧镜像，回退要恢复数据库备份。

## 3. 主线：从现在走到目标

顺序来自[产品差距](product-gap.md)的建议与[目标架构第 11 节](target-architecture.md#11-从现在走过去)。每一阶段都能单独上线；旧路径在新路径接管后才删。第 1 节的底线问题与阶段 1 并行。

| 阶段 | 做什么 | 做到什么算完 | 依据 |
| --- | --- | --- | --- |
| **0 定方向** | 产品目标的主要问题拍板；写成决策；同步 `AGENTS.md` | 2026-11-29 完成（还没定的见[产品目标第 8 节](product.md#8-还没定的)） | [0029](decisions/0029-personal-butler-positioning.md)–[0039](decisions/0039-four-surfaces-and-stage.md) |
| **1 定边界、立度量** | import-linter 合约先只报告；冻结新增跨领域 import 与 `core` 反向依赖。七条素养各写一组真实场景，用真实模型跑出五个度量的基线 | CI 出边界报告；度量有第一版基线 | [0033](decisions/0033-kernel-contexts-and-engineering.md)、[0036](decisions/0036-butler-cognitive-loop.md) |
| **2 主人成为隔离的根** | 内核引入 `Scope`；租户降为组织或隔间；本人自己注册或自托管首次启动即可用；主人自己连搜索、工具与个人账号（先接飞书与 Google） | 一个人不依赖任何企业，装起来就能用；现有数据按一人一隔间迁移完 | [0030](decisions/0030-owner-compartments-and-accounts.md)、[0031](decisions/0031-server-and-clients.md) |
| **3 事件骨干与委托** | 统一发件箱与事件日志；委托成为持久聚合；舞台、概览、唤醒改读同一条流 | 舞台每个动作都能追到事件；概览的「在办」就是委托 | [0033](decisions/0033-kernel-contexts-and-engineering.md)、[0036](decisions/0036-butler-cognitive-loop.md)、[0039](decisions/0039-four-surfaces-and-stage.md) |
| **4 记忆账本** | 断言带出处与状态；人物图谱与知识迁入；语义检索接入 | 管家的陈述能追到断言或标成推演 | [0037](decisions/0037-memory-ledger.md) |
| **5 管家回路** | 先做禀报（注意力预算）与预见检测器，再做领会与查证；联网调研匠人进仓；多匠人结果真正综合；`SOUL.md` 与产品目标第 1 节对齐 | 每做完一段，对应素养的度量比基线好 | [0036](decisions/0036-butler-cognitive-loop.md) |
| **6 组织玄圃** | 内核加签名身份与互联；组织、交办、审批、共享事项、协作收成组织上下文；交办改为派到席位；飞书、企业微信同步挪到组织玄圃 | 一个人可以加入两家组织，两边互不相见；交接就是给席位换人 | [0032](decisions/0032-organization-seats-and-federation.md) |
| **7 插件收口** | 统一插件清单；浏览器、造匠草稿执行移出进程；插件按主人开关、按主人卸载 | 内核进程里只剩一方模块 | [0034](decisions/0034-unified-plugins.md) |
| **8 进化流水线** | L0 裁判接管发版；技能与插件按评测发布；内核改动人工审批加蓝绿 | 任一版本能一键回退；每次发版附评测报告 | [0038](decisions/0038-self-evolution.md) |

**第一个给真人用的版本只兑现一句话：说一次，就不会丢。** 它是个人管家，跑在海外云上的一台测试服务器（Google Cloud 或 AWS），Web，主人填自己的模型密钥，接飞书、Google 与搜索。

- 范围以[产品目标第 6 节](product.md#6-形态)的清单为准。要点：不动别人（只写主人自己的日历和待办，只发消息给主人自己）；搜索只在要查的时候用。
- 顺延到下一个版本：发给别人、接受邀请、长期授权、久不回时自己判断、主动到外面查证、调研匠人、跨话题的关系版图、浏览器推送（阶段 4、5 里相应的部分）。
- 在那之后：组织玄圃（阶段 6）、官方市场与自己长本事（阶段 7、8）。现有的试点企业照旧运行，到阶段 6 迁成第一个组织玄圃。
- 怎么算好了：十位早期用户连续两周每天在用；五个度量有了基线；没有发现、也没有人报告安全事故；自托管一条命令、十分钟内跑起来（不含连接账号）。
- 要提前办的：Google 的应用验证。没验证的应用只能有 100 个测试用户，授权 7 天就过期，会让「说一次就不会丢」落空。公司的飞书或 Google 管理员可能要先批准应用。

### 第一版的设计稿与计划

2026-11-30 写成。第一版拆成能并行的几波：第 0 波两条线（绿基线、契约与并行底座）是唯一的前置；第 1 波 14 条线全部并行，只经冻结的契约互相依赖；第 2 波集成上线。上面的阶段 1–5 中第一版用得到的部分，都落在这些线里；阶段 6–8 在第 4 波。

- 总设计稿：[第一个版本总设计稿](superpowers/specs/2026-11-30-v1-program.md)；执行计划：[第一个版本执行计划](superpowers/plans/2026-11-30-v1-execution.md)（含进度表）
- W0b 状态：已完成并入 `v1/integration`（含终审修正；底座说明见[架构总览](architecture/README.md#第一版底座)）
- 第 0 波：[W0a 绿基线](superpowers/specs/2026-11-30-w0-green-baseline.md)（[计划](superpowers/plans/2026-11-30-w0-green-baseline.md)）· [W0b 契约与并行底座](superpowers/specs/2026-11-30-w0-contracts.md)（[计划](superpowers/plans/2026-11-30-w0-contracts.md)）
- 第一版各线（实施计划在各线开工时写，写好后链接在这里）：
  - [L1 主人与账号](superpowers/specs/2026-11-30-v1-l01-owner.md)
  - [L2 单人存储与部署](superpowers/specs/2026-11-30-v1-l02-selfhost-deploy.md)（[计划](superpowers/plans/2026-11-30-v1-l02-selfhost-deploy.md)）
  - [L3 事件骨干与委托](superpowers/specs/2026-11-30-v1-l03-events-commission.md)
  - [L4 事务](superpowers/specs/2026-11-30-v1-l04-agenda.md)
  - [L5 连接](superpowers/specs/2026-11-30-v1-l05-connections.md)
  - [L6 闸门与撤回](superpowers/specs/2026-11-30-v1-l06-gate-undo.md)
  - [L7 记忆](superpowers/specs/2026-11-30-v1-l07-memory.md)
  - [L8 管家](superpowers/specs/2026-11-30-v1-l08-steward.md)
  - [L9 匠人](superpowers/specs/2026-11-30-v1-l09-artisans.md)
  - [L10 模型与用量](superpowers/specs/2026-11-30-v1-l10-models-usage.md)
  - [L11 通知](superpowers/specs/2026-11-30-v1-l11-notify.md)
  - [L12 界面](superpowers/specs/2026-11-30-v1-l12-web.md)
  - [L13 度量与评测](superpowers/specs/2026-11-30-v1-l13-evals.md)
  - [L14 底线修复](superpowers/specs/2026-11-30-v1-l14-baseline-fixes.md)

界面一侧贯穿各阶段，以 Web 为先：四样画面对所有人打开前，先把普通视图里的「宽屏 DAG 编排看板」移进天眼（[0039](decisions/0039-four-surfaces-and-stage.md)）。

## 4. 已经写好、可以接着用的

这些能力在主线里、没上线，按上表并进对应阶段，不另起工作线。

| 能力 | 并进 |
| --- | --- |
| 持久执行、定时与事件触发、工作动态 | 阶段 3 |
| 管家与匠人编排、执行追踪、常在线、事件驱动唤醒、跨轮任务板 | 阶段 3、5 |
| 四样界面、小院、控制中心、天眼 | 界面一侧；阶段 3 起读事件流 |
| 人物与关系、长文档与自动归类、主动跟进 | 阶段 4、5 |
| 企业微信只读、组织、交接、组织审批、共享事项 | 阶段 6 |
| 能力目录、安装、评测、发布与回退；造匠 | 阶段 7、8 |
| Transcript 与跨节点排查 | 阶段 8（自我排查） |
| 财务（发票与报销内部流转） | 冻结；测试默认不跑（标 `finance`，CI 单独跑、允许失败），等移到它自己的仓库，作为组织匠人的样板（待办） |

## 5. 等内核的

| 编号 | 现状 |
| --- | --- |
| #16 单 `skills_dir` | `add_dir` 不在 `taifeng.__all__` |
| #2、#17 会话日志与 skill 授权在实验层 | 未变 |
| #15 执行器不带归属 | 未变，引擎池按归属拆开 |
| #18 `McpStdioClient` 读输出 64 KiB 行长上限 | 未变 |
| #19 `LocalWorkspaceFS` 契约差异 | 未变 |
| #20、#22、#23 取消、用量、哨兵 | 未变，平台兜底 |
| #32 OTel 按事件附加属性 | `FanoutSink` 不在 `__all__` |
| `taifeng.plugin` 与 `provide_backends` | 仍在实验层 |
| 清理 | 2026.11.14.1 起已修的多项，「逐项核对后删除绕开代码」没做；`taifeng-sandbox` 子模块仍跟踪临时分支 |

## 6. 不再做的

- 管理员开通账号、员工经企业进入的上线路径：个人自己注册或自托管（[0030](decisions/0030-owner-compartments-and-accounts.md)）。
- 「部门助理」：由席位取代（[0032](decisions/0032-organization-seats-and-federation.md)）。
- 以租户为单位的企业级底座（细粒度角色、单点登录、出站防泄漏、多实例）排在最前：在新定位下属于组织玄圃一侧，等阶段 6 之后按需排。
- 单独的 MCP 网关（[0034](decisions/0034-unified-plugins.md)）。
- 普通视图里的执行树与 DAG（[0039](decisions/0039-four-surfaces-and-stage.md)）。

## 7. 维护本文

- 新写的设计稿与计划放在 `docs/superpowers/specs/`、`docs/superpowers/plans/`，必须以产品目标与现行决策为依据，并在本文里链接（有测试检查）。
- 某一阶段做完，就在第 3 节的表里写明，并同步[产品差距](product-gap.md)。
- 第 1 节的问题修掉一条，删一条。
