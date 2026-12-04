# 使用手册

> 这里是「怎么用」；「怎么设计的」见 [../architecture/](../architecture/README.md)，「为什么这么定」见 [../decisions/](../decisions/README.md)。
> 手册描述的是当前版本的行为，随实现一起更新。
>
> 当前版本仍以租户为根：账号由管理员开通，员工经企业进入。产品要做成的样子（属于一个人的管家，企业是另一个玄圃）见[产品目标](../product.md)，差距见[产品差距](../product-gap.md)。

按你的角色挑着看：

| 你是谁 | 要做什么 | 看哪篇 |
| --- | --- | --- |
| 第一次接触 | 在自己机器上把平台跑起来，走通一次带审批的对话 | [快速上手](quickstart.md) |
| 业务方 | 把一个业务场景写成业务包：skill、外部接口（HTTP、MCP、远端 MCP）、脚本、审批强度、评测 | [编写业务包](writing-packages.md) |
| 应用开发者 | 在自己的系统里调用平台：建会话、收事件流、处理审批、停止生成、断线补齐 | [应用接入](integrating.md) |
| 平台管理员 / 租户管理员 | 开通玄圃账号、第一名管理员、设置链接、用户名口令登录与改口令 | [玄圃账号](accounts.md) |
| 租户管理员 / 应用开发者 | 飞书自建应用、登录、离职事件、通讯录权限与首位管理员 | [接入飞书登录](feishu-login.md) |
| 平台管理员 / 运维 | 部署、配置、多实例、密钥轮换、备份、升级、监控与排障、安全须知 | [部署与运维](operations.md) |
| 平台管理员 / 试用者 | 在一台 Mac 上用真实模型、Postgres 和飞书登录持续试用（需要 Docker） | [本机开箱](local-trial.md) |
| 个人 / 自托管者 | 在自己的 Mac 或 Linux 上一条命令装好、开机自启、备份、找回口令，不要 Postgres 与 Docker | [自托管](selfhost.md) |
| 平台管理员 / 运维 | 构建镜像、在 Linux 服务器上用 Docker Compose 部署单实例 | [Docker 部署](docker-deployment.md) |
| 平台管理员 / 运维 | 在 Google Cloud 上开一台测试服务器：开通、部署、每晚备份、恢复演练（命令尚未在真实项目上执行） | [测试服务器部署](test-server.md) |
| 平台管理员 / 运维 | 备齐 Google 与飞书的应用验证材料：范围分类、品牌验证、上线状态、CASA、飞书两条路、自托管登记 | [应用验证](app-verification.md) |
| 员工 / 平台管理员 | 安装 macOS 桌面客户端，或自己构建安装包 | [桌面客户端](desktop-client.md) |
| 员工 / 应用开发者 | 交办会议与表格、确认行动项、下载成果和补读进展 | [办公交办](work-tasks.md) |
| 员工 / 试点管理员 | 对管家说话、看匠人交付、回答匠人的问题、停止派工 | [管家](butler.md) |
| 平台管理员 | 为企业开启极简入口（概览、对话、提示、输入），「更多」保留功能页 | [极简入口](minimal-entry.md) |
| 业务方 / 前端开发者 | 随业务包发布自己的舞台皮肤：换一种画法看管家和匠人在做什么 | [写一个舞台皮肤](writing-stage-skins.md) |
| 员工 / 试点管理员 | 直接邀请同事共享资料、交接、审批、交付与独立签收，部门可选 | [共享资料与到人协作](shared-matters.md) |
| 租户管理员 / 交付方 | 登记交付说明、预检权限并保存待发布配置 | [能力登记与安装](capability-delivery.md) |
| 主人 | 页面关了也在电脑、手机上收到要紧的事：打开浏览器推送（含 iPhone 添加到主屏幕的步骤） | [浏览器推送](web-push.md) |
| 主人 / 自托管的人 | 连上自己的 Google、飞书，选以哪家为准，开关联网搜索；自托管时在 Google Cloud 与飞书开放平台登记应用 | [连接](connections.md) |
| 安全 / 合规 | 审计里有什么、没有什么，怎么查、怎么导出，用量怎么算 | [审计与用量](audit-and-usage.md) |
| 开发者 | 跑测试：各个标记的含义、本机与 CI 怎么跑、财务为什么默认不跑 | [测试](testing.md) |
| 开发者 / 产品负责人 | 跑管家的素养评测：五个度量、三个适配器、每晚的真实模型评测、写新场景 | [素养评测](evals.md) |

参考资料（查字段、查接口时用）：

| 资料 | 内容 |
| --- | --- |
| [业务包规范](../architecture/package-spec.md) | 清单 `xuanpu.yaml` 的全部字段与规则 |
| [HTTP 接口](../architecture/http-api.md) | 全部接口、错误码、事件流格式 |
| [命令行](../../cli/README.md) | `xuanpu` 各子命令与退出码 |
| [Python 客户端](../../sdk/README.md) | `XuanpuClient` 的全部方法 |
| [控制台](../../web/README.md) | 网页界面能做什么 |
| [examples/](../../examples/) | 样例业务包 `support-desk`、样例工单接口、两份配置 |

员工使用主动跟进见[主动业务助理](proactive-assistant.md)。

- [2026-10-20 主动业务助理发布验收](releases/2026-10-20-proactive-business.md)

- [2026-10-21 R1办公交付验收](releases/2026-10-21-r1-acceptance.md)

- [2026-10-21 R1生产部署与验收](releases/2026-10-21-r1-production.md)

- [2026-10-24 R3到人协作灰度与分层验收](releases/2026-10-24-r3-acceptance.md)

- [2026-10-25 R4-A目录与安装本地验收](releases/2026-10-25-r4a-acceptance.md)

发票与报销内部试用见[F15真实模型验收指南](finance-f15.md)、[公司制度和人员资料缺项](finance-company-readiness.md)及[当轮验收记录](releases/2026-10-23-finance-f15-acceptance.md)。
