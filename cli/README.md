# xuanpu-cli

`xuanpu` 命令行。业务方用它校验、打包业务包和跑评测；平台管理员用它生成凭据、迁移表结构、启动服务。

装了本包就同时装上了平台服务、Python 客户端和控制台。

## 命令

| 命令 | 谁用 | 用途 |
| --- | --- | --- |
| `xuanpu validate <目录>` | 业务方 | 校验业务包 |
| `xuanpu pack <目录> -o <文件>` | 业务方 | 校验并打包业务包 |
| `xuanpu schema` | 业务方 | 打印业务包清单的 JSON Schema |
| `xuanpu eval --package <名>` | 业务方 | 在平台上运行业务包的评测用例 |
| `xuanpu keygen root\|master\|metrics` | 平台管理员 | 生成根凭据、主密钥或指标抓取令牌 |
| `xuanpu migrate --config <文件>` | 平台管理员 | 迁移控制面的表结构 |
| `xuanpu serve --config <文件>` | 平台管理员 | 启动平台服务 |
| `xuanpu up` | 自托管的主人 | 单人自托管：检查本机、首次初始化、迁移并起服务 |
| `xuanpu migrate-orgs --config <文件>` | 平台管理员 | 将试点旧租户幂等迁成组织玄圃并输出对账报告 |
| `xuanpu plugin-sign keygen\|sign\|verify` | 市场维护者与插件作者 | 生成 Ed25519 密钥对、对插件包打包签名、产出静态 `index.json` 与离线验签 |

退出码：`0` 成功；`1` 失败（校验不通过、评测有用例未通过、配置不合法、表结构迁移失败等）；`2` 用法错误。

### `validate`

```bash
xuanpu validate ./support-desk
# support-desk 1.0.0：校验通过

# 校验引用了共享技能库的业务包
xuanpu validate ./travel-planner --library ./common-skills
```

检查清单本身是否合法，以及清单与包内容是否对得上（入口存在、skill 引用的连接器工具有效、OpenAPI 文档可解析）。业务包声明了 `skills.uses` 时，可重复传 `--library <目录>` 一并核对本地共享技能库的导出项与重名冲突。「提醒」打到标准输出，不影响退出码；「错误」打到标准错误，有任何一条就以 `1` 退出。

本地校验通过不等于一定能发布：发布时平台还会让内核实际加载一遍 skill。

### `pack`

```bash
xuanpu pack ./support-desk -o support-desk.zip
# support-desk 1.0.0：校验通过
# 已写入 support-desk.zip（3254 字节，sha256:71887b9e…）
```

`-o` / `--output` 是输出文件，必填；如包引用了本地共享技能库，也可传入 `--library <目录>` 在打包前一起校验。先校验，通过了才打包。打包是确定性的：内容相同，归档逐字节相同，打印出来的 SHA-256 就是发布后的版本指纹。

### `schema`

```bash
xuanpu schema > xuanpu.schema.json
```

把 JSON Schema 接进编辑器，写 `xuanpu.yaml` 时就有补全和即时校验。

### `eval`

```bash
xuanpu eval --key $KEY --package support-desk
# support-desk 1.0.0：2 个用例，0 个未通过，共 912 token
#   [通过] greet  completed  456 token  86 ms
#   [通过] refund-window  completed  456 token  84 ms
```

| 参数 | 说明 |
| --- | --- |
| `--package` | 业务包名，必填 |
| `--version` | 版本；不给用生效版本。用它在切换生效版本之前先测新版本 |
| `--case` | 只跑这个用例，可以重复给多个 |
| `--url` | 平台地址，默认 `http://127.0.0.1:8420` |
| `--key` | 租户管理员的 API key；不给则读环境变量 `XUANPU_API_KEY` |

没通过的用例会逐条列出原因。有用例未通过时退出码是 `1`，可以直接放进发布流水线。评测会真的调用模型与连接器，计入用量。

### `keygen`

```bash
xuanpu keygen root      # 根凭据（只显示一次）与它的摘要；摘要写进配置的 root_key_hash
xuanpu keygen master    # 一把主密钥（base64）；写进配置的 master_keys
xuanpu keygen metrics   # 指标抓取令牌（只显示一次，交给 Prometheus）与它的摘要；摘要写进配置的 metrics.token_hash
```

```bash
xuanpu keygen metrics
# 指标抓取令牌（只显示这一次，交给 Prometheus）：
#   <令牌>
# 写进配置文件的 metrics.token_hash：
#   <摘要>
```

### `migrate`

```bash
xuanpu migrate --config xuanpu.yaml
# 已执行 0001_control_plane
# 已执行 0002_tenant_concurrent_turns
# 已执行 0003_session_metadata
# 已执行 0004_identity
```

把控制面的表结构迁到最新。可以重复运行，已是最新时什么都不做。每次升级平台版本前先跑它。控制面用内存存储时没有表可迁。

### `serve`

```bash
xuanpu serve --config xuanpu.yaml
```

启动平台服务，直到收到终止信号。控制台挂在 `/console/`。停机过程见[部署与运维](../docs/guides/operations.md#单实例运行与停机)。

### `up`

```bash
xuanpu up [--data-dir 路径] [--host 127.0.0.1] [--port 8420] [--public-url URL]
          [--service | --check | --reset-password 邮箱]
```

单人自托管一条命令起来，不需要 Postgres，也不用手写配置：

1. **检查**：Python ≥ 3.12；`sqlite3` 带 FTS5 与 `trigram` 分词；Linux 上有 `bwrap`、macOS 上有 `sandbox-exec`（匠人的本机沙盒）；端口能绑。缺什么说什么、怎么装，打到标准错误，不往下走。
2. **首次初始化**：数据目录缺省 `~/.xuanpu`（权限 0700）。生成根凭据（明文写进 `root.key`，0600，配置里只存摘要）与主密钥，写 `config.yaml`（0600）：控制面与核心存储共用 `<数据目录>/xuanpu.db`，状态、沙盒、对象存储用本机实现，第一版开着。已经初始化过就什么都不写；只有 `config.yaml`、`root.key` 其中一个时报错，说清缺哪个、怎么办，不悄悄重新生成（换掉主密钥会让库里已加密的密钥全部读不出）。
3. **迁移**：把核心存储与各线声明的迁移集合迁到最新；SQLite 控制面打开时自己迁。
4. **起服务**：前台跑，打印地址；还没有主人时打印首位主人的设置链接；最后一句「装在自己电脑上时，电脑合上就停，再打开接着办」。

退出码：`0` 正常；检查没过时以 `3` 退出；配置类的错误（配置不对、命令行覆盖不合法、数据目录半截初始化、库在而密钥文件没了、打开了旧功能、缺端口）重跑也一样失败，同样以 `3` 退出；`1` 是别的出错（崩溃等）。`3` 与崩溃分开：开机自启的 systemd 单元遇到 `3` 不重启，崩溃照常重启（300 秒内最多拉起 5 次）。

数据目录以 `--data-dir` 为准：目录搬过或从备份拷来，`config.yaml` 里的 `data_dir`、`v1.core.sqlite_path`、`control_plane.sqlite.path` 还指着原来的目录时，改写成给定目录下的路径（原子替换，仍是 0600，`${NAME}` 占位符原样保留），并打印一行说明；不重新初始化。

`--host`、`--port`、`--public-url` 只在首次初始化时写进配置；之后再给只覆盖这一次运行，不改文件（`--service` 时带进服务命令）。设置链接与各行提示立刻冲出（不受管道、日志文件的块缓冲影响），单元里也设了 `PYTHONUNBUFFERED=1`。监听 `0.0.0.0` 又没给 `--public-url` 时照常起，链接用 `http://127.0.0.1:<端口>`，并提醒「对外访问请用 --public-url」。

| 选项 | 做什么 |
| --- | --- |
| `--check` | 只做第 1 步，不写任何文件；都过了打印「检查通过」，以 `0` 退出 |
| `--service` | 先确保初始化，再装成开机自启，不前台跑；可以重复跑（改地址、升级之后重装），这时不查端口（服务自己正占着）。macOS：先 `launchctl bootout` 卸下已加载的（没加载不算错），写 `~/Library/LaunchAgents/ai.xuanpu.up.plist`，再 `launchctl bootstrap`（代理还没拆完报 5 或 37 时隔 0.5 秒重试，最多 5 次；日志在 `<数据目录>/logs/`，设置链接在 `xuanpu.out.log` 里）。Linux：写 `~/.config/systemd/user/xuanpu.service`，`systemctl --user daemon-reload`、`enable`、`restart`；检查没过或配置不对（退出码 `3`）时不重启，看 `journalctl --user -u xuanpu`（设置链接也在这里），崩溃照常重启。launchd 排除不了某个退出码，检查没过时也会再拉起，但两次之间至少隔 60 秒（`ThrottleInterval`） |
| `--reset-password 邮箱` | 本机找回口令：不起 HTTP，打出一条重置链接；数据目录要已初始化 |

### `migrate-orgs`

```bash
xuanpu migrate-orgs --config xuanpu.yaml [--tenant <租户ID>] [--admin-user <员工ID>] [--dry-run] [--report <路径>]
```

将旧控制面非影子租户（排除个人主人的影子租户）幂等迁成组织玄圃：为租户建组织主人、按已回填的个人玄圃建签名互联绑定与组织隔间、把部门/岗位/审批策略映射为席位、把共享事项与在途交接迁为组织交办，并输出计数与摘要对账报告（`diff_count == 0` 才标记完成，重复运行 100% 幂等）。

| 选项 | 说明 |
| --- | --- |
| `--config` | 服务端配置文件路径，必填 |
| `--tenant` | 只迁移指定的旧租户标识；省略则迁移全部旧租户 |
| `--admin-user` | 显式指定唯一组织管理员的旧员工标识；存在多位活跃管理员时必传 |
| `--dry-run` | 试运行：只输出对账预览与多位管理员候选清单，不写入任何数据 |
| `--report` | 将 JSON 对账报告写入指定路径；省略则打印到标准输出 |

在命令行沙盒里（不让监听端口）跑 `--check` 的实际输出：

```text
$ xuanpu up --check --data-dir /tmp/xp-check
问题：端口 8420：127.0.0.1:8420 绑不上：Operation not permitted
  怎么办：没有权限监听 127.0.0.1:8420：换一个 1024 以上的端口（--port 8421），或检查本机的安全策略与防火墙
```

## 配置文件与环境变量

`migrate` 与 `serve` 读同一份配置文件，各项含义见[部署与运维](../docs/guides/operations.md#配置)。

配置里的 `${NAME}` 用进程的环境变量展开，引用了没设置的变量会报错。命令行是平台里唯一读环境变量的地方：

| 环境变量 | 用在哪 |
| --- | --- |
| 配置文件里 `${…}` 引用到的任何变量 | `migrate`、`serve` |
| `XUANPU_API_KEY` | `eval`，没给 `--key` 时 |

## 本人后台工作和执行安排

`xuanpu work-tasks`、`xuanpu task-definitions`使用组参数`--credentials`读取私有JSON，字段为`base_url`、`api_key`、`act_as_user`。该文件含凭据，应仅本人可读；命令行没有覆盖租户或员工身份的参数。默认输出本人摘要，不能依靠管理员身份查看其他员工私有任务。

work-tasks提供list/get/events/create/capability/cancel/decide/reconcile；task-definitions提供list/get/create/update/pause/resume/cancel/occurrences。写操作的`--body`指向严格请求JSON，保留原request_id和版本；网络结果不确定时重发同一文件，不生成新标识。分页使用`--limit`及`--after`，按服务端游标继续补读。安排创建/修改须confirmed=true；模型草稿不能充当确认。回执核实只接受已登记的权威查询，不重试原写操作。

两个组的`--help`及各子命令`--help`可直接查看当前参数，无需模型或网络。CLI仅在原生HTTP接口上封装操作，关闭R2后读取、暂停、取消和已有成果仍使用兼容reader。

## 本人的企业只读连接

`xuanpu connections` 使用 `--credentials` 指向权限600的私有JSON档案，字段仅`base_url`、`api_key`、`act_as_user`。不提供tenant/user/key命令行覆盖：`list`列本人连接；`read <identifier>`读本人基础资料；`revoke <identifier> <consent_id> --request-id <稳定请求> --expected-version <当前版本>`撤销；`confirm`只显示浏览器确认地址，不创建或扩大同意。个人同意必须由员工本人登录浏览器确认，API key及act-as不能代替。命令已通过帮助和行为测试；真实企业接入按服务端验收记录判断。


## 组织与职责

`xuanpu organization --credentials <权限600的私有JSON档案>`使用固定调用身份。支持me、directory、list/get/create/change（集合为units、positions、memberships、roles）、authority、preview-authority、apply-authority、preview-import、get-import、apply-import。写操作用`--body`保留request_id、expected_version及明确selected_changes；分页用`--limit`和`--cursor`。目标user_id不是调用身份覆盖，服务端仍按组织范围授权。

## `xuanpu shared`（R3 候选）

同一员工的共享事项、材料及来源阅读。新增能力尚未生产发布，CLI 不会自动确认或指定他人身份。
`--credentials` 为权限600的 JSON，字段仅 `base_url`、`api_key`、可选 `act_as_user`（密钥须已有相应委托权）；不要把凭据放进命令参数或输出。

已实际检查帮助：

```bash
xuanpu shared --help
xuanpu shared --credentials private.json download --help
```

子命令 `list/get/create/change/members/invite/revoke/transfer/events` 管理当前可见事项；
`materials/publish/publish-text/publication/upload/download/withdraw` 管理固定共享副本；
`context-list/context-create/context-get/context-read/context-close/context-ask` 管理本人独立来源阅读；
`notifications/read-notification` 读取来源通知。通知不向第三方发送。

写操作的 `--body` 文件保存明确的 `request_id`、`confirmed=true`、`expected_version` 及该动作字段；网络重试重用原文件，409后重新核对。
创建不要求 `expected_version`；context-ask使用 `request_id/text`，不接受另传身份、租户、来源正文或主机路径。
`--limit/--cursor/--search` 为列表参数；notifications用 `--after-id`。
撤销成员用 `--member`；publication用 `--publication`；withdraw/download用 `--material`；
下载还需明确 `--revision`、新路径 `--output`，经20MiB和SHA验证后创建权限600文件，拒绝覆盖已有文件。
上传用 `--file`，确认文件中包括名称、事项版本及操作号，实际字节有界读取；publish指明本人文件的固定revision，不追随最新版。

SDK经合成租户的正式ASGI/认证/双后端测试验证，真实员工使用及生产发布另行记录。

### 到人交接和组织审批候选

`xuanpu collaboration --credentials private-employee.json list --view received` 查询本人收到的工作；`--view sent|assigned|department_queue` 分别为发出、承办及可选部门队列。无需先配置部门。

命令使用权限600的固定员工凭据文件（base_url、api_key、可选act_as_user）；有权API key代表员工时，服务端仍检查当前员工及委托权限。写入的`--body`同样须为权限600的JSON文件，明确原request_id、confirmed及版本；断线重试使用同一文件，冲突后必须重新核对。不得通过body覆盖tenant、actor或调用身份。

| 命令 | 用途 |
| --- | --- |
| list/get/submit | 本人交接列表、当前详情、原生确认提交 |
| accept/start/return/request-information/provide-information | 接收、开始、退回、请求补充及明确新输入 |
| transfer/cancel/request-cancel/confirm-cancel | 明确转交、未接受取消及接受后双方取消确认 |
| result-upload/result-text/result-publication | `--file`上传本次新成果、固定本人助手消息发布、补读发布状态；上传body含name、mime_type、shared_version及expected_version |
| policies/policy-create/policy-change | 可选规则名；`--admin`完整规则、创建及追加修订需要企业级管理资格 |
| approval-list/approval-get/approval-submit | 本人参与的组织审批及固定目标申请 |
| approve/reject/approval-return/approval-withdraw | 当前步骤决定或申请人撤销，不授予个人工具权限 |
| deliver/sign-off/dispute/reopen | 固定成果交付、精确delivery_version签收、争议及重新办理 |
| notifications/read-notification | 当前本人站内动态及幂等标读 |

上传不提升整事项编辑权。组织批准、承办交付和发起人签收分别记录，不能用后台任务成功或模型文字代替。当前为未部署候选；完整功能与生产验收进度以发布证据为准。

## 能力目录与安装（R4-A）

`xuanpu capabilities --credentials <私有JSON> list|mine|register|install-preview|install|state`使用公开SDK。写入传`--body`文件；install-preview/install/state还需精确记录编号。凭据文件权限须仅当前用户可读，含base_url/api_key及可选act_as_user；拒绝正文覆盖身份。保留原操作号重试，confirmed必须由调用者明确提供。当前不激活或分配运行；[手册和实际本地命令](../docs/guides/capability-delivery.md)。

`xuanpu knowledge --credentials <私有JSON> sources|register|search|contexts|context|pin|ask|memories|outcomes|admin-outcomes|batch`经公开SDK操作本人知识来源、依据材料提问、工作记忆与能力结果（R4-D/F）。`register <item_id> <revision>`登记本人文件的明确版本；`search <词> --limit N`；`pin --request-id <操作号> --source <来源ID:块序号>`（可重复，来自检索结果）建问答；`ask <上下文ID> --request-id <操作号> --question <问题>`只依据选定片段回答并带引用；`outcomes`/`admin-outcomes`可带`--since`、`--until`（受理时间，秒）；`batch <批次ID>`看验收核实通过率。凭据规则同`capabilities`；不自动选依据、确认记忆或登记核实结论。依据来源失效时提示重新检索。[使用说明](../docs/guides/knowledge-memory.md)。

## 插件签名与静态市场索引（`plugin-sign`）

`xuanpu plugin-sign` 用于生成 Ed25519 签名密钥对、对 `plugin/1` 或 `xuanpu/v1` 插件包过静态安全硬门禁后确定性打包签名、更新静态官方市场 `index.json`，以及离线验签。

```bash
# 1. 生成 Ed25519 密钥对（私钥 0600 权限）
xuanpu plugin-sign keygen --private-out root.key --public-out root.pub

# 2. 对插件目录打包、签名并写入静态市场 index.json
xuanpu plugin-sign sign ./my-artisan --key root.key --output-dir ./mirror \
  --issuer lumorax_market --eval-score 0.92 --index ./mirror/index.json \
  --base-url https://market.lumorax.ai/v1/archives \
  --display-name "zh-CN=文档匠人" --summary "zh-CN=整理文档" --uses example.skill.common

# 3. 离线验签归档与索引
xuanpu plugin-sign verify ./mirror/example.artisan.docs-1.0.0.zip \
  --signature ./mirror/example.artisan.docs-1.0.0.sig.json \
  --public-key ./root.pub --index ./mirror/index.json
```

| 子命令与选项 | 说明 |
| --- | --- |
| `keygen`：`--private-out`、`--public-out`、`--force`、`--json` | 生成 32 字节 Ed25519 密钥对；默认拒绝覆盖已有文件（传 `--force` 覆盖）；`--json` 输出 JSON |
| `sign <source>`：`--key`、`--output`（`-o`）、`--output-dir`、`--issuer`、`--eval-score`、`--index`、`--base-url`、`--display-name`、`--summary`、`--uses`、`--revoke` | 先跑静态安全硬门禁再签名写出 `.zip` 与 `.sig.json`；给 `--index` 时同时更新并签名静态 `index.json`（含 `plugins`、`uses` 与可选 `--revoke` 吊销记录） |
| `verify <archive>`：`--signature`、`--public-key`、`--index` | 离线校验 Ed25519 归档签名、防 Zip-Confusion 与静态硬门禁；给 `--index` 时一并验签市场索引 |
