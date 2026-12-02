# 规划总览

> 本文是从现在的代码走到[产品目标](product.md)的路线：先修什么、按什么顺序做、做到什么算完。差距逐条见[产品差距](product-gap.md)，形态见[目标架构](target-architecture.md)，依据见[决策记录](decisions/README.md)。核对日期 2026-11-29~~。~~；2026-11-30 补组织玄圃的管理员与组织目标（[0032](decisions/0032-organization-seats-and-federation.md) 第 13 至 16 条）。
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
| 10 | **发版路径待更新**：工程扁平化后 `docker/deploy.sh` 和财务镜像仍指向已删除的 `packages/`。财务验收的测试路径及 JUnit 模块名已对齐现有目录 | `docker/deploy.sh`、`docker/finance/` | 完成定义 |
| 11 | **目录测试样本已进仓**。报销助手和订单助手从 Git 历史恢复，另外五个样本覆盖技能库、市场安装和匠人装配 | [目录测试样本来源](../tests/fixtures/catalog/SOURCE.md) | 已修复 |
| 12 | **管家唤醒用例在本机通过**。先前的超时出现在受 Seatbelt 限制的测试环境中，样例连接器无法启动本机隔离进程 | `uv run pytest -q tests/server/butler/test_wakeup.py` | 测试环境限制 |
| 13 | **生产迁移要先对账**：生产曾单独执行旧号 `0026_desktop_handoff`，主线改为 `0027_desktop_handoff`、`0026_local_credential` | [部署与运维](guides/operations.md) | 发版前置 |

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
| **6 组织玄圃** | 内核加签名身份与互联；组织、交办、审批、共享事项、协作收成组织上下文；交办改为派到席位；界面加「我 / 组织」切换，管理员直接跟组织的管家说话；组织目标；飞书、企业微信同步挪到组织玄圃；试点企业迁成第一个组织玄圃 | 一个人可以加入两家组织，两边互不相见；交接就是给席位换人；管理员交代一件事，组织的管家派到席位并把验收后的结果禀报回来 | [0032](decisions/0032-organization-seats-and-federation.md) |
| **7 插件收口** | 统一插件清单；浏览器、造匠草稿执行移出进程；插件按主人开关、按主人卸载 | 内核进程里只剩一方模块 | [0034](decisions/0034-unified-plugins.md) |
| **8 进化流水线** | L0 裁判接管发版；技能与插件按评测发布；内核改动人工审批加蓝绿 | 任一版本能一键回退；每次发版附评测报告 | [0038](decisions/0038-self-evolution.md) |

**第一个给真人用的版本只兑现一句话：说一次，就不会丢。** 它是个人管家，跑在海外云上的一台测试服务器（Google Cloud 或 AWS），Web，主人填自己的模型密钥，接飞书、Google 与搜索。

- 范围以[产品目标第 6 节](product.md#6-形态)的清单为准。要点：不动别人（只写主人自己的日历和待办，只发消息给主人自己）；搜索只在要查的时候用。
- 第一版要的、但不在下面阶段 1 至 5 里的：邮箱与 Google 注册、改魂（每位主人一份 `SOUL.md`）、看用量与设月上限、导出与注销、邮件通知、自托管一条命令十分钟跑起来。还没排进阶段，由第一个版本的设计稿排定。
- 顺延到下一个版本：发给别人、接受邀请、长期授权、久不回时自己判断、主动到外面查证、调研匠人、跨话题的关系版图、浏览器推送（阶段 4、5 里相应的部分）。
- 在那之后：组织玄圃（阶段 6）、官方市场与自己长本事（阶段 7、8）。现有的试点企业照旧运行，到阶段 6 迁成第一个组织玄圃。
- 怎么算好了：十位早期用户连续两周每天在用；五个度量有了基线；没有发现、也没有人报告安全事故；自托管一条命令、十分钟内跑起来（不含连接账号）。
- 要提前办的：Google 的应用验证。没验证的应用只能有 100 个测试用户，授权 7 天就过期，会让「说一次就不会丢」落空。公司的飞书或 Google 管理员可能要先批准应用。下一步是写第一个版本的设计稿，开发层面的细节写在那里，不写进产品目标。

界面一侧贯穿各阶段，以 Web 为先：四样画面对所有人打开前，先把普通视图里的「宽屏 DAG 编排看板」移进天眼（[0039](decisions/0039-four-surfaces-and-stage.md)）。

### 内容工作台计划

“AFFiNE × Notion × VS Code：玄圃内容工作台”把文件、对话和附件作为原始资料入口，由管家后台完成关联、补全、整理和调查。 [设计计划](superpowers/plans/2026-11-30-affine-notion-vscode-butler.md)

个人工作站支持在左侧展开、折叠、拖动父子文件，直接新建和自动保存正文，以及通过 `/` 把正文或选区复制到子文件。可以从左侧把文件拖到正文生成引用，也可以用 `@` 显式引用文件、人物、公司、事项和待办。引用和正文版本一起保存，可供管家读取。

写作页可从 `/` 新建原生待办，录入时用 `@` 绑定人物或事项，并按需设置起止时间。正文原句旁的复选框和待办列表操作同一条记录。待办可以跳回创建时的段落，管家按文件来源版本补充上下文。

选中文字即可问管家。回答随文件保存，可回看提问时的选区并插入当前正文。后台回答期间可继续写作。

文件可插入项目待办清单，并同「我的待办」共用完成状态。项目的待办增删或状态变化后，清单会读取最新记录。

文件查找、写作恢复和反向引用已进入个人工作站。按天的输入记录显示文件、附件和对话原话；候选提示复用本人档案与事项。管家能按固定来源整理，在主对话和管家产物交付。后续开放遵循产品版本，持续用真实使用场景度量输入到交付的闭环。 [实施与验收](superpowers/plans/2026-11-30-affine-notion-vscode-butler.md#82-实施与验收)

文件区采用并排侧栏和写作面，文件列表把次要操作收进菜单，窄屏写作页单独占满屏幕。明暗主题覆盖导航、查找、写作和上下文浮层。

文件可按归属日期整理和筛选。写作页显示创建时间与最近修改时间，已有文件从原始创建时间补齐归属日期。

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
| 财务（发票与报销内部流转） | 冻结；移到它自己的仓库，作为组织匠人的样板（待办） |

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
