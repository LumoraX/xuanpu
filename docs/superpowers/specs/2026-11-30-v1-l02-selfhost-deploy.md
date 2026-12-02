# L2 单人存储与部署

> 属于[第一个版本总设计稿](2026-11-30-v1-program.md)的第 1 波。依据：[产品目标](../../product.md)第 6 节、[目标架构第 2、8 节](../../target-architecture.md)、[ADR 0031](../../decisions/0031-server-and-clients.md)、[ADR 0033](../../decisions/0033-kernel-contexts-and-engineering.md) 第 8–10 条、[ADR 0034](../../decisions/0034-unified-plugins.md) 第 10 条、[规划总览](../../roadmap.md)第 1 节第 10、13 条、[W0b 契约](2026-11-30-w0-contracts.md)。日期 2026-11-30。
>
> 本线让玄圃不靠 Postgres 与 Docker 就能在一个人的机器上跑起来，并且能发版、能上海外的测试服务器。W0b 已经给新的文档存储与事件日志做了 SQLite 实现；本线补旧控制面的 SQLite、一条命令自托管、测试服务器、发版修复、许可证与 Google 应用验证的准备。

## 1. 产品依据

- 「**服务端有两种用法**：玄圃的云服务（先在海外的云上跑一台测试用的服务器，Google Cloud 或 AWS；国内的以后再说）；或者自托管，装在自己的服务器、云主机或自己的电脑上。装在自己电脑上时，电脑合上就停，再打开接着办，不丢东西。」（第 6 节）
- 「怎么算好了：十位早期用户连续两周每天在用；五个度量有了基线；没有发现、也没有人报告安全事故；自托管一条命令、十分钟内跑起来（不含连接账号）。」（第 6 节）
- 「**许可**：源码开放，Apache 2.0 加两条附加条款，做法参照 Dify。一，不能去掉或改动玄圃的标识与商标。二，未经许可，不能拿玄圃给不相干的人开云服务。自己用、给家人用、给自己的组织和成员用都不受限，包括商用。」（第 6 节）
- 「**持续运行** | 到点的事、等来的事、该跟进的事，主人不在时接着推进；关页、断网、重启都不丢」（第 2 节）
- 「**连什么由主人定。** ……主人自己连、自己断，玄圃这边不需要先有谁批准；对方平台或公司的管理员可能要批准。」（第 3 节）
- 规划总览第 3 节：「要提前办的：Google 的应用验证。没验证的应用只能有 100 个测试用户，授权 7 天就过期，会让「说一次就不会丢」落空。」

## 2. 范围

**做**

1. 旧控制面 `ControlPlaneStore` 的 SQLite 实现（第 5.1 节），自托管不再需要 Postgres。
2. 一条命令自托管：`xuanpu up`，十分钟内从一台干净的机器到能注册、能用（不含连接账号）。
3. 海外测试服务器：默认 Google Cloud，一台虚拟机，Postgres，一键部署、每晚备份、能恢复。
4. 能发版：修 `docker/deploy.sh` 与财务镜像对已删除的 `packages/` 的引用（规划总览第 1 节第 10 条，测试部分归 W0a）；生产迁移 0026 对账（第 13 条）。
5. `LICENSE` 改为 Apache 2.0 加两条附加条款，新建 `NOTICE`；条款文字标明「待律师审」。
6. Google 应用验证的准备：范围清单、品牌验证材料、上线状态的选择；同时列出飞书应用的准备。

**不做**

- 新的文档存储、事件日志、全文索引的 SQLite 实现（W0b 已做）；按集合编号的迁移执行器（W0b）。
- 把旧控制面的 21 个子存储逐个改写成 SQLite（第 5.1 节说明为什么不做）；它们随各上下文迁到文档存储后自然退场。
- 多实例、读写分离、国内云、AWS 部署（产品目标第 8 节、ADR 0031 第 9 条）。
- 自托管的 Windows 原生支持（第 7 节第 4 问）。
- 浏览器推送、邮件发送服务本身（L11）；沙盒镜像的内容（L9 请求 5 转来的依赖与字体，本线只在镜像构建里加上，见第 5.4 节）。

## 3. 消费的契约

| 契约 | 文件 | 测试时用 |
| --- | --- | --- |
| SQLite 文档存储、事件日志、`TextIndex` | `server/kernel/storage/sqlite/documents.py`（W0b） | 真实现 |
| 按集合的迁移执行器与台账 | `server/kernel/storage/migrations/`（W0b） | 真实现 |
| 旧 `ControlPlaneStore` 协议与契约测试 | `server/kernel/storage/controlplane/store.py`；`tests/server/test_controlplane_contract.py` | 内存版对照 |
| `Composer`、配置分段、开关 `product_v1.enabled` | `server/composition/__init__.py`、`server/kernel/config_sections/` | — |
| `OwnerBootstrap`（打设置链接，L1 第 8 节请求 8） | `server/kernel/owner/ports.py` | 假版 |

## 4. 产出

- **端口**：`SqliteControlPlane`，实现现有 `ControlPlaneStore` 协议；外加 L1 请求 6 的 `erase_tenant` 的 SQLite 版。
- **事件、命令与表单、HTTP 接口**：无。本线不产生主人数据，W0b 第 9 节表里没有本线的接口。
- **命令行**：`xuanpu up`（`cli/commands/up.py`）。
- **部署物**：`deploy/install.sh`、`deploy/gcp/`、`deploy/prod/preflight_0026.py`、修好的 `docker/deploy.sh` 与 `docker/finance/`、`LICENSE`、`NOTICE`、`deploy/legal/`（隐私政策与服务条款草稿）。
- **Exportable**：无。

## 5. 设计

### 5.1 旧控制面的 SQLite 实现

现状：`ControlPlaneStore`（`server/kernel/storage/controlplane/store.py`）有 30 个方法与 21 个子存储属性。`InMemoryControlPlane`（`memory.py`，423 行）与 `PostgresControlPlane`（`postgres.py`，608 行，另有 `postgres_audit.py`、`postgres_receipts.py`）各自在构造时拼出 21 个子存储；其中 17 个的实现放在 `server/contexts/**`（如 `contexts/agenda/workspace/postgres.py`、`contexts/memory/people/postgres.py`），Postgres 一侧合计约 7,600 行 asyncpg 代码。

做法分两层：

| 层 | 内容 | SQLite 下怎么办 |
| --- | --- | --- |
| A：内核自己的部分 | 租户与 API key（8 个方法）、业务包（5）、密钥（4）、会话与租约（8）、用量（3）、留痕（2）；子存储 `operation_receipts`（`kernel/gate`）、`trace_store`、`transcript_store`（`kernel/telemetry`）、`plugin_collection_store`（`kernel/plugins`） | 本线写真的 SQLite 实现：`controlplane/sqlite.py`（主类）、`sqlite_tables.py`（租户、key、包、密钥、会话）、`sqlite_audit.py`（用量与留痕）、`sqlite_kernel_subs.py`（四个内核子存储） |
| B：上下文的子存储 | `coordination`、`connection`、`workspace`、`reminder`、`memory`、`context`、`knowledge`、`people`、`google_contacts`、`binding`、`dispatch`、`wake`、`group`、`group_message`、`task_board`、`trace_artifact`、`release` 共 17 个 | 用现有的内存实现，启动时打一行警告列出它们「不跨重启」；不写 SQLite |

为什么 B 层不写：它们是旧 `/v1` 功能的存储，第一版的新路径一律存进 W0b 的文档存储（总设计稿第 3 节第 3 条）；在内核里给它们写 SQLite 实现要新增 `kernel` 对 `contexts` 的依赖，违背 `AGENTS.md`；它们本来就要随各上下文拆走（目标架构第 11.2 节）。为了不让 B 层悄悄丢数据，SQLite 模式加三道约束：

1. 旧的按租户名单开的功能（`butler`、`knowledge`、`connections`、`organization`、`shared_matters`、`handoffs`、`approvals`、`capability_delivery`、`durable_execution`、`task_triggers`、`task_activity`、`google_contacts`）在 SQLite 模式下任何一项打开，启动直接失败并说出是哪一项。
2. SQLite 模式不提供旧 `/v1` 登录（L1 第 5.7 节），旧路由没有人能以员工身份调到。
3. 验收第 3 条：第一版端到端流程跑完，B 层子存储一次都没被调用。

实现要点：

- 用 `aiosqlite`（W0b 已加依赖），开 WAL、`busy_timeout=5000`、`foreign_keys=ON`；写操作经一把进程内锁串行（SQLite 只有一个写者），读不加锁。连接与这些设置放在 `server/kernel/storage/sqlite/connection.py`，与 W0b 的文档存储共用同一个库文件 `<data_dir>/xuanpu.db`，一份文件备份全部。
- `acquire_lease`、`add_usage` 用 `BEGIN IMMEDIATE` 保证原子；留痕按 `(stream, seq)` 去重，与 Postgres 版相同。
- 表结构单独放在迁移集合 `selfhost`（第 8 节请求 2）：`0001_controlplane_core.sqlite.sql`，只建 A 层的表，列与 `controlplane` 集合的 Postgres 表逐列对应（`JSONB`→`TEXT`，`BYTEA`→`BLOB`，`TIMESTAMPTZ`/`DOUBLE PRECISION`→`REAL`）。
- 在 `tests/server/test_controlplane_contract.py` 的参数里加 `sqlite`（第 8 节请求 3）；B 层的用例在 SQLite 参数下跳过并写明原因。

### 5.2 `xuanpu up`

```
xuanpu up [--data-dir 路径] [--host 127.0.0.1] [--port 8420] [--public-url URL]
          [--service] [--check] [--reset-password 邮箱]
```

| 步骤 | 做什么 |
| --- | --- |
| 1 检查 | Python ≥ 3.12；`sqlite3` 带 FTS5；Linux 上有 `bwrap`（本机沙盒，L9 的匠人要用），macOS 用 seatbelt；端口空闲。缺什么说什么、怎么装，不往下走 |
| 2 首次初始化 | 数据目录默认 `~/.xuanpu`（权限 0700）；生成主密钥与根凭据（根凭据只存摘要，明文写进 `<data_dir>/root.key`，0600）；写 `config.yaml`：控制面 `sqlite`、文档存储 `sqlite`、对象存储 `local`、沙盒 `local`、`v1.enabled=true`、`v1.l01.signup=closed` |
| 3 迁移 | 按集合把全部 SQLite 迁移跑到最新 |
| 4 启动 | 前台跑服务；打印地址；还没有主人时经 `OwnerBootstrap.setup_link()` 打印首位主人的设置链接；打印「装在自己电脑上时，电脑合上就停，再打开接着办」 |

- `--service`：装成开机自启（macOS 用 launchd 用户代理，Linux 用 `systemd --user`），重启电脑后接着办。
- `--reset-password`：本机找回口令，打出一条重置链接（L1 第 7 节第 8 问）。
- 数据目录以 `--data-dir` 为准：目录搬过或从备份拷来，`config.yaml` 里的 `data_dir` 与库路径还指着原目录时改写到给定目录（打印一行），不重新初始化。
- 配置类错误（半截初始化、打开了旧功能、缺端口）与检查没过一样以 3 退出，服务管理器不空转重启。
- 模型密钥不在命令行里填，首次登录后在界面里填（L10）。
- 安装一条命令：`curl -fsSL https://github.com/LumoraX/xuanpu/releases/latest/download/install.sh | sh`。`deploy/install.sh` 没有 `uv` 就用官方安装器装上，再从同一个 Release 的轮子（`xuanpu` 加 `taifeng`、`taifeng-sandbox`、`taifeng-stores`，后三者不在 PyPI）`uv tool install`，最后执行 `xuanpu up`。另给一条 Docker 用法（可选，不要求）：`docker run -p 8420:8420 -v xuanpu:/data <镜像> up --data-dir /data --host 0.0.0.0`。

### 5.3 海外测试服务器（Google Cloud）

| 项 | 选择 |
| --- | --- |
| 计算 | 一台 `e2-standard-2` 虚拟机，Debian 12，区域默认 `asia-east1`（第 7 节第 1 问） |
| 组成 | 沿用 `docker/compose.yml`：平台镜像、`postgres:16-bookworm`、迁移任务；前面加 Caddy 自动签 TLS；L9 的办公执行按 `docker/install_office_executor.py` 装 rootless Docker |
| 存储 | 数据库与 `data_dir` 在持久盘上（云平台默认静态加密）；对象存储第一版用本地盘 |
| 密钥 | 主密钥、根凭据摘要、Google 与飞书的客户端密钥、SMTP 凭据放 Secret Manager，开机由 systemd 单元渲染进 `/run/xuanpu/config.json`（tmpfs）；虚拟机的服务账号只有读这些密钥的权限 |
| 运维入口 | 只开 80、443；SSH 只经 IAP，用 OS Login；云平台审计日志打开，运维登录都有记录 |
| 备份 | 每晚 `pg_dump` 加 `data_dir` 打包，上传到一个 GCS 桶，保留 30 天 |
| 健康 | 云平台的可用性检查打 `/healthz`，失败发邮件 |
| 第一版 | 配置开着 `v1.enabled`，核心存储 `v1.core.backend: postgres`，按运维手册的两个角色：运行时角色 `xuanpu_app`（`NOSUPERUSER NOBYPASSRLS`）给 `postgres_dsn`，Compose 的超级用户 `xuanpu` 当迁移角色给 `postgres_migrate_dsn`；角色由部署脚本在迁移前幂等地建。不开 `v1.test_auth` |

`deploy/gcp/provision.sh` 用 `gcloud` 幂等地建出以上全部；`deploy/gcp/deploy.sh` 拉指定版本的镜像、先跑迁移再换容器。手册写进 `docs/guides/`（新建「测试服务器部署」一篇），命令与输出必须是实际跑过的。

### 5.4 能发版

- `docker/deploy.sh` 第 23–24 行的 `for package in xuanpu-spec xuanpu-server … ; uv build --wheel "packages/$package"` 改为在仓库根 `uv build --wheel`（`pyproject.toml` 现在只构建一个 `xuanpu` 轮子）；`uv export` 改用 `--no-emit-project`；子模块三个包的构建（第 27–31 行）不变。
- 财务镜像：`docker/finance/Dockerfile` 第 7–8 行与 `docker/finance/build_image.py` 第 18–19 行改为安装根轮子（`xuanpu` 轮子里已含 `finance` 包与 `xuanpu-finance` 入口）。财务移到自己的仓库之后（总设计稿第 8 节第 1 问），整个 `docker/finance/` 跟着移走。
- 核对：`scripts/acceptance/` 里已经没有对 `packages/` 的引用（2026-11-30 用 grep 核过），规划总览第 10 条这一处的证据已过时；根目录 `README.md` 第 120 行的 `uv run mypy packages/*/src` 不归本线，转协调者。
- 镜像里加上 L9 要的 `python-docx`、`openpyxl`、`matplotlib` 与 Noto Sans CJK 字体（`docker/office-sandbox.Dockerfile` 与 `docker/office-requirements.in`）。

### 5.5 生产迁移 0026 对账

生产曾单独执行旧号 `0026_desktop_handoff`；主线现在是 `0026_local_credential.sql` 与 `0027_desktop_handoff.sql`，直接迁移会因摘要不符报 `SchemaError` 且什么都不改（`docs/guides/operations.md` 第 447–469 行）。W0b 要把台账改成按集合、按摘要认旧脚本，旧台账里这一行也认不出来，所以对账必须在 W0b 的台账转换之前做。

`deploy/prod/preflight_0026.py`：

- 默认只读：查 `xp_schema_migrations` 里 `version >= 26` 的行，报「要对账 / 不用对账」。
- `--apply --backup <文件>`：要求给出不早于 24 小时的备份文件；在一个事务里删掉 `26|desktop_handoff` 这一行，然后交给迁移执行器补跑 `0026_local_credential` 与可重跑的 `0027_desktop_handoff`。
- 已经是 `26|local_credential` 的库不碰。

### 5.6 许可证

`LICENSE` 保留 Apache License 2.0 全文，版权行从现在的「Copyright 2026 Taifeng Contributors」改为玄圃的版权人（第 7 节第 2 问），末尾加「Additional Terms」两条。条款用英文写正式文本，`NOTICE` 里附中文说明。草稿如下，**待律师审**：

> 1. **Marks.** You may not remove or alter the Xuanpu name, logo or other trademarks shown in the software's user interface or included in its distribution, except with the Licensor's prior written permission.
> 2. **Hosted service.** You may not, without the Licensor's prior written permission, use the software or any derivative work to provide a hosted or cloud service to third parties other than (a) yourself, (b) members of your family or household, and (c) your own organization and its members. Use for (a)–(c), including commercial use, is not restricted by these Additional Terms.

`NOTICE`：玄圃的版权、附加条款的中文说明、所含第三方组件（taifeng 等子模块仍是纯 Apache-2.0，附加条款只管玄圃自己的代码；字体按其许可）。`pyproject.toml` 的 `license = "Apache-2.0"` 要随之改成 `LicenseRef-Xuanpu`（第 8 节请求 5）。

### 5.7 Google 与飞书应用的准备

Google（与测试服务器同一个 Cloud 项目）：

1. 范围清单：登录只要 `openid email profile`（L1）；读写日历、通讯录、邮件、文档的范围以 L5 设计稿为准，按「敏感」「受限」分好类。受限范围（如读邮件、读云端硬盘）要过 CASA 安全评估，周期以月计。
2. 品牌验证材料：主页、隐私政策、服务条款放在已在 Search Console 验证过的域名上（`deploy/legal/` 出草稿，由反向代理直接提供）；隐私政策写明遵守 Google API Services User Data Policy 的「有限使用」要求。
3. 上线状态：同意屏幕一开始就设为「In production」，不留在「Testing」，避免授权 7 天过期；未验证期间最多 100 位用户、登录时有「未验证应用」提示，十位早期用户够用。实施前在控制台按 Google 当时的规则复核一遍。
4. 提交验证：每个范围的用途说明与演示视频；验证结果与 CASA 进度记进运维手册。

飞书：自建应用只能被创建它的企业的人使用；要让不同公司的早期用户用飞书登录与读数据，需要申请商店应用，或者由每家公司的管理员安装（产品目标：「对方平台或公司的管理员可能要批准」）。本线写清两条路的步骤与耗时，供 L1、L5 选。自托管的人在两家平台自己登记应用（ADR 0034 第 10 条），手册写步骤。

## 6. 验收

1. 在一台没有 Postgres、没有 Docker 的 Linux 虚拟机与一台 macOS 上，从执行安装命令开始，十分钟内能打开首位主人的设置链接、注册、在「更多」里建一条待办、在对话里发出一条消息（模型用一个假的兼容端点，不含连接账号）；`scripts/acceptance/selfhost_up.py` 记录每一步的耗时。
2. 用 `kill -9` 停掉服务再 `xuanpu up`：主人、会话、文档、事件、密钥、用量全部还在。
3. 第一版端到端流程在 SQLite 模式下跑完，B 层 17 个子存储的调用计数为 0。
4. SQLite 模式下打开 `butler` 等任何一项旧功能，启动失败，错误里有它的名字。
5. `ControlPlaneStore` 契约测试的 A 层用例，SQLite 参数全部通过；`acquire_lease` 并发 50 次只有一个成功；`add_usage` 并发 100 次总数不丢。
6. `docker/deploy.sh` 在 `OUTPUT_MODE=load` 下打出镜像；镜像里 `xuanpu serve --help` 与 `xuanpu up --check` 能跑；财务镜像也能打出来。
7. 对一个复现生产台账（0001–0025 加 `26|desktop_handoff`）的 Postgres 库：`preflight_0026.py` 只读模式报「要对账」；`--apply` 之后迁到最新，台账与全新库一致；对正常的库报「不用对账」，`--apply` 不改任何行。
8. `deploy/gcp/provision.sh` 连跑两次不报错、不重复建资源；恢复演练：用前一晚的备份在一台新虚拟机上恢复，主人能登录、数据在。
9. `LICENSE` 含 Apache 2.0 全文与两条附加条款；`NOTICE` 存在；文件头标明「待律师审」的说明写在 `NOTICE` 里，不写进条款正文。
10. Google 同意屏幕的上线状态是「In production」；用一个测试账号授权，8 天后刷新令牌仍然有效（在测试服务器上做一次，记进手册）。

## 7. 风险与开放问题

| # | 问题 | 建议的默认 |
| --- | --- | --- |
| 1 | 测试服务器放在哪个区域 | `asia-east1`（台湾）：离早期用户近，连 Google 与飞书都通；以后有国内云再说 |
| 2 | 版权人写谁 | 「Copyright 2026 LumoraX」，由产品负责人确认实体名 |
| 3 | 测试服务器用虚拟机上的 Postgres 还是 Cloud SQL | 虚拟机上的容器：十位用户、单实例；备份靠每晚导出 |
| 4 | Windows 自托管 | 第一版只支持 macOS 与 Linux；Windows 用 WSL2，手册写明 |
| 5 | 受限范围（邮件、云端硬盘）的 CASA 评估赶不上第一版 | 第一版在 100 位用户以内以「未验证、已上线」运行；同时启动评估 |
| 6 | 飞书商店应用审核赶不上 | 先让早期用户所在公司的管理员各自安装；同时提交商店应用 |
| 7 | B 层用内存实现，将来有人在 SQLite 模式下打开旧功能 | 启动即失败（第 5.1 节第 1 道约束）；各上下文迁到文档存储后删掉这一层 |
| 8 | 三个 taifeng 包不在 PyPI，一条命令要从 GitHub Release 取轮子 | 每次发版在 Release 上附全部轮子与 `install.sh`；国内网络取不到 GitHub 的问题以后再说 |
| 9 | 附加条款让许可证不再是 OSI 认可的开源许可 | 对外说「源码开放」，与产品目标的用词一致 |

需要有云凭据或 Docker 的人来做的验收项（本线在没有这些的机器上做不了）：第 1 项（真实的 Linux 虚拟机与 macOS，集成之后）、第 6 项（真实的镜像构建）、第 8 项（真实的 GCP 开通与恢复演练）、第 10 项（Google 同意屏幕上线与 8 天后刷新令牌仍有效）。

### 第 0 波留下的事（2026-11-30，协调者转来）

- **必须在任何 Postgres 上跑第一版之前修**：核心存储（`v1.core`）与控制面默认共用 `public.xp_schema_migrations` 台账；运维手册写的双角色做法里，控制面由另一个角色迁移时，`xuanpu migrate` 以迁移角色改台账会报 `must be owner of table xp_schema_migrations`。改法二选一：核心存储用独立的台账（单独的 schema 或前缀），或写明控制面与核心存储用同一个迁移角色；加一条「台账属于另一个角色」的用例。
- 核心存储连接池上限现在写死 10，按需改成可配。

## 8. 契约变更请求

> 2026-11-30 冻结前，下列请求已由协调者并进 [W0b 设计稿](2026-11-30-w0-contracts.md#12-并进来的契约变更与跨线约定)（第 12 节写明每条去了哪、哪几条取了别的写法）。本线实现以 W0b 的签名为准，下面的原文只留作来历。

都是加法：

1. **配置与启动接上 SQLite**：`ControlPlaneConfig.backend` 加 `"sqlite"` 与 `sqlite: SqliteConfig(path: Path | None = None)`（默认 `<data_dir>/xuanpu.db`）；`server/bootstrap.py::_stores()` 在 `sqlite` 时调本线的 `server.kernel.storage.controlplane.sqlite.open_sqlite_control_plane(config)`，身份存储用 `InMemoryIdentityStore`，实例守卫用现有的 `FileInstanceGuard`。`config.py` 归 W0b、`bootstrap.py` 第 1 波没有人改，由协调者加。
2. **给本线一个只有 SQLite 方言的迁移集合 `selfhost`**：W0b 的执行器允许一个集合只在一种方言下存在（`controlplane` 集合只有 Postgres、`selfhost` 只有 SQLite），按后端选择要跑的集合。
3. **`tests/server/conftest.py` 的 `store` 夹具参数加 `"sqlite"`**；`tests/server/` 的共享夹具不归本线。
4. **命令行自动发现**：`cli/main.py` 自动发现 `cli/commands/*.py` 里的 `register(subparsers) -> None`；本线只在 `cli/commands/up.py` 里登记 `up`。`cli/main.py` 不归任何一条线。
5. **`pyproject.toml`**：`license` 改为 `LicenseRef-Xuanpu` 并加 `license-files = ["LICENSE", "NOTICE"]`；`ServerConfig.models` 在 `v1.enabled=true` 时可以省略（模型由主人自己填密钥，L10），否则 `xuanpu up` 只能写一个假的模型段。
6. **目录归属说明**：总设计稿第 5 节把 `server/kernel/storage/sqlite/**` 划给本线，而 W0b 设计稿第 3 节把 SQLite 文档存储放在同一目录的 `documents.py`。建议写明：`documents.py` 及其冻结行为归 W0b，本线在同目录只新建 `connection.py` 等，不改 `documents.py`。

### 契约变更请求（第 1 波）

1. 平台的旧后台循环（`reminder_store.due`、`reminder_store.claim_deliveries`、`workspace_store.owners`、`workspace_store.task_owners`、`workspace_store.configure_activity`）在 SQLite 模式下照样轮询 B 层；请 L14/I1 在 `platform.py` 里按控制面后端（或旧功能全关）不起这些循环，然后把验收 3 的断言收紧为 0。在那之前验收 3 按「/v2 流程 0 次、后台只有这 5 个方法」验（清单在 `tests/server/test_selfhost_legacy_untouched.py` 的 `BACKGROUND_LEGACY_CALLS`）。
2. L1 的 `v1.owner.signup` 字段合入后，`xuanpu up` 首次初始化会自动写 `signup: closed`（代码按字段在 `OwnerSection.model_fields` 里存在与否判断）；请 L1 保留这个字段名。
3. `scripts/acceptance/selfhost_up.py` 用的接口形状：`POST /v2/auth/signup` 的 `setup_token`、设置链接里的 `token` 查询参数、`agenda.create_todo` 命令名、`PUT /v2/models/key` 的 `{base_url, api_key}`，要在 I1 集成时按 L1、L4、L10 的实现核对。（合并评审已按 L10 的 `KeyBody` 核对并改正：请求体是 `{provider: "openai_compatible", base_url, api_key}`，单测用真 `KeyBody` 校验。）
4. `server/contexts/agenda/workspace/task_usage.py::bind_memory_usage` 直接读写内存控制面的私有字典 `_usage`；SQLite 模式下只在 `durable_execution` 路径可达（该功能在 SQLite 模式启动即拒绝），请 L4 在拆旧代码时去掉对私有字段的依赖。
5. 根目录 `README.md` 第 120 行的 `uv run mypy packages/*/src` 已过时，转协调者。
6. 删旧配置段或旧子存储的线，要同步改 `server/kernel/storage/controlplane/backends/sqlite.py` 的 `LEGACY_FEATURES` 与 `sqlite.py` 的 `LEGACY_SUB_STORES`（否则 SQLite 模式启动报 `AttributeError`）。
7. `cli/main.py` 的 `xuanpu migrate` 在 SQLite 控制面下提示「控制面用的不是 Postgres，没有需要迁移的表」有误导（`selfhost` 集合在打开时迁），转协调者；自托管手册已注明。
8. 测试服务器开着第一版（`v1.enabled`，核心存储用 Postgres 的两个角色，见第 5.3 节）：各线合并之前，平台在那台机器上会以缺端口拒绝启动，I1 集成后再部署。
