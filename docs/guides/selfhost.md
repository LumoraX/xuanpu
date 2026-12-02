# 自托管：装在自己的电脑或服务器上

> 适合：一个人，一台 macOS 或 Linux 机器，不想装 Postgres 与 Docker。数据都在一个目录里，一个 SQLite 库加一个对象目录。
> Windows 暂不直接支持，请在 WSL2（Ubuntu）里按 Linux 的步骤做。

## 当前状态

- `xuanpu up --check`、数据目录的首次初始化、`sqlite3 .backup` 已在本机实际跑过，下面贴的是实际输出。
- **完整的 `xuanpu up`（前台起服务）在本线的工作树里还起不来**：服务装配时还缺闸门、作用域签发等其他线的实现（报 `MissingPort`），要等各线合并后才能端到端跑通。所以本篇没有「起来之后打开浏览器」的截图与输出，合并后补。
- 一条命令安装（`deploy/install.sh`）要等第一次发版把轮子挂到 Release 上才能真正用；脚本本身的结构已有测试，没有在真实 Release 上跑过。
- 没有在真实的 Linux 虚拟机与 Docker 上跑过。

## 安装

发版后一条命令（装 `uv`、装玄圃与三个内核轮子、然后直接 `xuanpu up`）：

```bash
curl -fsSL https://github.com/LumoraX/xuanpu/releases/latest/download/install.sh | sh
```

可用环境变量：`XUANPU_RELEASE_URL`（发布附件目录，其下要有 `wheels.txt` 与四个轮子，缺省取 GitHub 最新发布）、`XUANPU_UP_ARGS`（原样传给 `xuanpu up` 的参数）。例如装好后用另一个端口：`XUANPU_UP_ARGS="--port 9000" sh install.sh`。

## `xuanpu up`

| 参数 | 作用 |
| --- | --- |
| （无） | 检查本机，首次运行时初始化数据目录，迁移，前台起服务 |
| `--data-dir <目录>` | 数据目录，缺省 `~/.xuanpu` |
| `--host <地址>` | 监听地址，首次缺省 `127.0.0.1`（只有本机能访问） |
| `--port <端口>` | 端口，首次缺省 `8420` |
| `--public-url <地址>` | 浏览器访问用的对外地址，首次缺省 `http://<host>:<port>` |
| `--check` | 只检查本机，不初始化、不起服务 |
| `--service` | 装成开机自启，不前台跑 |
| `--reset-password <邮箱>` | 本机找回口令：打出一条只能用一次的重置链接；要先停掉正在跑的服务（同一数据目录只许一个实例，服务开着时报错退出） |

`--host`、`--port`、`--public-url` 只在**首次**初始化时写进 `config.yaml`；之后再给只覆盖这一次运行，不改文件（和 `--service` 一起给时带进服务命令，开机后照样生效）。要永久改，直接改 `config.yaml`。监听全部网卡（`--host 0.0.0.0`）而对外地址还是本机时，会提醒你配 `--public-url`。

`--check`、`--service`、`--reset-password` 三个互斥。退出码：`0` 正常；`3` 检查没过（缺什么、怎么装会打到标准错误），或配置不对（数据目录半截初始化、库在而密钥文件没了、命令行覆盖的值不合法、打开了旧功能、缺端口：重跑也一样失败）；`1` 是别的出错。

### 先检查

`--check` 检查 Python 版本、`sqlite3` 的 FTS5 与 `trigram` 分词、本机沙盒工具（Linux 需要 `bwrap`，macOS 用系统自带的 `sandbox-exec`）、端口能不能绑，什么都不写。本机实际运行：

```console
$ xuanpu up --check --data-dir $TMPDIR/xp-doc
检查通过：本机能跑玄圃，127.0.0.1:8420 空着
$ echo $?
0
```

检查没过时每一项都有「问题」与「怎么办」，退出码是 3。

### 首次初始化写了什么

首次 `xuanpu up` 会生成根凭据与主密钥，选好单人自托管的后端，写进数据目录。下面是用初始化函数在空目录里实际跑出来的结果（`xuanpu up` 首次运行做的就是这一步，之后才迁移、起服务）：

```console
$ ls -la xp-init
drwx------  4 …  .
-rw-------  1 …  config.yaml
-rw-------  1 …  root.key
```

`config.yaml` 的内容（主密钥与摘要略）：

```yaml
data_dir: <数据目录>
root_key_hash: <摘要>
master_keys:
  k1: <主密钥>
primary_master_key: k1
listen: {host: 127.0.0.1, port: 8420}
public_url: http://127.0.0.1:8420
control_plane: {backend: sqlite}
state: {backend: local}
sandbox: {backend: local}
object_store: {backend: local}
v1:
  enabled: true
  core: {backend: sqlite, sqlite_path: <数据目录>/xuanpu.db}
```

数据目录里有什么：

| 路径 | 是什么 |
| --- | --- |
| `config.yaml`（0600） | 配置，**含主密钥**；弄丢它，库里已加密的密钥就读不出来了 |
| `root.key`（0600） | 根凭据明文，配置里只存摘要；只有 `xuanpu up` 自己与你用 |
| `xuanpu.db`、`xuanpu.db-wal`、`xuanpu.db-shm` | 控制面与核心存储共用的 SQLite 库（WAL 模式，运行时才有后两个） |
| `xuanpu-blobs/` | 核心存储的对象字节（库文件旁的 `<库名>-blobs/`） |
| `objects/` | 本机对象存储（业务包归档的正本等） |
| `instance.lock` | 单实例锁，同一数据目录只能起一个服务 |
| 会话线程、业务包缓存、工作区等 | 本机状态面与沙盒按需在数据目录下建 |
| `logs/` | 只有装成开机自启的 macOS 才有（launchd 的标准输出与错误） |

数据目录本身是 0700。只有 `config.yaml` 或只有 `root.key` 的半截目录不会被自动补全（补了会换掉主密钥或对不上摘要），`xuanpu up` 报错并说明怎么办。两个文件都没了、库（`xuanpu.db`、`xuanpu.db-wal` 或 `xuanpu-blobs/`）却还在时也一样：不会生成新的主密钥（新主密钥解不开库里已加密的密钥），以 `3` 退出，提示从备份恢复这两个文件，或把库挪出目录从头开始。

## 开机自启

```bash
xuanpu up --service
```

macOS 装成 launchd 用户代理 `~/Library/LaunchAgents/ai.xuanpu.up.plist`；Linux 装成 `systemd --user` 单元 `~/.config/systemd/user/xuanpu.service`，没登录也要起来时再运行一次 `loginctl enable-linger $USER`。单元里跑的是前台的 `xuanpu up`，崩溃会被拉起，检查没过或配置不对（退出码 3）时 systemd 不再重启，别的反复失败 300 秒内最多拉起 5 次；launchd 分不出退出码，每 60 秒重试一次。

装成开机自启后服务在后台跑，**首位主人的设置链接打在日志里**，装完时也会提示去哪看：

- macOS：`<数据目录>/logs/xuanpu.out.log`（如 `grep 设置链接 ~/.xuanpu/logs/xuanpu.out.log`）；
- Linux：`journalctl --user -u xuanpu`。

链接与各行提示是立刻写出的（单元里设了 `PYTHONUNBUFFERED=1`），服务一起来就看得到。

### 装在自己电脑上时，电脑合上就停，再打开接着办

笔记本合盖睡眠时服务跟着停：提醒不会在睡眠期间响，对话与办事也停着。打开电脑后服务随登录自动起来（或你重新运行 `xuanpu up`），数据都在库里，之前没办完的事接着办。要「一直在」就装在一台不关机的机器或云服务器上。

## 找回口令

忘了口令，在装玄圃的那台机器上运行：

```bash
xuanpu up --reset-password 你的邮箱
```

打出一条只能用一次的重置链接，尽快在浏览器里打开。数据目录没初始化完时报错（先 `xuanpu up`）。服务正开着时报「数据目录 … 已有一个玄圃实例在运行」并退出：同一数据目录只许一个实例，先停服务（装成了开机自启的，先停掉那个服务），拿到链接后再起。注意：这一条需要主人线（L1）的 `OwnerBootstrap`，在它合并前会报缺端口。

## 备份与恢复

备份就是拷数据目录里的这些东西：

- `xuanpu.db`、`xuanpu.db-wal`、`xuanpu.db-shm`（三个都要，漏了 WAL 会丢最近的写入）；
- `xuanpu-blobs/` 与 `objects/`，以及数据目录下其他的子目录；
- `config.yaml` 与 `root.key`（没有它们，库里加密的密钥读不出来，也进不去）。

最稳的做法：**停服务，再拷**。

```bash
# 停服务后
cp -a ~/.xuanpu ~/xuanpu-backup-$(date +%F)
```

不想停服务时，库文件可以用 SQLite 自带的在线备份（对象目录与两个配置文件仍直接拷）。本机实际跑过，在库上执行：

```console
$ sqlite3 xuanpu.db ".backup bk/xuanpu.db"
$ sqlite3 bk/xuanpu.db "pragma integrity_check;"
ok
```

恢复：停服务，把备份拷回数据目录，再 `xuanpu up`；也可以直接 `xuanpu up --data-dir <备份目录>`。数据目录以 `--data-dir` 为准：`config.yaml` 里的路径（`data_dir`、`v1.core.sqlite_path`，以及写了的 `control_plane.sqlite.path`）还指着原来的目录时，`xuanpu up` 把它们改写到给定目录（仍是 0600），打印一行「数据目录从 … 换到了 …」，用的是这个目录里的数据和原来的主密钥，不会重新初始化。装成开机自启的，换了目录后用新的 `--data-dir` 再跑一次 `xuanpu up --service`，单元才指向新目录。SQLite 备份不含 `-wal`，因为 `.backup` 已经把它合进去了。

服务打开库时会自动把表迁到最新，平时不用手动迁。想在启动前先迁（比如升级之后先看一眼要跑哪些迁移），`xuanpu migrate` 在 SQLite 控制面下迁库文件里的 `selfhost` 集合，再迁核心存储，并说出库在哪。本机实际跑过（一个新数据目录，跑两次；路径换成了 `<数据目录>`，前面几行组合根的提示略去）：

```console
$ xuanpu migrate --config <数据目录>/config.yaml
已执行 selfhost/0001_controlplane_core（控制面 SQLite：<数据目录>/xuanpu.db）
已执行 selfhost/0002_kernel_substores（控制面 SQLite：<数据目录>/xuanpu.db）
已执行 core/0001_documents_and_events
已执行 owner/0001_owner
$ xuanpu migrate --config <数据目录>/config.yaml
控制面（SQLite，<数据目录>/xuanpu.db，集合 selfhost）表结构已是最新
核心存储（sqlite，集合 core、connections、governance、memory、owner）表结构已是最新
```

`xuanpu migrate` 与 `xuanpu up` 拿同一把单实例锁：服务开着时它拒绝、退出码 1、一张表都不迁，先停服务再迁。本机实际跑过（另一个进程拿着锁时）：

```console
$ xuanpu migrate --config <数据目录>/config.yaml
错误：数据目录 <数据目录> 已有一个玄圃实例在运行（锁文件 <数据目录>/instance.lock）；第一版只支持单实例，先停掉那个实例再启动（迁移要先停掉正在跑的服务）
```

## 旧功能在这个模式下不可用

SQLite 模式只提供第一版的功能。旧的按企业名单开的功能的数据只放在内存里、重启即丢，所以只要配置里打开了下面任何一项，`xuanpu up` 在启动时就**直接失败**并说出是哪一项，不会悄悄丢数据：

`butler`、`knowledge`、`connections`、`organization`、`shared_matters`、`handoffs`、`approvals`、`capability_delivery`、`durable_execution`、`task_triggers`、`task_activity`、`google_contacts`（各自配置段里的 `enabled`）。

首次初始化生成的配置里这些都没开。要用它们请改用 Postgres（`control_plane.backend: postgres`，见[部署与运维](operations.md)）。

## 在 Docker 里用

见 [Docker 部署](docker-deployment.md) 的「单机一键起」。

## 云上的测试服务器与应用验证

- 在 Google Cloud 上开一台：[测试服务器部署](test-server.md)
- Google 与飞书的应用验证材料：[应用验证](app-verification.md)
