# 决策记录（ADR）

只增不改；要推翻旧决策，写新 ADR 并标 `Supersedes #NNNN`。旧 ADR 的正文不动，被取代、修订的部分在下表的状态一栏注明。

| 编号 | 标题 | 状态 |
| --- | --- | --- |
| [0001](0001-positioning-and-layering.md) | 定位与分层 —— 业务方只管业务，平台是 taifeng 之上的发行版 | Accepted |
| [0002](0002-out-of-process-extensions-only.md) | 业务扩展只走进程外 —— 平台进程内不加载业务方代码 | Accepted（决策 2、3 由 0008 修订；决策 2 的「经 MCP 网关接入」由 0013 修订） |
| [0003](0003-adopt-mature-components.md) | 成熟组件采用不自研 | Accepted |
| [0004](0004-planes-and-effect-gates.md) | 平台按「四平面 + 效应闸门」组织，不照搬「CPU + 外设」 | Accepted |
| [0005](0005-first-release-scope.md) | 第一版的取舍 —— 连接器先内置、密钥先自管、会话靠租约单写 | Accepted（决策 5 被 0011 决策 1 取代；决策 1 由 0013 补充，后果第 1 条被 0013 取代） |
| [0006](0006-mcp-gateway-evaluation.md) | MCP 网关的评估 —— 远端连接器经 IBM ContextForge 接入，平台自己的闸门保留 | Proposed（暂缓，见 0007 拍板结果；远端 MCP 先直连，见 0013） |
| [0007](0007-workbench-enterprise-apps-and-personal-space.md) | 企业版产品形态 —— 员工工作台、企业应用、个人空间（参照 open-dots） | Accepted（决策 3–6 与拆分顺序由 0009 修订；拍板结果第 5 项由 0011 决策 9 收窄，「对内核的依赖」一节以 0011 决策 1 为准；决策 1 的「工作台」、决策 3 的员工视角、决策 7 的页面骨架被 0012 取代） |
| [0008](0008-declarative-http-connectors.md) | 声明式 HTTP 连接器 —— 用 OpenAPI 文档把外部接口接成工具（修订 0002） | Accepted |
| [0009](0009-small-core-connect-everything.md) | 平台保持小核 —— 企业数据一律接入、自有文件走对象存储、垂直业务各自独立（修订 0007） | Accepted |
| [0010](0010-user-identity-feishu-login.md) | 用户身份 —— 飞书登录、服务端登录会话、离职事件走回调 | Accepted |
| [0011](0011-system-design-decisions.md) | 整体设计定下的九件事 —— 底座先无状态、员工内容管理员默认不可见、新增触发与个人 skill | Accepted |
| [0012](0012-personal-workstation.md) | 员工端是个人工作站 —— 一人一个助理、事项、四种待办、部门助理透明 | Accepted |
| [0013](0013-connector-sandbox-and-remote-mcp.md) | 连接器进沙盒、远端 MCP 直连 —— stdio 连接器在单独的连接器沙盒里运行，`transport: remote` 不等网关 | Accepted |
| [0014](0014-enterprise-core-and-durable-reminders.md) | 玄圃企业核心、持久提醒与渠道分离 | Accepted（修订0009决策1/3与0012决策5，旧文保留历史） |
| [0015](0015-proactive-business-assistant.md) | 主动业务理解与持久规则分离 | Accepted（补充0014，纯提醒继续独立于模型） |
| [0017](0017-butler-artisan-orchestration.md) | 管家—匠人编排、执行追踪与极简入口 | R5 候选实现，生产验收尚未完成（修订 0012 决策 1 的「助理只做分流」） |
| [0018](0018-kernel-as-git-submodules.md) | 内核与适配包以 git submodule 纳入 —— taifeng、taifeng-sandbox、taifeng-stores 放在 external/ | Accepted |
| [0019](0019-native-accounts.md) | 玄圃自有账号 —— 用户名口令登录，外部平台降为可选登录方式 | Accepted（取代 0007「平台不自建账号密码体系」一条） |
| [0020](0020-butler-always-online.md) | 管家常在线 —— 回执与一轮解耦、时限与预算随任务伸缩 | Accepted（R6 实施中；修订 0017 决策 1 的实现方式） |
| [0021](0021-desktop-browser-handoff-login.md) | 桌面客户端经浏览器接力完成飞书登录 —— 等待页轮询，不用深链、不开本地端口 | Accepted |
| [0022](0022-display-names.md) | 匠人、skill 与工具各有给员工看的名字 | Accepted |
| [0023](0023-execution-story.md) | 执行旁白与小院 —— 匠人动手前说的那句话进 trace，进展卡换成小院 | Accepted（修订 0017 决策 5「span 不含正文」一处） |
| [0024](0024-event-driven-wakeup-and-task-board.md) | 事件驱动唤醒、跨轮任务板与同会话顺序执行 | Accepted（修订 0020 决策 1 的同会话并发语义，补充 0017 唤醒与跨轮状态机制；已实现） |
| [0025](0025-artisan-forge-and-versioned-releases.md) | 管家造匠、三层修改边界与 L1/L2/L3 不可变发布节点 | Accepted（细化补充 0017 决策 4/9：沙盒造匠、控制面强类型代码 Tool、三层版本化发版与回退；已实现） |
| [0026](0026-local-transcript-and-cross-node-diagnosis.md) | 本地双层 Transcript 完整保留与跨节点透明检索 | Accepted（补充 0017 决策 5 与 0023，提供脱敏本地现场留存、跨节点热读/冷归档与自排查底座；已实现） |
| [0028](0028-stage-skin-slot.md) | 舞台皮肤 —— 「管家和匠人在做什么」的画法是插件，普通视图与天眼由本人切换 | Accepted（补充 0023 决策 5 与 0027 的前端插槽；已实现） |
