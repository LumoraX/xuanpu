# 部署与运维

面向平台管理员：平台由什么组成、怎么配置、单实例怎么跑、密钥怎么轮换、备份什么、升级怎么做、安全上要把住什么。

## 组成

```
                 ┌────────────────────────┐
  调用方 ─HTTPS─▶│ 反向代理（TLS、粘性路由）│
                 └───────────┬────────────┘
                             │ HTTP + SSE
              ┌──────────────┼──────────────┐
              ▼              ▼              ▼
                     xuanpu serve                         单个平台进程
        本地数据目录    本地数据目录    本地数据目录      各自一份，只放缓存
              │              │              │
   ┌──────────┼──────────────┼──────────────┼─────────────┐
   ▼          ▼              ▼              ▼             ▼
Postgres    对象存储       模型网关       沙盒后端      外部系统
控制面、审计 业务包归档    OpenAI 兼容    本机隔离      连接器、HTTP
状态面      （OSS 等）                    或 Docker     接口要连的地方
```

| 部件 | 由谁提供 | 说明 |
| --- | --- | --- |
| 平台实例 | `xuanpu serve` | 一个控制面只运行一个进程，先获得专用连接持有锁 |
| Postgres | 部署方 | 控制面（租户、凭据、业务包登记、密钥密文、会话、用量、审计）与状态面（线程目录、会话主存，每个租户一组表） |
| 对象存储 | 部署方 | 业务包归档的正本。S3 兼容服务，首选阿里云 OSS |
| 数据目录 | 部署方 | 每个实例自己的一份本地目录：业务包解包后的缓存、脚本沙盒的工作区、连接器的工作目录。丢了可以重建，**不在实例之间共用** |
| 模型网关 | 部署方 | 支持 Chat Completions 或 Responses 的地址，要支持流式与工具调用。各家模型的接入、限流、回退在网关上做 |
| 沙盒后端 | 部署方 | 本机隔离（macOS seatbelt / Linux bubblewrap）或 Docker。业务包的脚本与 stdio 连接器都在里面跑 |
| 反向代理 | 部署方 | 平台不做 TLS，默认只监听本机 |

## 安装

内核 `taifeng`（≥ 2026.11.14.1）与 `taifeng-sandbox`、`taifeng-stores` 从 `external/` 下的 git submodule 源码安装，版本以子模块指针为准。检出时带上子模块：`git clone --recurse-submodules`，或检出后执行 `git submodule update --init`。

```bash
cd xuanpu
uv sync --all-packages --all-extras      # --all-extras 带上 Postgres 与 S3 支持
uv run xuanpu --help
```

要求 Python 3.12+。

## 配置

配置是一个 YAML 文件，完整示例见 [`examples/xuanpu.yaml`](../../examples/xuanpu.yaml)，单机试用的最小示例见 [`examples/xuanpu.trial.yaml`](../../examples/xuanpu.trial.yaml)。

两条规则：

- 取值里的 `${NAME}` 在启动时用进程的环境变量展开。引用了没设置的变量会报错并拒绝启动，不会当成空串。**凭据都走这条路，不要直接写进文件。**
- 拼错的键会报错，不会被悄悄忽略。

### 顶层

| 键 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `data_dir` | 是 | — | 平台数据目录，必须是绝对路径。每个实例各用各的，只放缓存与工作目录；一个数据目录只能归一个进程（见[数据目录](#数据目录)） |
| `root_key_hash` | 是 | — | 根凭据的摘要，`xuanpu keygen root` 生成 |
| `master_keys` | 是 | — | 加密租户密钥的主密钥，`标识: base64` 的映射，至少一把。`xuanpu keygen master` 生成 |
| `primary_master_key` | 是 | — | 新写入的密钥用哪一把主密钥加密 |
| `models` | 是（`v1.enabled` 为真时可省略） | — | 模型网关，见下。第一版开着时可以不配：第一版的模型由主人在设置里填自己的密钥；这时旧接口里要调模型的地方报 `model_not_configured` |
| `listen.host`、`listen.port` | 否 | `127.0.0.1`、`8420` | 监听地址。默认只监听本机；对外提供服务时放在反向代理后面 |
| `control_plane` | 否 | `memory` | 控制面存储，见下 |
| `state` | 否 | `local` | 状态面后端，见下 |
| `sandbox` | 否 | `local` | 沙盒后端，见下 |
| `object_store` | 否 | `local` | 对象存储，见下 |
| `limits` | 否 | 见下 | 每个会话的上限与回收时间 |
| `audit.capture_requests` | 否 | `false` | 是否把每次发给模型的完整请求写进审计。内容敏感、体量大，排查问题时才开 |
| `metrics.token_hash` | 否 | 不开 | 指标抓取令牌的摘要，`xuanpu keygen metrics` 生成。给了才开 `GET /metrics`（见[监控与排查](#监控与排查)） |
| `public_url` | 否（启用飞书登录时必填） | 无 | 平台对外的地址，即浏览器与飞书访问平台用的那个，见下 |
| `identity` | 否 | 见下 | 员工身份（飞书登录）的平台级设置 |
| `google_contacts` | 否 | 关闭 | 本人 Google 通讯录只读关联，见下 |
| `lease_seconds` | 否 | `60` | 会话租约时长，最小 5。旧进程退出后，新进程可能需要等旧会话租约到期再续接 |
| `shutdown_drain_seconds` | 否 | `30` | 停机时给在途对话多少秒跑完；HTTP 服务器等已打开的事件流发完的时限是它再加 5 秒（见[单实例停机](#单实例运行与停机)） |
| `proactive_interval_seconds` | 否 | `1800` | 每用户语义业务评估的最短间隔（秒），最小60；调用使用既有模型、租户配额和员工计量 |
| `proactive_scan_seconds` | 否 | `60` | 主动规则与语义任务扫描频率（秒，1至300）；与模型评估间隔独立 |
| `execution_mode` | 否 | `single_instance` | 首期唯一支持模式；控制面 PostgreSQL 用专用连接排他持有，memory 仅约束相同数据目录。多 worker 不支持 |
| `instance_id` | 否 | 随机 | 本实例的标识，写进会话租约与 `/healthz`。建议显式设置稳定标识以便排查重启与旧租约 |
| `v1` | 否 | 关 | 第一版（`product_v1`）的开关与各线配置，见[第一版配置](#第一版配置v1) |
| `v2` | 否 | 关 | 第二版（产品的第二个版本，与 HTTP 的 `/v2/` 前缀无关）的开关与七个配置段，见[第二版配置](#第二版配置v2) |
| `v3` | 否 | 关 | 第三版（产品的第三个版本）的开关与七个配置段，见[第三版配置](#第三版配置v3) |

### `models`

`models.protocol` 默认 `chat`，也可为 `responses`（OpenAI Responses）或 `codex_responses`（Codex 网关方言）。三个档位共用协议，平台复用 taifeng 稳定客户端，不根据模型名猜测，也不自动换协议。Responses 的地址仍填以 `/v1` 结尾的基地址，客户端请求 `/responses`。模型名与可用协议由网关决定，不能用 Chat 请求失败来断定模型不存在。

Responses 当前只支持 `state.backend: local`；`control_plane.backend: postgres` 可以照常用于保存租户、用户与审计。配置了外部 Postgres 会话主存和非 Chat 协议时，启动立即报错，不等到第一次对话才失败。本地持续使用见[本地部署](local-trial.md)。

| 键 | 说明 |
| --- | --- |
| `base_url` | 网关地址，以 `/v1` 结尾 |
| `api_key` | 平台访问网关的凭据，所有租户共用。与 `api_key_secret` 二选一 |
| `api_key_secret` | 一个密钥名。给了它，平台就用**各租户自己**存在保管库里的这条密钥访问网关，网关可以据此按租户计费、限流。租户没配这条密钥时对话会失败（`secret_missing`） |
| `tiers.fast` / `balanced` / `deep` | 三个档位各对应网关上的哪个模型，三个都要配。每个档位有 `model`（必填）与 `timeout_seconds`（默认 300） |

业务包只写档位，不写模型名。换模型改这里再重启实例，不用动业务包。

### `control_plane`

| 键 | 说明 |
| --- | --- |
| `backend` | `memory`：进程退出即丢失，只用于试用。`postgres`：正式部署。`sqlite`：单人自托管（第一版），旧功能开关打开时启动失败，见 `v1.selfhost` |
| `sqlite.path` | `backend: sqlite` 时库文件的绝对路径，默认 `<data_dir>/xuanpu.db` |
| `postgres.dsn` | 连接串 |
| `postgres.schema` | 表所在的 schema，默认 `public`。表名都带 `xp_` 前缀 |
| `postgres.pool_min` / `pool_max` | 连接池大小，默认 1 / 10 |
| `postgres.connect_timeout_seconds` | 新建一条连接的时限（秒），默认 10 |
| `postgres.command_timeout_seconds` | 单条语句的时限（秒），默认 60。库卡住时请求与会话续期会报错，而不是一直挂着。连接池满时取连接没有时限、会排队，所以 `pool_max` 要按并发留足 |

### `state`

| 键 | 说明 |
| --- | --- |
| `backend` | `local`：线程目录与会话主存是数据目录 `threads/` 下的本机文件，只适合单实例。`postgres`：线程目录与会话主存都在库里，各实例从库里续接会话，不需要共享数据目录 |
| `postgres.*` | 同上。可以和控制面用同一个库、同一个 schema，但连接池是各自的一个 |

`postgres` 后端给每个租户建一组带专属前缀的表，**建表发生在该租户第一次对话时**。所以这个连接用的数据库角色需要在 schema 里建表的权限；建表受 `command_timeout_seconds` 约束，以后若有大表上的迁移，要临时调大状态面的这一项。

`postgres` 后端只支持 Chat 协议的模型客户端（内核对外部会话主存的限制）；选择 `responses` 或 `codex_responses` 时必须使用 `state.backend=local`；控制面仍可使用 PostgreSQL。

### `sandbox`

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `backend` | `local` | `local`：操作系统级隔离。`docker`：每个运行时一个脚本容器，业务包有 stdio 连接器时再加一个连接器容器 |
| `image` | `python:3.12-slim` | 容器镜像，里面必须有 `python3`（3.9+）。业务包脚本能用什么命令，取决于镜像里装了什么 |
| `memory_mb` | `1024` | 容器内存上限 |
| `cpus` | `1.0` | 容器 CPU 配额 |
| `docker_binary` | `docker` | docker 命令 |
| `docker_env` | 空 | 运行 docker 命令时的环境变量。平台不把自己的环境传给子进程，所以要在这里给出 `PATH`，以及 `HOME` 或 `DOCKER_HOST`，docker 客户端才找得到守护进程 |
| `connector_readable_roots` | 空 | 只用于 `local` 后端（`docker` 后端配了会报错）：连接器沙盒里额外可读的目录，必须是绝对路径。本机连接器沙盒用受限读策略，系统运行时目录（见[安全须知](#安全须知)）之外默认都读不到，所以要把连接器自己的解释器与依赖所在的目录列进来。Python 虚拟环境要列两个：虚拟环境目录（`sys.prefix`）与它背后的解释器安装目录（`sys.base_prefix`），少一个解释器就起不来。启动时解析符号链接后检查：目录必须存在；不能是 `/`；不能与 `data_dir`、本机对象存储目录相同或互为上下级。**列进来的目录对所有租户的连接器都可读**，只放解释器与依赖 |
| `connector_image` | 同 `image` | 只用于 `docker` 后端（`local` 后端配了会报错）：连接器容器用的镜像，里面必须有 `python3`（3.9+），还要装好业务包里 stdio 连接器需要的运行时（如 `node`），否则连接器起不来 |
| `user` | 空 | 只用于 `docker` 后端，数字UID字符串或UID:GID，如 `"1001:1001"`；同时用于脚本和连接器。rootful绑定私有宿主目录时，选择与目录所有者匹配的身份；不自动改权限或所有权。留空沿用镜像身份，rootless部署保留其既有UID映射，不直接套用宿主UID |

`memory_mb`、`cpus`、`docker_binary`、`docker_env` 只对 `docker` 后端有意义。

业务包声明了 stdio 连接器时，每个运行时另开一个**连接器沙盒**，与脚本的沙盒分开：只读业务包目录，只写这个运行时的连接器工作目录 `<data_dir>/connectors/<租户目录>/<名>/<版本>/`，**允许出网**（脚本是否出网仍按清单）。连接器进程的 `HOME`、`TMPDIR`、`WORKSPACE` 都指向这个工作目录，环境里只有最小的 `PATH`、`LANG` 加上清单声明的变量与密钥。`docker` 后端下连接器容器挂载方式与脚本容器相同、带 `xuanpu.role=connectors` 标签，`memory_mb`、`cpus` 与进程数上限对两个容器各自生效。清单里没有 stdio 连接器就不开这个沙盒。设计理由见 [ADR 0034](../decisions/0034-unified-plugins.md)。

| 后端 | 前提 | 隔离强度 | 适用 |
| --- | --- | --- | --- |
| `local`（macOS） | 系统自带 `sandbox-exec`，SIP 开着 | 文件与网络访问受限，本机 Unix 套接字除 DNS 外不通；不限内存与 CPU。**沙盒里能读到同一用户下其他进程（包括平台进程）的完整参数与初始环境** | 只用于开发试用 |
| `local`（Linux） | 装了 `bubblewrap`，且允许创建用户命名空间 | 文件与网络访问受限，另有独立的进程、IPC 与挂载命名空间，看不到平台进程；不过滤 Unix 套接字，没有 seccomp、Landlock；不限内存与 CPU | 可用于生产，按[安全须知](#安全须知)放置平台的文件 |
| `docker` | 平台节点能访问 Docker 守护进程；平台进程与守护进程看到的 `data_dir` 路径一致 | 容器：去掉全部 capability、禁止提权、只读根文件系统、脚本容器默认断网、限制内存 / CPU / 进程数 | **生产推荐** |

沙盒后端不可用时，对话会以 `503 runtime_unavailable` 失败。平台**不会**退回到无隔离执行，连接器也不会退回到在平台节点上直接起。

生产环境用 Linux，推荐 `docker`：本机隔离不限制资源用量，一个失控的脚本或连接器可以占满节点；各后端剩下的缺口见[安全须知](#安全须知)。

### `object_store`

业务包归档与以后的员工文件放在对象存储里。生产可使用 `s3`；R0 不支持多实例（阿里云 OSS 等 S3 兼容服务）；`local` 只落本机目录，只用于试用与单机。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `backend` | `local` | `local`：本机目录。`s3`：S3 兼容服务，需要安装 `xuanpu-server[s3]` |
| `local.root` | `<data_dir>/objects` | 存放对象的目录。给了必须是绝对路径 |
| `s3.endpoint` | — | 服务地址，如 `https://s3.oss-cn-hangzhou.aliyuncs.com`（OSS 的 S3 兼容 endpoint） |
| `s3.bucket` | — | 桶名 |
| `s3.region` | — | 地域，如 `cn-hangzhou` |
| `s3.prefix` | 空 | 加在所有对象键前面的前缀，如 `xuanpu/`；为空，或不以 `/` 开头、以 `/` 结尾 |
| `s3.access_key_id` | — | 访问密钥标识，用 `${VAR}` 从环境取，不要直接写进文件 |
| `s3.secret_access_key` | — | 访问密钥，同上，与主密钥同等对待 |
| `s3.addressing_style` | `virtual` | `virtual`：虚拟主机风格，阿里云 OSS 只接受这种。`path`：路径风格，本机 moto、MinIO 等用 |

`backend` 为 `s3` 时必须给出 `s3` 段。S3 客户端（boto3）会读取标准的 `AWS_*` 与 `HTTP(S)_PROXY` 环境变量，部署时注意不要残留无关的 AWS 配置或代理设置。

`s3.endpoint` 的写法按阿里云 OSS 的 S3 兼容文档；平台的 S3 实现经本机 moto 测过，尚未对真实的 OSS 做过冒烟，首次部署时先发布一个业务包、建一个会话确认能读写。

### `limits`

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `max_session_tokens` | `2000000` | 单个会话累计 token 的上限。业务包可以调低，不能调高 |
| `max_iterations` | `60` | 单轮对话里模型与工具往返次数的上限。同上 |
| `connector_timeout_seconds` | `60` | 连接器单次请求的超时。HTTP 与远端 MCP 连接器另受业务包里声明的 `timeoutSeconds` 约束，取两者中小的；远端 MCP 的握手与列工具也按它算 |
| `connector_startup_seconds` | `30` | 启动一个 stdio 连接器（起进程、握手、列出工具）或连上一个远端 MCP server（握手、列出工具）的时限。超时算连接器启动失败，对话以 `503 runtime_unavailable` 失败，已经起来的进程会被收回 |
| `session_idle_seconds` | `300` | 会话多久没有对话就释放它的引擎。会话保持活动，下次对话时从存储续接 |
| `runtime_idle_seconds` | `900` | 运行时（一个租户的一个业务包版本）多久没有会话使用就回收：关掉引擎池、连接器（进程与远端连接）、连接器沙盒、脚本沙盒 |

后两项是内存与承载量之间的旋钮：调小，常驻内存少，但续接更频繁、每次续接都要重新加载会话；调大则相反。

### `public_url` 与 `identity`

`public_url` 只写源——协议、主机与端口，如 `https://xuanpu.example.com`，不带路径、查询串或用户名密码。平台的接口与控制台都挂在根路径下（`/v1/…`、`/console/`），飞书的回调地址就是 `<public_url>/v1/auth/feishu/callback`；平台不支持挂在反向代理的子路径下。加载时规整成浏览器 `Origin` 头的写法：协议与主机名转小写，去掉默认端口（http 的 80、https 的 443）与末尾的 `/`。主机名只能含字母、数字、点与连字符（国际化域名写成 punycode），或是 IP 地址（IPv6 写在方括号里）；端口 1–65535；空白、`%` 编码一律拒绝。

它还用来校验员工浏览器发来的写请求确实来自平台自己的页面（`Origin` 必须等于它，见[接口文档的浏览器登录一节](../architecture/http-api.md#浏览器登录)）。**没配置 `public_url` 时平台不认登录 cookie**（员工无法用浏览器登录，API key 不受影响）；启用飞书登录必须配置。本地用 HTTP 开发时配：

```yaml
public_url: http://127.0.0.1:8420
identity:
  cookie_secure: false     # 登录 cookie 名变成 xuanpu_session，不带 Secure
```

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `identity.session_ttl_seconds` | `604800`（7 天） | 登录会话的默认有效期，60 到 2592000（30 天）。从登录时刻算起，不随使用延长；租户的飞书配置可以覆盖（同样的范围） |
| `identity.cookie_secure` | `true` | 登录 cookie 是否只走 HTTPS。为 `true` 时 cookie 名是 `__Host-xuanpu_session`（带 `Secure`，浏览器拒收别的子域写来的同名 cookie）；本地用 HTTP 开发时设为 `false`，cookie 名是 `xuanpu_session`、不带 `Secure`，否则浏览器不会带上它 |
| `identity.reconcile_interval_seconds` | `86400` | 按飞书通讯录对账的周期，最小 60 |
| `identity.default_tenant` | 无 | 登录链接省略 `tenant` 时用的租户，只有一家企业的部署用得上 |
| `identity.login_landing_path` | `/console/` | 登录完成或失败后的默认落地页。必须是站内路径：以 `/` 开头，不以 `//` 或 `/\` 开头，不含反斜杠与空白 |
| `identity.feishu_open_base`、`identity.feishu_accounts_base` | `https://open.feishu.cn`、`https://accounts.feishu.cn` | 飞书开放接口与授权页的基地址，与 `public_url` 一样只写源、同样规整。接 Lark 国际版，或测试时指向模拟服务端才需要改 |

飞书登录的接口与租户的飞书配置见[接口文档的飞书登录一节](../architecture/http-api.md#飞书登录)：没配 `public_url` 时不能启用飞书登录（配置接口报 `400`，登录跳回落地页带 `login_error=tenant_unavailable`）。通讯录对账与登录清理共用每 5 分钟的维护循环，逐个检查 active 且已绑定飞书企业的租户；`identity.reconcile_interval_seconds` 从上次成功完成起计算（默认每日）。

启用飞书登录时还要注意：

- **出站网络**：平台要能直连 `identity.feishu_open_base`（默认 `https://open.feishu.cn`），用来换令牌、取员工信息。飞书客户端**不读环境变量里的代理设置**（`HTTPS_PROXY` 等），出口只能是直连或网络层的透明代理。`identity.feishu_accounts_base`（默认 `https://accounts.feishu.cn`）是飞书授权页，由员工的浏览器访问，平台自己不连它。每次调飞书总时限 10 秒，响应体超过 1 MiB 按出错处理。
- **限速**：`/v1/auth/feishu/login` 与 `/v1/auth/feishu/callback` 不需要凭据，在反向代理上按来源地址限速（见下文[反向代理](#反向代理)）。平台自己也有几道防线：开始登录写的登录尝试 10 分钟就过期，`return_to` 最长 512 个字符；回调里 `state` 形状不对不查库、授权码形状不对不调飞书；每个租户同时在调飞书的登录最多 8 个，再来的最多排队 5 秒，等不到就跳回落地页带 `login_error=identity_unavailable`；匿名请求刷不出审计记录。
- **清理**：每个实例每 5 分钟清一次过期的登录尝试与登录会话（不需要配置）。清理出错只在标准错误里记一条，下一轮再试。
- **访问日志**：回调地址的查询串里有授权码。`xuanpu serve` 的访问日志把这一行的查询串抹成 `?…`（`GET /v1/auth/feishu/callback?… HTTP/1.1`）；2026-10-04 已用真实 CLI 与模拟飞书登录验证，见[接入手册的实际日志](feishu-login.md#6-本地验证边界与真实应用核对清单)。第一版的登录路径（`/v2/auth/` 下全部，含 OAuth 开始与回调）同样抹掉查询串，比如 `GET /v2/auth/oauth/google/callback?… HTTP/1.1`。反向代理的访问日志要自己处理，比如不记 `/v1/auth/feishu/callback` 与 `/v2/auth/` 的查询串。
- **事件回调**：离职事件经 `POST <public_url>/v1/identity/feishu/events/<租户>` 推给平台（见[接口文档的飞书事件回调一节](../architecture/http-api.md#飞书事件回调)），所以这个地址要能从飞书的服务器访问到（公网可达）。它不需要平台的凭据、只认飞书的签名，在反向代理上同样按来源地址限速；请求体最大 1 MiB。签名不符的请求只计指标 `xuanpu_feishu_events_total{result="bad_signature"}`、记一条告警，不写审计。

### 飞书仅登录模式

只配 App ID 与 App Secret 即可启用登录。`encrypt_key_ref`、`verification_token_ref` 可省略、为空或 null；接口以 null 返回未配引用，`events_enabled` 仅在两项齐备时为 true。可以先保存 Verification Token、以后再启用 Encrypt Key。事件未启用时回调拒绝请求，不接受明文事件或明文地址验证；后续补齐密钥即可启用，不影响已有用户与企业绑定。

控制面迁移 `0005_identity_optional_event_secrets.sql` 允许事件密钥引用为空，保留旧配置。升级时先运行迁移，再启动新版本。

### `google_contacts`

本人「人物与关系」里的 Google 通讯录只读关联（接口见[接口文档的人物与关系一节](../architecture/http-api.md#人物与关系-v1people)）。默认关闭，不配置时不发任何外网请求；`enabled`、`client_id`、`client_secret` 与顶层 `public_url` 四者齐备才能发起授权。要在 Google Cloud Console 注册 OAuth 2.0 Web 客户端、启用 People API，并把回调地址配成 `<public_url>/v1/people/google/callback`。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `google_contacts.enabled` | `false` | 是否开放关联 |
| `google_contacts.client_id`、`google_contacts.client_secret` | 空 | OAuth 客户端的凭据，经 `${NAME}` 从环境变量取，不要直接写进文件 |
| `google_contacts.auth_base` | `https://accounts.google.com` | 授权页的基地址，只写源，规整规则同 `public_url` |
| `google_contacts.token_base` | `https://oauth2.googleapis.com` | 换令牌的基地址，只写源 |
| `google_contacts.people_api_base` | `https://people.googleapis.com` | People API 的基地址，只写源。测试时指向模拟服务端才需要改 |
| `google_contacts.scopes` | `openid`、`email`、`profile`、`https://www.googleapis.com/auth/contacts.readonly` | 申请的授权范围；只读通讯录，不申请写权限 |

### 第一版配置（`v1`）

第一版（`product_v1`）在 `/v2/` 下提供新的接口，由 `v1` 段控制。不写 `v1` 段时开关关着，平台的行为与以前完全一样。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `v1.enabled` | `true` | 总开关，默认开（2026-12-02 起；第一版之前的旧部署升级上来要保持旧形态就写 `v1: {enabled: false}`）。关着时 `/v2/` 下任何路径、任何方法都返回 404，第一版的组合根什么都不接、不启动工作者。开着时启动前检查各线声明要用的端口都有实现，缺了就拒绝启动并说出缺哪个；`models` 段可以省略 |
| `v1.test_auth` | `false` | **只给测试用**：`/v2/` 认请求头 `X-Test-Owner` 里的主人 id，不验任何凭据。正式部署必须关着；只许在 `listen.host` 是本机地址（`127.0.0.1`、`::1`、`localhost`）时打开，否则配置校验拒绝启动；打开时启动日志里有一条 WARNING。请求时也只认本机直连、不带转发头的请求，经反向代理来的一律不认。关着时 `X-Test-Owner` 不起作用，`/v2/` 只认登录会话 |

`v1.core` 是 W0b 自己的核心存储；其余每条线一个配置段，W0b 时都还是空的（没有可配的键，写了别的键会报错）；各线加键时在自己那一小节里写明。

#### `v1.core`

核心存储（W0b）：各线的文档、事件日志、全文索引与对象都经 `Storage` 端口存在这里。第一版开着时由组合模块 `server/composition/core.py` 在启动时打开，作为 `Storage`、`EventReader`、`OwnerInventory` 三个端口交给各线。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `backend` | `memory` | `memory`：进程内，重启即丢，只给开发与测试。`sqlite`：单人自托管，一个库文件加一个对象目录，启动时自动把 `core` 与各线声明的迁移集合迁到最新。`postgres`：云服务，许多主人同一个库，按主人开行级安全；表由 `xuanpu migrate` 建，启动时不迁移 |
| `sqlite_path` | `<data_dir>/core.db` | `backend: sqlite` 时库文件的绝对路径；对象放在库文件旁的 `<库名>-blobs/` 目录（缺省 `<data_dir>/core-blobs/`） |
| `postgres_dsn` | 无 | `backend: postgres` 时必填：**运行时角色**的连接串 |
| `postgres_migrate_dsn` | 同 `postgres_dsn` | **迁移角色**的连接串，只有 `xuanpu migrate` 用它 |
| `postgres_schema` | `public` | 核心表所在的 schema，表名都带 `xp_` 前缀（`xp_documents`、`xp_events`、`xp_event_seq`、`xp_text_docs`、`xp_blobs`，台账 `xp_core_schema_migrations`） |
| `pool_max_size` | `10` | 运行时连接池的连接数上限（至少 1）；按数据库允许的连接数与副本数调 |
| `pool_acquire_timeout_seconds` | `10` | 从运行时连接池（上限 `pool_max_size`）取连接最多等几秒；等不到就报 `storage_pool_timeout`（503），不会一直挂着 |

Postgres 的对象字节存在平台的对象存储里（`object_store` 段），库里只存元数据。

核心存储的台账是 `xp_core_schema_migrations`，控制面的是 `xp_schema_migrations`；两者可以由不同的迁移角色执行。

**升级提醒（核心台账分开之前建的 Postgres 库）。** 早先的版本把 `core` 与各线的集合也记在 `<postgres_schema>.xp_schema_migrations` 里；新版只看 `xp_core_schema_migrations`，不处理就会把 `core/0001` 等脚本当成没跑过再跑一遍（建表撞上已有的表，`xuanpu migrate` 失败）。升级前停掉旧服务，用迁移角色（`postgres_migrate_dsn` 那个）执行下面这段，把 `controlplane` 以外的记录抄进新台账（`public` 换成你的 `v1.core.postgres_schema`；重复执行无害）：

```sql
BEGIN;
CREATE TABLE IF NOT EXISTS public.xp_core_schema_migrations (
    migration_set TEXT NOT NULL DEFAULT 'controlplane', version INTEGER NOT NULL,
    name TEXT NOT NULL, checksum TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (migration_set, version));
INSERT INTO public.xp_core_schema_migrations (migration_set, version, name, checksum, applied_at)
SELECT migration_set, version, name, checksum, applied_at
  FROM public.xp_schema_migrations
 WHERE migration_set <> 'controlplane'
ON CONFLICT (migration_set, version) DO NOTHING;
COMMIT;
```

表结构与 `xuanpu migrate` 自己建的台账一致；抄过来之后 `xuanpu migrate` 按摘要认出这些脚本，不重跑。旧台账里的这些记录留着不删（回滚到旧版本时它还要用）。全新的库、或核心存储用 SQLite / 内存的，不用做这一步。

**两个角色。** 主人隔离靠行级安全（表上开着并 `FORCE`），只有运行时角色既不是超级用户、也没有 `BYPASSRLS` 时它才真正起作用；而 `owners()` 用的安全定义函数 `owner_ids()` 以它的属主（迁移角色）身份执行，属主必须能绕过行级安全，否则它什么都查不到。`serve` 打开核心存储时两项都核对，不满足就以 `RoleSetupError` 拒绝启动、说清是哪个角色缺什么。两个角色同库不同权限：

```sql
-- 全文检索用的扩展：由有权限的角色先装一次（核心迁移里的 CREATE EXTENSION IF NOT EXISTS 就会跳过）
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- 迁移角色：建表、建函数；要能绕过行级安全（托管 Postgres 的主用户通常两者都不是，要单独授予）
CREATE ROLE xuanpu_migrate LOGIN PASSWORD '…' BYPASSRLS;
GRANT CREATE, USAGE ON SCHEMA public TO xuanpu_migrate;

-- 运行时角色：不是超级用户、没有 BYPASSRLS
CREATE ROLE xuanpu_app LOGIN PASSWORD '…' NOSUPERUSER NOBYPASSRLS;
GRANT USAGE ON SCHEMA public TO xuanpu_app;

-- 迁移角色以后建的表、序列与函数，运行时角色自动拿到读写与执行权限
-- （各线以后的迁移集合在同一个 schema 里加表，不用再逐张授权）
ALTER DEFAULT PRIVILEGES FOR ROLE xuanpu_migrate IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO xuanpu_app;
ALTER DEFAULT PRIVILEGES FOR ROLE xuanpu_migrate IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO xuanpu_app;
ALTER DEFAULT PRIVILEGES FOR ROLE xuanpu_migrate IN SCHEMA public
    GRANT EXECUTE ON FUNCTIONS TO xuanpu_app;
```

配置里 `postgres_migrate_dsn` 用 `xuanpu_migrate`，`postgres_dsn` 用 `xuanpu_app`。默认权限只对**之后**建的对象生效，所以先执行上面几句，再跑 `xuanpu migrate`；在这之前已经建好的核心表要补一次 `GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO xuanpu_app` 与 `GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO xuanpu_app`。

**迁移集合。** `xuanpu migrate` 先迁控制面（集合 `controlplane`，控制面是 Postgres 时），再按 `v1.core.backend` 迁 `core` 与各线在组合模块里用 `composer.migration_set(...)` 声明的集合（按声明顺序）。Postgres 上这一整批在一个事务里，开头取咨询锁，任何一个脚本失败整批回滚；台账按（集合，版本）记录：控制面记在 `xp_schema_migrations`，`core` 与各线的集合记在核心自己的 `xp_core_schema_migrations`。

#### `v1.owner`

主人与账号（L1）：注册、登录、邮箱验证与找回口令、导出与注销。

| 字段 | 默认 | 含义 |
| --- | --- | --- |
| `signup` | `invite` | 注册策略。`open`：谁都能注册；`invite`：必须带邀请或设置令牌；`closed`：不开放自助注册，只收运维打出的设置令牌与邀请令牌（没有令牌回 `403 signup_closed`；`open` 时带了令牌也认） |
| `session_ttl_days` | `30` | 登录会话有效天数，1–365，不滑动 |
| `google.client_id` / `google.client_secret` | 空 | Google OAuth 应用；两个要么都给要么都不给，都不给即不开 Google 登录。`client_secret` 是密文字段 |
| `feishu.app_id` / `feishu.app_secret` | 空 | 飞书应用，成对出现；`app_secret` 是密文字段 |
| `feishu.open_base` / `feishu.accounts_base` | `https://open.feishu.cn` / `https://accounts.feishu.cn` | 飞书接口地址，私有化部署时改 |
| `accept_legacy_session` | `false` | 为真时 `/v2` 也认旧 `/v1` 的登录 cookie（经旧员工与主人的对应认出主人，只读） |
| `legacy_backfill` | `off` | 旧数据回填：`off` 不做；`dry_run` 只报告（日志一条，含旧员工数、已有对应、待建、失败）；`apply` 真做。幂等，可反复跑 |
| `export_retention_days` | `7` | 导出包保留天数，到期后删包、文档标 `expired` |
| `worker_interval_seconds` | `30` | 导出、注销、过期清理工作者的轮询间隔（秒） |

**回调地址。** 在 Google 与飞书的应用后台登记 `<public_url>/v2/auth/oauth/google/callback` 与 `<public_url>/v2/auth/oauth/feishu/callback`。**必须配置 `server.public_url`**：没配时 `/v2` 不认 `xp_session` cookie，所有要写 cookie 的接口（注册、登录、验证、OAuth）回 `503`「没有配置 public_url」。`public_url` 是 https 时 cookie 带 Secure。

**限速。** 注册按 IP 每小时至多 10 次；找回口令按 IP 每小时至多 10 次、按邮箱每小时至多 3 次（超了接口照常回 `202`，只是不发信）。这些限速都在**进程内存里**，每个进程各算各的，重启即清零；按**直连的客户端地址**算，注册与找回口令的限速都取 `request.client.host`：放在反向代理后面时，要让 uvicorn 信任代理并还原真实客户端地址（启动参数 `--proxy-headers`，并把 `--forwarded-allow-ips` 设成代理的地址，只信自己的代理，不要设成 `*`），否则所有人共用代理那一个地址，很快互相限死，多实例部署时上限按实例数放大。

**首位主人、找回与邀请链接。** 都由 `OwnerBootstrapService` 在本机进程里打出，不开 HTTP：`setup_link()`（已有主人时返回 `None`；24 小时）、`reset_link(email)`（1 小时）、`invite_link(email=None)`（7 天，用一次；给了邮箱只有该邮箱能用）。链接形如 `<public_url>/setup#token=…`，令牌在片段里。命令行入口（`xuanpu up`）归 L2，本线不提供。验证邮件 24 小时有效；发信走 `TransactionalMail` 端口（SMTP 由 L11 提供）。

**迁移与权限。** 迁移集合 `owner`（七张表：`xp_owners`、`xp_owner_logins`、`xp_owner_sessions`、`xp_owner_tokens`、`xp_owner_oauth_attempts`、`xp_owner_legacy_links`、`xp_owner_erasure_progress`），随 `xuanpu migrate` 迁。Postgres 运行角色需要这些表的 DML 权限；`v1.core` 一节里的默认权限语句已覆盖新建的表，不用另授权。

**工作者。** `owner.export`：导出、注销（断点续删）、过期清理；`owner.legacy_backfill`：只在 `legacy_backfill` 不是 `off` 时起，跑一遍就结束。

#### `v1.selfhost`

单人存储与部署（L2）：SQLite 后端、本机开通与找回链接。

**没有 `v1.selfhost` 配置段，没有字段。** 自托管只是换后端，开关在别处：

- 控制面用 SQLite：`control_plane.backend: sqlite`；库文件 `control_plane.sqlite.path`，不给就是 `<data_dir>/xuanpu.db`。
- 核心存储用 SQLite：`v1.core.backend: sqlite`；`v1.core.sqlite_path` 要写成**同一个**绝对路径，两者共用一个库文件（不给则核心存储另用 `<data_dir>/core.db`）；对象字节在库文件旁的 `<库名>-blobs/`。
- `xuanpu up` 首次运行时按以上写好 `config.yaml`，手册见[自托管](selfhost.md)。手工配时，`state`、`sandbox`、`object_store` 同样选 `local`。

SQLite 模式的几个边界：

- 旧 `/v1` 功能的 17 个子存储（B 层）是内存实现，**不跨重启**；打开时日志里有一行警告。
- 旧功能开关 `butler`、`knowledge`、`connections`、`organization`、`shared_matters`、`handoffs`、`approvals`、`capability_delivery`、`durable_execution`、`task_triggers`、`task_activity`、`google_contacts` 任何一项 `enabled: true`，启动即失败，错误里列出打开的项；改成 `false`，或改用 `control_plane.backend: postgres`。
- 身份存储是内存实现，这个模式下没有旧的 `/v1` 登录（账号、口令与登录由主人线提供）。
- 迁移用 `selfhost` 集合（只有 SQLite 方言），不碰 `controlplane` 集合。

#### `v1.events`

事件骨干与委托（L3）：事件分发、事件流（SSE）、概览与舞台。

字段都有默认值，数值都必须大于 0；写别的键会报错。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `v1.events.dispatcher_max_parallel` | `16` | 分发器同时处理的（主人，处理器）对的上限；某个处理器卡死会一直占一个名额 |
| `v1.events.dispatcher_reconcile_seconds` | `30` | 分发器兜底对账的间隔（秒）：遍历全部主人与处理器，补上丢失的提交提示 |
| `v1.events.dispatcher_page_size` | `200` | 分发器与事件流每次从日志读取的事件条数 |
| `v1.events.scheduler_tick_seconds` | `1` | 定时器与分发器工作者循环的最长睡眠（秒）；处理器失败、定时触发失败后的重试也按这个节拍检查（退避 1、5、30、120、600、3600 秒，之后每小时一次） |
| `v1.events.presence_grace_seconds` | `60` | 页面断开事件流后仍算在线的宽限（秒），刷新页面不算离线 |
| `v1.events.stream_idle_poll_seconds` | `5` | 事件流空闲时兜底重读日志的间隔（秒），补上丢失的提交提示 |
| `v1.events.stream_gap_grace_seconds` | `10` | 事件流遇到 seq 空洞时等它补上的宽限（秒），超过就记一条 WARNING 并越过 |
| `v1.events.stage_recent` | `200` | 舞台不带游标时给的最近事件条数 |
| `v1.events.overview_notifications_limit` | `20` | 概览通知块的条数 |

当前只支持单实例：分发与定时没有租约，不要同时跑多个服务进程指向同一个核心存储。全部定时装在内存里，启动时重建；对账每 `dispatcher_reconcile_seconds` 遍历全部主人。处理器连续失败时不会跳过，退避到每小时重试一次：每次失败记一条 WARNING（处理器名、主人、seq、事件类型、异常类名，不含 payload 与异常消息），游标文档里留下 `attempts`、`next_attempt_at` 与 `error_code`。分发器另有进程内计数（`DurableDispatcher.stats()`：送到条数、失败次数、停在退避里的对数），目前没有接到 `GET /metrics`，排查看日志与游标文档。定时触发失败按同样的退避重试，同一条定时只在第一次失败（或异常类变了）时记一条 WARNING，恢复时记一条 INFO，故障期间不刷屏。

#### `v1.agenda`

事务（L4）：事项、待办、日程、提醒、承诺与撞车判定（见[第一版事务](../architecture/agenda.md)）。事务全用核心存储的通用文档，没有自己的迁移集合。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `tight_gap_minutes` | `30` | 两条日程之间的间隔不足这么多分钟算「挨得太紧」（首尾相接也算）；`0` 表示只报重叠。范围 0–1440 |
| `source_write_timeout_seconds` | `10` | 写进正本（飞书、Google 的日历与待办）最多等几秒；超时按「写不进去」处理：先存在玄圃这边、告诉主人、稍后重试。范围 (0, 120] |
| `source_read_timeout_seconds` | `3` | 合并视图读每一家来源最多等几秒；超时的那一家这次算没读到，其余照常返回并写明是哪一家。范围 (0, 60] |

#### `v1.connections`

连接（L5）：主人自己的 Google、飞书与联网搜索，选正本。不写这一段也能启动；没配哪一家，连那一家时返回 409（`provider_not_configured`）。怎么在对方平台登记应用、权限与限制见[连接使用手册](connections.md)。

| 字段 | 缺省 | 含义 |
| --- | --- | --- |
| `redirect_base_url` | `public_url` | 平台对外的地址，如 `https://xuanpu.example.com`；回调地址是 `<redirect_base_url>/v2/connections/{google\|feishu}/callback`，要原样登记到对方平台。不写用顶层的 `public_url`，两个都没有就连不了任何一家；是 `https://` 时授权用的 Cookie 带 `Secure` |
| `return_path` | `/more/connections` | 回调办完后浏览器跳回的界面路径，查询串带结果 |
| `app_secrets_tenant` | `platform` | 平台应用 secret 存在保管库的哪个租户下；自托管只有一位主人时可填主人的 owner_id，用 `PUT /v1/secrets/<名字>` 写入（名字不要以 `conn-` 开头） |
| `google` | 无 | Google 应用：`client_id`（Google 的 client id）与 `client_secret_ref`（secret 在保管库里的密钥名，须符合密钥名规则）；不配就连不了 Google |
| `feishu` | 无 | 飞书应用：`client_id`（飞书的 app id）与 `client_secret_ref`；不配就连不了飞书 |
| `http_timeout_seconds` | `15.0` | 调对方接口的超时（秒） |
| `attempt_ttl_seconds` | `300` | 一次授权尝试的有效期（秒），过期的回调一律作废 |
| `refresh_lease_seconds` | `20.0` | 刷新令牌的租约时长（秒）：同一连接同时只有一个刷新，别的调用最多等这么久再用新令牌 |
| `google_mail_send` | `false` | Google 发信范围 `gmail.send` 的应用验证通过没有（第二版对外段 N1）。为假时 Google 的发邮件能力行带 `needs_verification: true`，授权或打开它报 400 `needs_verification`，发邮件只走飞书邮箱；验证通过后改成 `true`。第二版对外段关着时不起作用（见[应用验证](app-verification.md)） |

`client_id` 与 `client_secret_ref` 是 `google`、`feishu` 两小段里各自的键，写法见 `examples/xuanpu.yaml`。应用 secret 放进 `app_secrets_tenant` 租户下，配置里只写它的名字。

#### `v1.gate`

闸门与撤回（L6）：判定、等我定、留痕、撤回。

| 字段 | 缺省 | 含义 |
| --- | --- | --- |
| `sweep_hour` | `3` | 每天清理过期撤回快照与 30 天前已了结判定的钟点，0–23，按主人当地时间 |
| `undo_timeout_seconds` | `30.0` | 撤回时派发反向命令的超时（秒），必须大于 0；超时记结果不明，句柄停在 `unknown`：不再派发，也没有后续流程，只提示主人到原处核对，到期后由每日清理删掉 |

#### `v1.memory`

记忆（L7）：记什么、怎么检索、怎么忘。

| 字段 | 缺省 | 含义 |
| --- | --- | --- |
| `people_enabled` | `false` | 旧的人物接口 `/v1/people/**`（连同 Google 授权回调 `/v1/people/google/callback` 与事项反查 `/v1/workspace/items/{id}/people`）开不开。关着时这组接口不论登没登录都返回 404，与没挂一样；第一版的人物走记忆账本，旧接口只为过渡期留着。这个开关不依赖 `v1.enabled` |
| `max_entities` | `10000` | 每位主人最多记多少个实体（人、组织等），至少 1；到上限再建明确报错，不丢弃，忘掉之后腾出名额 |
| `max_assertions` | `100000` | 每位主人最多记多少条断言，至少 1；到上限再记明确报错，不丢弃，忘掉之后腾出名额 |

#### `v1.steward`

管家（L8）：对话、魂、委托与晨报。

| 字段 | 缺省 | 含义 |
| --- | --- | --- |
| `ack_window_seconds` | `3.0` | 收到一句话后等多久：窗口内办完就交回真回复，否则先回一条「在办」；大于 0、至多 5（产品目标：5 秒内回一句），超出配置校验拒绝启动 |
| `max_surfaced` | `3` | 一次回复或一份晨报最多点几件事，1–3；其余记下（`surfaced=false`），只在概览里看得到 |
| `stall_days` | `3` | 委托或事项几天没推进算停滞，至少 1 |
| `nudge_cooldown_days` | `7` | 同一件事提过之后多少天内不再提，至少 1 |
| `surface_dedupe_hours` | `24` | 同一件事多少小时内不重复点出，至少 1 |
| `onboarding_days` | `3` | 新主人头几天：每条回复最多附一句认识主人的问题；0 表示不问 |
| `max_rounds` | `6` | 一轮管家最多「想一步、做一步」几次，2–20；到了以一句确定性的话收尾 |
| `model_tier` | `balanced` | 管家对话用的模型档位：`fast`、`balanced`、`deep` |
| `history_page_max` | `200` | `GET /v2/conversation/messages` 一页最多几条，1–1000 |
| `butler_commands` | 见说明 | 管家在对话里能直接调的命令名单（每次调用都过闸门）。缺省：`agenda.create_todo`、`agenda.update_todo`、`agenda.complete_todo`、`agenda.reopen_todo`、`agenda.create_event`、`agenda.update_event`、`agenda.set_reminder`、`agenda.update_reminder`、`agenda.cancel_reminder`、`agenda.create_matter`、`agenda.update_matter`、`agenda.archive_matter`、`agenda.record_commitment`、`agenda.update_commitment`、`agenda.close_commitment`、`steward.snooze_followup`、`steward.cancel_followup`、`steward.dismiss_concern`、`vault.create_document`、`memory.create_entity`、`memory.correct`、`memory.reclassify_entity`、`memory.deactivate_entity`、`memory.reactivate_entity`。加载时校验：记忆的核实、撤回与忘记（`memory.confirm`、`memory.retract`、`memory.forget`、`memory.forget_entity`、`memory.forget_import`、`memory.restore_revision`、`memory.restore_entity`、`memory.merge_entities`、`memory.unmerge_entities`），删除主人数据（`agenda.delete_todo`、`agenda.delete_event`、`agenda.delete_commitment`、`agenda.delete_matter`、`agenda.discard_invitation`、`vault.delete_file`），魂、名字与对外名义（`steward.update_soul`、`steward.reset_soul`、`steward.set_butler_name`、`steward.set_outward_name`），`governance.resolve_decision`、`governance.undo`、`notify.update_settings`，以及 `identity.`、`owner.`、`account.`、`accounts.`、`settings.`、`models.`、`connections.`、`usage.` 开头的命令写进来就报错；效应不是 `owner_domain` 的命令组合时记 ERROR、不给管家用 |

#### `v1.workshop`

匠人（L9）：文件、成果、并行与接力。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `v1.workshop.max_parallel_jobs` | `3` | 同一主人同时在跑的派工上限，1–16；多出来的排队，前面有一件结束才开始 |
| `v1.workshop.max_job_seconds` | `900` | 一次尝试（匠人干一遍）最长多少秒，大于 0；超时关沙盒、派工 `failed(timeout)`。验收不过重做的那一次另起时限，所以一件派工最长约两倍 |
| `v1.workshop.purge_after_days` | `30` | 资料库里删掉的文件保留多少天，至少 1；期间可撤回（`vault.undelete_file`），到期由定时真删（文档、成果记录与全部版本的字节） |
| `v1.workshop.sandbox_python` | `python3` | 沙盒里跑技能脚本的解释器。本机后端写宿主上的解释器（建议写绝对路径）；Docker 后端写镜像里的解释器 |
| `v1.workshop.extra_readable_roots` | 空 | 沙盒里额外可读的目录。**本机后端必须把解释器与技能脚本依赖（`python-docx`、`openpyxl`、`matplotlib` 等）所在的目录列进来**，否则脚本起不来：Python 虚拟环境要列虚拟环境目录（`sys.prefix`）与它背后的解释器安装目录（`sys.base_prefix`）。Docker 后端按原路径只读挂载进容器。列进来的目录对所有匠人可读，只放解释器与依赖 |
| `v1.workshop.workspace_dir` | 空（`<data_dir>/workshop`） | 各派工工作区的根目录，下面是 `<owner_id>/<job_id>-<attempt>/`；每次尝试结束（成败、取消）都整个删掉 |
| `v1.workshop.artisans_dir` | 空（仓库里的 `plugins/artisans`） | 匠人包目录，每个子目录一位匠人；有一个包不合规，名册整体报错 |
| `v1.workshop.max_output_bytes` | `20971520`（20 MiB） | 一次交付的字节上限：每个成果文件不超过它（验收），清单加全部成果的导出总量也不超过它；至少 1 |

**只能单实例（硬性要求，已强制）。** 第一版的匠人调度只支持一个服务实例：两个实例会把对方正在跑的派工当成「干到一半」重新排队，同一件活跑两遍。启动时先拿单实例锁（见[单实例运行与停机](#单实例运行与停机)），同一数据目录或同一控制面库上的第二个实例报「数据目录 … 已有一个玄圃实例在运行」并拒绝启动；`xuanpu up --reset-password` 也要先停掉正在跑的服务。

**沙盒后端。** 匠人用 `server.sandbox` 选的后端，断网、只读包目录与 `extra_readable_roots`、只写自己的工作区。正式部署用 `docker`：输入只读挂载，销毁容器时全部进程一起没。`local`（seatbelt / bubblewrap）**只供开发**，启动时记一条 WARNING：没有只读挂载，输入复制进工作区并改成只读权限，但沙盒里的进程能把权限改回去（只影响这次工作区的副本，不碰资料库）；不限内存与 CPU；`fork` + `setsid` 脱离进程组的子进程在派工收尾后还活着；`/usr`、`/opt`、`/etc`（macOS 还有 `/Library`、`/System` 等）总是可读。

**数据不能放在沙盒可读的目录下。** `data_dir`、`v1.workshop.workspace_dir`、SQLite 库文件与它旁边的对象字节目录、本机对象存储目录，只要（解析后）落在 `extra_readable_roots`、匠人包目录或本机后端的系统可读目录（`/usr`、`/opt`、`/etc`、`/Library` 等）之下，启动就报错拒绝，报错里写明是哪个路径在哪个可读目录下。沙盒后端不可用时派工 `failed(sandbox_unavailable)`，不会退回无隔离执行。

**沙盒镜像要带的东西**（`docker` 后端的 `server.sandbox.image`；本机后端则是 `extra_readable_roots` 里那套 Python）：Python 3.12、`python-docx`、`openpyxl`、`matplotlib`（版本与 `pyproject.toml` 一致），以及一套开源中文字体（如 Noto Sans CJK），否则图表里的中文是方框。默认的 `python:3.12-slim` 不带这些；镜像归 L2（设计稿第 8 节请求 5）。Docker 下的匠人执行还没有在真 Docker 上跑过。

设计与行为见[匠人与资料库](../architecture/artisans.md)。

#### `v1.usage`

模型与用量（L10）：主人自己的模型密钥、计量与上限。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `v1.usage.allow_private_base_url` | `false` | 主人填的模型接口地址能不能落在内网。关着（云上）：回环、私有、链路本地地址一律拒绝。自托管写 `true`：允许回环与私有地址（接本机模型）。已知的云元数据地址（`169.254.169.254`、`fd00:ec2::254`、`100.100.100.200`、`169.254.170.2`）不管开不开都拒绝——其中 AWS 的 IPv6 元数据地址按类别是私有地址，是单列出来拒的；其他链路本地、非公网地址也一律拒绝。检查在每次调用前按此刻的解析结果做。`xuanpu up` 现在还不写这一项，自托管要接本机模型需手动在配置里写 `true` |
| `v1.usage.provider_retry_delay_seconds` | `1.0` | 模型服务商返回 429、5xx 或传输出错、且这次还没交出任何内容时，重试一次前等多久（秒，不小于 0） |

设计与行为见[模型与用量](../architecture/models-usage.md)。

#### `v1.notify`

通知（L11）：投递、静默时段与每日次数。主人的晨报时间、静默时段、每天次数是主人自己的设置（「更多」→ 设置，或 `PUT /v2/notifications/settings`），不在配置文件里；这里只配发信通道。不配 `smtp` 时不发邮件（通知只在页面里），注册验证、找回口令这类事务邮件会报 `email_not_configured`（503）。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `v1.notify.public_base_url` | 空（用 `server.public_url`，也没配用 `http://localhost:8000`） | 邮件里「回到玄圃」的链接 |
| `v1.notify.smtp.host` | （必填） | SMTP 主机；托管服务（如 Amazon SES）填它的 SMTP 端点 |
| `v1.notify.smtp.port` | `587` | 端口；465 端口配 `use_tls: true` |
| `v1.notify.smtp.starttls` | `true` | 连上后升级 TLS（`use_tls` 为真时不用） |
| `v1.notify.smtp.use_tls` | `false` | 一连上就是 TLS |
| `v1.notify.smtp.username` | 空 | 登录名；不填表示不登录 |
| `v1.notify.smtp.password_secret` | 空 | 口令在密钥库里的名字（口令本身不写进配置文件） |
| `v1.notify.smtp.password_tenant` | `operator` | 口令所在的密钥库租户：云上放运营方保留名下；自托管填主人的 owner_id |
| `v1.notify.smtp.from_address` | （必填） | 发件人地址 |
| `v1.notify.smtp.timeout_seconds` | `10` | 连接与每条命令的超时（秒） |

口令要先写进密钥库：租户是 `password_tenant`、名字是 `password_secret`，发信那一刻才解出来。自托管时 `password_tenant` 填主人的 owner_id（影子租户与主人同号），以该租户身份经 `PUT /v1/secrets/<名字>` 写入；云上运营方保留租户的写入工具第一版还没有，要由部署脚本直接写密钥库。设计与行为见[通知](../architecture/notify.md)。

#### `v1.baseline`

底线修复（L14）：第一版先把造匠、能力市场、浏览器插件、IM 外推关掉，进程内插件逐个开关。**这一段管的是旧路径，不论 `v1.enabled` 开没开都生效**；默认值就是第一版的安全状态，不写这一段即可。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `forge_enabled` | `false` | 造匠与发布节点接口（`/v1/forge/**`、`/v1/releases/**`）。关着时全部 404，管家的 `forge_artisan` 回「造匠没有开放」。打开也只给租户管理员，草稿代码不在主机上执行（L2 一律不通过），发布一律拒绝 |
| `marketplace_enabled` | `false` | 能力市场（`/v1/marketplace/**`）。关着时全部 404 |
| `builtin_plugins` | 见下 | 进程内置后端插件逐个开关，键是插件 id。只写要改的键，其余取默认；写了不认识的 id 配置校验失败、拒绝启动 |

`builtin_plugins` 的默认值：`custom-records`、`topic-watch`、`proactive-briefing`、`people-graph`、`doc-taxonomy` 开；`browser-sandbox`、`im-outreach` 关。

- `browser-sandbox` 在服务进程里启动 Chromium，违背 [ADR 0034](../decisions/0034-unified-plugins.md) 第 2 条（外来代码不进内核进程），它的「批准」还可以被调用方自己填。只在试点确实要用时由运维打开，并清楚这是在等第 4 波把它移出进程。
- `im-outreach` 第一版没有真实的飞书、企业微信发送器：打开它而没有注入发送器时挂载被拒，**平台启动失败**。它的卡片不再带批准、驳回按钮（拍板只在玄圃里做），回调签名密钥按租户存在保管库（名字 `im-outreach-hmac`，平台自管，租户的密钥接口写、删它都会被拒；业务包的连接器也不许引用它：发布时整包 `package_invalid`，运行时按清单取密钥的地方再拒一次）；数据目录下旧的 `secrets/im_outreach_hmac.key` 在每次启动时删除，以前发出的卡片只剩「查看」。

示例（打开浏览器插件，其余不变）：

```yaml
v1:
  baseline:
    builtin_plugins:
      browser-sandbox: true
```

与这一段一起生效、但写在别处的两条启动检查：

- `durable_execution`、`task_triggers`、`task_activity` 任一 `enabled: true` 而 `tenant_ids` 为空时拒绝启动，错误里写出是哪个字段（如 `durable_execution.tenant_ids`）。以前空名单表示「全部租户」，第一版不再这样；要开就列出租户。
- 进程级插件的卸载与重新挂载（`POST /v1/plugins/{id}/unmount`、`/mount`）只给平台管理员（根凭据），留痕记在作用域 `_platform` 下。

> 生产装配（`server/bootstrap.py`）把 `v1.baseline` 传给平台的那一行由协调者加（L14 设计稿第 8 节请求 3）；在那之前生产按上表默认值运行，配置里写的这一段不生效。

### 第二版配置（`v2`）

配置里的 `v2` 指产品的第二个版本；HTTP 的 `/v2/` 前缀是接口版本，两者无关。

第二版建在第一版上：只有 `v1.enabled` 与 `v2.enabled` 都开着才生效，某一段再要它自己的 `enabled` 开着。不写 `v2` 段时第二版关着，第一版的行为、接口与以前完全一样。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `v2.enabled` | `false` | 总开关。显式写成 `true` 而 `v1.enabled` 为 `false` 时配置校验报「第二版建在第一版上：先开 v1.enabled」，拒绝启动 |
| `v2.<段>.enabled` | `true` | 每段自己的开关；总开关关着时不起作用 |
| `v2.<段>.butler_commands` | 见各段 | 这一段生效时，管家能经命令目录调的领域命令。一般不用改 |

七个段：`outbound`、`grants`、`silence`、`inquiry`、`relation_map`、`push`、`research`。现在各段只有开关与初始值，行为由第 3 波各线接上；各线加键时在自己那一小节里写明。

#### `v2.outbound`

对外渠道（N1）：替主人发邮件、消息、会议邀请，回复收到的邀请，撤回发出的邀请。段生效时连接多出三种发送能力，要主人在「更多 › 连接」里自己打开；Google 发邮件还受 `v1.connections.google_mail_send` 管。怎么工作见[对外发送与邀请](../architecture/outbound.md)。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `butler_commands` | `["outbound.edit_draft"]` | 管家只经命令目录改稿；建稿与发送走管家的专用工具，不进命令目录 |
| `invitation_horizon_days` | `30` | 收到的邀请读今后多少天的（1–365） |
| `invitation_scan_minutes` | `30` | 主人有含回邀请的长期授权时，每多少分钟定时读一次主日历（≥ 1）；没有这种授权就不定时读 |
| `invitation_refresh_minutes` | `5` | 看邀请列表时，距上次读主日历超过多少分钟就先再读一次（≥ 1） |
| `max_recipients` | `20` | 一份拟稿收件人加抄送的上限（1–20） |
| `body_max_chars` | `20000` | 正文的字数上限（1–20000） |
| `preview_chars` | `500` | 对话里拟稿卡的正文预览字数（≥ 1） |
| `resolve_cache_seconds` | `60` | 按称呼认人的结果缓存多少秒（≥ 0，0 表示不缓存） |

#### `v2.grants`

长期授权（N2）：主人给的「这类事不用每次问我」。授权必写到期。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `default_days` | `90` | 主人没写到期时默认多少天 |
| `max_days` | `365` | 到期最长多少天 |
| `expiry_notice_days` | `7` | 到期前多少天提醒主人 |
| `butler_commands` | `[]` | 无（管家只经扩展工具 `grants_propose` 复述成卡；确认、收回、延期只许主人） |

段生效时多出：命令 `grants.*` 六条与查询 `grants.list`、`grants.uses`（「更多 · 长期授权」一栏）、`/v2/grants*` 六条接口、`workflow.TimerFired` 处理器 `governance.grants`（主题 `grants.expire`、`grants.expiry_notice`、`grants.schedule`、`grants.proposal_expire`）、`governance.GrantScheduleDue` 处理器 `steward.grants`、管家扩展 `grants`。不用跑迁移（只用文档集合 `governance.grant`、`governance.grant_use`）。按称呼给授权要先接上对外渠道（N1 的认人目录），没接时建授权报 `grant_invalid`「对外渠道还没接」。

#### `v2.silence`

久不回（N3）：主人久不回时，管家先说好的打算到点怎么办。等到 `min(default_hours, 期限 − deadline_margin_hours)`。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `default_hours` | `24` | 默认等主人多少小时（1–168） |
| `deadline_margin_hours` | `2` | 离这件事的期限至少留多少小时 |
| `remind_before_hours` | `2` | 到点前多少小时再提醒一次 |
| `min_wait_minutes` | `30` | 能等的时间短于它就不等，交主人定 |
| `butler_commands` | `[]` | 无 |

段生效时多出：命令 `silence.update_settings`、`silence.hold` 与查询 `silence.settings`、`silence.watches`（「更多 · 设置」一栏）、`GET|PUT /v2/silence/settings`、处理器 `governance.silence`（订阅 `GateDecided`、`DecisionMade`、`DecisionWithdrawn`、`EffectRecorded`、`outbound.DraftEdited`、`outbound.DraftDiscarded` 与定时主题 `governance.silence_due`、`governance.silence_remind`、`governance.silence_sweep`）、管家扩展 `silence`。不用跑迁移（只用文档集合 `governance.silence_settings`、`governance.silence_watch`）。

主人自己的设置在「更多 · 设置」或 `PUT /v2/silence/settings`：`hours` 是这位主人等多久（1–168，没设过取上表的 `default_hours`），`enabled: false` 关掉久不回——之后的事一直等主人定；关掉或改时长之前已在等的事照原来说好的时间办，结果里的 `pending_with_wait` 告诉主人还有几件，不想让它们自己办就在「等我」里拒绝，或在对话里说「先别发」。钱、组织审批、碰过外面读来内容的、回应外来邀请或消息的事永远不会自己办。到点前 2 小时提醒一次（落在静默时段里就提前到静默开始前 15 分钟）；做没做都回报一条，不占每天三次。

#### `v2.inquiry`

查证（N4）：管家替主人查清一件事，查到的一律标「待核实」。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `max_searches` | `3` | 一次查证最多搜几次 |
| `max_reads` | `5` | 一次查证最多读几个网页 |
| `watch_min_interval_hours` | `24` | 「盯着」一件事最短多少小时查一次；只收 ≥ 24 |
| `butler_commands` | `["inquiry.open"]` | 管家能开查证 |
| `max_gap_per_day` | `5` | 主人没开口、管家判定明摆着要查的，每位主人每天至多查几件（主人本地日）；多的记成线索 |
| `max_watches` | `10` | 同时至多盯几条 |
| `watch_default_days` | `30` | 「盯着」默认盯几天 |
| `watch_max_days` | `90` | 「盯着」最长盯几天 |
| `check_timeout_seconds` | `45` | 对话里当轮快查的总时长 |
| `background_timeout_seconds` | `120` | 「更多」里开的查证在后台跑的时长 |

段生效时多出：命令 `inquiry.open`、`inquiry.cancel` 与查询 `inquiry.list`（「更多 · 事项」一栏）、`GET /v2/inquiries`、`GET /v2/inquiries/{id}`、处理器 `steward.inquiry`（订阅 `steward.InquiryOpened`、`workflow.TimerFired` 的 `steward.inquiry.watch` 主题、`workshop.JobAccepted`、`workshop.JobFailed`）、管家扩展 `inquiry`。不用跑迁移（只用文档集合 `steward.inquiry`）。到外面查要主人连着联网搜索（「连接」里的搜索设置）；没连时管家照实说「这件事我没法到外面查」并记成待核实的线索。查到的一律是待核实，主人在记忆里确认了才算已证实。

#### `v2.relation_map`

关系图与语义检索（N5）。核心存储是 Postgres 时，打开第二版与这一段之后要跑一次 `xuanpu migrate` 建向量表。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `max_hops` | `3` | 关系图最多走几跳 |
| `vector_max_rows` | `20000` | 每位主人的向量索引最多多少条（1,000–100,000） |
| `vector_dims` | `512` | 向量维数 |
| `semantic_min_score` | `0.30` | 语义检索的最低分，低于它的不算命中 |
| `index_batches_per_run` | `10` | 每轮建索引最多处理几批 |
| `cache_max_mb` | `256` | 内存缓存上限（MB） |
| `context_timeout_seconds` | `2.5` | 给管家取关系上下文的时限（秒） |
| `embed_timeout_seconds` | `2.5` | 一次向量化的时限（秒） |
| `butler_commands` | `["memory.link"]` | 管家能连两条记忆 |

段生效时多出：迁移集合 `memory_vector`（表 `xp_vectors`）、命令 `memory.link`、`memory.unlink`、`memory.resolve_contradiction`（与撤回用的 `memory.reopen_contradiction`）、查询 `memory.related`、`memory.contradictions`、`memory.semantic_status`、`GET /v2/memory/related`、`/contradictions`、`/semantic`、处理器 `memory.vector_index`（订阅 `workflow.TimerFired` 的 `memory.vector_sweep`、`memory.vector_reconcile` 两个主题与账本的断言、合并事件）、管家扩展 `relation_map`。启动后给每位主人重建一次关系与矛盾投影（段关着那些日子记下的补上，定时主题 `memory.map_rebuild`），给还没有索引状态的主人回填（第 n 位延后 n×7 秒起排，每分钟约 640 条；2,000 条约 4 分钟），每天主人当地 03:30 对账。语义检索只用主人在「模型」里配的 OpenAI 密钥（`text-embedding-3-small`、512 维，计进用量的 `indexing` 桶，快到月上限先停）；兼容接口不提供，`GET /v2/memory/semantic` 的 `reason` 是 `unavailable`，照常用文字检索。导出项 `memory_vector`（导出为空，注销删向量）不看段开关，一直登记：开过又关的主人注销时向量照样删干净。每位主人至多 `vector_max_rows` 条，满了不淘汰，暂停语义检索、退回文字检索，忘掉或撤回降到九成五以下自动恢复。

#### `v2.push`

浏览器推送（N6）：页面关了，要紧的事推到主人登记过的浏览器（Chrome、Edge、Firefox、macOS 13 起的 Safari；iPhone、iPad 要先把玄圃添加到主屏幕）。推送只是通知的一个渠道，静默时段、每天三次、轻重照旧；推送里只有按种类定死的一句话，不带标题、正文与人名。怎么工作见[通知](../architecture/notify.md)的「推送渠道」。

**要 https**：浏览器只在 `https`（或 `localhost`）下给推送；局域网 `http://` 自托管收不到推送，页面关时靠邮件。

**VAPID 密钥**按这个顺序取：配置里给了 `vapid_private_key` 就用（同时给了 `vapid_public_key` 却与私钥不配对、或只给了公钥，启动报 `VapidConfigError`）；没给就在启动就绪时从密钥库（租户 `vapid_tenant`、名字 `vapid_secret_name`）取；再取不到就生成一把存进去（日志 INFO「已生成推送密钥并存进保管库」），之后一直用它——自托管不用手配密钥对。删了密钥库里的那把会生成新的，旧订阅在下次推送时被推送服务拒收（403）而清理，主人再进「我 · 通知」时浏览器自动重订。联系方式取 `vapid_subject`，没给就用 `https` 的 `public_url`；两者都没有时启动日志记一条 WARNING「推送缺联系地址（v2.push.vapid_subject），先不开」，推送接口 404、设置里不出现推送，不阻塞启动。

段生效时多出：渠道 `web_push`、命令 `notify.remove_push_subscription` 与查询 `notify.push_subscriptions`（「更多 · 设置」一栏）、`notify.update_settings` 多一项 `push_enabled`、`/v2/push/*` 六条接口（见 [HTTP 接口](../architecture/http-api.md)）。不用跑迁移（只用文档集合 `notify.push_subscription`）。推送服务的出网是 `fcm.googleapis.com`、`updates.push.services.mozilla.com`、`*.push.apple.com`、`*.notify.windows.com` 的 443 端口，有出网白名单时要放行。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `vapid_public_key` | 无 | VAPID 公钥 |
| `vapid_private_key` | 无 | VAPID 私钥；写配置时用 `${…}` 经环境变量传入 |
| `vapid_subject` | 无 | VAPID 联系方式（`mailto:` 或 `https:` 地址） |
| `ttl_seconds` | `3600` | 推送在推送服务里最多留多少秒 |
| `vapid_tenant` | `operator` | 私钥所在的密钥库租户 |
| `vapid_secret_name` | `push-vapid-private` | 私钥在密钥库里的名字 |
| `endpoint_hosts` | `fcm.googleapis.com`、`updates.push.services.mozilla.com`、`web.push.apple.com`、`*.push.apple.com`、`*.notify.windows.com` | 订阅地址只认这些推送服务的主机，`*.` 开头是子域通配 |
| `max_devices` | `10` | 每位主人最多登记几台设备 |
| `max_per_hour` | `30` | 每位主人每小时最多推几条；超了的那条不推（`rate_limited`，记 WARNING），页面里与邮件不受影响 |
| `recheck_seconds` | `90` | 页面刚关（断开后 60 秒内仍算在线）时来的要紧事，过多少秒再看一次主人在不在、读没读，不在就推 |
| `butler_commands` | `[]` | 无 |

#### `v2.research`

调研匠人、匠人联网代理、读网页与会诊（N7）。段生效（`v1.enabled`、`v2.enabled`、本段 `enabled` 都开着）时名册里才有调研匠人 `researcher`；读网页挂在主人的联网搜索连接上——主人在「更多 › 连接」里关了搜索（或选了搜索密钥却没连），管家与匠人就既不搜也不读网页。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `web_read_max_bytes` | `2000000` | 读一个网页最多取多少字节（解压后同样封顶） |
| `web_read_timeout_seconds` | `10` | 读一个网页的时限（秒，1–60，含解析、连接、所有跳与抽正文） |
| `consult_max_artisans` | `4` | 一次会诊最多请几位匠人（2–4） |
| `web_search_per_job` | `8` | 匠人每次尝试至多搜几次（1–20） |
| `web_read_per_job` | `12` | 匠人每次尝试至多读几页（1–30） |
| `web_read_ports` | `[80, 443]` | 读网页只连这些端口（至少一个）；自托管要读别的端口可加（自负） |
| `web_read_max_redirects` | `5` | 至多跟几跳重定向（0–10），每跳重新核对地址 |
| `web_read_text_chars` | `8000` | 交给匠人的正文至多多少字（1000–20000） |
| `butler_commands` | `[]` | 无（会诊由管家的规划工具发起，不经命令目录） |

读网页拒内网、回环、链路本地、运营商级 NAT、云元数据地址及 IPv4 映射/NAT64/6to4 嵌入的这些地址，连接时解析即核即连（防 DNS 重绑定）；这些不可配置。

### 第三版配置（`v3`）

第三版（组织的玄圃、官方市场与插件出进程、自己长本事）建在第一、二版上：只有 `v1.enabled`、`v2.enabled` 与 `v3.enabled` 都开着才生效，某一段再要它自己的 `enabled` 开着。不写 `v3` 段时第三版关着，第一、二版的行为、接口与以前完全一样。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `v3.enabled` | `false` | 总开关。显式写成 `true` 而 `v1.enabled` 或 `v2.enabled` 为 `false` 时配置校验报「第三版建在第一、二版上：先开 v1.enabled 与 v2.enabled」，拒绝启动 |
| `v3.<段>.enabled` | `true` | 每段自己的开关；总开关关着时不起作用 |
| `v3.<段>.butler_commands` | 见各段 | 这一段生效时，管家能经命令目录调的领域命令。一般不用改 |

七个段：`federation`、`organization`、`compartments`、`market`、`plugin_host`、`evolution`、`learning`。现在各段只有开关与初始值，行为由第 4 波各线接上；各线加键时在自己那一小节里写明。

#### `v3.federation`

签名身份与互联（O1）：每个玄圃的签名身份，组织邀请与加入，同一台服务器上的两个玄圃也经互联协议往来。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `invite_ttl_hours` | `72` | 组织邀请多少小时内有效（≥ 1） |
| `replay_window_seconds` | `300` | 信封时间戳与本机时钟允许相差多少秒，配合 nonce 防重放（≥ 1） |
| `outbox_max_retries` | `5` | 发件箱一封信封最多重试几次（≥ 0） |
| `allow_http_loopback_only` | `true` | 只许 `https://` 与同机 `loopback://` 端点，明文 `http://` 仅限回环地址 |
| `butler_commands` | `[]` | 无（加入、退出组织只许主人亲手做） |

#### `v3.organization`

组织上下文与席位（O2）：组织把活派给席位，组织目标同时不超过 5 条。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `max_active_goals` | `5` | 同时生效的组织目标上限（1–5） |
| `default_sla_hours` | `24` | 新席位默认多久要回（小时，1–720） |
| `butler_commands` | `["organization.dispatch_seat"]` | 组织管家只能派活到席位；改席位、目标、制度只许唯一管理员 |

#### `v3.compartments`

隔间、跨隔间与退出（O3）：每家组织在主人这边各占一个隔间，退出后清掉工作缓存。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `purge_cache_on_exit` | `true` | 退出组织时默认清掉该隔间的工作缓存与组织引用（本人笔记保留） |
| `butler_commands` | `["compartments.respond_assignment"]` | 成员管家能回应组织交办（接、推、商量改期、交成果）；退出组织只许主人 |

#### `v3.market`

官方市场与插件签名（M1）：在线目录与离线镜像走同一套 Ed25519 验签。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `index_url` | `https://market.lumorax.ai/v1/index.json` | 官方市场目录地址 |
| `official_public_keys` | `[]` | 信任的官方签名公钥（`ed25519:<base64url>`）；空表示还没有可信根，一切官方验签都不通过 |
| `mirror_dirs` | `[]` | 离线签名包镜像目录 |
| `fetch_timeout_seconds` | `15` | 拉目录与下载包的时限（秒，≥ 1） |
| `max_archive_bytes` | `20000000` | 一个插件包最大多少字节（≥ 1） |
| `butler_commands` | `[]` | 无（装插件只许主人或组织管理员） |

#### `v3.plugin_host`

插件出进程与按主人托管（M2）：外来代码不进内核进程。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `worker_idle_seconds` | `300` | 进程外 worker 空闲多少秒后收掉（≥ 1） |
| `worker_call_timeout_seconds` | `30` | 一次调 worker 的时限（秒，≥ 1） |
| `browser_max_pages` | `2` | 浏览器沙盒同时最多开几页（≥ 1） |
| `sandbox_test_timeout_seconds` | `30` | 沙盒里跑草稿单测的时限（秒，≥ 1） |
| `out_of_process_connections` | `true` | 第一版的连接移到进程外 worker 里跑 |
| `butler_commands` | `[]` | 无 |

#### `v3.evolution`

进化流水线与 L0 裁判（E1）：新本事先过评测、再经人批准，一键可退。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `min_l3_closure` | `0.80` | 造匠 L3 行为评测闭环率的下限（0–1） |
| `max_l3_over_proactive_delta` | `0.02` | 过度主动率比基线最多高多少（0–1） |
| `share_preview_ttl_minutes` | `30` | 脱敏分享预览多少分钟内有效（≥ 1） |
| `butler_commands` | `[]` | 无（批准、回退、分享只许主人） |

#### `v3.learning`

越用越懂与自己长本事（E2）：纠正一次就记住，反复出现的事提议新本事。

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 段开关 |
| `repeat_threshold` | `3` | 同类事反复出现几次才算一个模式（≥ 2） |
| `pattern_window_days` | `14` | 在多少天的窗口里数重复（≥ 1） |
| `max_proposals_per_week` | `2` | 每周至多提议几项新本事（≥ 0） |
| `butler_commands` | `[]` | 无 |

## 初次部署

```bash
# 1. 生成凭据。根凭据交给平台管理员保管；摘要和主密钥进配置（经环境变量）
xuanpu keygen root
xuanpu keygen master
xuanpu keygen metrics      # 可选：要开指标端点时生成抓取令牌（见「指标」）

# 2. 建控制面的表，第一版开着且核心存储是 Postgres 时连同核心与各线的表（见「第一版配置」）；
#    状态面的表在每个租户第一次对话时自动建
xuanpu migrate --config /srv/xuanpu/xuanpu.yaml

# 3. 启动
xuanpu serve --config /srv/xuanpu/xuanpu.yaml

# 4. 探活
curl http://127.0.0.1:8420/healthz
```

控制面的表结构落后于代码时，`serve` 会在启动时直接报错退出，不会带着旧表结构跑。

之后开通租户、签发凭据的步骤见[快速上手](quickstart.md#3-开通租户)。

### 反向代理

平台只说 HTTP。对外提供服务时前面放一个做 TLS 的反向代理，并注意事件流：

- 关闭响应缓冲（平台已带 `X-Accel-Buffering: no`，nginx 会照办）；
- 读超时大于 15 秒（平台每 15 秒发一次保活）；
- 发布业务包的请求体最大 64 MiB；
- 启用飞书登录时，对 `/v1/auth/feishu/*` 按来源地址限速（比如每个地址每分钟几十次）。这两个接口不需要凭据，正常员工一次登录各访问一次。`/v1/identity/feishu/events/*`（飞书事件回调）也不需要凭据，同样限速，并且要允许飞书的服务器访问到。

`/console/` 是控制台的静态页面，不需要的话在代理上屏蔽这个路径。`/metrics` 只给 Prometheus 抓，不要对外暴露。框架自动生成的接口描述 `/openapi.json` 与 `/docs`、`/redoc` 都是关着的：

```bash
curl -i localhost:8420/openapi.json
# HTTP/1.1 404 Not Found
# …
# {"detail":"Not Found"}
```

### 核心存储的数据库角色（Postgres，行级安全）

核心存储（文档、事件、检索、对象元数据，迁移集合 `core`）是许多主人共用一个库，靠行级安全按主人隔离。它还没有接入 `xuanpu migrate` / `serve`，接入之后也照下面的要求配角色。要两个角色：

- **迁移角色**：执行 `core` 迁移，也是迁移建出的函数 `owner_ids()` 的属主。它必须是超级用户，或者有 `BYPASSRLS`。否则这个函数受行级安全约束，查不到任何主人，内核启动时就不会重建定时器、不会对账。托管 Postgres（RDS、Cloud SQL）的主用户通常两者都不是，要另建一个有 `BYPASSRLS` 的角色来跑迁移。
- **运行时角色**：服务的连接池用它登录。它必须是 `NOSUPERUSER NOBYPASSRLS`，因为超级用户和有 `BYPASSRLS` 的角色总是绕过行级安全。

迁移之后，用迁移角色建运行时角色并授权（`<schema>` 换成实际的 schema）：

```sql
CREATE ROLE xuanpu_app LOGIN PASSWORD '…' NOSUPERUSER NOBYPASSRLS;
GRANT USAGE ON SCHEMA "<schema>" TO xuanpu_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "<schema>" TO xuanpu_app;
GRANT EXECUTE ON FUNCTION "<schema>"."xp_owner_ids"() TO xuanpu_app;
```

`PostgresStorage.open` 打开时会核对这两条，不满足就报 `RoleSetupError`，指明是哪个角色、缺了或多了什么，不会带着失效的隔离继续跑。例如连接池误用了 `postgres`：

```
运行时角色 'postgres' 有 SUPERUSER、BYPASSRLS，会绕过行级安全，主人隔离不由数据库强制。请让连接池用 NOSUPERUSER NOBYPASSRLS 的角色登录
```

另外两点：

- 连接池的上限要大于同时开着的事务数：一个事务占一条连接，事务里读已提交的数据还要另取一条。
- 迁移会执行 `CREATE EXTENSION IF NOT EXISTS pg_trgm`，迁移角色需要建扩展的权限（PG13 起 pg_trgm 是可信扩展，有库的 `CREATE` 权限即可）。

## 单实例运行与停机

R0 只支持 `execution_mode: single_instance`。每套控制面只运行一个服务进程，包含会话、
主动扫描、提醒与身份维护；禁止多副本和多 worker。第二进程启动时先争持有权，失败即退出，
不能先启动后台工作。Compose 使用一个平台副本；扩容会被相同控制面的持有锁拒绝。

PostgreSQL 控制面使用独立连接上的会话级咨询锁，范围为当前数据库与控制面 schema/前缀。
该连接不占业务连接池的额度，不能经过事务池代理。连接终止通知到达后同步停接计算请求，
健康接口与新 HTTP 请求返回 `503 runtime_unavailable`，随后关闭在途、准备任务和全部后台工作。
不自动重连继续旧工作，需要进程退出并重新启动。已有外部请求可能已经执行或稍后完成，
咨询锁不是存储 fencing，不能据此承诺外部写入严格一次。

memory 与 SQLite 控制面锁相同 `data_dir/instance.lock`（非阻塞 `flock`，进程退出即由系统释放）。不同数据目录不互斥：把 `v1.core.sqlite_path` 指到数据目录外、再让两个数据目录共用它，锁拦不住，不要这样配。
以 Python 库直接组装 PostgreSQL 平台时，须显式注入 `PostgresInstanceGuard`；配置启动入口已代为装配。

正常停机先停止接受新工作，取消主动、提醒、路由和身份后台，再按 `shutdown_drain_seconds`
等待已提交对话；取消并等待准备中的请求退出，释放引擎、运行时和审计后才释放实例锁。
清理失败则记录错误并保留持有权，必须终止旧进程，不能启动第二实例绕过。
`serve` 的 HTTP 收尾另有 `shutdown_drain_seconds + 5` 秒窗口；各存储操作没有统一硬超时。
升级采用“停旧进程、迁移、启动新进程”，不并行滚动。旧会话租约未到期时，重启可能需要等待。

横向扩容开放前还需存储 fencing、跨实例并发配额、状态接管及外部结果核实测试。
崩溃中的审批或写动作禁止自动重发：回执 `outcome_unknown` 必须核实，不能按超时清理后再执行。

## 凭据与密钥

| 东西 | 在哪 | 丢了会怎样 |
| --- | --- | --- |
| 根凭据 | 平台管理员手里。平台只存摘要 | 重新生成一个，换掉配置里的 `root_key_hash`，重启 |
| 主密钥 | 配置（经环境变量） | **租户存的密钥全部无法解开**，只能让租户重新录入 |
| 租户 API key | 调用方手里。平台只存摘要 | 吊销后重新签发 |
| 租户密钥 | Postgres 里，AES-256-GCM 加密，与租户和密钥名绑定 | — |

### 轮换主密钥

```yaml
master_keys:
  k1: ${XUANPU_MASTER_KEY_OLD}
  k2: ${XUANPU_MASTER_KEY_NEW}
primary_master_key: k2          # 新写入的用 k2；k1 留着，旧密文还要靠它解
```

1. 加入新密钥并把 `primary_master_key` 指向它，停旧进程后重启唯一实例。
2. 让每个租户把密钥重新写一遍（`PUT /v1/secrets/<名字>`，取值不变也行）——重写后就是用新主密钥加密的。**目前没有批量重新加密的工具。**
3. 确认没有旧密文之后，从配置里删掉旧主密钥。

删早了的后果：用旧主密钥加密的密钥在使用时报 `500 secret_corrupted`，重新录入才能恢复。

### 租户管理

| 操作 | 接口 |
| --- | --- |
| 新建（可带配额） | `POST /v1/admin/tenants` |
| 停用 / 启用 | `PUT /v1/admin/tenants/{id}/status`，`{"status": "suspended"}` 或 `"active"` |
| 修改配额 | `PUT /v1/admin/tenants/{id}/quota`，整体替换（见下） |
| 签发 API key | `POST /v1/admin/tenants/{id}/keys` |

停用后，该租户的全部 API key 立即失效；已经在进行的那一轮对话会跑完。

改配额是**整体替换**：请求体里没给的项恢复为不限，不保留原值。只想调一项，先 `GET /v1/admin/tenants` 看现值，把另外两项照原样带上：

```bash
curl -X PUT localhost:8420/v1/admin/tenants/acme/quota \
     -H "Authorization: Bearer $ROOT_KEY" -H 'Content-Type: application/json' \
     -d '{"max_active_sessions": 200, "max_daily_tokens": 10000000}'
# {"tenant_id":"acme","name":"Acme","status":"active","quota":{"max_active_sessions":200,"max_daily_tokens":10000000,"max_concurrent_turns":null},"created_at":1790898324.358114}

curl -X PUT localhost:8420/v1/admin/tenants/acme/quota \
     -H "Authorization: Bearer $ROOT_KEY" -H 'Content-Type: application/json' \
     -d '{"max_daily_tokens": 0}'
# {"error":{"code":"invalid_request","message":"请求参数不合法","problems":["body.max_daily_tokens：Input should be greater than or equal to 1"]}}
```

新值立即生效：配额每次检查都现读，下一次建会话、发消息就按新值。已经超出新上限的不受影响（活动会话不会被关掉），只拦之后的。每次修改在该租户的审计里记一条 `tenant_quota_changed`，带改之前与改之后的值。

目前没有删除租户的接口。

**代员工调用的 key 只能由根凭据签发**：`POST /v1/admin/tenants/{id}/keys` 或 `POST /v1/keys` 里带 `"act_as_users": true` 时，调用者不是平台管理员就回 403「代员工调用只能由平台运营方授予」。这道限制之前租户管理员自己签出的代调用 key 不会自动失效，升级上线前查出来吊销：在控制面审计里找 `action = 'api_key_issued'`、`data` 里 `act_as_users` 为真、执行者不是根凭据的记录，对其中的 `key_id` 调 `DELETE /v1/keys/{key_id}`。

**主人的影子租户不归运营方管**：租户标识是主人 id（`own_` 加 26 位）的租户由主人开户时建，放着主人的保险箱与运行时状态。上面四个接口都当它不存在（404），`GET /v1/admin/tenants` 不列它，也不能新建这种形状的租户（409）。

### 员工停用与离职

员工有三种途径被停用：租户管理员调 `PUT /v1/users/{id}/status`（原因 `admin`）、飞书推来的离职事件（原因 `feishu_resigned`、`feishu_frozen` 或 `feishu_exited`，见[接口文档的飞书事件回调一节](../architecture/http-api.md#飞书事件回调)），以及按飞书通讯录的每日对账。三种都走同一条停用流水线：

1. 把员工标为停用，记下原因与时间；
2. 删掉他的全部登录会话：浏览器里的 cookie 下一个请求就是 `401`，代他调用是 `403`。然后，状态真的变了的，才记一条审计 `user_disabled`、指标 `xuanpu_users_disabled_total{reason}` 计一次。审计排在最后，是为了它写不进去时（这次停用照样报错）停用与删登录会话都已经落下；代价是重试时状态已是停用，这条 `user_disabled` 不会补写——平台日志里有错误、`xuanpu_audit_write_failures_total` 会计一次；
3. 依次执行停用之后的收尾。现在只有一项：关闭他名下全部活动会话（审计 `session_closed`，`actor` 是 `system:user-disabled`），正在进行的对话随之取消。某项收尾失败时记一条 `user_cleanup_failed`（哪一项、什么异常类型；细节在平台日志「停用后的收尾」里），不影响其余的。

- **重跑收尾**：对已经停用的员工再停用一次（`PUT /v1/users/{id}/status`，`{"status": "disabled"}`），状态不变、不再记 `user_disabled`，但第 3 步全部重跑。看到 `user_cleanup_failed` 时这样重试；响应里的 `cleanup_failed` 列出这一次仍然失败的收尾。
- **离职事件的收尾在后台跑**：飞书要求 3 秒内响应，事件回调同步做完前两步就回 `200`，关会话放在后台。每个实例同时在跑的后台收尾最多 8 个，多出来的排队，一阵批量离职不会占满连接池、拖慢正常请求；同一名员工已有后台收尾在跑时不另开，只在它跑完之后再跑一轮（期间来的重推不论几次都并成这一轮），所以不会有两个收尾同时关他的同一个会话。实例停机时最多再等 5 秒，没跑完的取消、记一条告警；实例崩溃时没跑完的直接丢了。两种情况都有兜底：主人已停用的会话，任何人都不能再发消息、送审批结果（`403 session_owner_disabled`），空闲会话照常回收；要彻底关掉，再停用他一次。
- **会话在别的实例上**：关闭以控制面里的记录为准，立即生效，之后任何实例都不再接受这个会话的消息与审批结果。持有它的那个实例不会收到通知：正在跑的那一轮跑完为止（要审批的写操作停在审批点），引擎按空闲回收（`limits.session_idle_seconds`）或停机时释放。与在别的实例上调 `DELETE /v1/sessions/{id}` 是同样的行为。
- **离职的管理员也会被停用**：管理员经接口降级、停用别人时，平台不让租户里一名启用的管理员都不剩（`409 conflict`）；但离职事件与对账不受这一条限制——离职的人必须停用，哪怕他是最后一名管理员。这时由平台管理员兜底：用根凭据给这个租户签发一把租户管理员的 API key，再用它把某名员工设为管理员：

  ```bash
  curl -X POST localhost:8420/v1/admin/tenants/acme/keys -H "Authorization: Bearer $ROOT_KEY" \
       -H 'Content-Type: application/json' -d '{"name": "bootstrap-admin", "role": "tenant_admin"}'
  # {"key":"xp_7321ed4ed6a1_…","key_id":"7321ed4ed6a1","tenant_id":"acme","name":"bootstrap-admin","role":"tenant_admin","act_as_users":false,"created_at":1790948455.255163,"revoked_at":null}

  curl "localhost:8420/v1/users?status=active" -H "Authorization: Bearer xp_7321ed4ed6a1_…"
  # {"users":[{"user_id":"usr_bc35eab7ea2b12fe8eddc08a","display_name":"张三","avatar_url":null,"role":"tenant_member","status":"active","disabled_reason":null,"created_at":1790948467.995469,"last_login_at":1790948467.995498,"disabled_at":null,"unverified_since":null}],"next_after":null}

  curl -X PUT localhost:8420/v1/users/usr_bc35eab7ea2b12fe8eddc08a/role -H "Authorization: Bearer xp_7321ed4ed6a1_…" \
       -H 'Content-Type: application/json' -d '{"role": "tenant_admin"}'
  # {"user_id":"usr_bc35eab7ea2b12fe8eddc08a","display_name":"张三","avatar_url":null,"role":"tenant_admin","status":"active",…}

  curl -X DELETE localhost:8420/v1/keys/7321ed4ed6a1 -H "Authorization: Bearer xp_7321ed4ed6a1_…"
  # {"revoked":true}
  ```

  最后一步吊销这把临时的 key。第一个管理员也是这样产生的。他是唯一的管理员时，再想把他降为成员是 `409`：`{"error":{"code":"conflict","message":"这是租户里最后一名启用的管理员，不能降级或停用"}}`。离职事件把他停用之后，审计里按 `user_id` 查得到全过程：

  ```
  user_created      user:usr_bc35…   {"provider": "feishu", "display_name": "张三", "role": "tenant_member"}
  login_succeeded   user:usr_bc35…   {"provider": "feishu"}
  user_role_changed key:7321ed4ed6a1 {"before": "tenant_member", "after": "tenant_admin"}
  user_disabled     system:feishu-event {"reason": "feishu_resigned", "event_id": "evt_local_1"}
  ```

  （本机试用实例上实际跑的：飞书接口指向一个本地的模拟服务端，员工登录一次之后设为管理员，再推一条签了名的离职事件。）
- **重新启用**：`PUT /v1/users/{id}/status`，`{"status": "active"}`，只改状态、记 `user_enabled`。已关闭的会话不恢复，员工重新登录即可。员工在飞书里仍是离职状态的，以后的对账会再把他停用。

## 数据目录

每个实例一份，必须是本机目录的绝对路径。正式部署（`state.backend: postgres`、`object_store.backend: s3`）下，里面只有可以重建的东西：

```
<data_dir>/
├── cache/
│   ├── packages/<租户目录>/<包名>/<版本>/          业务包解包后的文件，用到时从对象存储重建
│   ├── packages/<租户目录>/<包名>/.<版本>.digest   这个版本目录对应的归档指纹
│   └── .staging/                                 发布与重建缓存时的暂存目录，启动时清空
├── workspaces/<租户目录>/<包名>/<版本>/            脚本沙盒的工作区
└── connectors/<租户目录>/<包名>/<版本>/            连接器沙盒的工作目录（业务包有 stdio 连接器才有）
```

试用与单机配置（`state`、`object_store` 都是 `local`）下另外还有两样，它们**不能丢**：

```
<data_dir>/
├── objects/tenants/<租户>/packages/<包名>/<版本>/<sha256>.zip   本机对象存储：业务包归档的正本
└── threads/<租户目录>/<包名>/<版本>/                            会话主存（内核的 JSONL 文件与线程索引）
```

`<租户目录>` 是「租户标识-摘要」，如 `acme-822b33ad`。一台用试用配置跑过几个业务包的实例：

```bash
ls <data_dir>
# cache  connectors  objects  threads  workspaces
```

几条规则：

- **一个数据目录只能归一个进程。** 业务包缓存的锁只在进程内；启动时会清空 `cache/.staging/`，别的进程正在用的暂存目录会被删掉。
- **`cache/` 可以在实例停机时整个清空**，下次用到某个业务包版本时从对象存储重新取归档、核对指纹、解包。运行中清空要重启实例（运行时手里拿着缓存目录的路径）。节点断电或宿主机崩溃之后，建议停机清空一次 `cache/`：缓存写入不做 `fsync`，指纹文件在、内容没落盘的情况查不出来。
- 缓存不做淘汰：版本不可变、体积有限，只增不减。
- `workspaces/`、`connectors/` 不自动清理，不跨实例共享，也不必备份：脚本与连接器不该把要长期保留的东西放在这里。`docker` 后端下这两处的文件可能属 root。
- 版本号的预发布段可以含大写字母。在大小写不敏感的文件系统上（如 macOS 默认），只差大小写的两个版本（`1.0.0-RC`、`1.0.0-rc`）缓存目录相撞，交替使用时反复重建。

## 备份

| 备份什么 | 里面有什么 |
| --- | --- |
| Postgres | 租户、凭据摘要、业务包登记、密钥密文、会话记录、用量、**审计**；`state.backend: postgres` 时还有**会话主存**与线程目录 |
| 对象存储 | 业务包归档的正本。用 `local` 对象存储时就是 `<data_dir>/objects/`，**不能丢** |
| 主密钥 | 没有它，库里的密钥密文解不开 |
| `<data_dir>/threads/` | 只在 `state.backend: local` 时有：会话主存，**不能丢** |

`<data_dir>` 里的其余部分（`cache/`、`workspaces/`、`connectors/`）不必备份。

Postgres 与对象存储要一起恢复：业务包登记里记着归档的键与指纹，只恢复其中一样，取用时会报归档缺失（`503`）或指纹不符（`400 package_invalid`）。

## 升级

```bash
xuanpu migrate --config /srv/xuanpu/xuanpu.yaml     # 先迁移表结构
# 再启动唯一实例
```

迁移在一个事务里执行，并持有咨询锁，多处同时运行也只会执行一次。新版本的实例遇到旧表结构会拒绝启动，所以顺序是先迁移、后升级实例。

控制面迁移 `0042_workspace_file_dates` 为已有文件补上归属日期，使用文件的创建时间和升级时该主人的工作台时区。回收站中的文件也会补齐，原有创建时间、最近修改时间和正文版本均保留。

### 从第一版升级

先按下面的 P1 控制面迁移说明安排维护窗口；若还未完成 P0，再同时处理状态面与业务包归档变更。

### P1 身份迁移与后续枚举升级

P1 控制面迁移为 `0004_identity.sql`，增加用户、外部身份、登录、配置、对账与按用户用量表，并给会话和审计增加 `user_id`。旧会话没有主人，保持 `NULL`，不会自动分给员工。身份状态跟控制面一样持久化；正式部署须使用 PostgreSQL，内存控制面重启即丢。

迁移在事务中使用普通 `CREATE INDEX`，**不是 `CREATE INDEX CONCURRENTLY`**；给大审计表建索引会阻塞写入，升级前估算表大小、备份并安排维护窗口，不能把首次 P1 迁移当作无停顿滚动升级。迁移完成再启动新版本。

用户 ID 是 `usr_` 加 24 位十六进制。模型严格校验角色、停用原因等枚举；以后引入新枚举值，应先让所有读取实例升级到能识别新值的版本，再开放写入新值。不要让旧实例读取不认识的新角色或停用原因。

首次升级后的飞书应用、权限、密钥与首位管理员配置见[接入飞书登录](feishu-login.md)。对账未验证标记需要人工处理，不能根据查不到用户就手工批量停用。

### 桌面接力迁移改号（0026 → 0027）

桌面客户端浏览器接力（~~ADR 0021~~ ADR 0030 第 7 条）的表结构曾以 `0026_desktop_handoff` 单独部署到生产，与主线的 `0026_local_credential`（玄圃自有账号）撞号，合并后改为 `0027_desktop_handoff`。**只有执行过旧 `0026_desktop_handoff` 的库**需要在升级到合并后的版本前做一次对账；其他库照常迁移即可。

直接迁移会报「迁移 controlplane/0026 已执行，但脚本内容与执行时不同」并拒绝执行，不会改动数据。用对账脚本 `deploy/prod/preflight_0026.py`（在仓库根目录运行，台账旧形态与迁移执行器转换后的形态都认）。连接串经环境变量 `XUANPU_PREFLIGHT_DSN` 给（`read -rs` 读入，不留在 shell 历史里）；`--dsn` 也能用，但连接串里的口令会出现在进程列表里，同机的人用 `ps` 看得见。默认只读，先确认是不是这种情况：

```bash
read -rs XUANPU_PREFLIGHT_DSN && export XUANPU_PREFLIGHT_DSN   # 粘贴 postgresql://xuanpu:…@localhost/xuanpu
uv run python deploy/prod/preflight_0026.py
# 要对账：台账里有旧号 26|desktop_handoff      ← 只有这一句时才需要对账
# 不用对账：台账里没有 26|desktop_handoff        ← 其他库照常迁移
```

停平台、按上文备份后，带上备份文件（须非空、不早于 24 小时，否则脚本直接退出，什么都不改）再执行 `--apply`。脚本在一个事务里删掉台账里这一行，然后把控制面迁到最新：

```bash
uv run python deploy/prod/preflight_0026.py --apply --backup backup.sql
# 要对账：台账里有旧号 26|desktop_handoff
# 已删除台账行 26|desktop_handoff
# 已执行 0026_local_credential
# 已执行 0027_desktop_handoff
# 已执行 0028_capability_assignments
# ……（其后到最新版本的迁移依次列出）
```

`0027_desktop_handoff` 全部是 `IF NOT EXISTS`，已有的 `client` 列与 `desktop_handoff` 表及其中数据原样保留。脚本只删 `name = 'desktop_handoff'` 的那一行；台账里 26 已是 `local_credential` 的库它不碰（`--apply` 只是照常迁移）。控制面不在 `public` 时加 `--schema`。

### P0 状态面升级

第一版里业务包解在共享的数据目录 `packages/` 下，会话主存是数据目录 `threads/` 下的 JSONL 文件，`state.backend: postgres` 只是把消息另外镜像进库。升级后：

- 业务包归档改放对象存储，登记记录的 `location` 改存对象存储的键。第一版的登记没有迁移工具（第一版没有正式部署过）：升级后用到第一版发布的版本时报 `503 runtime_unavailable`（平台日志里是「登记的归档键 … 与按记录算出的 … 不符」），同名同版本又不能再发布（`409`）。只能升版本号重新发布，新会话用新版本。
- `state.backend: postgres` 时，会话主存直接用库里的那张消息表，不再读数据目录里的 JSONL。**第一版的镜像是尽力写入的，可能缺条**：升级前有活动会话的，以节点本地的 JSONL 为准，镜像缺了的会话升级后历史不全；本地 JSONL 里有、库里完全没有的线程，续接时报错（`resume_thread_id … not found`），对话失败。所以升级前先让会话都结束（或确认镜像完整），并保留旧的数据目录，必要时回退。
- R0 不开放多实例；确认旧进程退出后，数据目录才可交给新进程。

## 监控与排查

| 看什么 | 怎么看 |
| --- | --- |
| 实例是否存活 | `GET /healthz`，不需要凭据，返回版本与实例标识 |
| 请求日志 | 标准输出（uvicorn 的访问日志） |
| 平台的告警与错误 | 标准错误。连接器启动与调用失败（已脱敏的排障线索）、审计写入失败、会话续期失败、停机时被取消的对话数都在这里 |
| 某个会话发生了什么 | 审计：`GET /v1/audit?session_id=…`（见[审计与用量](audit-and-usage.md)） |
| 用量 | `GET /v1/usage` |
| 指标 | `GET /metrics`，Prometheus 文本格式，见下 |

### 指标

```bash
uv run xuanpu keygen metrics
# 指标抓取令牌（只显示这一次，交给 Prometheus）：
#   <令牌>
# 写进配置文件的 metrics.token_hash：
#   <摘要>
```

摘要写进配置 `metrics.token_hash`（经环境变量展开），令牌交给 Prometheus：

```yaml
scrape_configs:
  - job_name: xuanpu
    authorization:
      credentials_file: /etc/prometheus/xuanpu-metrics-token
    static_configs:
      - targets: ["10.0.0.11:8420", "10.0.0.12:8420"]
```

每个实例只报自己的数，按实例抓。没配 `metrics.token_hash` 时 `/metrics` 是 404，令牌不对是 401。一台试用实例跑过几轮对话（批准一次、拒绝一次、停下一轮）之后的实际输出（`curl -s localhost:8420/metrics -H "Authorization: Bearer $METRICS_TOKEN" | grep -v '^#'`，节选）：

```
xuanpu_sessions_live 2.0
xuanpu_turns_in_flight 0.0
xuanpu_runtimes_live 2.0
xuanpu_turns_total{outcome="completed"} 4.0
xuanpu_turns_total{outcome="suspended"} 2.0
xuanpu_turns_total{outcome="cancelled"} 1.0
xuanpu_turns_total{outcome="resume_rejected"} 0.0
xuanpu_connector_calls_total{decision="allowed",transport="http"} 2.0
xuanpu_connector_calls_total{decision="rejected",transport="http"} 1.0
xuanpu_connector_calls_total{decision="allowed",transport="remote"} 0.0
xuanpu_audit_write_failures_total 0.0
xuanpu_gate_backfill_failures_total{stage="unconfirmed"} 0.0
xuanpu_usage_estimated_total 1.0
```

| 指标 | 类型 | 标签 | 含义 |
| --- | --- | --- | --- |
| `xuanpu_sessions_live` | gauge | — | 本实例当前持有引擎的会话数 |
| `xuanpu_turns_in_flight` | gauge | — | 本实例当前进行中的对话数 |
| `xuanpu_runtimes_live` | gauge | — | 本实例当前组装着的运行时数 |
| `xuanpu_turns_total` | counter | `outcome` | 结束的对话轮数：`completed`、`failed`、`suspended`、`cancelled`，以及送回审批被内核拒绝的 `resume_rejected`、只核销了一部分的 `resume_partial` |
| `xuanpu_connector_calls_total` | counter | `transport`、`decision` | 过闸记录数：`allowed`、`denied`（策略拒绝）、`rejected`（人工拒绝） |
| `xuanpu_audit_write_failures_total` | counter | — | 审计写入失败的次数。大于 0 说明审计不完整，查数据库 |
| `xuanpu_gate_backfill_failures_total` | counter | `stage` | 人工拒绝的过闸记录没补上的次数（`incomplete` 待办缺字段、`write` 写库失败、`unconfirmed` 等不到内核对那次送回的结论）。送回在内核里排队时就被停下的不算：内核没处理它，待办还在，可以再送 |
| `xuanpu_usage_estimated_total` | counter | — | 被停下的一轮按上下文估算入账的次数 |
| `xuanpu_usage_write_failures_total` | counter | — | 一轮对话结束时用量写库失败的次数（先写租户总量，成了再写按员工的；哪笔失败都计一次，租户那笔失败时员工那笔不写）。这一轮照常结束，但没写成的不再补记：`/v1/usage` 与当天的 token 配额、`/v1/usage/users` 会少算，查数据库 |
| `xuanpu_logins_total` | counter | `result` | 飞书登录的结果：`succeeded`，或失败原因（`feishu_denied`、`not_in_app_scope`、`state_invalid`、`tenant_mismatch`、`tenant_unavailable`、`user_disabled`、`identity_unavailable`，含义见[接口文档](../architecture/http-api.md#飞书登录)）。`identity_unavailable` 持续上涨说明平台连不上飞书或应用凭据不对，看平台日志里「飞书登录失败」的告警 |
| `xuanpu_users_disabled_total` | counter | `reason` | 被停用的员工数，按原因：`admin`（管理员停用）、`feishu_resigned`、`feishu_frozen`、`feishu_exited`（飞书离职事件或对账）。只在状态确实从启用变成停用时计，重复停用不计 |
| `xuanpu_feishu_events_total` | counter | `result` | 飞书事件回调的请求数：`url_verification`（回了 URL 验证）、`accepted`（处理了离职事件）、`ignored`（合法但无事可做：别的事件类型、平台里没有这名员工、租户还没绑定飞书企业）、`bad_signature`（签名不符，或没有签名又不是 URL 验证）、`rejected`（签名对了，Verification Token、App ID 或飞书企业对不上）、`bad_request`（请求体超过 1 MiB，或签名对了而内容解不开）、`unknown_tenant`（租户没有可用的飞书配置）、`internal_error`（平台内部出错，回了 `500`：存储报错、保管库里的密文解不开等，看平台日志）。`bad_signature`、`rejected` 持续出现说明飞书后台的 Encrypt Key、Verification Token 与平台保管库里的不一致，或有人在刷这个地址；看平台日志里「飞书事件回调…被拒」的告警 |

指标不带租户标签（避免标签基数随租户数膨胀）；按租户看用量用 `GET /v1/usage`。

常见问题：

| 现象 | 查什么 |
| --- | --- |
| 启动时报表结构落后 | 没跑 `xuanpu migrate` |
| 启动时报配置引用了未提供的变量 | 环境变量没设 |
| 启动时报 `sandbox.connector_readable_roots` 不合要求 | 目录不存在、是 `/`，或与 `data_dir`、本机对象存储目录相同或互为上下级 |
| 对话返回 `503`，提示隔离后端不可用 | Linux 上没装 `bubblewrap` 或不允许用户命名空间；Docker 后端连不上守护进程（检查 `docker_env`） |
| 对话返回 `503`，提示连接器启动失败 | 业务包里的 stdio 连接器在连接器沙盒里起不来，或远端 MCP 连不上。细节只在平台日志里，见下文[连接器起不来](#连接器起不来) |
| 对话返回 `503`，提示「请重试」 | 会话的持有在准备期间中断过（租约到期过）、准备期间别的实例换了它的线程，或取租约时持有者刚好变化。直接重试 |
| 对话返回 `503`，提示对象存储暂时不可用、归档缺失 | 对象存储连不上或凭据不对（日志里有异常）；归档缺失是登记记录指向的对象不在了，检查对象存储与 Postgres 是不是一起恢复的 |
| 对话返回 `503`，提示本实例正在停机 | 实例收到了终止信号，换一个实例 |
| 对话返回 `400 package_invalid`，提示归档与登记的指纹不符 | 对象存储里的归档被改过，或对象存储与 Postgres 不是同一时刻的备份 |
| 大量 `409 session_busy` | 负载均衡没有按会话做粘性路由 |
| 审计里出现 `audit_gap` | 事件产生得比平台消费得快，内核丢了事件。通常是节点过载 |
| Docker 沙盒残留容器 | 实例被强杀时来不及清理，见下文[清理残留](#清理残留) |

### 连接器起不来

调用方只拿到 `503 runtime_unavailable` 和异常类型；平台日志（标准错误）里有一条「连接器 … 启动失败」，带按值脱敏后的异常文本、退出码与 stderr 末尾约 2 KiB（注入给它的密钥明文都换成 `***`）。一个往 stderr 写了带密钥的一行、再以退出码 3 退出的 stdio 连接器，平台日志里是这样的：

```
连接器 crm 启动失败：RuntimeError: 'mcp connection closed'；退出码 3；stderr 末尾 'login failed with token=***\n'
请求失败：连接器 'crm' 启动失败：RuntimeError（runtime_unavailable）
```

常见的原因：

- 本机后端读不到连接器的解释器或依赖：装到系统目录，或把所在目录列进 `sandbox.connector_readable_roots`（Python 虚拟环境要把 `sys.prefix` 与 `sys.base_prefix` 两个都列上）。
- `docker` 后端的 `connector_image` 里没装连接器要的运行时（如 `node`）。
- 第一次启动现场下载依赖（`uvx`、`npx` 这类写法），超过了 `limits.connector_startup_seconds`。运行时要预装进镜像或节点。
- 连接器想写工作目录之外的地方：它只能写 `$HOME`、`$TMPDIR`、`$WORKSPACE`（都指向它的工作目录）。
- 清单白名单里的工具 server 没有提供：日志里是另一条「连接器 … 缺少声明的工具 …」。
- 远端 MCP：地址不通、证书不被信任（平台不读环境里的代理与证书配置）、凭据不对；超时也算在 `connector_startup_seconds` 里。

### 清理残留

`docker` 后端下实例被强杀时，容器来不及销毁。平台起的容器都带 `xuanpu.role`（`scripts` 是脚本容器，`connectors` 是连接器容器）、`xuanpu.tenant`、`xuanpu.package`、`xuanpu.version` 标签。先停掉这台节点上的实例，再按标签找出来清掉（下面是一次实际的强杀之后）：

```bash
docker ps -a --filter label=xuanpu.role \
    --format 'table {{.ID}}\t{{.Label "xuanpu.role"}}\t{{.Label "xuanpu.package"}}\t{{.Status}}'
# CONTAINER ID   role         package    STATUS
# 309866b2f677   scripts      crm-desk   Up 19 seconds
# 0cc5249cf557   connectors   crm-desk   Up 19 seconds

docker rm --force $(docker ps -aq --filter label=xuanpu.role)
# 309866b2f677
# 0cc5249cf557
```

同一台 Docker 主机上有几个实例时，只清已经停掉的那个实例的：给 `DockerSandboxProvider` 传 `labels`（例如部署标识）的话可以按它再筛一层；用 `xuanpu serve` 时容器上没有实例标识，就只在整台主机的实例都停下时清。

本机后端：Linux 的 bubblewrap 带 `--die-with-parent`，平台进程退出时沙盒里的进程随之被杀。macOS 上靠连接器自己在标准输入关闭时退出（常见的 MCP server 都这样，样例里的连接器实测随之退出）；不退出的，按工作目录找出来（连接器的工作目录在业务包缓存里）：

```bash
lsof -nP -d cwd | grep '<data_dir>/cache/packages'
# 没有输出就是没有残留
```

## 容量与并发

平台实例本身几乎不做计算，时间都花在等模型和等外部接口上。承载量主要由这几样决定：

- **常驻内存**：每个活着的会话一个引擎，每个「租户 + 业务包版本」一个运行时（含连接器进程、连接器沙盒与脚本沙盒）。靠 `session_idle_seconds`、`runtime_idle_seconds` 回收。`docker` 后端下每个运行时最多两个容器，`memory_mb`、`cpus` 与进程数上限各算一份。
- **模型网关的限额**：平台不排队，网关拒绝就是这一轮失败。
- **Postgres 连接**：每个实例两个连接池（控制面、状态面各一个，同一个库也是两个），各自最多 `pool_max` 条。库的 `max_connections` 至少要有「实例数 ×（控制面 `pool_max` + 状态面 `pool_max`）」，再给迁移与运维留余量。默认每个实例最多 20 条，Postgres 默认的 `max_connections`（100）只够约 5 个实例。`pool_max` 按每个实例的并发对话数定：取连接没有时限，池满时请求与会话续期都会排队。
- **租户配额**：`max_active_sessions`、`max_daily_tokens`、`max_concurrent_turns`。注意 `max_concurrent_turns` 是每个实例各自计数的，N 个实例下租户实际能同时跑的对话数最多是它的 N 倍。

审计表只增不减，平台不做清理与归档。按你们的留存要求自行分区或归档（见[审计与用量](audit-and-usage.md#留存)）。

## 安全须知

部署方要自己把住的几处，平台替你做不了。~~设计上的取舍见 ADR 0034。~~这是现状，其中出网不限与 [ADR 0034](../decisions/0034-unified-plugins.md) 第 5 条「出口约束写死在实现里」不一致，见[产品差距](../product-gap.md)。

### 沙盒后端怎么选

业务包的脚本与 stdio 连接器都在沙盒里跑，信任边界就是沙盒后端：

| 后端 | 结论 |
| --- | --- |
| macOS 本机（seatbelt） | **只用于开发试用，不能承载不受信任的业务包。** 沙盒里的进程能读到同一用户下其他（非系统）进程的完整参数与初始环境，平台进程环境里的主密钥、数据库连接串、网关凭据都在其中——内核对这种读取（`KERN_PROCARGS2`）不走沙盒检查，seatbelt 配置拦不住。出网时还能连本机任意 TCP 端口；隔离依赖 SIP 开着 |
| Linux 本机（bubblewrap） | 可用于生产，前提是按下一节放好平台的文件。启动器只用空环境，连接器的环境经封口的 memfd 传进沙盒，`LD_PRELOAD` 一类变量到不了沙盒外；有独立的进程命名空间，看不到平台进程。剩下的面：不过滤 Unix 套接字（挂进沙盒的目录里的套接字连得上，出网时宿主的抽象 Unix 套接字也连得上；受限读不挂 `/run`、`/var/run`，宿主服务的套接字默认看不到），没有 seccomp、Landlock；不限资源 |
| `docker` | **生产推荐。** 去掉全部 capability、禁止提权、只读根文件系统、资源有上限。连接器容器要出网，按「出网」一节约束 |

### 平台自己的文件放在哪

本机后端的受限读策略下，脚本沙盒与连接器沙盒都读得到这些系统目录：

| 平台 | 沙盒里可读的系统目录 |
| --- | --- |
| Linux | `/usr`、`/bin`、`/sbin`、`/lib`、`/lib32`、`/lib64`、`/etc`、`/opt` |
| macOS | `/bin`、`/sbin`、`/usr`、`/System`、`/Library`、`/opt`、`/private/etc`、`/private/var/db`、`/dev`、`/Applications/Xcode.app` |

此外是业务包目录，以及（只对连接器沙盒）`connector_readable_roots`。沙盒里的进程以平台进程的系统用户运行，平台用户读得到的文件它都读得到。所以：

- **`data_dir`、配置文件、带凭据的环境变量文件、本机对象存储目录，不要放在上面这些目录下面。** 特别注意 Linux 上整个 `/etc` 可读：`/etc/xuanpu/` 下平台用户读得到的文件，连接器沙盒里都读得到。本文的例子把配置放在 `/srv/xuanpu/`、数据目录放在 `/var/lib/xuanpu`，都不在沙盒可读的范围里。带凭据的环境变量文件如果一定要放在 `/etc` 下，就设成只有 root 可读，由 systemd 以 root 身份读入（`EnvironmentFile=`）再交给平台进程。
- **`connector_readable_roots` 只列连接器的解释器与依赖**：列进来的目录对所有租户的连接器都可读。
- 平台的密钥（主密钥、数据库连接串、网关凭据、对象存储的访问密钥）不要放在任何挂进沙盒的目录里。

### 出网

连接器沙盒允许出网，「出网」就是平台节点能到的地方连接器都能到：

- 本机后端：包括 `127.0.0.1` 上的 Postgres、模型网关、平台自己的接口，以及节点所在的内网。
- `docker` 后端：连接器容器在 Docker 的默认网络上，能到宿主的网关地址、内网与云厂商的元数据地址（阿里云是 `100.100.100.200`，另有通用的 `169.254.169.254`）。
- HTTP 连接器与远端 MCP 的请求从平台节点发出，目标由租户管理员在清单里写，平台不限（含内网与元数据地址）；回包交给模型，等于一次能读到结果的 SSRF。

平台目前没有按连接器限制出网的配置，要靠部署的网络策略：

- `docker` 后端在宿主的 `DOCKER-USER` 链上丢弃容器发往元数据地址与内网段的包；平台节点自己的出口按同样的原则收紧。
- 数据库不要用 `trust` 认证，模型网关、平台接口都要凭据：本机后端的连接器连得到 `127.0.0.1`。

### 连接器

- **同一业务包内的连接器互信**：它们共用一个连接器沙盒与工作目录。`docker` 与 macOS 下它们能看到彼此的进程环境（含注入的密钥）；bubblewrap 下彼此的进程看不到，但工作目录是共用的。不信任彼此的连接器放进不同的业务包。
- **平台不管连接器自己泄露凭据**：连接器拿到明文后发给谁、写到哪里，平台管不了。平台只保证日志、错误文本里按值脱敏（stdio 连接器**成功**的结果不脱敏，远端 MCP 的脱敏）。
- 连接器的 `env` 不能设置 `LD_*`、`DYLD_*`（发布时校验，组装时再拦一次）。
- 连接器要的运行时要预装：本机后端装在系统目录或列进 `connector_readable_roots`，`docker` 后端装进 `connector_image`。第一次启动受 `limits.connector_startup_seconds` 约束。
- 每个运行时的连接器有自己的 `HOME`（就是它的工作目录）。工作目录在节点本地，不备份、不跨实例共享、不自动清理；`docker` 下里面的文件可能属 root。

### 其他

- **生产环境用 Linux，推荐 `docker` 后端**，并控制镜像内容（脚本镜像与连接器镜像）。
- **根凭据、主密钥、指标抓取令牌、对象存储访问密钥的保管**：经环境变量或密钥管理系统注入，不写进配置文件，不进版本库。
- **TLS 与访问控制在反向代理上做。** 平台默认只监听 `127.0.0.1`。
- **`audit.capture_requests` 默认关着是有原因的**：打开后完整的提示词与对话正文都会进审计表。

已知限制的完整清单见[架构总览](../architecture/README.md#已知限制)。


### 通讯录对账运维

管理员可通过 `POST /v1/identity/feishu/reconcile` 立即对账，正常返回检查、停用、查不到人数；409 表示租约被占，503 表示本次未完成。失败不推进每日周期，下一次维护（约 5 分钟后）重试。飞书报错前已经停用的员工保持停用。查不到通常与通讯录可见范围有关，只设未验证标记；检查应用权限及可见范围，修复后再对账。返回员工但缺状态不会被推断为离职，因此应同时核对员工状态字段权限。

应用令牌只在内存保存，过期前 5 分钟更新，应用或密钥变化后下次对账重新获取；不写日志与审计。对账与登录共享每租户出站并发限制。对账租约 120 秒，在批次和每名员工处理前原子续期，单步最多 30 秒；失租停止。没有整租户运行时限。关闭平台先取消维护，再关闭停用流水线和飞书连接；失败审计与释放租约也有 30 秒时限。存储不可达时释放可能失败，租约到期后其他实例可接手。

| 指标 | 类型 | 标签 | 含义 |
| --- | --- | --- | --- |
| `xuanpu_reconcile_runs_total` | counter | `result` | `succeeded`、`failed`、`cancelled`；只计已认领的运行，不计未到周期/被占跳过 |
| `xuanpu_reconcile_users_total` | counter | `outcome` | `checked`、`disabled`、`unverified`；checked 包含后两项，失败时已处理计数保留，重试可能再次检查 |

指标不带租户标签；租户级排查使用审计的 `identity_reconciled`。缺状态本身暂无独立指标。

升级已有身份数据库时，先执行包含 `0005` 的迁移，并将所有服务实例升级，再保存空事件密钥引用；旧版本不能读取这种配置。


## R2-A持久任务配置

`durable_execution`默认关闭。仅对新v2任务生效；已有R1记录不自动改写恢复策略。
生产要求PostgreSQL、持久对象存储与已验收Docker执行环境，并继续采用single_instance。

| 字段 | 默认 | 行为 |
| --- | --- | --- |
| `enabled` | false | 新交办启用持久派发；关闭时既有R2恢复阻塞 |
| `verified_text_bounds` | false | 部署者验收模型纯文本上界和输出限制后方可开启；不透明推理/多模态仍阻塞 |
| `max_attempts` | 3 | 每项计算最大次数，配置只能缩小到1或2 |
| `recovery_seconds` | 1800 | 恢复窗口，最大1800秒 |
| `attempt_seconds` | 600 | 每次活动执行上限，最大600秒 |
| `lease_seconds` | 60 | 执行租约，最大60秒 |
| `renew_seconds` | 20 | 续约间隔，最大20秒；部署时应显著小于租约 |
| `stateless_http_tools` | [] | 仅登记已经过无文件/无进程内状态冷恢复验收的HTTP工具完整名称 |

首期任务模型强制`reasoning_effort=none`和每次最多4096输出tokens，出现不可核定provider状态即阻塞。
预算未知预留不会自动退款。外部写入默认无权威验证器，HTTP成功也不能单独解除未知屏障。
升级迁移0011/0012为新增表；回滚应用时保留这些表和v2记录，不将其交给旧R1执行者。
发布前应核对[工作任务恢复机制](../architecture/work-tasks.md)和[R2-A验收边界](releases/2026-10-21-r2a-acceptance.md)。


## R2-B 触发安排试点

候选server 2026.10.21.5新增迁移0013。部署前仍需备份数据库/对象/配置，并按既有单实例迁移流程升级；本轮仅完成本地验收，没有生产发布。
新增配置task_triggers.enabled（默认false）、scan_seconds（默认5，0.1..60）、eligibility_seconds（默认60，1..300）；
开启还要求durable_execution.enabled。沿用R2-A已验收的文本模型上界、沙盒和单实例guard，不增加第二个模型worker。

关闭开关会停止产生新实例，查询/暂停/取消继续可用。逐行暂存投递与去重墓碑保留，不能删除未知记录或用最大事件序号代替结算。
内部WorkspaceStore.trigger_backlog()返回unsettled数量与oldest_at，供后续C3观测接入；不包含员工、目标或材料正文。
排查实例看reason_code：feature_disabled、definition_paused可按原权限恢复；task_quota/object_quota/budget_unavailable等待额度；
grant_revoked须重新明确确认；misfire_window_expired是错过记录；same_origin_chain跳过自身来源；chain_depth/hourly_limit需核实安排后恢复。
取消不是外部回滚；保留原任务、版本授权、occurrence、delivery及效应回执供审计，不将新表记录交给旧R1执行者。

## R2 日常观测与验收

观察可运行最老任务、排队/blocked原因、租户公平性、attempt上限、held预算、unknown效应、执行容器残留、重复或漏触发、语义通知计数。至少两个实际调度扫描周期及一个主动扫描周期的证据，不能以healthz 200代替。

验收工具为scripts/acceptance/r2_durable.py（显式credentials/evidence/mode）及r2_effect_server.py（明确私网/回环监听、SQLite持久合成计数）。每次运行使用新证据目录；production模式仍只允许独立r2-acceptance-租户。凭据私有保存，原始模型产物与业务评估分开；关闭测试定义、提醒、用户、key和登录，遵守末位管理员保护，保留证据。

R2配置中的`task_activity.enabled`控制工作动态通知，默认false；`task_activity.tenant_ids`、`task_triggers.tenant_ids`与`durable_execution.tenant_ids`分别限制灰度租户。非空名单须同时满足相关开关的范围，员工请求不能修改名单；三个名单都是严格名单：**名单为空时谁都不放**（`enabled=true`也一样，平台照常启动），第一版不再把空名单当作全部租户。

`durable_execution.max_task_tokens`为管理员配置的单项任务累计上限，默认150000，允许1–300000；即使调大也仍同时受员工已确认的grant总额与租户额度限制。请求须在发送前覆盖完整保守上界，不能只按历史平均用量放行。额度不足保存blocked/block_budget，原生查询与取消可用；确认卡展示单项和累计两个限制。

## R3-A 企业只读连接

`connections` 配置独立于飞书登录：`enabled` 默认false，`tenants` 默认为空且不放行任何租户，`max_consent_seconds` 默认86400、允许60–86400秒。开关关闭后仍可查看本人连接及撤销既有同意，但不能新绑定、同意或读取。生产安装还必须disabled→核定真实应用权限→明确active，开关不能代替权限核定。

新增0015迁移保存connection_record、独立connection_credential和五分钟connection_auth_attempt；纳入既有PG备份及主密钥轮换。内部密文不能由普通租户密钥API访问。先部署兼容reader且全关，再隔离试点，最后按已核定租户启用；关闭新读取时保留查询、撤销和既有R2取消。新格式已落库后不能降到旧R2严格reader。

企微应用创建、私有配置、员工确认与验收前提见[企业微信只读接入](wecom-connections.md)。部署前反向代理应只记录路径，去掉OAuth回调query；供应商HTTP客户端已隐藏认证URL。当前仅支持企业微信客户端网页授权，桌面扫码入口待核定，不能拿合成Cookie代替真实登录证据。


## R3-B 组织与职责

`organization.enabled`默认false，`organization.tenants`默认空；两项同时匹配才允许组织新写入。关闭后保留目录读取和必要撤销／停用。0016组织与协调事务迁移增加身份lifecycle_epoch/profile_version列，旧行默认1。本次acme灰度已停写备份、迁移并部署兼容reader；不得切回旧R2 reader读取新格式。详见[组织架构](../architecture/organization.md)、[配置手册](organization.md)与[分层验收](releases/2026-10-24-r3-acceptance.md)。


## R3-C 共享事项

`shared_matters.enabled`默认false，`tenants`默认空且不开放新共享。`max_matters`默认1000；`max_material_bytes`默认20971520（20MiB）；`max_storage_bytes`默认1073741824（1GiB）；`copy_lease_seconds`默认30秒；`max_concurrent_copies`默认2。意图先预留空间，失败副本实际清理后才释放预留；历史和撤回材料仍计入空间。关闭新共享后保留已有读取、归档、成员撤销和材料撤回。

0017建立固定材料、发布意图、受保护上下文、来源依赖及通知来源结构。C0–C4已实现，来源保护、完整员工入口、SIGKILL、真实模型及灰度运行分别留证；真实员工闭环尚待本人验收，不得以开关启用替代。详见[共享边界](../architecture/shared-matters.md)。

### R3-D 交接与组织审批灰度

`handoffs` 与 `approvals` 均为独立配置对象：`enabled: false`、`tenants: []` 默认关闭，`max_active: 500` 为每企业同时未结束交接或未决审批上限（允许1–5000）。两个对象都必须明确启用并列出试点租户才接受相应新业务。关闭新建保留已有合法查询、决定、交付与签收，权限仍逐次核验；没有可用审批人时不自动通过。部门不是前置条件，可直接指定已启用员工。

0018/0019已在2026-10-24的acme灰度迁移执行，包括共享资料用途授权、成果发布关联、组织规则修订、决定和来源通知，不再修改已发布SQL。不得混跑新旧平台进程读取新结构；后续升级仍须停写备份、迁移、整体切换并验收。五开关关闭的兼容实例及关闭新建后既有合法收尾已验；不把源码或合成测试当成真实员工签收。

期限和失效收尾复用既有组织治理周期，单轮至多100项交接。期限只产生站内提示；原身份或职责失效只阻塞并撤销本用途，不自动猜测接收或审批人。全部通知仅在玄圃站内，未向企微、邮箱等外部发送。


## R4-A 能力目录与安装

当前源码新增0020_capability_delivery（尚未正式部署），建立五张能力及安装表。复用协调事务，登记修订、预检、配置不可改写，关闭新建仍保留查询和停止。升级前停写、备份旧PG和data/配置/密钥，执行迁移后整体切换兼容reader；不可让旧R3 reader混跑或直接降级读取新协调结构。0001–0019保持原字节。

`capability_delivery`构造配置：enabled默认false；tenants默认[]，空始终关闭；max_revisions默认1000（1–10000）；max_previews默认1000（1–10000）；preview_seconds默认900（60–900）；probe_seconds默认30（1–60）。关闭不自动删除历史或纳管旧包。容量上限达到后明确拒绝新记录，当前不提供历史清除功能。

R4-B/C 新增 0028_capability_assignments（能力分配与调用绑定）、0029_capability_releases（隔离评测与发布），R4-D 新增 0030_knowledge_governance（本人知识来源、文本块与工作记忆），R4-F 新增 0031_business_outcomes（验收批次与人工核实观察），R4-D1 新增 0032_knowledge_contexts（知识问答上下文与回答缓存），均尚未正式部署。

`knowledge`构造配置：enabled默认false；tenants默认[]，空始终关闭。开启后名单内企业的员工可登记本人文件为知识来源、检索、依据选定片段提问（与助理路由同一配额与计量）与管理本人工作记忆（见[本人知识与工作记忆](knowledge-memory.md)）。关闭不删除已登记的来源与记忆，只拒绝相关接口。

预检专属data_dir/capability-probes保留未完成的清理责任。Docker按目录确定容器名回收；本机重启后未知探测目录不能证明进程已退出，会阻止启动/新预检。先核实对应进程及作用范围，确认退出后才处理专属目录，不删除普通办公工作区。详见[能力安装边界](../architecture/capability-delivery.md)。本段尚无生产镜像、服务器迁移或真实员工验收结论。

## R5-B 执行追踪存储

当前源码新增 `0021_execution_spans`（尚未正式部署），建立 `trace` 与 `trace_span` 两张表：按租户与员工归属，只存执行元数据（身份、父子、状态、时间、逐尝试用量），不存正文、工具参数与输出。0001–0020 保持原字节；~~R4 计划里的候选编号 0021–0024 开工时顺延。~~（已删除：旧计划已删）

`execution_trace` 构造配置：enabled 默认 false；tenants 默认 []，空始终关闭；max_spans_per_trace 默认 2048（16–20000），超出停止新增并标记截断；max_attempts_per_span 默认 64（1–1000）；retention_days 默认 90（1–3650）。

开启后，名单内租户的员工会话在事件枢纽上采集 span（API key 自己的会话不采集），员工经 `GET /v1/traces` 读本人的执行树与瀑布（见[执行追踪](../architecture/execution-trace.md)）。写入失败只记标准错误日志「执行追踪写入失败」并把 trace 标为不完整，不影响对话。平台每小时按租户清理超过保留天数的 trace，失败记「清理租户 … 的执行追踪失败」，下一轮重试。采集依赖内核 taifeng 2026.11.14.1 起稳定层的执行身份。

员工也可以经 `GET /v1/traces/{id}/events`（SSE）跟随一条进行中的 trace：首帧完整快照，之后只推有变化的 span，全部到终态后发 `end` 收尾；断线重连带 `Last-Event-ID`，落后时重发一次快照。

`telemetry.otel` 构造配置（可选 OTel 导出）：enabled 默认 false，关闭时不建任何连接；开启时必须给 endpoint（平台不读 `OTEL_*` 环境变量），protocol 为 `grpc`（默认）或 `http/protobuf`，service_name 默认 xuanpu，resource_attributes 不能覆盖 `xuanpu.tenant`、`service.name`、`service.version`。只导出 `execution_trace` 名单内租户的事件；每个租户一个内核 `OtelTelemetrySink`，资源属性带 `xuanpu.tenant`。正文过滤沿用内核（参数、输出、增量、完整提示词不导出）。导出失败由内核记告警，不影响执行。OTel span 暂不带 `xuanpu.trace_id`（内核 sink 不支持按事件附加属性，缺口清单第 32 项），用 `taifeng.execution_id` 与平台 span `ex.<execution_id>` 关联。

## R5-E 极简入口与员工概览

`minimal_entry` 构造配置：enabled 默认 false；tenants 默认 []，空始终关闭；名单内租户必须同时在 `butler` 名单内，否则配置加载失败（「minimal_entry 租户须同时在 butler 中开启」）。启用后，该租户员工打开 `/console/` 会跳到 `/console/entry.html`（概览、对话、提示、输入）；页脚「更多」进入 `/console/index.html?classic=1` 的功能页，管理员入口 `?admin=1` 不变。未启用的租户打开新页会回到旧页。

`GET /v1/dashboard` 不调模型，模型停用时概览、通知与「更多」照常可用；某一块读取失败会在该块显示「暂时读不出」，意外异常记标准错误日志「概览块 … 读取失败」。没有新的迁移。

## R5-C 管家派工存储与配置

当前源码新增 `0022_butler_dispatch`（尚未正式部署）：一次派工一行，按租户与员工归属（复合外键到员工表），只存管家交给匠人的任务说明与材料引用；匠人的正文与结果仍在其任务或会话里。

`butler` 构造配置：enabled 默认 false；tenants 默认 []，空始终关闭；max_artisans_per_trace 默认 4（1–16）；max_butler_turns_per_trace 默认 8（1–64）；max_tokens_per_trace 默认 400000（1000–20000000，管家与匠人合计，用量未知时不放行派工）；max_active_traces_per_tenant 默认 50（1–10000）。超限时不建派工记录，管家在答复里说明。R6 起前三项是**起始预算**，管家可用 `raise_budget` 说明理由提高到 max_tokens_per_trace_ceiling（默认 20000000，最大 10 亿）、max_butler_turns_per_trace_ceiling（默认 64，最大 1000）、max_artisans_per_trace_ceiling（默认 16，最大 64），上限不得小于起始值；租户每日 token 配额仍是硬上限。reply_window_seconds 默认 20（1–120），请求最多等这么久，没办完先回进行中；turn_seconds 默认 300（10–86400）为一轮的默认时限，max_turn_seconds 默认 86400（60–604800，不得小于 turn_seconds）为管家用 `extend_turn` 能延到的上限。延长与提高都记审计（`butler_turn_extended`、`butler_budget_raised`）。名单内租户必须同时在 `execution_trace` 中开启，否则配置加载失败（「butler 租户须同时在 execution_trace 中开启」）。

开启后，名单内租户的员工经 `POST /v1/assistant/messages` 对管家说话（见[管家](../architecture/butler.md)）；未开启的租户同一入口走既有分流。管家引擎每租户一个，线程文件在 `<data_dir>/butler/<租户目录>/threads`，每轮新建、结束即释放；一轮在平台后台任务里跑，进行中每 20 秒续一次认领租约。管家处理失败记标准错误日志「管家处理失败」：回复窗口内返回 503，窗口过后写进员工主对话，原话都已保留。进程中途退出时，进行中的一轮在租约（60 秒）过期后由唤醒循环按同一请求标识重跑一次。

R5-C2 新增 `0023_butler_wakeup`（尚未正式部署）：`butler_event`（唤醒事件，按派工与宿主事实去重、带处理决定与确认标记）与 `butler_pending`（待本人处理项与代答记录，含答复原文及出处），均按租户与员工归属，外键到派工与员工表；另给派工表加进行中派工的部分索引。`butler.wake_interval_seconds` 默认 2（0.2–300），升级事件驱动唤醒后另可配置 `butler.reconcile_interval_seconds` 作为低频对账兜底周期（默认沿用 `wake_interval_seconds`）；同会话并发排队与三阶段强制插入合并由 `butler.serialize_user_turns`（默认 `true`）与 `butler.max_interrupt_merges`（默认 3，0–10）控制；只读工具默认并发上限由 `butler.max_parallel_tool_calls`（默认 `max(4, min(cpu_count, 16))`，1–32）控制；有界动态多步接力上限由 `butler.max_dynamic_relay_hops`（默认 3，0–5）控制。唤醒后的复核会再跑一轮管家，计入 `max_butler_turns_per_trace` 与 token 上限，超限时只做确定性验收后交付。员工侧用法见[管家使用说明](butler.md)。

后续控制面迁移 `0036_butler_task_board.sql`（跨轮持久任务板）、`0037_transcript_index.sql`（双层本地脱敏 Transcript 全局索引）、`0038_trace_artifacts.sql`（过程产物分层表）与 `0039_release_nodes.sql`（L1/L2/L3 不可变发布节点账本）支撑 ~~ADR 0024–0026~~ ADR 0036 第 6 条（任务板）、ADR 0035 第 8 条（Transcript）与 ADR 0038 第 4 条（造匠发布）；过程产物表没有对应的现行决策。

R5-D0 新增 `0024_artisan_groups`（尚未正式部署）：`butler_group` 一个编组一行，计划与成员执行在 `record` 里按版本整体保存，按租户与员工归属（复合外键到员工表），另有未收口编组的部分索引；成员各是一条派工记录（`butler_dispatch` 的 JSON 里带 `group_id`）。`butler.max_group_members` 默认 4（1–8），`butler.max_group_steps` 默认 3（1–5）；编组全部成员加上本次请求已有的派工仍受 `max_artisans_per_trace` 约束。编组由唤醒循环推进，单个编组推进失败记「推进编组 … 失败，下一轮重试」。

R5-D1 会诊不新增表：比对结论存在编组记录的 `verdicts` 里，高分歧的裁决项复用 `butler_pending`（`kind=ruling`）。R5-D2 新增 `0025_group_messages`（尚未正式部署）：`butler_group_message` 只追加，按 `(租户, 编组, 序号)` 主键、`(租户, 编组, msg_key)` 去重，复合外键到编组与员工；同一编组的追加由事务咨询锁串行。`butler.max_consult_rounds` 默认 2（0–5）：会诊里 @ 追问最多几轮，超过由管家在消息区收口；每次追问是一次派工，同样受 `max_artisans_per_trace` 约束（超限的追问记为失败，不阻塞比对）。

## 可选 HTTP 调用身份签名

`call_context` 默认为空。只有需要真实员工上下文的进程外 HTTP 连接器才启用；旧连接器继续原有行为。字段如下：

| 配置项 | 含义 |
| --- | --- |
| `issuer` | JWT签发者，必须与接收服务固定值一致 |
| `keyId` | JWT头/载荷的密钥标识，对应接收方公钥目录 |
| `privateKeySecret` | 租户保险库中的Ed25519 PEM私钥名称；不得写入业务包 |
| `allowedAudiences` | 目标HTTP origin到允许audience列表的映射；scheme/host/port必须匹配 |

```yaml
call_context:
  issuer: xuanpu
  keyId: platform-ed25519-1
  privateKeySecret: platform-signing-key
  allowedAudiences:
    https://finance.example: [xuanpu-finance]
```

租户私钥每次签发从保险库读取，轮换时接收方先配置新kid公钥再切换签发配置，保留旧公钥至在途短令牌过期。服务签名最长60秒，接收方允许5秒时钟差；运维须保证时钟同步。请求签名绑定实际HTTP报文，工具审批通过后才签发，不可作为财务业务批准。无真实员工会话或不在origin/audience许可表内的调用拒绝，不回退为任意身份。独立财务实例配置见[财务F0指南](finance-f0.md)，轻量报销与人工网关见[财务F1指南](finance-f1.md)。

## 内核蓝绿切流要人工批准（L0）

`warden/` 是 L0 监护根。平台与内核的切流（`python -m warden.l3_blue_green_release promote`，以及 `L0Supervisor.promote_with_watchdog` 与 `evolve_kernel_from_worktree`）都要一份**与候选版本对得上的人工批准**：候选摘要是平台提交、内核提交、迁移号三者的 SHA-256，批准里的摘要必须与之相同，账本节点记下批准人（`approved_by`）。没有批准、摘要对不上、或者没有配置门禁（`gate_runner`）时一律拒绝，账本不变。回退（`rollback`）回到已验证过的节点，不要批准。

命令行切流必须写 `--approved-by`，并在终端里输入候选摘要的前 8 位确认；没有跳过确认的参数。2026-11-30 在 L14 工作树里实际跑的一次（确认码故意输错）：

```text
$ echo 00000000 | python -m warden.l3_blue_green_release --ledger $TMPDIR/l3demo.json promote --migration 40 --approved-by ops-alice
候选版本：平台 c63bc36334b4，内核 c63bc36334b4，迁移 40
候选摘要：a0d8c0e68320fe8086448954b0aa709d58b447221658ff997a718085d0d62d41
ops-alice，请输入候选摘要前 8 位确认切流：确认码不符，未切流
$ echo $?
2

$ python -m warden.l3_blue_green_release --ledger $TMPDIR/l3demo.json promote --migration 40
python -m warden.l3_blue_green_release promote: error: the following arguments are required: --approved-by
```

（那个工作树没有初始化 `external/taifeng` 子模块，所以内核提交读到的是平台自己的提交；正式切流前先 `git submodule update --init`。）批准只绑定候选摘要、不看时间：同一个候选在回退之后再切一次，要重新走一遍确认。

## 能力市场配置（匠人市场 + 通用技能市场）

第一版里能力市场默认关：先在 `v1.baseline.marketplace_enabled` 打开（见[第一版配置](#v1baseline)），否则 `/v1/marketplace/**` 一律 404。`marketplace` 默认为空（`catalog_dirs: []`）。配置一个或多个包含 `xuanpu.yaml` 包目录或 `.zip` 归档的目录后，控制台「能力市场」页即可自动区分展示**匠人市场**与 **Skill 市场**，并支持租户管理员按依赖拓扑一键安装。

| 配置项 | 含义 |
| --- | --- |
| `marketplace.catalog_dirs` | 本地能力包或归档目录路径列表；仅做只读扫描，安装时经既有业务包发布、校验与对象存储流水线落入对应租户 |
