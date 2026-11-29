# 玄圃规划总览

> **要做成什么产品**见[产品目标](product.md)，**离目标还差什么**见[产品差距](product-gap.md)。本文是两者背后的逐项台账：全部规划与提案的唯一汇总入口。核对日期 2026-11-28，基线 `main@30eb75c`；基线之外的工作区改动单独标「未提交」。
>
> - 汇总范围：`docs/superpowers/specs/` 与 `docs/superpowers/plans/` 顶层的 115 份设计、提案、计划与进度快照，加上 `specs/finance-v1/`、`specs/prototypes/` 子目录；全部 ADR（0001–0028）里的待办、暂缓与「以后再议」；`docs/architecture/` 与 `docs/guides/` 的已知限制；以及没有计划文档、直接合入主线的工作。
> - 状态不照抄计划里的复选框，而是逐项对照了 `docs/guides/releases/` 验收记录、活文档、`git log` 和代码。计划复选框与实际不符的地方，以本文为准。
> - 原始设计与计划保留为历史记录，不再单独维护进度；某项能力「现在怎么工作」以 [architecture/](architecture/README.md) 为准，「为什么这么定」以 [decisions/](decisions/README.md) 为准。
> - 维护规则见文末「维护本文」。

## 目录

1. 状态口径
2. 一页现状
3. 当前风险与阻断
4. 生产基线
5. 跨切面原则
6. 奠基期：P0、P1、自有账号、工作站、提醒、主动业务、R0、R1
7. R2 持久执行、触发与工作动态
8. R3 企业数据与协同
9. R4 业务能力可复制交付
10. R5 管家—匠人、执行追踪与极简入口
11. R6 管家常在线
12. R7 小院、舞台皮肤与入口体验续作
13. 管家进化线：SOUL、运行时与造匠、自进化微内核、匠人目录、个人助理、人物与关系、长文档
14. R8 企业级平台底座
15. 财务 F0–F15
16. 全局未闭环清单
17. 建议的推进顺序
18. 计划之间的重叠与冲突
19. 已作废或被取代的提案
20. 暂缓与以后再议
21. 文档债
22. 维护本文

---

## 1. 状态口径

| 状态 | 含义 |
| --- | --- |
| **已上线** | 已在生产部署并按开关开放（开放范围另注） |
| **已上线（未启用）** | 代码与迁移已在生产，但所有租户默认关闭 |
| **已实现未上线** | 代码在 `main`，通过了本机或隔离验收，没有生产部署 |
| **部分实现** | 计划内有明确的项还没有代码，或关键验收没有通过 |
| **未开始** | 没有代码 |
| **已被取代** | 方案被后来的计划或 ADR 替换，见第 19 节 |
| **暂缓** | 明确推迟、没有承接的工作线，见第 20 节 |

「真人验收」与「技术验收」分开计：真人项暂缓记为 `deferred_by_user`（用户明确暂缓）、`pending_user`（等用户）或 `not_checked`（未验、未暂缓），都不计为通过。

## 2. 一页现状

| 工作线 | 一句话 | 状态 | 最主要的未闭环 |
| --- | --- | --- | --- |
| 首版平台底座（M0） | 租户、API key、密钥库、业务包发布与激活、会话、配额、评测、CLI、声明式 HTTP 连接器 | 已上线 | 配额拦的是下一轮 |
| P0 底座升级 | Postgres 会话主存、对象存储归档、停止生成、连接器沙盒、远端 MCP | 已上线 | 多实例目标没有用上 |
| P1 用户身份 | 飞书登录、停用流水线、离职对账 | 已上线 | 真实飞书从未实机验收；离职空间处置未做 |
| 自有账号（ADR 0019） | 用户名口令、一次性设置链接 | 已实现未上线 | 二次验证、通用 OIDC、令牌签发 |
| 个人工作站 | 原生文件、事项、待办、日程、主对话 | 已上线（核心部分，其余见第 6 节） | 外部网页窗口、手机端、个人 skill 文件化未做 |
| 对话优先、功能兜底 | 对话是主入口，「功能/更多」始终可直接操作 | 已上线 | 持续约束 |
| 提醒与通知中心 | 持久提醒、站内通知、悬浮卡 | 已上线 | 系统推送、飞书真实投递、月度规则 |
| 主动业务 | 规则检查加语义跟进 | 已上线（2026.10.20.1） | 后台语义判断偶发超时 |
| R0 基础加固 | 内容权限、审批回执、取消语义、单实例锁 | 已上线 | 多实例 fencing；取证通道未交付 |
| R1 交办与办公成果 | 隔离环境执行会议/表格任务，成果写回 | 已上线（2026.10.21.3） | 升级镜像不自动开启办公执行 |
| 桌面客户端 | Tauri 打包的 macOS 客户端 | 部分实现 | 原生完整验收、签名公证与分发 |
| Docker 部署 | 单实例镜像与 Compose | 已上线 | 扁平化后 `deploy.sh` 打不出镜像；积压统一发版（迁移 0026–0040） |
| R2 持久工作 | 持久执行、时间/事件触发、工作动态 | 已上线（2026.10.22.2，仅 acme） | 重启后批准续接名单为空；多员工压测 |
| R3 企业协同 | 企微只读、组织、共享事项、交接与审批 | 已上线（仅 acme 灰度；R3-D、R3-E 部分实现） | 真实双员工闭环 `deferred_by_user`；部门助理视图未做 |
| R4 能力治理 | 目录、分配、评测发布、知识、样板、效果面板 | 部分实现；仅 R4-A 已上线（未启用） | 候选 `d577dbc` 已过时；外部能力评测 blocked |
| R5 管家与极简入口 | 管家派工、编组、trace、极简入口 | 已上线（未启用，2026-11-15） | 开启前须先上 R4-B/C；真人签收 `pending_user` |
| R6 管家常在线 | 短回执、可延长时限、可提高预算、中断重跑 | 已实现未上线 | 部署；真实进程终止下的重跑 |
| R7 小院 | 按真实 trace 演出的执行过程 | 已实现未上线 | 部署；真实浏览器端到端 |
| 舞台皮肤（ADR 0028） | 小院变皮肤，新增三维控制中心与天眼 | 已实现未上线 | 部署；真实 WebGL 设备验收 |
| 入口体验续作 | 看板抽屉、DAG 编排看板、常驻成果、附件预览、干净路由 | 已实现未上线（无计划文档） | 浏览器验收 |
| SOUL 与 M1–M4 | 管家素养、护栏、多模态、主动简报、召回 | 部分实现 | 外源事实分级、编组模型综合、素养基线 |
| 运行时、造匠、可观测（ADR 0024–0026） | 事件唤醒、任务板、Hook、Forge、Transcript | 部分实现 | **多项安全缺口，见第 3 节** |
| 自进化微内核（ADR 0027） | L0–L3 分层、前后端插件化 | 部分实现 | ADR 未拍板；内核进化缺人工审批；插件无租户开关 |
| 匠人目录 | 共享技能库与标准匠人矩阵 | 部分实现 | 多数标准匠人未做或只在仓外目录 |
| 个人助理自主化 | 撤回、长文、图片、简报、外推 | 部分实现 | IM 外推只是空转；pgvector、团队共享投影 |
| 人物与关系 | 个人人物库、关系图谱、通讯录导入、Google 只读 | 已实现未上线（无计划文档） | 向量召回、团队共享投影、超长前端文件 |
| 长文档与自动归类 | 超长文档渐进读写、流式长文、自动归类 | 已实现未上线（无计划文档） | 验收记录缺失；自研 AST 引擎未按 ADR 0003 论证 |
| 工程与质量加固 | 外部 PR 加固、CI 分片与依赖修复 | 已上线（主线） | `scripts/` 不过 ruff/mypy；桌面 cargo 测试不进 CI |
| R8 企业平台底座 | RBAC、模型路由与配额、市场、SSO、DLP、多实例 | Phase 0、2 部分实现，1、3 未开始 | 全部主体工作；迁移须从 0041 起编号 |
| 财务 F0–F14 | 发票、报销、审批、内部流转记录与加固 | 已实现未上线（当前无法构建镜像） | **扁平化后镜像与验收工具已坏**；正式制度与人员 |
| 财务 F15 | 真实模型完整员工旅程 | 部分实现 | 完整旅程 0/2；是否仍是关闭条件待用户定 |

## 3. 当前风险与阻断

本次核对中确认的、需要先于新功能处理的问题。都已用代码复核。

| # | 问题 | 证据 | 影响 |
| --- | --- | --- | --- |
| 1 | **任一员工可在平台宿主上执行任意 Python**：造匠草稿的创建、内容修改（`apply_patch` 可在 `tests/` 下新建文件）和跑门禁都不要求管理员；L2 门禁用平台自己的解释器、进程身份与环境变量运行草稿里的 `tests/test_*.py`，不断网、不走 DaemonWorkspace；草稿没有测试时 L2「默认通过」 | `server/api/forge.py`（草稿接口只用 `Caller`）；`server/engine/forge/service.py::run_l2_unit_tests`；`server/engine/forge/content_tools.py`（`_ALLOWED_PREFIXES`） | 能读到 `data_dir`、各租户数据与配置里的主密钥，影响跨租户；违背 ADR 0025 与红线 1 |
| 2 | **造匠 L3 不是行为评测，发布绕过 R4 治理**：L3 只检查是否声明 eval、skill 能否装载，没有调用 R4-C 评测套件；`publish_draft` 审核通过后直接 `packages.publish` 加 `releases.promote`，不经 R4 预检、分配与发布 | `server/engine/forge/service.py`（`run_l3_eval_check`、`publish_draft`） | 未经行为验证的匠人可以生效 |
| 3 | **发布节点接口授权不全**：`POST /v1/releases/{layer}/{target}/disable` 只查租户，任何员工都能吊销本租户匠人、造匠、内核三层的生效节点；匠人回退的管理员检查（在 `packages.activate` 里）排在发布账本写入之后，非管理员调用会先切换账本再报 403，留下账本与 PackageRegistry 不一致 | `server/api/forge.py`（`disable_release`）；`server/engine/forge/service.py::rollback_artisan`；`server/engine/forge/releases.py` | 越权；状态不一致 |
| 4 | **插件卸载跨租户生效**：`POST /v1/plugins/{id}/unmount` 只要求租户管理员，卸的却是进程级、所有租户共用的插件；没有重新挂载的接口，只能重启恢复 | `server/api/plugins.py`（`unmount_backend_plugin`）；`server/core/plugins/host.py`；`server/platform.py`（唯一的 `mount_all`） | 违背红线 5（租户隔离） |
| 5 | **租户管理员可读任一员工的完整 Transcript**（模型交互、工具入参与输出），入口有三个：trace 的 Transcript 列表与切片、`GET /v1/diagnostics/failed-transcripts`、管家内置工具 `diagnose_trace` | `server/api/transcripts.py`（`tenant_admin` 时 `scoped_user=None`）；`server/engine/butler/ops_tools.py` | 违背 ADR 0011 决策 4（员工内容管理员默认不可见） |
| 6 | **审计底账存外部内容原文**：工具返回原文进审计，只截到 8000 字符；ADR 0011 决策 5「以员工身份读到的内容只记摘要」从未落地 | `server/core/audit.py`（`_MAX_STRING = 8000`）；[audit-and-usage](guides/audit-and-usage.md) | R3-A 企微只读已在 acme 灰度，是实际隐私风险 |
| 7 | **内核自进化缺人工审批**：L0 门禁一过就切流，ADR 0027 要求的人工审批环节不存在 | `scripts/l0_supervisor/worktree_evolve.py`、`supervisor.py` | 违背 ADR 0027 决策 1 |
| 8 | **多项能力不能逐租户开放**：平台无条件挂载 7 个插件（含在平台进程内 import playwright 的 browser-sandbox、IM 外推）；人物域、造匠、能力市场没有开关，Google 通讯录只有全局开关，业务结果统计（R4-F）接口不受任何开关控制；R2 三个开关（`durable_execution`、`task_triggers`、`task_activity`）在 `enabled: true` 且名单为空时对全部租户开放 | `server/platform.py` 插件注册段；`server/core/config.py`；`server/domains/marketplace/config.py`；`server/domains/people/google_config.py`；`server/domains/work_tasks/config.py`（`allows`） | 违背原则 12；统一发版无法逐租户灰度 |
| 9 | **IM 拍板卡不接审批**：一键批准/驳回只改插件内状态；回调签名密钥存在数据目录文件，不进 SecretVault；默认发送器是空转 | `server/core/plugins/channel_plugins.py`（`DryRunChannelTransport`） | 与原则 4、R3「不做外部写入」口径不一致 |
| 10 | **扁平化（`e6746af`，11-24）后平台与财务镜像都打不出来**：`docker/deploy.sh` 仍逐个构建 `packages/xuanpu-*` 的 wheel；财务镜像、验收工具同样指向已删除的 `packages/`；`tests/finance` 有 6 项与沙盒无关的失败 | `docker/deploy.sh`；`docker/finance/build_image.py`、`docker/finance/Dockerfile`；`scripts/acceptance/finance_runner.py`、`finance_model.py`、`finance_browser.py` | 统一发版被直接阻断；F15 无法复跑；违背完成定义 |
| 11 | **全量测试在单独检出时必红**：4 个测试文件硬依赖仓外 `../lumorax-catalog`，不 skip，CI 也不检出（本机这 4 个文件 13 项失败，其中 11 项因缺 catalog，另 2 项因沙盒禁止绑定端口） | `tests/cli/test_travel_skills.py`、`test_demo_artisans.py`、`tests/server/test_marketplace.py`、`test_skill_assembly.py` | 完成定义「pytest 全绿」做不到 |
| 12 | **R4 候选 `d577dbc` 已过时**：早于成果回执修复（`c02ae81`/`6259bda`）、样板修复（`d8fd763`）与 PG 故障用例（`1553e90`）；真实模型「四组两次通过」是在之后的提交上取得的 | [R4 候选记录](guides/releases/2026-11-19-r4-candidate.md)、[R4 真实模型验收](guides/releases/2026-11-19-r4-real-model-acceptance.md) | 按旧候选发版，样板经能力入口跑不出成果 |
| 13 | **生产迁移需先对账**：生产曾单独执行旧号 `0026_desktop_handoff`，主线改为 `0027_desktop_handoff`、`0026_local_credential`；不先对账迁移会拒绝执行 | [operations「桌面接力迁移改号」](guides/operations.md)；ADR 0021 | 统一发版的前置步骤 |

## 4. 生产基线

- **最近一次有记录的生产发布**：R5，2026-11-15，`main@735698d`，镜像 `xuanpu:2026.11.15.1.r5-candidate`，内核 taifeng 2026.11.14.1，执行迁移 0020–0025（schema 19→25）。R5 与随镜像带上的 R4-A 对所有租户关闭。
- **之后另有一次没有发布记录的生产变更**：桌面浏览器接力（ADR 0021，约 2026-11-16）以旧号 `0026_desktop_handoff` 单独部署到生产（见 ADR 0021 与运维手册）。
- **开关开放情况**：R2 的 `durable_execution`、`task_triggers`、`task_activity` 只开 acme（注意这三个开关在名单为空时对全部租户开放）；R3 的五个开关只对 acme 灰度。
- **主线与生产的差距**：源码迁移已到 0040，内核子模块到 taifeng `v2026.11.26.0`（子模块提交 `4259c4b`，由玄圃提交 `3517f0b` 升级）。未上生产的迁移是 **0026–0040**：0026 自有账号、0027 桌面接力（改号）、0028–0032 R4-B/C/D/F（R4-E、R4-G 无迁移）、0033–0035 人物与关系、0036–0039 ADR 0024–0026（任务板、Transcript、产物、发布节点）、0040 插件集合。未上生产的能力另含 R6、R7、舞台皮肤、入口体验续作、长文档与财务全部阶段。
- **部署约束**：只支持单实例（`server/core/config.py` 的 `execution_mode: Literal["single_instance"]`）；办公执行需要生产 rootless 容器；schema 前进后不能直接运行旧镜像，回退要恢复数据库备份；生产镜像因上行带宽只能在生产宿主上构建；扁平化后 `docker/deploy.sh` 仍构建 `packages/*`，当前打不出平台镜像（第 3 节第 10 条）。

## 5. 跨切面原则

奠基期定下、至今仍约束所有后续规划的原则：

1. **六条红线**（[AGENTS.md](../AGENTS.md)）：业务扩展只走进程外；平台概念不下沉内核；只 import `taifeng.__all__`；成熟组件优先；租户隔离强制（越权按「不存在」处理）；规范是对外契约。
2. **玄圃是企业核心**（ADR 0014）：外部平台可替换；每个集成写明权威来源与同步方向。 **2026-11-29 定位已更新为「玄圃属于个人，企业是可选的连接之一」（见[产品目标](product.md)）；本条与 ADR 0014、AGENTS.md 待新 ADR 修订，在那之前以产品目标为准。**
3. **对话优先，功能兜底**：「功能/更多」始终保留直接操作；两种入口共用数据、权限、规则与审计；必要操作不依赖模型。
4. **模型只提建议，写入须本人确认**：服务端复核证据与版本；明确与推测分开；结果未知进「待核实」，不自动重发。**例外**：管家对本人私域（待办、日程、提醒、事项、文件局部编辑）受本人设置 `auto_execute_personal`（默认开）控制，可直接写入，事后经 `/undo` 撤回；对外、跨人、金额与审批类写入不在此列。
5. **副作用都过闸、都留审计，凭据只以名字出现**（ADR 0004）；读到外部内容后，对外操作须本人确认；以员工身份读到的外部内容，审计只应记摘要（ADR 0011 决策 5，**尚未落地**，见第 3 节第 6 条）。
6. **员工内容管理员默认不可见**（ADR 0011 决策 4，R0 落地）；唯一的例外通道是调查取证（尚未交付）。
7. **持久状态以数据库事务为准**：短事务、固定锁序、唯一约束、租约 outbox；进程内计时器只负责唤醒；模型与网络调用不进事务。
8. **幂等与版本**：request_id 加 version CAS；同一请求号内容不同返回 409。
9. **只支持单实例**：多实例须先补 fencing、跨实例配额与接管验收。
10. **验收分层留证**：模拟不当真实，skip 不当 pass；部署环境信息不进仓库。
11. **内核缺口回 taifeng 立项**，按 [kernel-seam-backlog](architecture/kernel-seam-backlog.md) 绕开，编号不重排。
12. **功能按开关逐租户开放**，默认关闭；回退采用前向关闭。插件、人物域、造匠、能力市场、业务结果统计目前不满足这一条；R2 三个开关在名单为空时对全部租户开放，也是例外（第 3 节第 8 条）。

---

## 6. 奠基期

奠基期最初的路线是 P0–P11 子项目与 M0–M7 里程碑（[系统设计](superpowers/specs/2026-09-30-system-design.md)），后来依次被 ADR 0014 定下的后续分期（[提醒计划](superpowers/plans/2026-10-05-core-reminders.md) 编为领域 A–D）→ R0–R4 → R5–R7 → R8 取代，顺序没有照做，但七条全局规则沿用为第 5 节原则。时点快照见 [2026-10-07 实现现状](superpowers/plans/2026-10-07-implementation-status.md)（已过时，仅作历史）。各 P 编号的去向见第 19 节。

### 首版平台底座（M0）

- **状态**：已上线（第一版，迁移 0001–0004）。没有单独计划文档；范围见 [系统设计](superpowers/specs/2026-09-30-system-design.md) 与 ADR 0005、0008。
- **内容**：租户与 API key、密钥库（按名字引用）、业务包发布与激活、会话 API（建立、消息、恢复、取消、回放）、租户配额、包内 `evals` 与 `POST /v1/packages/{name}/evals`、CLI（`validate/pack/schema/keygen/migrate/serve/eval`）、ADR 0008 声明式 HTTP（OpenAPI）连接器与人工网关、平台级租户管理接口（`/v1/admin/tenants*`，只给 `platform_admin`）。
- **遗留**：用量在一轮结束时才入账，配额拦的是下一轮，当天可能超出一轮的量（ADR 0005 后果）；租户管理只有接口与 SDK，没有页面（归 R8 3.1）。

### P0 底座升级

- **状态**：已上线（2026-10-07 首次部署起一直在生产）。
- **目标**：多实例无需共享数据目录；能停止生成；stdio 连接器进沙盒；支持远端 MCP；补齐过闸审计。
- **关键设计**：包归档存对象存储（键带 sha256）；`PostgresMessageStore` 会话主存（仅 Chat 协议）；连接器沙盒；`transport: remote` 凭据每次现取、只发同源；停止生成按估算入账；`/metrics` 与配额接口。
- **遗留**：生产模型走 Responses 协议只能用本机主存，R0 起固定单实例，多实例与 Responses 外部主存转 R8 3.3（A4）；生产 `object_store` 用哪种后端未在仓库核实（部署信息不进仓库），S3/OSS 没有生产验收记录，扩容前须核实并做迁移验证；上传「限时链接直传对象存储」没有实现（平台代收字节）；向量记忆后端无配置（A3）；租户删除、密钥轮换批量重加密、审计清理（A2）；响应脱敏与出网限制（A5）；统一 MCP 网关暂缓（A9）。
- **出处**：[设计](superpowers/specs/2026-10-02-p0-foundation-upgrade-design.md)、[计划](superpowers/plans/2026-10-02-p0-foundation-upgrade.md)；ADR 0005、0011、0013、0018。

### P1 用户身份

- **状态**：已上线；真实飞书从未实机验收。
- **目标**：员工经飞书登录，平台里每件事归到具体的人；离职自动停用。
- **关键设计**：PKCE、一次性 state；服务端会话每请求查库，停用立即生效；外部身份按 `(tenant, provider, union_id)` 唯一；代员工调用取较低角色；cookie 写请求要求自定义头与同源 Origin；离职事件验签，对账查不到的人只标记不停用；飞书事件两项密钥可以为空（迁移 0005），不配就关闭事件入口，离职只靠每日对账，**最长滞后一个对账周期**。
- **遗留**：[feishu-login](guides/feishu-login.md) 五项实机核对全部未勾、公网事件回调未验；**员工停用后个人空间的处置**（ADR 0007 拍板：冻结、默认保留 90 天、可移交给指定员工、到期删除）与持久任务的「移交」都没有实现（A14）；调查取证通道未交付（A15）。「飞书是唯一账号来源」已被 ADR 0019 取代。
- **出处**：[设计](superpowers/specs/2026-09-30-p1-user-identity-design.md)、[计划](superpowers/plans/2026-10-02-p1-user-identity.md)、[进度](superpowers/plans/2026-10-02-p1-progress.md)、[开箱可用](superpowers/plans/2026-10-04-local-ready.md)；ADR 0007、0010、0019、0021。

### 玄圃自有账号（ADR 0019）

- **状态**：已实现未上线（`9cb7989`，2026-11-17，迁移 0026 不在生产）。没有计划文档；现行设计见 [accounts](architecture/accounts.md)。
- **目标**：员工账号以玄圃为准；飞书、企业微信是挂在账号上的可选登录方式。
- **关键设计**：管理员开通用户名，员工经一次性设置链接设口令（argon2id）；外部登录方式挂到已有账号，不按姓名或邮箱合并。
- **遗留**：二次验证（TOTP）；邮箱、手机作可验证联系方式；Google、GitHub、通用 OIDC 登录与外部登录方式统一抽象；给桌面端和命令行签发令牌；修改用户名；「自己作 OIDC 提供方还是接现成产品」的评估。
- **出处**：ADR 0019、[accounts 指南](guides/accounts.md)。

### 开箱可用与对话分流

- **状态**：已上线；开启 R5 管家的租户里被管家会话替代（R5 默认关闭，所以分流仍是默认路径）。本机试用链路（`scripts/local_trial.py`、[local-trial](guides/local-trial.md)、`examples/xuanpu.trial.yaml`）也在此列；`examples/support-desk` 加 `ticket-api` 与生产 Compose 的 `trial-tickets` 侧车（`profile: trial`）是试用工单样例。
- **目标**：管理员配置一次，员工只需登录就直接说需求，不选业务包、不填模型。
- **关键设计**：模型协议显式选 chat / responses / codex_responses；管理员入口与普通入口只是展示分开；`POST /v1/assistant/route` 由模型从已生效入口中选一项，服务端核对，不默认选第一个。
- **遗留**：「每轮只选一个包」与「多包合成一个助理」的差距，由 ADR 0017 匠人加 R4 能力目录承接。
- **出处**：[member-ready](superpowers/plans/2026-10-05-member-ready.md)、[conversation-entry](superpowers/plans/2026-10-05-conversation-entry.md)；ADR 0012、0017。

### 个人工作站

- **状态**：已上线（核心）。现行设计见 [personal-workspace](architecture/personal-workspace.md)。
- **目标**：一人一台云端工作站、一个自己的助理；打开就是对话，文件、事项、待办、日程、个人能力、设置按需打开。
- **关键设计**：`/v1/workspace/items` 管理 folder/file/matter/todo/event/skill，request_id 幂等加 version CAS，按 `(tenant,user)` 隔离；文件版本不可变，单文件 20 MiB、每人 1 GiB，有回收站；外部文档只存 HTTPS 引用。**未提交**：修改改为 `PATCH`（只合并带上的字段），`PUT` 保留为弃用兼容入口，前端调用方已全部改为 `PATCH`。基线上主界面常驻成果（`courtyard-stage.js`）已发 `PATCH` 而服务端只有 `PUT`（返回 405），此改动一并修复。
- **遗留**：外部网页窗口（`X-Frame-Options: DENY`）与手机端未做；「交出去的」「要你批的」由 R3 提供，统一待办索引未建；孤儿对象清理与永久删除；个人 skill 仍是文本指令，没有 SKILL.md 与脚本（依赖内核 #16）；写外部日历与约会议、跨来源「找一下」搜索没有承接（A17）；员工查看自己的审计记录（`/v1/audit` 仍只对管理员开放）未开放（A20）。
- **出处**：[产品设计](superpowers/specs/2026-10-02-workstation-product-design.md)、[完成计划](superpowers/plans/2026-10-05-workstation-completion.md)、[附件菜单](superpowers/plans/2026-10-05-composer-attachment-menu.md)；ADR 0012、0014、0017。

### 对话优先与功能兜底

- **状态**：已上线；原则写进 AGENTS.md「企业核心定位」第 2 条，极简入口里「功能」改名「更多」。
- **目标**：对话是主入口；功能逻辑始终存在，员工可以主动直接操作，也可以始终不用；模型不可用时仍能完成必要操作。
- **关键设计**：隐藏能力只在员工明确要求时出现在对话里；「功能」页直接调用个人接口，与对话共用组件与规则；迟到响应按代际丢弃；未实现的领域不显示成可用模块。
- **遗留**：无（每个新领域都要同时设计对话入口与直接操作兜底）。
- **出处**：[设计](superpowers/specs/2026-10-05-conversation-and-functions-design.md)、[计划](superpowers/plans/2026-10-05-conversation-and-functions.md)、[按需显示设计](superpowers/specs/2026-10-05-conversation-capabilities-design.md)、[按需显示计划](superpowers/plans/2026-10-05-conversation-capabilities.md)；ADR 0014、0017。

### 持久提醒与通知中心

- **状态**：已上线（2026-10-05 本机验收，10-07 进生产）。
- **目标**：自然语言提出提醒，确认后持久保存；到点由玄圃生成站内通知，断网、重启都不影响；飞书只是可选渠道（提醒计划所称领域 A）。
- **关键设计**：reminder / notification / delivery 三表；到期短事务原子写通知与 outbox；once/daily/weekly，UTC 加 IANA 时区；外部投递最多 5 次、限 1 小时，站内 exactly-once；SSE 加 HTTP；悬浮卡最多 3 张、不抢焦点；通知中心是不改布局的浮层；不引入 Celery/Temporal/APScheduler。
- **遗留**：浏览器关闭后的系统推送与声音；飞书从未真实投递；企微、邮箱 sender；读屏实测；**月度、工作日等重复规则不支持**（R2-B 也不做任意 cron）。
- **出处**：[提醒设计](superpowers/specs/2026-10-05-core-reminders-design.md)、[提醒计划](superpowers/plans/2026-10-05-core-reminders.md)、[悬浮通知设计](superpowers/specs/2026-10-05-notification-popups-design.md)、[悬浮通知计划](superpowers/plans/2026-10-05-notification-popups.md)、[通知中心浮层](superpowers/plans/2026-10-06-notification-center-popover.md)；ADR 0014。

### 主动业务助理

- **状态**：已上线（2026-10-20，`2026.10.20.1.f9d9b89`，真实模型与正式 worker 验收通过）。现行设计见 [proactive-business](architecture/proactive-business.md)。
- **目标**：员工没建待办时，也能从对话识别承诺、等待与停滞，主动核实、安排后续；完成或忽略后停止。
- **关键设计**：规则每 60 秒扫描（有截止 0/1h/1d/3d，无截止 3/7/14 天）；LLM 每人 30 分钟至多一次，只出经校验、引用真实的候选；模型在事务外调用、提交时复核版本；模型判断不能触发外部写入。
- **遗留**：日程出席与外部业务结果没有数据来源；后台语义判断偶发超时；飞书真实送达未验；「主动助理有效性」指标（正确识别、错误提醒、重复通知、漏检）没有统计。
- **出处**：[设计](superpowers/specs/2026-10-19-proactive-assistant-checks-design.md)、[计划](superpowers/plans/2026-10-20-proactive-business-implementation.md)、[验收](guides/releases/2026-10-20-proactive-business.md)；ADR 0015。

### 能力规划 R0–R4 路线

- **状态**：部分实现（R0–R2 已上线，R3 灰度，R4 未部署；之后由 ADR 0017 的 R5–R7 与 R8 接续）。
- **目标**：交办的事有负责人、有执行状态、结果可检查，员工离线后已授权工作继续推进；首批场景是会议材料转行动项、办公表格转成果、承诺跟进、跨员工交接。
- **关键设计**：会话、任务、事项三者分开；一次 `turn_completed` 不等于整件事完成；任务有「结果待核实」；个人确认不能替代组织审批；首期以单实例为验收基线。
- **非目标**：否决「研发与通用编程优先」「单部门垂直优先」两条路线；语音、远程桌面、复杂网页自动操作、代码导航定为后续能力包。
- **遗留**：§七效果指标（含「先建立固定场景基线，再定成功率与成本目标」）只由 R4-F 覆盖了技术完成率、业务核实与用量。
- **出处**：[能力规划设计](superpowers/specs/2026-10-20-platform-capabilities-design.md)、[R0–R1 交付索引](superpowers/plans/2026-10-20-r0-r1-delivery.md)。

### R0 基础加固

- **状态**：已上线（10-21 本地验收 1653 passed；迁移 0009 随 R1 进生产）。
- **目标**：开放执行能力之前，先建立版本基线、个人内容隐私、审批幂等、确定的取消终态与单实例约束。
- **关键设计**：管理员与服务 key 默认读不到员工正文，管理审计只返回元数据白名单；`operation_receipt` 整组认领审批，冲突或未知返回 409；取消区分 requested / unconfirmed / cancelled；`PostgresInstanceGuard` 持 Postgres 咨询锁（不是 fencing，`server/engine/runtime/instance_guard.py`）；memory/local 文件锁只约束同一数据目录。
- **遗留**：多实例 fencing（A4）；调查取证通道（A15）；批准后再次挂起时，结果自动补齐与自动恢复保持关闭，未知回执只能阻止重复批准；内核缺口 #20、#22、#23 由平台兜底；审计底账仍存正文（第 3 节第 6 条）。
- **出处**：[计划](superpowers/plans/2026-10-20-r0-foundation.md)、[基线](guides/releases/2026-10-21-r0-baseline.md)、[验收](guides/releases/2026-10-21-r0-acceptance.md)。

### R1 员工交办与办公成果

- **状态**：已上线（2026-10-21，`2026.10.21.3`；真实模型完成 CSV、XLSX、会议三条路径）。现行设计见 [work-tasks](architecture/work-tasks.md)。
- **目标**：员工交办会议整理或表格汇总，玄圃在本人隔离环境完成，成果存入个人空间；离开网页后继续执行。
- **关键设计**：任务钉住输入 revision 与 sha256；`ExecutionScope(tenant, owner, task)` 进入运行时键；输入只读、外部输入标记只增不减；成果服务端校验并幂等写回；生产执行用 UID 10002 的 rootless Docker，不挂宿主 socket。
- **遗留**：本机 `local` 后端拒绝办公任务；既有 Compose 升级镜像不自动开启办公执行；只声明 amd64；rootless 没有容器 AppArmor，未启用额外 PID namespace；扫描件 PDF（OCR）不支持，XLSX 遇公式、宏、外部链接一律拒绝。
- **出处**：[计划](superpowers/plans/2026-10-20-r1-office-delivery.md)、[生产接线](superpowers/plans/2026-10-21-r1-production.md)、[验收](guides/releases/2026-10-21-r1-acceptance.md)、[生产记录](guides/releases/2026-10-21-r1-production.md)。

### macOS 桌面客户端

- **状态**：部分实现（arm64 包可用，ad-hoc 签名；浏览器接力登录已单独部署到生产）。现行设计见 [desktop-client](architecture/desktop-client.md)。
- **目标**：Tauri 打包可双击打开的 .app 与 DMG，连接已部署的玄圃，不内置服务与密钥。
- **关键设计**：直接加载服务同源页面，保留 HttpOnly 会话与 SSE；只允许 HTTPS 或回环；远程页面无原生 API；服务器地址由用户首次填写；登录走 ADR 0021 浏览器接力。
- **遗留**：原生 Mac 完整验收（断线与超时恢复修复后的复验、真实部署窗口、桌面里创建提醒与看到通知卡）未完成；Developer ID 签名与公证、跨机分发；无 Windows / Intel 包；Tauri 2 原生通知与受控本机目录桥待评估。
- **出处**：[计划](superpowers/plans/2026-10-06-macos-desktop.md)；ADR 0021。

### Docker 单实例部署

- **状态**：已上线（10-07 首次部署，10-20 起所有发布经正式 HTTPS 入口）。现行说明见 [deployment](architecture/deployment.md)、[docker-deployment](guides/docker-deployment.md)。
- **关键设计**：`docker/deploy.sh` 推送成功才写 VERSION；容器 UID 10001、只读根、去除全部能力；环境信息只放在被忽略的 `.env`；切换前备份并核对表计数，回滚不盲目降库。
- **遗留**：扁平化后 `deploy.sh` 打不出镜像（第 3 节第 10 条）；积压待统一发版（第 17 节第 3 步）。
- **出处**：[计划](superpowers/plans/2026-10-07-docker-server-deployment.md)；ADR 0018。

### 工程与质量加固

- **状态**：已上线（主线）；没有计划文档。
- **内容**：外部 PR 加固 #16–#18（`d58c8cc` 热读去掉 FOR UPDATE、`8935f4c` TurnStream 溢出挂起与会话/运行时淘汰竞态、`185fee5` OpenAPI 展开上限与 HTTP 连接器路径/URL 校验）；10-29 依赖漂移修复与独立财务测试库（[记录](guides/releases/2026-10-29-ci-dependency-fix.md)）；Linux 沙盒封口与 rootful 容器兼容；CI 全量在 11-15～11-18 从 45 分钟放宽到 90 分钟，11-19 切成 3.12/3.13 × 4 片后单片回到 45 分钟，每片带 `--durations=20`。
- **遗留**：`scripts/`（含 L0 监护根、蓝绿脚本与全部验收脚本）不在 ruff、mypy 门禁内；`desktop/` 的 23 个 cargo 测试不进 CI；L0 迁移检查器不进普通迁移 CI；各片耗时只有切片时的一次占比，没有趋势跟踪。

---

## 7. R2 持久执行、触发与工作动态

- **状态**：已上线（2026-10-22，server `2026.10.22.2`，迁移 0011–0014，三个开关只开 acme；含共享宿主整机重启补验）。
- **目标**：员工交办或确认执行安排后，关页、登出、进程重建都不丢已授权工作；时间与可信事件能产生持久任务；重启后只从可证明安全的阶段继续，外部结果不明就停下等人核实。
- **开关**：`durable_execution`、`task_triggers`、`task_activity`；与其他开关不同，`enabled: true` 且名单为空时对全部租户开放。
- **关键设计**：扩展现有 PostgreSQL 事务与唯一 TaskRegistry，不引入 Redis/MQ/工作流引擎；epoch-CAS 隔离迟到执行者；外部效应先写意图账本，`outcome_unknown` 永不自动重发；持久 ExecutionGrant 独立于 cookie，跨 attempt 累计预算；后台任务每次输出至多 4096 tokens、`reasoning_effort=none`，无法核定输入上界的请求（如多模态）调用前即阻塞。
- **整体遗留**：真实 OAuth 与真实外部消息投递未验；多员工生产压测 not_checked；快照恢复到新库后启动服务未演练；多实例（A4）；多模态与长文任务走持久承载前要另开 `verified_text_bounds`。（生产里那条 `outcome_unknown` 任务是合成验收租户有意保留的证据，不是待办。）
- **出处**：[设计](superpowers/specs/2026-10-21-r2-durable-work-design.md)、[总计划](superpowers/plans/2026-10-21-r2-delivery.md)、[验收](guides/releases/2026-10-21-r2-acceptance.md)；现行设计见 [work-tasks](architecture/work-tasks.md)。

| 子阶段 | 内容 | 状态 | 遗留 |
| --- | --- | --- | --- |
| [R2-A 持久执行与安全恢复](superpowers/plans/2026-10-21-r2a-durable-execution.md) | Grant/Dispatch/Attempt/预算预留（0011）、效应意图与回执（0012）；总并发 8、每员工 1；分阶段检查点；后台通用能力只读 | 已上线（[验收](guides/releases/2026-10-21-r2a-acceptance.md)） | 效应对账没有服务端权威查询适配器；**重启后续接原批准只对 `stateless_http_tools` 名单开放，名单默认且生产为空**，MCP、脚本、文件类挂起批准一律 `block_resume` |
| [R2-B 时间与事件触发](superpowers/plans/2026-10-21-r2b-time-event-triggers.md) | 定义 + 发生实例（稳定键唯一）+ 领域事件（0013）；once/daily/weekly；迟到 15 分钟内补 1 次；深度 >3 或每小时 >20 次即暂停 | 已上线（[验收](guides/releases/2026-10-21-r2b-acceptance.md)） | 可信事件只有三种平台内事件，没有公开发布接口；积压只有内部 `trigger_backlog()`，没有运维监控；外部 webhook、组织级事件总线、任意 cron 不在范围 |
| [R2-C 工作动态与员工入口](superpowers/plans/2026-10-21-r2c-experience-release.md) | 本人任务视图（0014）、语义去重通知、「执行安排」入口、SDK/CLI；跨层故障矩阵 | 已上线 | 生产只观察过单个合成员工 |

## 8. R3 企业数据与协同

- **状态**：已上线（仅 acme 灰度，`2026.10.24.1`，schema 15→19；验收记录 `overall_status=partial`，R3-D、R3-E 部分实现）。
- **目标**：员工以玄圃身份接入企业微信只读数据，把明确的材料交给他人，经认领、补充、交付、组织审批，再由发起人签收；状态都在玄圃，外部来源可替换。
- **关键设计**：A 连接 → B 组织 → C 共享 → D 交接审批 → E 发布，每层独立验收；跨员工变更走 CoordinationStore 短事务（固定锁序），网络、模型与对象 I/O 在事务外；2026-10-23 [到人优先补充](superpowers/specs/2026-10-23-r3-person-first-amendment.md)：交办与审批直接指定员工，部门路径可选。
- **不含**：BPMN、会签、代理、外部写入、跨租户、企微消息代发与聊天归档、全量文档检索、个人邮箱、统一能力市场（归 R4）、行业财务流程。
- **整体遗留**：真实双员工闭环 2026-10-25 `deferred_by_user`；管理员目录预览 `not_checked`；R3 没有重复整机重启（未改开机依赖）。
- **出处**：[设计](superpowers/specs/2026-10-22-r3-enterprise-collaboration-design.md)、[总计划](superpowers/plans/2026-10-22-r3-delivery.md)、[验收](guides/releases/2026-10-24-r3-acceptance.md)；现行设计见 [connections](architecture/connections.md)、[organization](architecture/organization.md)、[shared-matters](architecture/shared-matters.md)、[collaboration](architecture/collaboration.md)；ADR 0016、0019。

| 子阶段 | 内容 | 状态 | 遗留 |
| --- | --- | --- | --- |
| [R3-A 连接与企微只读](superpowers/plans/2026-10-22-r3a-connections-wecom.md)（[契约](superpowers/specs/2026-10-22-r3a-wecom-contract.md)） | 安装、外部账号绑定、本人同意（≤24 小时，带 epoch）、凭据分离（0015）；每次调用复核；只返回白名单字段 | 已上线（本人资料只读试点已在生产签收，[验收](guides/releases/2026-10-22-r3a-acceptance.md)） | 管理员目录预览未启用；第二名成员同意未验；桌面扫码 unsupported；本地 CLI 端到端间歇超时原因未查明；员工在连接页查看「agent 用我的授权做过什么」未做 |
| [R3-B 组织岗位与来源权威](superpowers/plans/2026-10-22-r3b-organization-authority.md) | 组织、岗位、任职、三种职责（0016）；采集 → 差异预览 → 显式应用；不写回企微 | 已上线（acme 灰度） | 真实目录导入全链路未执行；**企微目录拿不到可核定的离职状态**，离职仍须人工走身份流水线；多批导入不做跨批全局回滚；玄圃向外同步离职与组织变更未承接（A16） |
| [R3-C 共享事项与材料](superpowers/plans/2026-10-22-r3c-shared-matters.md) | 共享事项独立于私人空间（0017）；固定版本发布；每次模型请求与流式块复核 ACL，fail-closed | 已上线（acme 灰度） | 真人跨员工试点；共享内容进 R2 沙盒不承诺；共享事项成员与资料管理仍只在「更多」 |
| [R3-D 交接与组织审批](superpowers/plans/2026-10-22-r3d-handoffs-approvals.md) | 交接状态机（0018）；1–3 步顺序单人审批、禁止自批（0019）；工具批准、组织批准、成果签收三类回执分开 | 部分实现（到人路径已灰度；部门队列有原生列表与 API） | 计划里的「部门助理视图」（模型起草建议）没有实现；部门路径没有真人验收；会签、或签、代理不支持 |
| [R3-E 统一体验与发布](superpowers/plans/2026-10-22-r3e-experience-release.md) | 对话草稿加「功能 → 工作交接与审批」；逐租户灰度；前向回退 | 部分实现 | E1 真实双员工试点 `deferred_by_user`；到期通知周期与组织采集周期的生产观察 |

## 9. R4 业务能力可复制交付

- **状态**：部分实现。A–F 源码在 main；G0 候选冻结于 `main@d577dbc`（2026-11-19；CI 全量通过记录在 PR #9 头提交 `8619932`），但**该候选已过时**（第 3 节第 12 条），需要重新冻结。只有 R4-A 代码与迁移 0020 随 R5 镜像进了生产（未启用）；0028–0032 只在测试库跑过，没有 R4 镜像。
- **目标**：把验证过的业务能力做成可登记、配置、分配、评测、按员工发布的交付物，升级、撤权、故障、回退都可核实；首个样板「办公材料汇总与交接复核」在两个隔离租户里复制成功。
- **关键设计**：独立 `delivery.json`（`xuanpu-delivery/v1`），包规范 `xuanpu/v1` 不变；授权逐层取交集（包声明 ∩ 安装 ∩ 分配 ∩ 连接 ∩ 来源 ∩ 操作确认），所有入口走同一能力决策；发布只影响以后受理的工作；灰度按固定员工名单，至多 100 人；开关 `capability_delivery`、`knowledge` 默认关闭，关闭后也不退回旧的全租户目录与无分配执行；计划中的 `business_outcomes` 开关没有实现，业务结果统计接口不受开关控制（第 3 节第 8 条）；知识问答与共享正文首期不送进 R2 办公沙盒。
- **整体遗留**：真实模型验收未覆盖对话与管家把请求路由到能力（R4×R5 集成）、PG 控制面、多来源知识、来源撤销、流式中途失效；**R4 真人试点依赖先补回 R3 双员工链路**；生产数据目录不能经过符号链接；任务失败时员工只看到 `source_or_output_invalid`，员工页能否看到失败原因待核；评测 `describe` 偶发不通过。
- **出处**：[设计](superpowers/specs/2026-10-25-r4-repeatable-capabilities-design.md)、[总计划](superpowers/plans/2026-10-25-r4-delivery.md)、[候选记录](guides/releases/2026-11-19-r4-candidate.md)、[真实模型验收](guides/releases/2026-11-19-r4-real-model-acceptance.md)、[浏览器核对清单](guides/releases/2026-11-18-r4-browser-checklist.md)；现行设计见 [capability-delivery](architecture/capability-delivery.md)、[knowledge-governance](architecture/knowledge-governance.md)、[business-outcomes](architecture/business-outcomes.md)。

| 子阶段 | 内容 | 状态 | 遗留 |
| --- | --- | --- | --- |
| [R4-A 目录与安装](superpowers/plans/2026-10-25-r4a-catalog-installation.md) | 严格解析交付描述；两阶段预检（15 分钟有效）；秘密指纹；安装只能 staged | 已上线（未启用，[验收](guides/releases/2026-10-25-r4a-acceptance.md)） | 远端实现版本无法核实（`implementation=unverified`） |
| [R4-B 到人分配与执行复核](superpowers/plans/2026-10-25-r4b-assignment-execution.md) | 分配到人（岗位/部门可选）（0028）；`capability_binding`；每轮、每次模型调用、每次工具调用前复核 | 已实现未上线 | 纳管标记没有单独持久化（由「任一入口已登记」推导）；首次纳管只有排空预览；发生实例能力分支无专门用例；任务/发生实例绑定窗口无真实 SIGKILL 覆盖 |
| [R4-C 评测、灰度与回退](superpowers/plans/2026-10-25-r4c-evaluation-release.md) | 评测套件 ≤50 例；预览加摘要确认；发布固定配置快照；retire / revoke（0029） | 部分实现 | 检查类型只有包含/不包含/token 上限；评测在进程内跑；评测制品未进对象存储、无报告下载；平台、沙盒、模型指纹未进证据；三个故障窗口未测；**带外部连接或写入的能力一律 blocked（A6）** |
| [R4-D 知识与工作记忆](superpowers/plans/2026-10-25-r4d-knowledge-memory.md) | 本人文件与共享材料来源；先过滤再计数的字面检索；带引用的受保护问答；本人确认的工作记忆（0030、0032） | 部分实现（真实模型三问两次通过） | 删除无后台清理 worker（A8）；`shared_body` 来源；工作记忆不进问答；页面缺记忆更正与问答历史；390px 与双身份未实测 |
| [R4-E 首个办公样板](superpowers/plans/2026-10-25-r4e-repeatable-office.md) | `examples/office-review/`；两企业复制均算出 250.00、对方 404 | 部分实现（真实模型四组连续两次通过） | 失败代码与处置未冻结；R3 交接导航与原生旅程未做；跨企业审批、知识来源 404、复制描述不含运行数据三项断言缺失；评测不支持带输入文件的确定性用例 |
| [R4-F 效果与用量面板](superpowers/plans/2026-10-25-r4f-operations-outcomes.md) | 按调用绑定归因；技术完成率与业务核实分开；无价格表标 `price_unavailable`（0031） | 部分实现 | 无聚合水位；部门维度、签收率、P50/P95 未做；验收批次无原生页（A7） |
| [R4-G 分层发布与验收](superpowers/plans/2026-10-25-r4g-release-acceptance.md) | 八层矩阵；G0 冻结、G1 迁移部署、G2 回退收尾 | 部分实现（G0 需重做，G1、G2 未开始） | 重新冻结候选；镜像、生产迁移（需授权，须含 0026、0027）、浏览器清单、若干 PG 故障窗口 |

## 10. R5 管家—匠人、执行追踪与极简入口

- **状态**：已上线（未启用）。2026-11-15 部署，执行迁移 0020–0025（0020 是 R4-A，0021–0025 是 R5）；真实模型回归 22 条 0 误派、0 漏派（11-16、11-17），三成员会诊通过。
- **目标**：员工只对管家说话；管家自办、派给一位匠人或编组派工；每次请求有可核对的执行树与瀑布；员工页收敛成概览、对话、输入、提示。
- **关键设计**：不新建执行内核；管家是平台内置 agent，匠人是员工可用的 `(包, 版本, 入口)`，派工复用 R2 任务或会话；span 只存元数据；派工深度固定 1；开关 `execution_trace`、`butler`、`minimal_entry`（另有可选 `telemetry.otel`）默认关闭，计划中的 `artisan_groups` 开关没有实现，编组随 `butler` 生效；匠人、skill 与工具可声明显示名（ADR 0022，已实现）。
- **整体遗留**：**对任何租户开启 R5 之前须先上线 R4-B～C**：生产镜像没有能力决策，管家会把租户所有生效包入口都当作匠人；真人试用签收 `pending_user`；n02 用例口径待用户决定；办公容器上的真实模型未跑；生产版不含之后的修复、R6 与 ADR 0024。
- **出处**：[设计](superpowers/specs/2026-11-14-r5-butler-artisan-design.md)、[总计划](superpowers/plans/2026-11-14-r5-delivery.md)、[生产记录](guides/releases/2026-11-15-r5-production.md)、[真实模型验收](guides/releases/2026-11-16-r5-real-model-acceptance.md)、[剩余验收](guides/releases/2026-11-17-r5-remaining-acceptance.md)；现行设计见 [butler](architecture/butler.md)、[execution-trace](architecture/execution-trace.md)、[minimal-entry](architecture/minimal-entry.md)；ADR 0017、0022。

| 子阶段 | 内容 | 状态 | 遗留 |
| --- | --- | --- | --- |
| R5-A 内核升级（[设计](superpowers/specs/2026-11-14-r5a-kernel-upgrade-design.md)、[计划](superpowers/plans/2026-11-14-r5a-kernel-upgrade.md)） | 执行身份提升到 taifeng 稳定层后升级平台 | 已上线 | 内核缺口 #32（OTel 不能带 `xuanpu.trace_id`） |
| R5-B trace 与 span（[设计](superpowers/specs/2026-11-14-r5b-trace-span-design.md)、[计划](superpowers/plans/2026-11-14-r5b-trace-span.md)） | 六类 span，0.5 秒批量写；多写入方去重；保留 90 天；OTel 可选（0021） | 已上线（未启用） | CLI 没有 trace 命令；SSE 是轮询；管理员无跨员工视图；冷恢复不重建父子关系，同一请求会分成两条 trace |
| R5-C 管家（[设计](superpowers/specs/2026-11-14-r5c-butler-design.md)、[计划](superpowers/plans/2026-11-14-r5c-butler.md)） | 每租户一个管家引擎池；派工记录与预算（0022）；持久唤醒（0023）；确定性五项验收；只引用原话代答 | 已上线（未启用） | 任务承载派工只有单元覆盖；审计前进程退出可能重发一次；会话承载的匠人不支持附带材料；任务承载的说话约定一改，同一请求号重新受理会冲突 |
| R5-D 匠人编组（[设计](superpowers/specs/2026-11-14-r5d-artisan-group-design.md)、[计划](superpowers/plans/2026-11-14-r5d-artisan-group.md)） | 并行、接力、会诊；每步默认 ≤4 位成员（`max_group_members`，可配 1–8）、≤3 步（`max_group_steps`，可配 1–5），总人数受每请求匠人预算约束；高分歧交员工裁决；会诊消息区（0024、0025） | 已上线（未启用） | 任务承载成员端到端；文件类成果不随接力挂载（第 13 节仍未兑现） |
| R5-E 极简入口（[设计](superpowers/specs/2026-11-14-r5e-minimal-entry-design.md)、[计划](superpowers/plans/2026-11-14-r5e-minimal-entry.md)、[浏览器验收](guides/releases/2026-11-14-r5e-browser-acceptance.md)） | `GET /v1/dashboard` 四块，不调模型；卡片调原模块接口 | 已上线（未启用） | 缺「连接授权过期」「预算将尽」提示；「未读通知」不含共享与协作通知流；「等我处理」的助手草稿只统计最近 100 条；交接转交、下载核验固定成果、新建执行安排仍只在「更多」 |

R5 设计里「暂不做」的五项（共享任务板、持久目标、外部 agent 作匠人、管家起草匠人、匠人再派工）没有另立设计：任务板由 ADR 0024 实现（ADR 文件头仍是 Proposed），管家起草匠人由 ADR 0025 承接，其余三项见第 20 节。

## 11. R6 管家常在线

- **状态**：已实现未上线（2026-11-18 真实模型验收通过：连续三句互不等待、预算 1→3、到时限正常收尾、管家主动延长时限）。
- **目标**：交代一件事后立刻可以交代下一件；办完主动回报；一轮的时限与预算随任务伸缩。
- **关键设计**：A 回执与一轮解耦（`reply_window_seconds` 默认 20 秒，没办完回 `running`）；B 动态时限（默认 300 秒，`extend_turn` 可延至 1 天，上限 7 天）；C 预算可提高（有 `*_ceiling` 上限，写审计）；D 中断后由唤醒按同一 `request_id` 重跑一次；E 极简入口与 SDK 适配；F 验收与文档。
- **遗留**：部署生产；真实进程终止下的重跑未验；真实模型只在本机内存平台上跑过，没有 PG 与办公容器；`turn_seconds` 短于单次采样时管家来不及延长，需写进运维建议；ADR 0020 文件头仍写「实施中」。
- **出处**：[计划](superpowers/plans/2026-11-18-r6-butler-always-online.md)、[验收](guides/releases/2026-11-18-r6-always-online-acceptance.md)；ADR 0020（ADR 0024 修订其决策 1 的同会话语义）。

## 12. R7 小院、舞台皮肤与入口体验续作

### R7 小院

- **状态**：已实现未上线（验收通过：solo 8/8、审批 8/8、会诊 4/4；`2442c2e` 合入主线）。
- **目标**：进展卡从「执行树加瀑布」改为按真实 trace 演出的小院，「经过」面板让每个角色用自己的话讲每一步；刷新后由持久记录重建。
- **关键设计**：工具 span 带旁白 `say`（调工具前说出口的话，≤160 字），推理与参数不进 trace；只读接口 `GET /v1/assistant/dispatches/{id}`（本人可读，他人 404）；纯模型 → 节拍 → SVG；工具按名称归到家具，业务包不能声明；无 SVG 退回执行树，reduced-motion 直接画终态；之后加了常驻小院、流式回执、试用匠人与清空对话。
- **遗留**：部署；真实浏览器登录后端到端；任务承载（写信）真实模型；订单、报销两个试用匠人已迁出仓库；`courtyard-scene.js`（1062 行）、`courtyard-stage.js`（919 行）超过 800 行上限。
- **出处**：[设计](superpowers/specs/2026-11-19-r7-courtyard-design.md)、[计划](superpowers/plans/2026-11-19-r7-courtyard.md)、[验收](guides/releases/2026-11-19-r7-courtyard-acceptance.md)；ADR 0023。

### 舞台皮肤

- **状态**：已实现未上线（`fbed5dc` 实现，`30eb75c` 合入 main）。
- **目标**：「管家和匠人在做什么」的画法改成插件：小院是第一个内置皮肤，三维控制中心是第二个，第三方可以自己写；普通视图与「天眼」开发者视图由本人切换，只看自己的数据。
- **关键设计**：宿主持有事实，皮肤只实现 `cast/settle/play/idle/select/setWorld/restyle/destroy`（可选 `setFeed`、`setMode`）；内置皮肤在页内运行，业务包皮肤只能是 `sandbox_iframe` 并声明 `stage.observe`（看单步入参与返回另需 `stage.audit`）；设置 `stage_skin`、`stage_mode`、`stage_prefs` 跟着账号走；控制中心要求 WebGL2 且窗口宽度 ≥720px，否则或出错时退回小院；three.js r160 随平台分发、按需加载；样例包 `examples/stage-skin-demo/`。
- **遗留**：部署并补真实 WebGL 设备验收；回放只用派工细节的最终状态，没有逐时刻快照；小院角色外观仍存 `localStorage`，没有并入 `stage_prefs`。
- **出处**：[设计](superpowers/specs/2026-11-28-stage-skins-design.md)、[原型索引](superpowers/specs/prototypes/README.md)、[皮肤编写指南](guides/writing-stage-skins.md)；ADR 0028。

### 入口体验续作

- **状态**：已实现未上线；没有计划文档，也没有浏览器验收记录（`993d223`、`3dc70d8`、`737732f`、`afa67f1`、`e6746af`）。
- **内容**：「看板 · 待办与日程」抽屉（直接操作待办、日程、提醒）；辅助工作台与 Live Focus；主界面常驻成果与成果总览卡；宽屏 DAG 编排看板与执行编排图；对话附件页内预览；清空对话；执行树单步审计详情 `GET /v1/traces/{id}/spans/{id}/audit`；无 `.html` 的干净路由与 `/assets` 静态资源边界（旧 `/console/*`、`?classic=1`、`?admin=1` 307 跳转）。
- **遗留**：真实浏览器验收；看板、DAG、常驻成果、附件预览与干净路由只同步了 [minimal-entry](architecture/minimal-entry.md)，单步审计接口已写入 [execution-trace](architecture/execution-trace.md)，`deployment.md` 仍有旧 `/console/` 路径。

---

## 13. 管家进化线

2026-11-22 之后的提交几乎都在这条线上。文档关系：**SOUL（业务层）与运行时/造匠（工程层）互补、共用 M1–M4 节奏；匠人目录与个人助理 TODO 是 SOUL M2–M4 的细化清单；自进化微内核把 Forge、Transcript 吸收为 L1 发布与 L3 原语**。人物与关系、长文档两条线没有计划文档，直接合入。ADR 0024–0027 的代码都已大部分落地，但状态口径混乱（第 21 节），也没有用户拍板记录。

### 管家灵魂与进化（SOUL、M1–M4）

- **状态**：部分实现。
- **目标**：「交代即忘」：管家是幕僚长大脑，共享技能库与隔离匠人是双手；6 项素养加工程护栏，按 M1 → M4 演进。
- **关键设计**：M1 SOUL 经 `InstructionLayer` 注入、有界并发、确定性日程冲突检测、真撤回、唤醒轮白名单缩权、FIFO 与强制插入、`event: plan`、双层交付、中期工作记忆；M2 视觉直读、doc-analyst、有界接力、编组综合；M3 注意力预算、会前速览、晨报、习惯画像、信息时效衰减；M4 向量召回、静默追踪、无头浏览器。
- **已完成**：`server/engine/butler/skills/butler/SOUL.md` 注入；`personal_guardrails.py`、`personal_actions.py`（快照与软回收）；`session_queue.py`；`multimodal.py`；`proactive_briefing.py`；`hybrid_recall.py`；`topic_watch.py`；`grant_converger.py`。
- **遗留**：外源事实分级（`as_of`、`verified=false`）未实现；编组综合仍是模板拼接；双层交付缺验收徽章与原文溯源卡；滚动摘要未确认；M3 信息时效衰减（过期且多次未理会的提醒转低优折叠）未做；R5 的 22 条派工回归已有基线，但扩充的素养回归集未建、未跑，度量（一次交代闭环率、盲区拦截率、过度主动率、首字与简单查询 P95）未建；内核默认并发仍为 1（平台显式传值）。
- **出处**：[计划](superpowers/plans/2026-11-26-butler-soul-and-evolution-plan.md)；ADR 0017、0020、0024。
- **后续**：[管家深度重构与自主规划](superpowers/specs/2026-11-28-butler-autonomous-planning-design.md)（2026-11-28 设计，`e8b8ae1` 已实施）：重写 SOUL.md 与 SKILL.md（入口 SKILL 加 4 份按需披露手册），去掉旧分流提示词冲突，迭代上限 24、历史 12 条，开局带匠人名册与待审批项，连接器缺密钥结构化反馈，审批与唤醒状态机加固。没有验收记录，未上线。

### 管家运行时、造匠与跨节点可观测（ADR 0024–0026）

- **状态**：部分实现；**有四项安全与治理缺口（第 3 节第 1–3、5 条）**。
- **目标**：事件驱动唤醒、跨轮任务板与侧窗、5 级 Hook 链与三层修改边界、Artisan Forge 与不可变发布节点、双层 Transcript 跨节点可查。
- **关键设计**：`pg_notify` 快路径加对账兜底；任务板以 JSON 注入；Hook 顺序 Pre → Deny → Ask → Allow → Post；修改边界 L-Control 只走强类型 `forge_*` 工具、L-Content 走 `apply_patch`；门禁为静态校验 → 断网沙盒单测 → R4-C 评测 → 管家审核 → `package@semver` 加 sha256 → R4 发布；`built_by` 血缘；Transcript 三态读取（本机、签名热读、对象存储冷读）。
- **已完成**：`wake_bus.py`；任务板（0036）；Transcript（0037，含凭 HMAC 票据的对端热读）；产物（0038）；Forge 与发布节点（0039）、`/v1/forge/*`、`/v1/releases/*`；`security_hooks.py`；Live Focus 与侧窗；`BuiltByProvenance`。部分：`scripts/release/l3_blue_green_release.py` 只改 JSON 账本里的指针，`docker/` 没有蓝绿两套槽位，且单实例锁会让影子槽位 `/healthz` 返回 503，蓝绿切流要等 R8 3.3 多实例。
- **遗留（按优先级）**：
  1. **【高】任一员工可经 L2 门禁在宿主执行任意代码**（第 3 节第 1 条）；另缺 `ui/` 渲染与 Bridge 协议的无头验证。
  2. **【高】L3 不是行为评测，发布绕过 R4 治理**（第 3 节第 2 条）。
  3. **【高】发布节点吊销不查管理员，匠人回退先写账本后验权**（第 3 节第 3 条）。
  4. **【高】管理员可读任一员工完整 Transcript**，含诊断接口与 `diagnose_trace` 工具（第 3 节第 5 条）。
  5. 条件超时器只在内存，没有持久 `deadline_at`。
  6. 接力时前一步文件没有只读挂进下一步沙盒（只把名称与 sha 写进说明，查询失败时照常继续）。
  7. 自我排查闭环（按 `trace_id` 定位根因 → 联动 Forge 提修复草稿）只有只读 `diagnose_trace`。
  8. 跨节点热读没有多节点验收；路由与 ADR 0026 约定的 `/internal/nodes/{node_id}/…` 不一致，冷归档是 gzip 而非 `.jsonl.zst`。
  9. 「唤醒 P95 < 500ms」「连发零重复写」未留验收；最小授权收敛未接进定时闭环；双向契约回归只做了解析加回写一次；L-Control 缺 `artisan_disable`、`forge_set_sandbox_profile`。
- **出处**：[计划](superpowers/plans/2026-11-27-butler-runtime-forge-and-observability-plan.md)；ADR 0024、0025、0026。

### 自进化微内核与前后端插件化（ADR 0027）

- **状态**：部分实现；规范仍是 v1.0 Draft，ADR 0027 未拍板。
- **目标**：前端、后端、业务包乃至内核都能安全自进化。五条铁律：裁判与选手物理分离、不原地热改、一切业务皆插件、安全边界零穿墙、只扩不删。
- **关键设计**：L0 约 500 行的不可变监护根（门禁、Live-LLM 黄金集、蓝绿切流、30 秒熔断），运行在服务之外的只读卷；内核进化走「隔离 Worktree → L0 门禁与影子验证 → 人工审批 → 蓝绿切流」；L3 内核只留 10 个原语、Web 主壳 ≤1200 行、4 个插槽；L2 后端插件分 `in_process_verified` 与 `isolated_worker`，前端分声明式与 iframe，插件要有 `plugin@semver` 版本指针、契约回归、灰度与原子切回；L1 `spec.ui` 前后端同包原子发布。
- **已完成**：`server/core/plugins/`（0040）与 `/v1/plugins*`；插件 custom-records、topic-watch、proactive-briefing、people-graph、doc-taxonomy、im-outreach、browser-sandbox；前端 `plugin-host.js` 与 9 个内置前端插件（消息渲染 mermaid-svg、unified-diff、declarative-ui、math-formula、code-highlight，产物查看 sandbox-iframe，插件管理页 plugin-manager，舞台皮肤 courtyard、control-center）；`spec.ui`；`scripts/l0_supervisor/` 与 25 条黄金用例；L0 迁移 Expand-and-Contract 检查器 `migration_linter.py`（只被 supervisor 调用）；舞台皮肤成为第 5 个插槽（ADR 0028）。
- **遗留**：
  1. **【高】内核进化缺人工审批**（第 3 节第 7 条）。
  2. **【高】插件无租户开关，卸载跨租户生效**（第 3 节第 4、8 条）。
  3. 先拍板 ADR 0027 并补进索引。
  4. **L2 插件自进化闭环不存在**：发布层只有 artisan、forge、kernel，没有 plugin 层；`PluginHost.hot_swap` 不过任何门禁。
  5. L0 没有物理隔离（在同仓 `scripts/`，靠 `protected_prefixes` 自查）；黄金集没接进门禁，也没有真实模型跑分；Supervisor 是库或 CLI，不是常驻只读进程。
  6. browser-sandbox 名为 `isolated_worker`，实际在平台进程内 import playwright。
  7. 内核未瘦身（`platform.py` 751 → 775 行），Web 主壳未达 1200 行。
  8. **自研组件未按 ADR 0003 论证**：math-formula（替代 KaTeX）、离线 Mermaid SVG 渲染、代码高亮、Markdown AST 引擎、人物图谱力导向布局、Mermaid 语法检查、browser-sandbox（ADR 0003 选定的是 Playwright MCP）。
  9. `office-python-v1` 沙盒档位未做；规范链接指向旧绝对路径并引用不存在的 `forge/ledger.py`。
- **出处**：[规范](superpowers/specs/2026-11-27-self-evolving-microkernel-architecture.md)；ADR 0027、0028。

### 匠人目录

- **状态**：部分实现。
- **目标**：确立「管家 / 共享技能库 / 匠人」三层分工与「Skill 还是 Agent」的判断尺；规划 document-skills 共享库、6 类标准匠人与四种编组剧本。
- **关键设计**：纯技能库只声明 `exports`、不进匠人名册；子 skill 渐进披露（`spec.skills.recall`、`child_recall`，经 `search_skills` 按需检索后 `read_skill`/`call_skill`）；联网采集与断网代码执行物理隔离；动态接力最多 3 跳；包规范新增 `model.webSearch`（Responses 原生联网，`searchContextSize`、`allowedDomains`），管家可联网派工。
- **逐项状态**：

| 项 | 状态 |
| --- | --- |
| document-skills 共享库（8 个 skill） | 部分实现：内嵌在 `examples/doc-analyst/`，没有独立成库 |
| doc-analyst（断网代码执行） | 已实现未上线（仍在 `examples/`，未进 catalog） |
| web-research、travel-planner、driver-dispatch、expense-helper、order-desk、common-skills、web-skills | 只在仓外 `../lumorax-catalog`，本仓无法验证（第 3 节第 11 条）；仓内 `examples/demo-map-api`、`demo-office-api` 是为这些已迁出的包服务的试用接口，已成孤儿 |
| wecom-readonly | 已实现（R3-A） |
| feishu-readonly、mail-readonly、crm-ops | 未开始 |
| vision-extractor、briefing-compiler | 未开始 |
| 剧本：有界动态接力 | 已实现 |
| 剧本：票据接力给 finance、拜访一页纸并行、合同会诊 | 未开始 |

- **出处**：[计划](superpowers/plans/2026-11-25-artisan-catalog-plan.md)。

### 个人助理自主化

- **状态**：部分实现（阶段一完成，TODO1–3 大部分有代码，TODO4 基本未做）。
- **目标**：完全自主、可一键撤回的私人助理；文档图片随手丢都能整理；主动感知；个人整理的内容可控地共享给团队。
- **已完成**：本人私域直接写入与 `/undo` 撤回；长文分段读取与附件预览；图片按魔数识别、粘贴上传；晨报与会前速览、话题关注；n-gram 混合召回。
- **部分**：飞书/企微外推只有空转发送器（`DryRunChannelTransport`），拍板卡不接审批、密钥不进 SecretVault（第 3 节第 9 条）。
- **遗留**：pgvector 与 Embedding；个人 → 团队共享投影；跟进卡快捷动作与生日提醒；周期整理的自然语言交办；白板、发票等图片场景分流；未读邮件与消息的定时只读拉取；真实 IM 发送器。
- **出处**：[TODO](superpowers/plans/2026-11-25-personal-assistant-autonomy-todo.md)。

### 人物与关系（个人知识图谱）

- **状态**：已实现未上线；没有计划文档（`e6746af`、`ccf52bf`、`a14733e`、`3ef4e70`，迁移 0033–0035）。现行设计见 [personal-people](architecture/personal-people.md)，使用见 [指南](guides/personal-people.md)。
- **内容**：`server/domains/people/` 独立领域；个人人物库、公司（组织）实体、软合并、1–3 跳关系图谱、头像存储；原始记录（会议纪要溯源，含决定、待议问题、行动项与跨实体引用，`/v1/people/records`、`/v1/people/notes`、`/v1/people/orgs*`）与事项—人物关联；复合提交 `people/bundle.py`；@人物复合拆解确认卡；vcf/csv 导入；Google 通讯录 OAuth2 + PKCE 只读同步（默认关闭）；前端 `people.js`、`people-graph.js`、`contacts-drawer.js`、`capture-card.js`。
- **遗留**：向量召回二期；团队共享投影；Google 同步真实环境未实测，`client_secret` 以明文写在配置里而非密钥名（违背原则 5）；没有租户开关；`people/importer.py`（1353 行）、`people-graph.js`（1216 行）、`contacts-drawer.js`（1863 行）、`people.js`（992 行）超过上限；SDK/CLI 未覆盖。

### 长文档与自动归类

- **状态**：已实现未上线；没有计划文档，也没有验收记录（`8d62f13`、`3dc70d8`）。
- **内容**：14MB+ 文档渐进读写（业务包脚本 `examples/doc-analyst/skills/markdown-publish/scripts/large_doc_tool.py`）；`document_io.py` 自研 Markdown AST 引擎；流式长文写作；会议纪要长转写全量处理；`workspace/taxonomy.py` 加 doc-taxonomy 插件的自动归类与知识库状态。
- **遗留**：验收记录；AST 引擎按 ADR 0003 补论证；没有活文档。

---

## 14. R8 企业级平台底座

- **状态**：Phase 0、Phase 2 部分实现，Phase 1、Phase 3 未开始（展示层解耦一项已由 ADR 0028 兑现）。
- **目标**：把玄圃从单机试点推进到企业可上线：独立生态目录、细粒度权限、在线模型与配额、能力市场、SSO、出站防泄漏、多实例高可用。
- **出处**：[计划](superpowers/plans/2026-11-22-r8-enterprise-platform-baseline.md)、[历史缺口审计](superpowers/plans/2026-11-22-historical-plans-gap-audit.md)（已由第 16 节刷新）。

| 阶段 | 内容 | 状态 | 说明 |
| --- | --- | --- | --- |
| Phase 0 生态与单机持久化 | 官方能力迁到 `../lumorax-catalog/`；市场扫描分组目录；`examples/xuanpu.local.yaml` | 部分实现 | 迁出已完成，但本机与 CI 都没有该目录，相关测试必红（第 3 节第 11 条）；`docker-compose.local.yml`、`scripts/dev_server.py` 不存在；「装匠人 → 写密钥 → 重启仍生效」未留记录 |
| Phase 1 RBAC、模型路由、三级配额 | `Role × Permission × Scope`、5 个内置角色、部门子树；在线模型供应商与主备降级、价格表；租户/部门/员工三级配额加 RPM/TPM | 未开始 | 计划定为第一优先；**预留的 0033、0034 已被占用，须从 0041 起编号**；现有配额只能拦下一轮（第 6 节首版底座）；自建模型路由与 ADR 0003 选定的 LiteLLM Proxy 冲突，动工前须论证 |
| Phase 2 能力市场 | 连接器成为一等资产 `kind: plugin`；artisan → skill_library → plugin 级联安装；接入审核发布；远端制品源 | 部分实现 | 匠人市场、Skill 市场与按 `uses` 拓扑的一键安装（含循环检测）、租户密钥页已存在（`marketplace/service.py`，无设计文档）；`kind: plugin`、远端源、受治理安装未做；承接 A6、A7、A9；「plugin」一词与 ADR 0027 冲突 |
| Phase 3 SSO、共享知识、DLP、高可用 | OIDC；只给 `platform_admin` 的平台级多租户管理页（租户列表、新建停用、全局配额与健康）；带权限的企业共享知识库；出站 `DlpGuard`；Responses 外部主存与多实例；迁到内核插件契约 | 未开始（租户管理 API 与 SDK 已有，缺页面、健康视图与全局配额） | 承接 A3、A4、A5、A8；自建 DLP 须按 ADR 0003 论证；共享知识库的向量索引与 ADR 0009/0012「平台不建全局搜索索引」的边界需要新 ADR；内核 `add_dir`、`FanoutSink`、`taifeng.plugin` 仍不在 `taifeng.__all__`，迁移被阻塞 |

---

## 15. 财务 F0–F15

- **总状态**：F0–F14 已实现未上线（扁平化回归未修，当前不可构建镜像）；F15 部分实现。2026-10-29 经用户授权合并进 main（合并当时全量 3979 passed、21 skipped、0 failures），2026-11-24 扁平化到 `finance/`。**扁平化后镜像构建与验收工具失效、`tests/finance` 有 6 项失败**（第 3 节第 10 条），上面的绿色结果不再代表现状。业务包 `examples/finance` 为 0.16.0-f15：77 个 API（finance 72、catalog 5），模型可调用并集 68 项，内部开放 24 项，7 个 Skill，两份 OpenAPI 为 3.1.0；服务版本 2026.10.23.5。从未构建生产镜像、从未部署，验收都在隔离测试库与合成身份上。
- **目标**：「发票 → 报销/应付 → 审批 → 付款结果 → 入账回执 → 归档」闭环，关键节点真人确认，财务存储完全独立；玄圃管规则、授权、流程、单据与审计，ERP、支付、税务渠道是外部权威。
- **关键设计**：独立 `finance` 进程，平台不 import；独立 PostgreSQL 与加密原件存储；平台只提供三样通用能力（Ed25519 可信调用上下文、文件桥、人工 cookie+CSRF 网关）；模型只起草与预检，提交、批准、执行都走真人入口；外部动作统一为「预检计划 → 专用审批 → 持久队列 → 原请求号查单」，结果未知不重发；启停四态 enabled / draining / read_only / disabled；外部审批只能有单一权威，内外两条链不并行各自批准；更换供应商按业务截止点迁移映射与在途操作，未知结果核清前不切新通道重付；财务提醒存在财务库自己的站内 inbox，不进平台通知中心；财务包保持 `approval: standard`，要减少重复确认须先有平台的「可撤销通用执行授权」（A21）。
- **非目标**：不自建总账、工资、税务申报、外币结算、自动银行开户；币种只支持 CNY；报表只汇总已确认部分。
- **范围变化**：2026-10-22 起（F7）用户把范围收窄为「只记录发票与报销流转，不做支付」，F2/F3/F5 的外部执行保留代码但正式通道关闭；2026-10-29 合并时交付范围定为「Skill 功能已实现」。
- **出处**：[总设计](superpowers/specs/2026-10-21-finance-capability-design.md)、[V1 原始规范](superpowers/specs/finance-v1/source-requirements-v1.md)、[领域契约](superpowers/specs/finance-v1/domain-contract.md)、[验收矩阵](superpowers/specs/finance-v1/acceptance-matrix.md)、[评审记录](superpowers/specs/finance-v1/review-record.md)、[合并记录](guides/releases/2026-10-29-finance-main-merge.md)、[缺口台账](guides/finance-gap-register.md)、[供应商接入清单](guides/finance-provider-acceptance.md)；现行设计见 [finance](architecture/finance.md)。

| 阶段 | 内容 | 状态 | 出处 |
| --- | --- | --- | --- |
| F0 发票基座 | 受权导入原件、受控解析、判重、溯源；AES-GCM 不可覆盖原件；单实例 worker | 已实现未上线 | [设计](superpowers/specs/2026-10-21-finance-f0-design.md)、[计划](superpowers/plans/2026-10-21-finance-f0-implementation.md)、[验收](guides/releases/2026-10-21-finance-f0-acceptance.md) |
| F1 报销与审批 | 报销草稿、原子分票占额、多步真人审批、无模型人工入口、`internal_record` 模式 | 已实现未上线 | [设计](superpowers/specs/2026-10-21-finance-f1-design.md)、[计划](superpowers/plans/2026-10-21-finance-f1-implementation.md)、[验收](guides/releases/2026-10-21-finance-f1-acceptance.md) |
| F2 应付、付款、记账 | 付款/记账/冲回各自审批；未知结果只按原号查单 | 已实现未上线（仅模拟，范围外） | [设计](superpowers/specs/2026-10-21-finance-f2-design.md)、[计划](superpowers/plans/2026-10-21-finance-f2-implementation.md)、[验收](guides/releases/2026-10-21-finance-f2-acceptance.md) |
| F3 查验、红字、归档 | 查验与用途确认、红字跟踪、加密 ZIP 档案读回与补包 | 已实现未上线（仅模拟，范围外） | [设计](superpowers/specs/2026-10-21-finance-f3-design.md)、[计划](superpowers/plans/2026-10-21-finance-f3.md)、[验收](guides/releases/2026-10-21-finance-f3-acceptance.md) |
| F4 缺口收敛 | 站内提醒、SQL 授权分页、运营概览、配套备份恢复 | 已实现未上线 | [设计](superpowers/specs/2026-10-21-finance-f4-design.md)、[计划](superpowers/plans/2026-10-21-finance-f4.md)、[验收](guides/releases/2026-10-21-finance-f4-acceptance.md) |
| F5 专用资金场景 | 预付、员工垫付、委托收款、核销与退回 | 已实现未上线（正式关闭） | [设计](superpowers/specs/2026-10-22-finance-f5-design.md)、[计划](superpowers/plans/2026-10-22-finance-f5.md)、[验收](guides/releases/2026-10-22-finance-f5-acceptance.md) |
| F6 接入准备 | 离线 preflight、在线 readiness、固定验收脚本 | 已实现未上线 | [设计](superpowers/specs/2026-10-22-finance-f6-design.md)、[计划](superpowers/plans/2026-10-22-finance-f6.md)、[验收](guides/releases/2026-10-22-finance-f6-acceptance.md) |
| F7 内部流转记录 | 发票信息随报销原样保存、历史意见、读原件；驳回 → 修订 → 重提 | 已实现未上线 | [设计](superpowers/specs/2026-10-22-finance-f7-design.md)、[计划](superpowers/plans/2026-10-22-finance-f7.md)、[验收](guides/releases/2026-10-22-finance-f7-acceptance.md) |
| F8 材料恢复与浏览器验收 | 收件目录、附件点选、刷新恢复 | 已实现未上线 | [设计](superpowers/specs/2026-10-22-finance-f8-design.md)、[计划](superpowers/plans/2026-10-22-finance-f8.md)、[验收](guides/releases/2026-10-22-finance-f8-acceptance.md) |
| F9 内部记录专用实例 | `profile=internal_records`、报销摘要检索 | 已实现未上线 | [设计](superpowers/specs/2026-10-22-finance-f9-design.md)、[计划](superpowers/plans/2026-10-22-finance-f9.md)、[验收](guides/releases/2026-10-22-finance-f9-acceptance.md) |
| F10 内部试用核对 | 12 项 readiness、health 补齐、恢复与撤权续办 | 已实现未上线 | [设计](superpowers/specs/2026-10-23-finance-f10-design.md)、[计划](superpowers/plans/2026-10-23-finance-f10.md)、[验收](guides/releases/2026-10-23-finance-f10-acceptance.md) |
| F11 正式启动门禁 | 启动前复验凭据、停机只读原件核对 | 已实现未上线 | [设计](superpowers/specs/2026-10-23-finance-f11-design.md)、[计划](superpowers/plans/2026-10-23-finance-f11.md)、[验收](guides/releases/2026-10-23-finance-f11-acceptance.md) |
| F12 中途撤权与崩溃恢复 | 撤权只失败单项；SIGKILL 与并发确认 | 已实现未上线 | [设计](superpowers/specs/2026-10-23-finance-f12-design.md)、[计划](superpowers/plans/2026-10-23-finance-f12.md)、[验收](guides/releases/2026-10-23-finance-f12-acceptance.md) |
| F13 原件目录边界 | `dir_fd`、`O_NOFOLLOW` 安全读写 | 已实现未上线 | [设计](superpowers/specs/2026-10-23-finance-f13-design.md)、[计划](superpowers/plans/2026-10-23-finance-f13.md)、[验收](guides/releases/2026-10-23-finance-f13-acceptance.md) |
| F14 维护凭据安全 | 备份恢复复用安全凭据读取、固定失败输出 | 已实现未上线 | [设计](superpowers/specs/2026-10-23-finance-f14-design.md)、[计划](superpowers/plans/2026-10-23-finance-f14.md)、[验收](guides/releases/2026-10-23-finance-f14-acceptance.md) |
| F15 真实模型验收与降耗 | 八步员工完整旅程两次全新状态通过；根入口直接编排（工具 1 → 13 项），前三阶段调用 35 → 10 次 | 部分实现（完整旅程 0/2） | [设计](superpowers/specs/2026-10-23-finance-f15-design.md)、[降耗设计](superpowers/specs/2026-10-24-finance-f15-efficiency-design.md)、[直接入口设计](superpowers/specs/2026-10-24-finance-f15-direct-entry-design.md)、[执行降耗设计](superpowers/specs/2026-10-29-finance-f15-execution-efficiency-design.md)、[计划](superpowers/plans/2026-10-23-finance-f15.md)、[降耗计划](superpowers/plans/2026-10-24-finance-f15-efficiency.md)、[执行降耗计划](superpowers/plans/2026-10-29-finance-f15-execution-efficiency.md)、[验收](guides/releases/2026-10-23-finance-f15-acceptance.md)、[降耗验收](guides/releases/2026-10-29-finance-execution-efficiency.md) |

**财务未闭环事项**：

1. **扁平化回归修复**（前置）：镜像构建、`finance_runner` full 套件与 skip 识别、`finance_model`、`finance_browser` 改到新目录；修好 `tests/finance` 6 项失败。没有设置 `FINANCE_TEST_DSN` 时 412 项 PG 测试会被 skip。
2. 生产上线：没有生产镜像、部署、真实 SSO 与员工试点。
3. 正式公司资料（[finance-company-readiness](guides/finance-company-readiness.md)）全部缺失：主体映射、生效制度、审批链、留存规则、实际人员。现有 schema 不支持的规则：按天/城市补贴、月累计额度、自动替岗、制度生效日期、分类细分限额、报销时限、任意附件条件。
4. **内部报销不防跨单重复报销**：`invoice_information` 只是原样保存的申报，不占票额、不做跨单判断（F8 明确不做）。这是当前交付范围内最主要的业务风险。
5. F15：两次完整真实旅程与两项负向挑战未完成；预算已用 218/240 次，需要用户批准新预算（400 次、320 次两份提案均未获批）；验收器把「已付款：0.00元」误判为付款，已离线修正但未复跑；前三阶段「≤22 次、≤15 万 tokens」目标已在 final7/final8 达成（10 次，约 8.3 万 tokens），整条旅程约 45 次的估计从未实测；**F15 的 0/2 是否仍是关闭条件，需要用户拍板**。
6. 验收矩阵仍为 partial 或未验的行：A01（官方票样与 production parser）、A15–A27（外部通道，正式关闭）、A28（真实模型的原始材料注入、多轮撤权、并发评测）、A29–A31（大规模查询计划）、A32–A34（员工亲自验收）、A35（正式凭据与对象 IAM）、A36–A38（生产停用、切换与网络灾难演练）。
7. 外部能力全部正式关闭：真实支付/ERP、税务查验与红字、法定归档（WORM、四性）、企微/飞书审批与外部通知；F5 没有跨已记账期间的更正写操作，核销与退回完成后差错只能追加异常。
8. 基础设施与安全边界：S3 版本备份未实现；真实 S3、异机灾备、生产 TLS、Linux 整套业务与生产负载未验；XML 解析只有 defusedxml、无操作系统级网络沙箱，生产没有官方解析 profile（真实 XML 会全部隔离）；F13/F14 不防恶意本机管理员、硬链接、挂载更换、掉电、残留临时文件、Windows，也不保证多文件原子轮换。
9. 代码缺口：通用发票 `finish_item_parsed` 的撤权单项隔离未开放；持久任务用量缓存释放时机（P3）；F3 补件构造偶发失败根因未定位；默认 Ruff 有 9 项 E501 与 1 项 ASYNC240 列为非阻断。

---

## 16. 全局未闭环清单

刷新自 [2026-11-22 历史缺口审计](superpowers/plans/2026-11-22-historical-plans-gap-audit.md)，核对日期 2026-11-28。

### A. 已规划但缺代码

| 编号 | 缺口 | 现状 | 归口 |
| --- | --- | --- | --- |
| A1 | `xuanpu-sdk-js` | 未变，`sdk/` 只有 Python | 开放生态期 |
| A2 | 租户删除、密钥轮换批量重加密、审计清理与归档；外部保管库（Vault / 云 KMS）；Kubernetes 部署编排 | 未变 | R8 运维 |
| A3 | 长期记忆向量后端配置化 | 部分：有 n-gram 混合召回，`memory_store` 与 Embedding 配置未接 | R8 3.2 |
| A4 | 多实例与 Responses 外部主存；单实例边界上的已知限制：PG 连接池取连接没有时限，业务包缓存不淘汰、大小写不敏感文件系统上目录可能碰撞 | 未变，只支持单实例；Forge、Transcript、插件已入 PG，前提有一部分 | R8 3.3 |
| A5 | 出网限制；HTTP 响应与 stdio 成功结果脱敏、JSON 参数按键脱敏；连接器 OAuth2 换令牌与私有 CA；同一业务包内连接器互信（能看到彼此环境与密钥）；连接器工作目录不备份、不清理；bubblewrap 无 seccomp/Landlock、不过滤 Unix 套接字；macOS 本机后端可读同用户进程参数、可连本机任意端口 | 未变。只有 browser-sandbox 做了 SSRF 防护；Google 通讯录自建了 OAuth2，通用连接器仍没有 | R8 3.2 |
| A6 | 带外部能力的评测环境策略（根因：评测如何获得员工身份，ADR 0011） | 未变，仍 `external_implementation_not_verified`；Forge L3 也绕开了 R4-C | R8 2.2 |
| A7 | 结果验收批次原生页 | 未变 | R8 2.2 |
| A8 | 知识删除后台清理 worker | 未变 | R8 3.2 |
| A9 | 统一 MCP 网关 | 未变 | R8 2.1 |
| A10 | RBAC、在线模型路由、三级配额 | 未开始 | R8 Phase 1 |
| A11 | Forge 草稿与门禁接口加管理员授权、L2 沙盒化、L3 行为评测、发布接入 R4 治理；发布节点吊销与回退的授权与顺序；Transcript 管理员读取收窄（三个入口）；内核进化人工审批 | 代码有，隔离与授权不达标（第 3 节第 1–3、5、7 条） | 管家进化线 |
| A12 | 外源事实分级、持久 `deadline_at`、编组模型综合、pgvector、document-skills 独立库、接力文件挂载、L2 插件发布层 | 未实现或部分实现 | 管家进化线 |
| A13 | 外部内容审计只记摘要（ADR 0011 决策 5） | 未实现，审计存原文（第 3 节第 6 条） | 隐私加固，可并入 R8 3.2 |
| A14 | 离职数据处置：个人空间冻结、保留期、移交、到期删除；持久任务与事项移交 | 未实现 | R8 运维或 R3-B 入转调离 |
| A15 | 调查取证通道（一人申请、另一人批准、限时只读、全程审计） | 未实现 | R8 Phase 1（RBAC） |
| A16 | 玄圃向飞书/企微出站同步离职与组织变更；员工手册与制度文件签收 | 未开始 | ADR 0014 后续分期（提醒计划所称领域 B、C），无工作线 |
| A17 | 员工 OAuth 授权连接（飞书云文档、日历、消息；Gmail）；写外部日历与约会议；跨来源搜索 | 未开始（ADR 0009 拍板，R3-A 只做了企微只读） | 无工作线 |
| A18 | SDK 与 CLI 覆盖 11-17 之后的领域（人物、市场、造匠与发布、插件、Transcript、账号、管家任务板）；CLI 没有管家命令（SDK 已有 `send_to_butler` 等） | 未做 | 开放生态期 |
| A19 | 插件、人物域、造匠、能力市场、Google 通讯录、业务结果统计的租户开关；插件状态按租户划分、卸载只由平台管理员执行；R2 开关空名单不再等于全部租户 | 未做（第 3 节第 4、8 条） | 统一发版前置 |
| A20 | 员工查看自己的审计记录 | 未做 | R8 Phase 1 |
| A21 | 可撤销的通用执行授权（绑定人员、资源、动作、金额、有效期） | 未立项（财务提出） | 平台缺口 |
| A22 | CI 覆盖：`scripts/` 进 ruff/mypy；桌面 cargo 测试进 CI；L0 迁移检查器进普通迁移 CI | 未做 | 工程 |

### B. 已实现，未上线或未完成真实验收

| 工作线 | 未闭环 |
| --- | --- |
| P1 飞书登录 | 真实自建应用与公网事件回调 |
| 自有账号 | 迁移 0026 未上生产 |
| R1 办公执行 | 生产 rootless 容器需单独开启 |
| R3 到人协作 | 真实双员工闭环 `deferred_by_user`；管理员目录预览 `not_checked` |
| R4 能力治理 | 重新冻结候选；镜像、生产迁移（需授权）、浏览器清单、PG 故障窗口 |
| R5 管家与极简入口 | 开启前须先上 R4-B～C；真人签收 `pending_user`；办公容器真实模型；跟进超时 |
| R6 管家常在线 | 部署；真实进程终止下的重跑；PG 与办公容器 |
| R7 小院 | 部署；真实浏览器端到端；写信任务 |
| 舞台皮肤、入口体验续作、人物与关系、长文档、ADR 0024–0027 全部能力 | 全部未上线，没有真实模型或浏览器验收记录 |
| 财务 F0–F15 | 扁平化回归修复；镜像；正式资料；F15 双旅程 0/2 |
| 桌面与 Docker | 原生完整验收、签名公证与分发；积压统一发版与 0026→0027 对账 |

### C. taifeng 内核对接口

内核子模块已从 `v2026.11.20.0` 附近（`6a17b82`）升到 `v2026.11.26.0`（子模块 `4259c4b`，玄圃提交 `3517f0b`）。

| 编号 | 现状 |
| --- | --- |
| #16 单 `skills_dir` | 未关闭：`add_dir` 不在 `taifeng.__all__`，平台没有使用 |
| #2、#17 会话日志与 skill 授权在实验层 | 未变 |
| #15 执行器不带归属 | 未变，按（租户、包、版本、用户）拆引擎池 |
| #18 `McpStdioClient` 读输出 64 KiB 行长上限 | 未变 |
| #19 `LocalWorkspaceFS` 契约差异 | 未变；Forge L2 本应走 DaemonWorkspace，实际是宿主子进程（A11） |
| #20、#22、#23 取消、用量、哨兵 | 未变，平台兜底保留 |
| #32 OTel 按事件附加属性 | 未变，`FanoutSink` 不在 `__all__` |
| `taifeng.plugin`（内核 ADR 0144/0145）与 `provide_backends` | 仍在实验层，R8 3.3 被阻塞 |
| 远端 MCP 404 重连 | 缺平台侧端到端回归 |
| 内核默认 `max_parallel_tool_calls=1` | 平台显式配置绕开 |
| 清理 | 2026.11.14.1 起已含 #18–#29 多项修复，「逐项核对后删除表项与绕开代码」一直没做；`taifeng-sandbox` 子模块仍跟踪分支 `ci/xuanpu-runtime-20261029`，未改回默认（ADR 0018） |

## 17. 建议的推进顺序

以下是本次汇总得出的**建议**，不是已批准的计划；涉及生产发布与预算的项需要用户授权。

1. **先收安全与隐私缺口**（第 3 节第 1–9 条）：造匠草稿与门禁接口加管理员授权、L2 改到断网沙盒、L3 接 R4-C、发布走 R4 治理；发布节点吊销加管理员授权、回退先验权再写账本；插件卸载只限平台管理员；Transcript 三个入口对管理员收窄；内核进化加人工审批；审计只记外部内容摘要；补齐租户开关；IM 拍板卡接审批、密钥入库。在此之前不对任何租户开放造匠与插件。
2. **恢复可构建与门禁全绿**：修复 `docker/deploy.sh` 与财务镜像、验收工具的扁平化回归；处理依赖 `../lumorax-catalog` 的测试（CI 检出或缺目录时 skip）。
3. **统一候选版本与生产发布**：重新冻结 R4 候选；把 R4-B～G、R6、R7、舞台皮肤、入口体验续作、人物与关系、长文档、ADR 0024–0027 合成一个候选；先做 0026→0027 改号对账，再停写备份、迁移 0026–0040，按开关逐租户灰度；开启 R5 依赖 R4-B～C 同批上线。需要用户授权 G1。
4. **拍板 ADR 0024–0027 并统一术语**：ADR 0025 与 0027 的 L2 含义不同（构造器还是插件层），造匠门禁又叫 L1/L2/L3，「plugin」一词与 R8 2.1 冲突；同时补齐自研组件的 ADR 0003 论证。
5. **R8 Phase 1**：RBAC → 在线模型路由与配额，迁移从 0041 起编号；取证通道与员工查看本人审计随 RBAC 一起设计。这是企业上线的前置。
6. **真人与真实环境验收积压**：R3 双员工闭环（R4 真人试点依赖它）、R5 真人签收与 n02 口径、P1 真实飞书、F15 是否仍为关闭条件与新预算。每项都需要用户决定或参与。
7. **清理文档债**（第 21 节）：让活文档与 ADR 状态回到「代表现状」。
8. 其余：R8 Phase 2–3、A12–A21、财务正式资料与外部通道。

## 18. 计划之间的重叠与冲突

1. **SOUL 与运行时/造匠**：互补，共用 M1–M4；FIFO 与强制插入、`event: plan`、工作记忆、接力文件传递两边都写了，以运行时计划与 ADR 0024 为准。
2. **ADR 0027 与 ADR 0025 的层级术语**：0025 的 L1/L2/L3 是匠人、构造器、内核；0027 的 L0–L3 是监护根、匠人包、插件层、内核。L1（匠人）、L3（内核）一致，**L2 不同**（构造器还是插件层）；造匠门禁本身又叫 L1/L2/L3（静态、单测、评测），三处同名。0027 是「演进并统合」，不取代 0025。
3. **微内核与 R8**：两份互不引用，方向不同（自进化与体验 vs 企业治理）。冲突两处：「plugin」（R8 指连接器资产，0027 指后端与 UI 插件）；迁移编号（R8 预留的 0033、0034 已被占用）。R8 3.3「迁到内核插件契约」在 taifeng 层，与玄圃 PluginHost 不在同一层，互不取代。
4. **R8、微内核与 ADR 0003**：自建模型路由（ADR 0003 选 LiteLLM Proxy）、自建 DLP、自研 browser-sandbox（ADR 0003 选 Playwright MCP）以及第 13 节列出的自研前端组件，都需要先写明现成方案为何不行。
5. **R8 企业共享知识库与 ADR 0009/0012**：后者否决了「平台建全局搜索索引」（权限同步代价高），R8 3.2 的向量加全文检索需要新 ADR 划清边界。
6. **原则 4 与管家自主写入**：管家对本人私域默认直接写入（`auto_execute_personal`），R5-C 原设计是「只出草稿、卡片确认」；已作为原则 4 的例外记录，但没有对应 ADR。
7. **工作站设计「不显示别的助理」与小院**：工作站设计否定过「显示别的部门的助理」（理由是多一层员工不需要理解的东西，交接是基础设施）和「每个岗位一个 agent」（理由是别让员工误以为丢给财务就完事）；R7 小院与舞台皮肤把匠人画成角色，展示的是本人请求下的派工过程，不是可选的「同事助理」，两者不冲突，但需在活文档写明。
8. **财务提醒与统一通知入口**：财务设计明确提醒只进财务库自己的 inbox、不进平台通知中心，与 AGENTS.md「通知采用统一入口」冲突，需要决定是否投影。
9. **匠人目录、个人助理 TODO 与 SOUL**：前两份是 SOUL M2–M4 的细化清单，状态以 SOUL 为准。
10. **R7 小院与舞台皮肤**：ADR 0028 是补充，小院原样成为 `builtin:courtyard`；ADR 0023「不改业务包规范」仍成立，业务包只能自带整个皮肤。
11. **历史缺口审计与 R8**：审计把缺代码的项全部归到 R8，但 R8 只做了 Phase 0 与 Phase 2 的一部分；11-22 之后新增的能力由本文第 16 节补入。

## 19. 已作废或被取代的提案

| 原提案 | 出处 | 取代者 |
| --- | --- | --- |
| 路线 P0–P11 / M0–M7 | 系统设计 | ADR 0014 后续分期（领域 A–D）→ R0–R4 → ADR 0017 R5–R7 → R8 |
| 平台只做通用的事、企业数据一律以外部为权威 | ADR 0009 | ADR 0014 玄圃企业核心 |
| 会话主存是节点本地文件 | ADR 0005 决策 5 | ADR 0011 决策 1 / P0；实际部署仍用本机主存 |
| P0「多实例无共享卷、可水平加节点」 | P0 设计 | R0 单实例；多实例转 R8 3.3 |
| 飞书是唯一身份源 | ADR 0007、P1 设计 | ADR 0019 自有账号，飞书、企微降为可选登录方式 |
| 管理员可读本租户全部会话正文 | P1 设计 8.1 | ADR 0011 决策 4，由 R0 落地 |
| 提醒到点跑一轮模型、必须经飞书提醒 | ADR 0012 决策 5 | ADR 0014 确定性通知，飞书可选 |
| 侧栏常驻提醒模块与手动新建 | 提醒设计 | 对话内按需显示加功能页兜底 |
| 统一 MCP 网关 | ADR 0006 | ADR 0013 `transport: remote` 直连；网关转 R8 2.1 |
| 适配包发布 PyPI、去掉同级源码源、三仓按序推送 | P0/P1 交接、10-07 快照 | ADR 0018 内核作为 git 子模块 |
| P2 能力包按岗位上架、多包合成一个助理 | 系统设计、ADR 0012 决策 2 | 先由每轮分流替代，再由 ADR 0017 匠人加 R4 能力目录取代 |
| 「助理只做分流」、工作站整屏 6 模块骨架 | ADR 0012 决策 1、工作站设计 | ADR 0017 管家—匠人与极简入口 |
| 工作站迭代中否定的六种形态：页签式工作台、先挑应用再对话、每岗位一个 agent、显示别的部门助理、日程待办常驻右侧、文件只按目录管 | 工作站设计 §10 | 不再采用（见第 18 节第 7 条） |
| P6 员工读飞书文档/日历/Gmail、预置连接模板包 | 系统设计、ADR 0009、0011 决策 8 | **部分取代**：R3-A 企业只读连接只做了企微；员工 OAuth 授权连接仍是 A17 |
| P7 在线编辑（WOPI 类编辑器） | 系统设计、ADR 0007、0012 决策 6 | 外部文档只存 HTTPS 引用，优先用飞书在线文档（AGENTS 企业核心定位） |
| P8 只读浏览与平台出口代理 | 系统设计 | 部分由 browser-sandbox 插件承接；平台出口代理未做，并入 A5 |
| P9 触发与动态 | ADR 0011 决策 3 | 提醒加主动业务加 R2 |
| P11 部门助理接交接 | 系统设计、ADR 0012 决策 4 | R3 到人协作（ADR 0016）；R3-D 的部门助理视图也未实现 |
| 上传走限时链接直传对象存储 | P0、工作站设计 | 未做，平台代收字节（单文件 20 MiB），未决定是否放弃 |
| 多包仓库布局、`packages/*/src` 路径与门禁命令 | 系统设计、R2–R4、R7、R8 计划 | 单一平台工程（AGENTS.md）；官方能力迁到独立仓 |
| 桌面包预置本机地址、等域名后重建 | 桌面计划 | 服务器地址由用户填写；ADR 0021 浏览器接力 |
| R3 部门优先、四人两部门试点 | R3 设计 | 到人优先补充，两名员工，部门路径可选 |
| R3 管理员允许时首次登录自动建成员 | R3 设计 §3.1 | 只接受预映射或本人显式链接；ADR 0019 |
| R3-A 真实令牌提前失效演练 | R3-A 计划 | 用户 2026-10-23 取消，记为排除项 |
| R2 独立消息队列/工作流引擎 | R2 设计备选 | 未采用；ADR 0016 再次否决 Temporal/Celery/BPMN |
| R4 候选迁移号 0021–0024 | R4 计划 | 被 R5 占用，R4 实际用 0028–0032 |
| R4-C 发布绑定安装当前配置、升级把安装打回 staged | R4-C 计划 | 发布固定配置快照，回退引用旧快照 |
| R4-C 持久租约评测 worker；R4-D 持久构建与清理 worker；R4-F 可重建聚合 | R4 计划 | 进程内评测、请求内同步删除、每次现算（清理 worker 仍是 A8） |
| R5-C 每员工一个长期会话 | R5-C 设计 | 每次输入新建一轮，带最近 6 条主对话；跨轮记忆由 ADR 0024 任务板承接 |
| R5-C 一轮 90 秒常量、同步答复 | R5-C 设计 | R6（ADR 0020）短回执与可延长时限 |
| R5-C 唤醒每 2 秒轮询 | R5-C 设计 | ADR 0024 事件驱动 `WakeBus`，对账只作兜底 |
| R5-C 管家写入只出草稿、卡片确认 | R5-C 设计 | 本人私域默认直接写入并可撤回（`auto_execute_personal`，原则 4 例外） |
| R5-E 旧页保留一个版本后删除 | R5-E 计划 | 干净路由（`993d223`），旧页成为常驻 `/workspace`（「更多」） |
| 财务 V1.0 原始规范 10 处要求（XML 唯一原件、72 小时自动作废、单一税率、哈希链即防篡改等） | V1 原始规范 | 财务总设计 §3 修订 |
| 财务「F0–F3 即完整首期」、F6 后首家外部供应商接入 | 财务总设计、F6 | F4–F15 增量拆分；2026-10-22 用户「不做支付，只记录流转」 |
| 财务归档直接绑定 S3 ObjectLock | F3 设计 | 通用档案 HTTP 接口 |
| F15 完整报销委派给子 Skill | F15 降耗设计 | 同日直接入口设计：根入口直接编排 |
| F15 两次完整通过后才提交 | F15 计划 | 2026-10-29 以「Skill 功能已实现」为范围合并；0/2 是否仍为关闭条件待用户定 |
| 财务设计草案包 0.1.0-design.1（34 个 operation） | finance-v1/pack | 发布包 0.16.0-f15（77 个 operation） |

## 20. 暂缓与以后再议

ADR 与设计里明确推迟、目前没有工作线承接的项：

| 项 | 出处 | 说明 |
| --- | --- | --- |
| 持久目标、外部 agent 作匠人、匠人再派工 | R5 设计「暂不做」 | 未启动 |
| 一轮中途在另一进程精确续跑 | ADR 0020「不采用」 | 现为中断后整轮重跑一次 |
| `xuanpu://` 深链免手动切回 | ADR 0021 后果 | 未做 |
| 纯内网部署补长连接进程（接飞书事件） | ADR 0010 后果 | 未做 |
| 转给管理员或上级审批 | ADR 0007 拍板 4 | R3 组织审批部分承接 |
| 跨系统长业务再评估工作流引擎 | ADR 0015 | 维持不引入 |
| 外部保管库（Vault / 云 KMS） | ADR 0005 决策 2 | 触发条件：首个要求接入的部署（并入 A2） |
| Kubernetes 部署编排 | ADR 0003 | 单实例阶段不做（并入 A2） |
| 像素精灵或 AI 生成形象；发布方声明形象 | R7 设计非目标、ADR 0023 后果 | 未做 |
| 皮肤市场与评分 | 舞台皮肤设计非目标 | 未做 |
| Tauri 2 原生通知与受控本机目录桥 | 运行时计划 M4 | 待评估 |
| 语音、远程桌面、复杂网页自动操作、代码导航 | 能力规划 | 定为后续能力包 |

## 21. 文档债

这些不一致违反「活文档永远代表现状」，按 AGENTS.md 应在下次相关改动时一并修正：

- **缺活文档**：PluginHost、L0 监护根、Forge 与发布节点、能力市场、IM 外推、browser-sandbox、长文档与自动归类都没有独立的 `docs/architecture/` 文档，只零散写进 `butler.md`、`http-api.md`；`architecture/README.md` 总览也没有收录。
- [architecture/README.md](architecture/README.md) 总览没有提到 ADR 0023–0028 的任何能力。
- [architecture/butler.md](architecture/butler.md) 写管家真实模型回归「未执行」，实际 11-16、11-17 已跑 22 条；SOUL 计划里「尚未跑出基线」同样过时。
- [architecture/minimal-entry.md](architecture/minimal-entry.md) 仍写「各模块在对话内查看与确认需要真实模型，未执行」，实际 2026-11-17 已完成（13/13、12/13）。
- [architecture/work-tasks.md](architecture/work-tasks.md) 的 R2-A 段仍写定时、事件触发「尚未实现」，R2-B 段仍写员工确认入口「属于后续 R2-C」。
- [architecture/package-spec.md](architecture/package-spec.md) 没有记录 `model.webSearch`。
- [guides/wecom-connections.md](guides/wecom-connections.md) 仍写通讯录同步属于「后续 R3-B」。
- [guides/operations.md](guides/operations.md) 沿用了代码里不存在的开关名 `business_outcomes`、`artisan_groups`（配置 `extra="forbid"`，照写会启动失败）。
- [architecture/kernel-seam-backlog.md](architecture/kernel-seam-backlog.md) 页首内核版本仍是 2026.11.14.1。
- **ADR 状态**：0016 仍是「候选实现」，0017 仍是「候选实现，生产验收尚未完成」，0020 仍是「实施中」；0024–0026 在[索引](decisions/README.md)里是「Accepted；已实现」，文件头却是「Proposed（待实施）」，0025 的「已实现」也与造匠门禁不达标矛盾；0027 文件头 Proposed；索引缺 0016、0027 两行。
- [原型索引](superpowers/specs/prototypes/README.md) 仍写控制中心「方向还在确认、未定稿」。
- [微内核规范](superpowers/specs/2026-11-27-self-evolving-microkernel-architecture.md) 链接指向旧绝对路径，并引用不存在的 `forge/ledger.py`（实际是 `releases.py`）。
- R7 设计与提交 `bea4efb` 把旁白 ADR 写成 0022，实际是 0023。
- 财务：旧验收记录命令仍写 `packages/*`；`finance/api.py`、`finance/README.md` 标题仍是「F0–F14」；[缺口台账](guides/finance-gap-register.md) 开头仍写「核对 F0–F6 范围」，F15 仍是「208/240、余 32」（实际 218/240、余 22）；`finance/README.md` 写人工页面保持 2026.10.23.1，而统一工程版本已是 2026.11.22.0，两者关系没有说明；`build_image.py` 镜像标签仍硬编码 2026.10.23.5。
- [examples/README.md](../examples/README.md) 没列 doc-analyst、finance、finance-internal-records、office-assistant、shared-reader、wecom-readonly。
- 各计划复选框普遍未更新（R3-B/E、R4、匠人目录、个人助理 TODO、SOUL）；进度以本文为准，不再回填。
- 超过 800 行的文件：`runtime/sessions.py`、`people/importer.py`、`courtyard-scene.js`、`courtyard-stage.js`、`people.js`、`people-graph.js`、`contacts-drawer.js`。

## 22. 维护本文

- **新提案**仍写在 `docs/superpowers/specs/`，实施计划写在 `docs/superpowers/plans/`；同一次提交里在本文对应章节加一条（或一行），状态写「未开始」。**没有计划文档就直接合入的工作**，也要在本文登记一行（第 12、13 节的「入口体验续作」「人物与关系」「长文档」就是补登的例子）。
- **状态变化**（合入、发布、验收、取代）只改本文与 `docs/architecture/`，不再回填旧计划的复选框。
- **状态必须有出处**：验收记录、发布版本、迁移号或代码路径；没有证据就不写「已上线」。
- **取代关系**写进第 19 节，推迟的写进第 20 节；推翻已定决策另写 ADR，标 `Supersedes #NNNN`。
- 代码里没有 TODO/FIXME 标记，规划性缺口以运行期报错（如「暂不支持」「尚未启用」）出现，只能靠本文与活文档追踪。
- 测试 `tests/cli/test_examples_and_docs.py::test_roadmap_covers_every_plan_and_spec` 保证 `docs/superpowers/specs/`、`docs/superpowers/plans/` 顶层每份文档都在本文里有链接；子目录 `finance-v1/`、`prototypes/` 由第 12、15 节人工维护。
