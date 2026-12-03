# 单机 Docker 部署

玄圃平台以单个服务容器承载控制台、HTTP API、会话调度、提醒定时工作线程及外部通知投递。网页对话与通知使用 SSE；不依赖网页在线，也不依赖飞书长连接来计时。Postgres 保存企业身份、权限、业务记录、提醒和审计。文件正本与会话线程分别持久化到 `volumes/data/objects` 和 `volumes/data/threads`。

R0 所有协议均必须保持一个平台副本、一个服务进程，启动时先取得控制面单实例锁。第一版（`v1.enabled`）同样靠这把锁强制单实例：应用生命周期先 `platform.start()` 拿锁（SQLite 与内存控制面锁 `<data_dir>/instance.lock`，非阻塞 `flock`，进程退出即释放；Postgres 控制面是专用连接上的会话级咨询锁），拿到后才跑第一版组合根的资源与工作者；拿不到抛 `InstanceLockHeld`，消息说出数据目录或库名与命名空间，进程拒绝启动。锁在碰库之前就拿：`open_platform` 打开控制面之前先拿（SQLite 控制面打开即迁 `selfhost`），`xuanpu up` 与本机找回口令更早，在跑核心迁移之前先拿、再交给平台；所以第二个实例被拒之前不迁任何库，`platform.start()` 再拿是同一把锁、不重复占用。`xuanpu migrate` 也先拿这把锁，服务开着时拒绝、不迁任何表。Postgres 锁连接在拿锁前设好服务端 TCP 保活（`LOCK_KEEPALIVES`：空闲 30 秒起探、每 10 秒一次、3 次不回即断），持锁主机断电或断网时服务端约一分钟内回收那个会话、锁随之释放；不用 `idle_session_timeout`（持锁连接平时就空闲，会把活着的持有者踢掉）。拿不到锁时报错里点出持锁会话在 `pg_stat_activity` 里的 pid（不带连接串与凭据），确认那台主机已死可以 `pg_terminate_backend` 它。`codex_responses` 模型协议使用本地会话状态。将来扩容前需要完成该协议与 Postgres 状态面的适配、对象存储替换及完整迁移验证；不能直接复制平台容器。

`docker/deploy.sh` 在本机构建 linux/amd64 镜像并推送到 `docker/.env`（或环境变量）指定的镜像仓库，只有推送成功才更新 `docker/.env` 的 IMAGE 与 VERSION。镜像仓库、代理网络名、服务器地址等部署环境信息只放在不进仓库的文件里：随 Compose 上传的 `docker/.env`（镜像仓库、版本、代理网络名），以及只留部署者本机的 `docker/deploy.env`（SSH 主机别名、服务器 IP、正式入口、服务器目录）；仓库只带 `docker/.env.example` 与 `docker/deploy.env.example` 模板，发布记录用占位符代替实际值。临时构建上下文只包含七个运行 wheel、锁定的公开依赖、Dockerfile 和试用工单入口；真实 JSON、凭据和业务文件均不发送到构建器。安装包保留各自版本，部署记录额外保留不可变镜像 digest。

服务器 `<部署目录>` 使用独立 Compose 项目和 Postgres。数据库不暴露宿主端口，平台仅绑定服务器回环 8420，并通过 `.env` 中 `PROXY_NETWORK` 指定的已有代理网络提供 HTTPS。Nginx 禁止响应缓冲和写请求重试，以支持 SSE 和避免重复业务。

默认local配置下，平台以 UID/GID 10001 运行，根文件系统只读、能力全部移除；JSON 配置只读挂载在 `/run/xuanpu/config.json`，不放在业务沙盒默认可读的 `/etc` 或 `/opt`。Docker socket 不挂载。业务脚本仍由 bubblewrap 创建独立 user/pid/ipc namespace，并限制可读业务包与可写工作区。为允许非特权 namespace，平台使用 seccomp unconfined、专属 AppArmor userns 许可 profile 及 systempaths unconfined；这放开容器默认系统调用过滤及 /proc 掩蔽，必须结合非 root、无能力、bubblewrap 和容器资源上限使用，不应将其误解为独立虚拟机。平台总内存 4 GiB、CPU 2、进程 512；PG 1 GiB、CPU 1。local业务运行时不单独划分 cgroup。

`trial-tickets` 是现有 support-desk 样例包的兼容侧车，显式启用 trial profile 才启动；共享平台网络空间以保留已有 loopback 8431 连接器。Compose 更新平台时一并更新侧车。其样例工单数据仍为内存数据，重建会重置；正式企业工单需接入真实系统，不属于玄圃业务正本存储。

从本地迁移必须先停平台及定时工作线程，再导出 PG 与整个 data 目录。加密主密钥、租户及用户标识保留；只改变监听地址、数据路径、PG 连接及对外 URL。恢复前后比较表计数与文件 SHA256；新实例健康后才能切换入口。切换后保留本地快照，但不得同时运行两个提醒调度实例。

Ubuntu 24.04 的全局非特权 user namespace 限制保持开启。仅对玄圃使用 `docker/xuanpu-platform.apparmor` 专属 profile 的 userns 许可；恢复后由 AppArmor 服务加载。Docker 的 /proc 掩蔽会阻止子 PID namespace 挂载 proc，因此仅本非 root 平台设置 systempaths unconfined。部署验收必须执行真实沙盒探针，不能只检查 bwrap 文件存在。参考 [Ubuntu userns 限制说明](https://ubuntu.com/blog/ubuntu-23-10-restricted-unprivileged-user-namespaces) 与 [Moby 的 rootless 嵌套容器说明](https://github.com/moby/buildkit/blob/master/docs/rootless.md)。

持有权使用独立 PostgreSQL 连接；断开后立即关闭接收闸门并清理工作，健康变 503，不能自动重连续跑。
启动新实例前须确认旧进程已退出。咨询锁没有为工具或状态面提供 fencing，已发出的外部动作可能完成。
迁移 0009 仅新增审批回执表；退回旧程序前必须停新写入并保留回执表，不通过删除回执解除未知操作。


## R1独立办公执行

办公部署复用DockerSandboxProvider稳定契约，服务镜像带固定官方摘要的CLI，独立rootless daemon
由无登录UID10002账户的systemd用户服务承载。平台仅绑定专用Unix接口目录；不挂宿主rootful socket，
不授予SYS_ADMIN，不开放Docker TCP。恢复平台Docker默认seccomp/AppArmor/systempaths。

数据面通过三个systemd绑定挂载保持相同inode及绝对路径：cache、workspaces、input-snapshots。
实际配置与对象继续留在root独占部署根，执行服务不共享这些目录。任务容器只得到自己的工作区、
只读包与只读输入，不获得daemon接口。rootless容器root映射到宿主UID10002，共享目录以内核idmapped mounts映射回平台10001，成果可由平台安全导出。
执行daemon与平台不同UID，任务容器保留Docker默认独立PID namespace。rootless不提供容器AppArmor，不能宣称与rootful所有防护相同。

聚合额度由root管理的user-10002.slice覆盖所有容器scope；daemon自身限额不视为总额。
稳定接口目录允许daemon重建socket后重新连接，临时执行进程丢失仍按R1中断处理，不自动重发。
安装、探针和回滚步骤见[办公执行部署](../guides/docker-deployment.md#r1办公执行的部署边界)。

共享目录使用Linux原生idmapped mounts（内核及util-linux需支持）：保持同一设备/inode和内容，挂载视图将平台UID/GID10001映射为执行UID/GID10002，新产物在底层仍属平台10001。不递归chown生产数据，不使用FUSE或放宽输入权限。安装器实际校验inode及映射属主，不支持时拒绝启动。

## R2-C 兼容发布

控制面最新增量迁移为0014_task_activity；0011–0013既有日志和墓碑保留。durable_execution、task_triggers、task_activity均默认enabled=false，分别有tenant_ids白名单。先部署兼容reader并核对旧对象，再仅给隔离合成租户开放；关闭触发和认领是前向回退，不是把有R2 JSON的数据库回退到R1进程。

平台UID10001和独立executor UID10002、idmapped共享、Unix socket目录及资源上限不随R2变更。daemon重启、平台重建、宿主整机重启分别留证；仅容器重启不能签收宿主重启。实时签收见R2验收记录。

## SQLite 控制面（单人自托管）

`control_plane.backend: sqlite` 时，控制面存储由 `server/kernel/storage/controlplane/sqlite.py` 的 `SqliteControlPlane` 提供（打开函数在 `backends/sqlite.py`，向后端登记表登记）。它与核心存储（`v1.core.backend: sqlite`、`v1.core.sqlite_path` 指向同一个路径）共用一个库文件 `<data_dir>/xuanpu.db`，控制面经 `plane_db.open_plane_db` 另开自己的一对读写连接（WAL、`foreign_keys` 开）；两边各有一条写连接，靠 `BEGIN IMMEDIATE` 的不等待加锁、短间隔重试轮流写，迁移台账按集合分行互不干扰。

**两层。**

- **A 层**真的落在 SQLite：租户与凭据、业务包、密钥、会话与租约、用量、留痕，表由迁移集合 `selfhost`（只有 SQLite 方言，`server/kernel/storage/migrations/selfhost/`）建出，实现分在 `sqlite_tables.py` 与 `sqlite_audit.py`。内核自己的 4 个子存储也在这一层：审批回执（`sqlite_receipts.py`，表 `xp_operation_receipt`）、执行追踪（`sqlite_spans.py`，`xp_trace`、`xp_trace_span`）、转写索引（`sqlite_transcripts.py`，`xp_transcript_index`）、插件集合（`sqlite_plugin_collections.py`，`xp_plugin_collection`）。打开库时（`SqliteControlPlane.open`）自动迁到最新；`xuanpu migrate` 也迁它（`plane_db.migrate_plane_db`，只迁不开），打印执行了哪些迁移与库文件路径，已是最新时说「控制面（SQLite，<路径>，集合 selfhost）表结构已是最新」。
- **B 层**是上下文的 17 个子存储（`LEGACY_SUB_STORES`：协调、连接、工作区、提醒、记忆等），用内嵌的 `InMemoryControlPlane`（属性 `legacy`）上的内存实现，**不跨重启**。内核里给它们写 SQLite 实现会让 `kernel` 反向依赖 `contexts`，而它们本来就要随各上下文迁到文档存储后退场。

**计数与拦截。** 对 B 层的每次调用都计数，键为 `<子存储名>.<方法名>`，存在 `SqliteControlPlane.legacy_calls`（`Counter`）；`holds_tenant`（探查）、`erase_tenant`（注销清理）与 `bind_*`（装配）不计。打开时打一行警告列出这 17 个子存储。旧功能的配置开关（`LEGACY_FEATURES` 共 12 项）任何一项为真，`check_legacy_features` 在打开时抛 `ConfigError`，所以第一版的 `/v2` 流程不会碰到 B 层。

**旧的后台循环不起。** SQLite 控制面下 `server/bootstrap.py` 给平台传 `legacy_background=False`：平台不给工作区子存储配工作动态、不打开旧任务执行器（`TaskRegistry.open`）、不起提醒扫描与投递、不起主动检查（它们的 B 层只在内存里、旧功能全关）。所以第一版流程加平台后台，B 层的计数都是 0；`tests/server/test_selfhost_legacy_untouched.py` 断言 `legacy_calls` 为空（`test_sqlite_mode_starts_no_legacy_loops` 只起平台，`test_v1_flow_never_touches_legacy_sub_stores` 走完 `/v2` 流程）。内存与 Postgres 控制面照旧起这些循环。

**租户镜像。** B 层的内存子存储要查租户是否存在、是否 active，所以租户写进 SQLite 后同步镜像进 `legacy`，打开时把库里全部租户镜像进去。身份存储（`InMemoryIdentityStore`）绑在 `legacy` 上，同样不跨重启，因此这个模式下没有旧的 `/v1` 登录。

**注销顺序。** `erase_tenant`：先 `legacy.erase_tenant`（身份存储里还有这个租户的数据时抛 `ConflictError`，此时 SQLite 里什么都没删），再在一个写事务里按「先删引用别人的」的顺序删行——内核子存储表（`KERNEL_SUB_TABLES`，回执引用会话，排在前面）、A 层数据表、最后租户行；这一步失败时把租户重新镜像回 `legacy` 再抛。`erase_tenant_data` 同上，只是不删租户行。

**并发。** 租约与用量在 `BEGIN IMMEDIATE` 的写事务里完成，保证原子（`acquire_lease` 并发抢只有一个成功、`add_usage` 并发不丢）；`tests/support/store_backends/sqlite.py` 登记了 `sqlite` 夹具；SQLite 只是本机后退版，这个夹具默认不进 `store` / `identity_stores` 的参数化，设 `XUANPU_TEST_SQLITE=on` 才让控制面契约测试的 A 层用例对它也跑一遍（`tests/server/test_controlplane_sqlite.py` 的专门用例照常跑）。**旧持久执行不支持 SQLite 模式**：内存工作台配 SQLite 控制面时，任务用量要记账就抛 `TaskUsageUnsupported`（`task_usage_unsupported`，503），不去碰别的后端的内部结构，也不悄悄丢账。

**核心存储的台账（Postgres）。** 核心存储（`v1.core`）的迁移台账表是 `xp_core_schema_migrations`，与控制面的 `xp_schema_migrations` 分开，所以两者可以由不同的数据库角色迁移。

自托管入口 `xuanpu up` 的行为见[自托管手册](../guides/selfhost.md)。
