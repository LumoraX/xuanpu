# 决策记录（ADR）

这里只放**现行**的决策，全部以[产品目标](../product.md)为依据，工程上的展开见[目标架构](../target-architecture.md)。

- 推翻或修订一条决策时，直接改写它，或者新写一条并删除旧的；在下面的「旧编号去向」表里登记。历史在 git 里。
- 和产品目标冲突的决策不能保留。

## 现行决策

| 编号 | 标题 |
| --- | --- |
| [0029](0029-personal-butler-positioning.md) | 产品定位：玄圃是属于一个人的管家 |
| [0030](0030-owner-compartments-and-accounts.md) | 主人、隔间与账号：隔离的根是主人 |
| [0031](0031-server-and-clients.md) | 部署形态：服务端加客户端，Web 先行 |
| [0032](0032-organization-seats-and-federation.md) | 组织玄圃、席位与互联 |
| [0033](0033-kernel-contexts-and-engineering.md) | 内核、限界上下文与工程基线 |
| [0034](0034-unified-plugins.md) | 插件：一种清单，按隔离级别运行 |
| [0035](0035-gates-labels-and-records.md) | 闸门、数据标签与留痕 |
| [0036](0036-butler-cognitive-loop.md) | 管家：认知回路、委托与素养评测 |
| [0037](0037-memory-ledger.md) | 记忆账本与事实分级 |
| [0038](0038-self-evolution.md) | 自进化：三条回路与不可变的裁判 |
| [0039](0039-four-surfaces-and-stage.md) | 界面：四样画面、概览即看板、舞台皮肤 |

## 旧编号去向

0001 至 0028 已于 2026-11-29 删除。代码注释与旧记录里还会看到这些编号，按下表找现在的依据：

| 旧编号 | 旧标题 | 现在看 |
| --- | --- | --- |
| 0001 | 定位与分层 | 定位见 [0029](0029-personal-butler-positioning.md)；分层见 [0033](0033-kernel-contexts-and-engineering.md) |
| 0002 | 业务扩展只走进程外 | [0034](0034-unified-plugins.md) |
| 0003 | 成熟组件采用不自研 | [0033](0033-kernel-contexts-and-engineering.md) |
| 0004 | 四平面与效应闸门 | 闸门见 [0035](0035-gates-labels-and-records.md)；分层见 [0033](0033-kernel-contexts-and-engineering.md)；无状态节点见 [0031](0031-server-and-clients.md) |
| 0005 | 第一版的取舍 | 密钥见 [0035](0035-gates-labels-and-records.md)；租约与存储见 [0031](0031-server-and-clients.md)；事件订阅与契约测试见 [0033](0033-kernel-contexts-and-engineering.md) |
| 0006 | MCP 网关的评估 | 不采用网关，见 [0034](0034-unified-plugins.md) |
| 0007 | 企业版产品形态 | 废止，见 [0029](0029-personal-butler-positioning.md) |
| 0008 | 声明式 HTTP 连接器 | [0034](0034-unified-plugins.md) |
| 0009 | 平台保持小核 | 定位与边界见 [0029](0029-personal-butler-positioning.md)；对象存储见 [0031](0031-server-and-clients.md)；不建外部全文索引见 [0037](0037-memory-ledger.md) |
| 0010 | 用户身份与飞书登录 | [0030](0030-owner-compartments-and-accounts.md)；离职等企业事件见 [0032](0032-organization-seats-and-federation.md) |
| 0011 | 整体设计九件事 | 内容可见性见 [0030](0030-owner-compartments-and-accounts.md)；外部内容标记与留痕见 [0035](0035-gates-labels-and-records.md)；持久触发见 [0033](0033-kernel-contexts-and-engineering.md) |
| 0012 | 个人工作站 | 一人一个管家见 [0036](0036-butler-cognitive-loop.md)；部门助理改为席位，见 [0032](0032-organization-seats-and-federation.md)；界面见 [0039](0039-four-surfaces-and-stage.md) |
| 0013 | 连接器沙盒与远端 MCP | [0034](0034-unified-plugins.md) |
| 0014 | 企业核心与持久提醒 | 企业核心定位废止，见 [0029](0029-personal-butler-positioning.md)；持久提醒见 [0033](0033-kernel-contexts-and-engineering.md)；实时与通知见 [0031](0031-server-and-clients.md) |
| 0015 | 主动业务助理 | [0036](0036-butler-cognitive-loop.md) |
| 0016 | 组织与跨员工协调 | [0032](0032-organization-seats-and-federation.md) |
| 0017 | 管家与匠人编排 | [0036](0036-butler-cognitive-loop.md)；执行追踪见 [0035](0035-gates-labels-and-records.md) |
| 0018 | 内核以 git submodule 纳入 | [0033](0033-kernel-contexts-and-engineering.md) |
| 0019 | 玄圃自有账号 | [0030](0030-owner-compartments-and-accounts.md) |
| 0020 | 管家常在线 | [0036](0036-butler-cognitive-loop.md) |
| 0021 | 桌面客户端经浏览器接力登录 | [0030](0030-owner-compartments-and-accounts.md) |
| 0022 | 显示名 | [0034](0034-unified-plugins.md) |
| 0023 | 执行旁白与小院 | 旁白见 [0035](0035-gates-labels-and-records.md)；小院见 [0039](0039-four-surfaces-and-stage.md) |
| 0024 | 事件驱动唤醒与任务板 | [0036](0036-butler-cognitive-loop.md) |
| 0025 | 造匠与不可变发布 | [0038](0038-self-evolution.md) |
| 0026 | 本地 Transcript 与跨节点排查 | [0035](0035-gates-labels-and-records.md) |
| 0027 | 自进化微内核与插件架构 | 插件见 [0034](0034-unified-plugins.md)；进化见 [0038](0038-self-evolution.md) |
| 0028 | 舞台皮肤插槽 | [0039](0039-four-surfaces-and-stage.md) |
