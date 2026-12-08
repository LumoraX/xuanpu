# 规划总览

> 本文是从现在的代码走到[产品目标](product.md)的路线：先修什么、按什么顺序做、做到什么算完。差距逐条见[产品差距](product-gap.md)，形态见[目标架构](target-architecture.md)，依据见[决策记录](decisions/README.md)。核对日期 2026-11-29~~。~~；2026-11-30 补组织玄圃的管理员与组织目标（[0032](decisions/0032-organization-seats-and-federation.md) 第 13 至 16 条）。
>
> 2026-11-29 起，以企业为根的旧设计稿、旧计划与旧决策已全部删除（历史在 git 里）。旧的工作线编号（R0–R8、F0–F15、P0–P11）只在发布记录与代码注释里还会出现，不再是规划单位。

状态只用这几种说法：**生产可用** · **写好未上线** · **在做** · **没做**。

## 1. 先修底线

这些问题不等任何新功能，先修。每一条都已用代码复核。

| # | 问题 | 证据 | 违背 |
| --- | --- | --- | --- |
| 5 | **上线前吊销旧的代调用 key；运营方仍能代旧租户的员工调用**：签发一侧已收紧（只有平台管理员能授予 `act_as_users`，主人的影子租户经 `/v1` 管理入口当作不存在），但收紧前租户管理员签出的代调用 key 仍有效，要按运维手册查出吊销；平台管理员仍能给旧租户签代调用 key，到 `/v1` 下线为止。另：注册时用别人邮箱抢注、受害人点了没申请过的验证链接后攻击者知道口令（预劫持）（注销迁移来的主人时旧飞书绑定与本地用户名删不掉的问题已在 I1 解决：`IdentityStore.erase_user_identities`、`CredentialStore.erase_credential`） | [运维手册 · 租户管理](guides/operations.md#租户管理)；`server/kernel/owner/accounts.py`；`server/kernel/owner/identity/` | [0030](decisions/0030-owner-compartments-and-accounts.md) 第 3 条；发版前置 |
| 6 | **留痕的旁路写者**（主路径已由 L6 修掉：经 `AuditLog` 写入的外部内容在落库前换成摘要）：直接调 `store.append_audit` 的写者没有覆盖，仍可能存外部原文 | 各线里绕过 `AuditLog._append` 的写者（见[架构审计一节](architecture/README.md#审计)） | [0035](decisions/0035-gates-labels-and-records.md) 第 5 条；各线处理 |
| 9 | **旧持久执行把进程内文件工具交给引擎**：`file_read`/`file_write` 在服务端进程里按 `LocalWorkspaceFS` 读写工作区，沙盒里的进程能在路径检查与打开之间把目录换成符号链接，读写工作区外的文件（L9 评审复现；第一版工坊已改成只经沙盒内的进程读写） | `server/contexts/workshop/work_tasks/tools.py` | 红线 1、2；[0034](decisions/0034-unified-plugins.md) |

## 2. 生产现状

- **最近一次有记录的生产发布**：2026-11-15，`main@735698d`，内核 taifeng 2026.11.14.1，迁移到 0025。之后桌面浏览器接力以旧号 `0026_desktop_handoff` 单独上过生产。
- **主线与生产的差距**：主线控制面迁移已到 0042，内核子模块到 taifeng `v2026.11.26.0`。管家、四样界面、舞台皮肤、人物与关系、长文档、造匠、财务全部阶段都是写好未上线；管家与四样界面对所有租户关闭，用户实际在用的是旧的「一次分流 + 功能页」。
- **部署约束**：只支持单实例（启动时的单实例锁已强制，第二个实例拒绝启动）；办公执行需要生产 rootless 容器；迁移前进后不能直接运行旧镜像，回退要恢复数据库备份。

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
- 要提前办的：Google 的应用验证。没验证的应用只能有 100 个测试用户，授权 7 天就过期，会让「说一次就不会丢」落空。公司的飞书或 Google 管理员可能要先批准应用。

### 第一版的设计稿与计划

2026-11-30 写成。第一版拆成能并行的几波：第 0 波两条线（绿基线、契约与并行底座）是唯一的前置；第 1 波 14 条线全部并行，只经冻结的契约互相依赖；第 2 波集成上线。上面的阶段 1–5 中第一版用得到的部分，都落在这些线里；阶段 6–8 在第 4 波。

- 总设计稿：[第一个版本总设计稿](superpowers/specs/2026-11-30-v1-program.md)；执行计划：[第一个版本执行计划](superpowers/plans/2026-11-30-v1-execution.md)（含进度表）
- W0b 状态：已完成并入 `v1/integration`（含终审修正；底座说明见[架构总览](architecture/README.md#第一版底座)）
- 第 0 波：[W0a 绿基线](superpowers/specs/2026-11-30-w0-green-baseline.md)（[计划](superpowers/plans/2026-11-30-w0-green-baseline.md)）· [W0b 契约与并行底座](superpowers/specs/2026-11-30-w0-contracts.md)（[计划](superpowers/plans/2026-11-30-w0-contracts.md)）
- 第一版各线（实施计划在各线开工时写，写好后链接在这里）：
  - [L1 主人与账号](superpowers/specs/2026-11-30-v1-l01-owner.md)（[计划](superpowers/plans/2026-11-30-v1-l01-owner.md)）
  - [L2 单人存储与部署](superpowers/specs/2026-11-30-v1-l02-selfhost-deploy.md)（[计划](superpowers/plans/2026-11-30-v1-l02-selfhost-deploy.md)）
  - [L3 事件骨干与委托](superpowers/specs/2026-11-30-v1-l03-events-commission.md)（[计划](superpowers/plans/2026-11-30-v1-l03-events-commission.md)）
  - [L4 事务](superpowers/specs/2026-11-30-v1-l04-agenda.md)（[计划](superpowers/plans/2026-11-30-v1-l04-agenda.md)）
  - [L5 连接](superpowers/specs/2026-11-30-v1-l05-connections.md)（[计划](superpowers/plans/2026-11-30-v1-l05-connections.md)）
  - [L6 闸门与撤回](superpowers/specs/2026-11-30-v1-l06-gate-undo.md)（[计划](superpowers/plans/2026-11-30-v1-l06-gate-undo.md)）
  - [L7 记忆](superpowers/specs/2026-11-30-v1-l07-memory.md)（[计划](superpowers/plans/2026-11-30-v1-l07-memory.md)）
  - [L8 管家](superpowers/specs/2026-11-30-v1-l08-steward.md)（[计划](superpowers/plans/2026-11-30-v1-l08-steward.md)）
  - [L9 匠人](superpowers/specs/2026-11-30-v1-l09-artisans.md)（[计划](superpowers/plans/2026-11-30-v1-l09-artisans.md)）
  - [L10 模型与用量](superpowers/specs/2026-11-30-v1-l10-models-usage.md)（[计划](superpowers/plans/2026-11-30-v1-l10-models-usage.md)）
  - [L11 通知](superpowers/specs/2026-11-30-v1-l11-notify.md)（[计划](superpowers/plans/2026-11-30-v1-l11-notify.md)）
  - [L12 界面](superpowers/specs/2026-11-30-v1-l12-web.md)（[计划](superpowers/plans/2026-11-30-v1-l12-web.md)）
  - [L13 度量与评测](superpowers/specs/2026-11-30-v1-l13-evals.md)（[计划](superpowers/plans/2026-11-30-v1-l13-evals.md)）
  - [L14 底线修复](superpowers/specs/2026-11-30-v1-l14-baseline-fixes.md)（[计划](superpowers/plans/2026-11-30-v1-l14-baseline-fixes.md)）
- 第一版第 2 波：
  - I1 端到端接线与开关（[执行计划 Task 2.1](superpowers/plans/2026-11-30-v1-execution.md#task-21-i1-端到端接线与开关)）（[计划](superpowers/plans/2026-12-02-v1-i1-integration.md)）

#### 第一版之后的转交项（I1 记下，2026-12-02）

第 1 波各线提出、I1 没在第一版里做的，按归属记在这里；做完一项就删一项。

| 归属 | 事项 | 出处 |
| --- | --- | --- |
| L1 / L12 | 皮肤自己的设置 `skin_prefs` 进主人偏好（现存本机 `localStorage` 的 `xv1.stage.skin_prefs`，换设备不跟着走） | [L12 设计稿第 8 节](superpowers/specs/2026-11-30-v1-l12-web.md) |
| L12 | 业务包里皮肤的命名规则 | 同上 |
| L12 / W0b | 表单字段「清空」的约定（区分不改与清空） | 同上 |
| L1 / L12 | 公布允许的登录主机（桌面端与网页按它校验登录跳转） | 同上 |
| L9 / L2-b | 沙盒派工超时要杀整个进程树 | [L9 设计稿第 8 节](superpowers/specs/2026-11-30-v1-l09-artisans.md) |
| L9 / L2-b | 沙盒供给方收 `unreadable_roots` | 同上 |
| L2 / L9 | 生产 Docker 镜像与真 Docker 用例（本机与 CI 现跳过） | 同上 |
| L9 / L2-b | 输入文件只读挂载进沙盒 | 同上 |
| W0b / L9 | 对象存储 `BlobStore` 的按前缀列举 | 同上 |
| W0b / L1 | `ScopeIssuer.system` 带隔间 | 同上 |
| L14 | 第 1 节 #9：旧 `work_tasks/tools.py` 进程内文件工具的符号链接竞态 | [第 1 节](#1-先修底线) |
| L14 | 造匠 `forge` 的 `op=publish`（M3） | [L14 设计稿](superpowers/specs/2026-11-30-v1-l14-baseline-fixes.md) |
| L7 | 两个过长的解析函数拆小（超出函数 80 行的约束） | [L7 设计稿](superpowers/specs/2026-11-30-v1-l07-memory.md) |
| I2 | 飞书写日程、待办按 `client_id` 去重的幂等，在真飞书上核实 | [L5 设计稿](superpowers/specs/2026-11-30-v1-l05-connections.md) |
| L8 / L13 | 评测里给真管家一轮塞外来内容的进程内入口（现 18 个注入场景只在替身上跑）；能建「认识期已过」的主人（现每条回复都带一句认识的问题，过度主动度偏高）；管家自己把委托标成卡住；评测的工作者能把派工做完（3 个场景） | [评测](architecture/evals.md) |
| L8 | 旧管家 `butler/service.py`、`reply_window_seconds` 与旧代码在第 4 波下线（旧管家只经 `/v1/assistant/*` 的 HTTP 入口接消息，没有飞书、企业微信的入站消息路径：飞书事件回调只处理员工离职，企业微信、飞书回调只是登录；这些入口第一版开着时已对主人关闭） | [管家下线清单](architecture/butler.md) |
| W0b / L6 | 命令总线限定哪些执行者能声称 `Origin.OWNER_SAID`：现在只有日程待办拒非主人的 `owner_said`，总线还不能拒，因为管家的逐字规则（`steward/application/acting.py`）与治理撤回（`governance/application/undo_service.py`）有意发它；要先给可信路径定一份显式允许清单 | [W0b 契约](superpowers/specs/2026-11-30-w0-contracts.md)；第 3 波由 W3-0 收口（[W3-0 契约稿第 3.4 节](superpowers/specs/2026-12-02-w3-0-contracts.md)） |
| L2 | `v1.core.sqlite_path` 指到数据目录外的同一文件时，两个数据目录各拿各的锁，挡不住 | [运维手册](guides/operations.md) |
| L1 / L9 | 注销后对象存储里留一个以主人 id 命名的空目录 | [账号](architecture/accounts.md) |

界面一侧贯穿各阶段，以 Web 为先：四样画面对所有人打开前，先把普通视图里的「宽屏 DAG 编排看板」移进天眼（[0039](decisions/0039-four-surfaces-and-stage.md)）。

### 第二版的设计稿与计划

2026-12-02 写成，2026-12-03 开工前裁定了各线的契约变更请求。第二版即第 3 波，范围逐字取自[产品目标第 6 节](product.md#6-形态)「放到下一个版本」：发给别人、接受邀请、长期授权、久不回时自己判断、主动到外面查证、调研匠人、跨话题的关系版图、浏览器推送。做法照第一版：第 3 波第 0 步 W3-0 冻结契约、开关与门后执行；之后 N1–N8 八条线并行；最后 J1–J3 集成上线（J1 起要等第一版验收通过）。第 4 波（组织玄圃、官方市场、自己长本事）只在总设计稿第 9 节留了骨架。

- 总设计稿：[第二个版本总设计稿](superpowers/specs/2026-12-02-v2-program.md)；执行计划：[第二个版本执行计划](superpowers/plans/2026-12-02-v2-execution.md)
- 第 3 波第 0 步：[W3-0 第 3 波契约、开关与门后执行](superpowers/specs/2026-12-02-w3-0-contracts.md)（第 17 节是开工前裁定记录）；实施计划：[W3-0a 契约与假实现](superpowers/plans/2026-12-02-w3-0a-contracts.md)、[W3-0b 闸门、门后执行与管家扩展点](superpowers/plans/2026-12-02-w3-0b-gate-deferred.md)
- 第 3 波各线（实施计划在各线开工时写，写好后链接在这里）：
  - [N1 对外发送与邀请](superpowers/specs/2026-12-02-v2-n1-outbound.md)；实施计划：[N1 实施计划](superpowers/plans/2026-12-04-v2-n1.md)（已合入主线）（现状见[对外发送与邀请](architecture/outbound.md)）
  - [N2 长期授权](superpowers/specs/2026-12-02-v2-n2-grants.md)；实施计划：[N2 长期授权实施计划](superpowers/plans/2026-12-04-v2-n2.md)（已合入主线）
  - [N3 久不回时自己判断](superpowers/specs/2026-12-02-v2-n3-silence.md)；实施计划：[N3 久不回实施计划](superpowers/plans/2026-12-04-v2-n3.md)（已合入主线）
  - [N4 主动查证](superpowers/specs/2026-12-02-v2-n4-inquiry.md)；实施计划：[N4 主动查证实施计划](superpowers/plans/2026-12-04-v2-n4.md)（已合入主线）
  - [N5 关系版图](superpowers/specs/2026-12-02-v2-n5-relation-map.md)；实施计划：[N5 关系版图实施计划](superpowers/plans/2026-12-04-v2-n5.md)（已合入主线）（现状见[记忆账本](architecture/memory-ledger.md)的「关系版图（N5）」）
  - [N6 浏览器推送](superpowers/specs/2026-12-02-v2-n6-web-push.md)；实施计划：[N6 浏览器推送实施计划](superpowers/plans/2026-12-04-v2-n6.md)（已合入主线）（现状见[通知](architecture/notify.md)的「推送渠道」）
  - [N7 调研匠人与会诊](superpowers/specs/2026-12-02-v2-n7-research.md)；实施计划：[N7 调研匠人与会诊实施计划](superpowers/plans/2026-12-04-v2-n7.md)（已合入主线）
  - [N8 第二版界面](superpowers/specs/2026-12-02-v2-n8-web.md)；实施计划：[N8 第二版界面实施计划](superpowers/plans/2026-12-04-v2-n8.md)（已合入主线）（现状见[极简入口](architecture/minimal-entry.md#第二版界面n8webstaticv1v2-等)）
  - C1 联网搜索的私事清洗收口（协调者开的收口线，收 N4 遗留 C12 与 N7-A7）：管家自带的 `web_search` 出网前走 N4 同一个 `scrub`，模型自带搜索套固定模板；实施计划：[C1 实施计划](superpowers/plans/2026-12-04-v2-c1-search-scrub.md)
  - 管家事务闭环与记忆更正：开轮未完成待办/承诺快照、只读工具 `read_agenda`（CaMeL 被动句柄不误触发 Gate R1）、补齐可撤回事务收口命令与 `memory.correct`、修正回顾式自述转述误判；设计稿：[管家事务闭环与记忆更正设计](superpowers/specs/2026-12-07-steward-agenda-closure-design.md)
  - 强实体分类、动态项目文档、生命周期与信息重新整理：取消 `person` 兜底、`EntityKind` 扩至 `document`、支持实体失效/恢复/改分类与项目删除、动态创建项目 Vault 文档、以及模型驱动的提示词重整理引擎（界面预览确认 + 对话共用）；设计稿：[强实体分类与信息重新整理设计](superpowers/specs/2026-12-07-entity-taxonomy-and-reorganize-design.md)

### 第三版（第 4 波）的设计稿与计划

2026-12-06 写成。第三版即第 4 波，对应本页阶段 6（组织玄圃）、阶段 7（插件收口）与阶段 8（进化流水线）：第 4 波不等第 3 波 J1（J1 照旧等第一版验收，放在 K1 之前；第三版只在第一、二版都开着时生效），以 W4-0 冻结契约、第三版跨隔间/组织审批闸门表与组织作用域，随后 O1–O3、M1–M2、E1–E2 与 U1 八条线同波并行，最后在集成波 K1–K3 打开 `v3.enabled`、下线旧路径、迁出冻结的财务包并完成试点组织搬迁与 L0 裁判发版验收。

- 总设计稿：[第三个版本总设计稿](superpowers/specs/2026-12-06-v3-program.md)；执行计划：[第三个版本执行计划](superpowers/plans/2026-12-06-v3-execution.md)
- 第 4 波第 0 步：[W4-0 第 4 波契约、开关、跨隔间闸门与组织作用域](superpowers/specs/2026-12-06-w4-0-contracts.md)；实施计划：[W4-0a 契约、配置段与假实现](superpowers/plans/2026-12-06-w4-0a-contracts.md)、[W4-0b 第三版闸门、组织作用域与卡片舞台扩展](superpowers/plans/2026-12-06-w4-0b-gate-scope.md)
- 第 4 波各线（实施计划在各线开工时写，写好后链接在这里）：
  - [O1 签名身份与互联](superpowers/specs/2026-12-06-v3-o1-federation.md)（[计划](superpowers/plans/2026-12-07-v3-o1-federation.md)）
  - [O2 组织上下文与席位](superpowers/specs/2026-12-06-v3-o2-organization.md)（[计划](superpowers/plans/2026-12-07-v3-o2-organization.md)）
  - [O3 隔间、跨隔间与退出](superpowers/specs/2026-12-06-v3-o3-compartments.md)（[计划](superpowers/plans/2026-12-07-v3-o3-compartments.md)）
  - [M1 官方市场与插件签名](superpowers/specs/2026-12-06-v3-m1-market.md)（[计划](superpowers/plans/2026-12-07-v3-m1-market.md)）
  - [M2 插件出进程与按主人托管](superpowers/specs/2026-12-06-v3-m2-plugin-host.md)（[计划](superpowers/plans/2026-12-07-v3-m2-plugin-host.md)）
  - [E1 进化流水线与 L0 裁判](superpowers/specs/2026-12-06-v3-e1-evolution.md)（[计划](superpowers/plans/2026-12-07-v3-e1-evolution.md)）
  - [E2 越用越懂与自己长本事](superpowers/specs/2026-12-06-v3-e2-learning.md)（[计划](superpowers/plans/2026-12-07-v3-e2-learning.md)）
  - [U1 第三版界面](superpowers/specs/2026-12-06-v3-u1-web.md)（[计划](superpowers/plans/2026-12-07-v3-u1-web.md)）
- 第 4 波集成收口（不翻默认开关，等 J1 后执行正式 K1 翻开关与旧路径下线）：[K1a 契约收口、端到端套件与 L0 发版演练计划](superpowers/plans/2026-12-08-v3-k1a-integration.md)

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
