# 业务包规范（活文档）

> 规范版本 `xuanpu/v1`。权威定义在 `spec/manifest.py`；
> `xuanpu schema` 可以导出 JSON Schema。
>
> 本文是字段与规则的参考。怎么一步步写出一个业务包见[编写业务包](../guides/writing-packages.md)，
> 完整的样例在 [`examples/support-desk`](../../examples/support-desk/)。

业务包是一个目录，根下有清单 `xuanpu.yaml`：

```
support-desk/
├── xuanpu.yaml
└── skills/
    ├── triage/
    │   ├── SKILL.md
    │   └── scripts/stamp.sh
    └── faq/
        └── SKILL.md
```

## 清单

```yaml
apiVersion: xuanpu/v1
kind: Package
metadata:
  name: support-desk          # 小写字母、数字、连字符
  version: 1.2.0              # 语义化版本
  description: 客服工单助手
spec:
  skills:
    dir: skills               # 默认 skills
    entries: [triage]         # 可以作为会话入口的 skill，至少一个
  model:
    tier: balanced            # fast | balanced | deep，默认 balanced
  policy:
    approval: standard        # strict | standard | relaxed，默认 standard
    budget:
      maxSessionTokens: 200000
      maxIterations: 40
    sandbox:
      network: false          # 脚本是否需要出网，默认否
      shell: false            # 是否开放沙盒内的后台命令工具，默认否
  connectors:
    - name: crm                 # stdio：平台在连接器沙盒里启动的 MCP server 进程
      command: ["uvx", "crm-mcp"]
      env:
        CRM_TOKEN: {secret: crm-token}   # 密钥引用，明文由平台注入
        CRM_REGION: {value: cn}          # 字面量
      effect: external        # 默认的副作用分类：read | write | external，默认 external
      tools:                  # 工具白名单；留空表示开放全部
        - {name: search_customer, effect: read}
        - {name: update_ticket}
    - name: erp                 # http：按 OpenAPI 文档直接调用的接口
      transport: http
      openapi: apis/erp.yaml    # 包内的 OpenAPI 3.x 文档（YAML 或 JSON）
      baseUrl: https://erp.internal/api   # 不给则用文档 servers 里的第一个
      auth: {type: bearer, secret: erp-token}
      timeoutSeconds: 30
      tools:                    # 按 operationId；留空表示开放文档里的全部 operation
        - {name: createOrder, effect: write}
    - name: docs                # remote：部署在别处、经 Streamable HTTP 访问的 MCP server
      transport: remote
      url: https://mcp.example.com/mcp
      auth: {type: bearer, secret: docs-token}
      timeoutSeconds: 30
      tools:
        - {name: search, effect: read}
  evals:
    - name: greet
      entry: triage
      input: 你好
      expect:
        contains: ["您好"]         # 回复必须包含的片段
        notContains: ["无法处理"]  # 回复不得包含的片段
        maxTokens: 2000           # 本轮 token 上限
```

## 字段参考

清单里的键用驼峰（`maxSessionTokens`、`baseUrl`）。没标「必填」的都可省略。

### `metadata`

| 字段 | 约束 | 说明 |
| --- | --- | --- |
| `name` | 必填。小写字母开头，只含小写字母、数字、连字符，最长 63 | 包名，租户内唯一 |
| `version` | 必填。语义化版本 `主.次.修订`，可带预发布后缀（`1.2.0-rc.1`），不支持构建元数据（`+…`） | 发布后不可变 |
| `description` | 最长 500 个字符 | |
| `displayName` | 可选，1–40 字、单行 | 这个匠人给员工看的名字（如「医生匠人」「设计师匠人」），出现在管家回报、会话列表与待确认里；不填用 `name` |

### `spec.skills`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `dir` | `skills` | skill 目录在包内的相对路径。支持平铺（`skills/<id>/SKILL.md`）或按分类嵌套（`skills/<分类>/<id>/SKILL.md`）；命中 `SKILL.md` 后不再向下扫描其内部 `references/`、`scripts/` |
| `entries` | 空 | 可以作为会话入口的 skill。第一个是建会话时的默认入口；与 `exports` 不能同时为空 |
| `exports` | 空 | 导出给同租户其他业务包复用的通用 skill 标识。只声明 `exports`、不声明 `entries` 的包是纯共享技能库，不会作为独立匠人出现在管家列表里 |
| `uses` | 空 | 引用同租户的共享技能库列表。每项 `{package, version?, categories?, skills?}`：按分类或 skill 标识引入对方 `exports` 中的通用技能及其配套连接器 |
| `recall` | `{threshold: 50, defaultTopK: 5, maxTopK: 20}` | 子 skill 渐进披露与 `search_skills` 召回边界。入口 skill 在 frontmatter 声明 `exposure: {child_recall: deferred}` 或可见子 skill 数超过 `threshold` 时，不将全部子 skill 平铺进提示词，而是经 `search_skills` 按分类、标签（`category` / `tags`）与描述按需检索，再以 `read_skill` / `call_skill` 渐进加载正文与 `references/` |

### `spec.model`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `tier` | `balanced` | `fast`、`balanced`、`deep`。对应哪个模型由平台的部署配置决定 |
| `webSearch` | `false` | 是否让模型用 Responses 协议自带的服务端联网搜索。写 `true` 用内核默认设置；写对象可细调，见下。共享只读（受保护）会话里一律不开 |
| `webSearch.enabled` | `true` | 写对象形态时可省略；`false` 等同于不开 |
| `webSearch.searchContextSize` | 内核默认 | 搜索上下文档位：`low`、`medium`、`high` |
| `webSearch.allowedDomains` | 空（不限） | 只在这些域名里检索。只写域名，不带 `http://` 等协议前缀；不能有空白、空串或重复项 |

### `spec.policy`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `approval` | `standard` | `strict`、`standard`、`relaxed`。各强度下哪些动作要审批，见[编写业务包](../guides/writing-packages.md#审批强度) |
| `budget.maxSessionTokens` | 平台上限 | 一个会话累计的 token 上限，至少 1000。高于平台上限时按平台上限 |
| `budget.maxIterations` | 平台上限 | 一轮对话里模型与工具往返次数的上限，1–500。高于平台上限时按平台上限 |
| `sandbox.network` | `false` | 沙盒里的脚本与命令能否出网 |
| `sandbox.shell` | `false` | 是否提供在沙盒里执行后台命令的工具（`run_in_background`、`wait_for_task`） |

### `spec.connectors[]`

连接器名在包内不能重复。

| 字段 | 适用 | 默认 | 说明 |
| --- | --- | --- | --- |
| `name` | 全部 | 必填 | 命名规则同包名。出现在工具名里 |
| `transport` | 全部 | `stdio` | `stdio`：平台在连接器沙盒里启动的 MCP server 进程；`http`：按 OpenAPI 文档调用的接口；`remote`：部署在别处的 MCP server |
| `effect` | 全部 | `external` | 这个连接器的工具默认的副作用分类：`read`、`write`、`external` |
| `tools` | 全部 | 空（开放全部） | 白名单。每项 `{name, effect, displayName}`，`effect` 省略时用默认分类；`displayName`（可选，1–40 字单行）是审批与待确认里给员工看的工具名，不填用 `name`；不能重名 |
| `command` | stdio | 必填 | 启动 MCP server 的命令，字符串数组。工作目录是业务包根目录。进程在连接器沙盒里运行，能读、能写什么见[编写业务包](../guides/writing-packages.md#mcp-连接器stdio) |
| `env` | stdio | 空 | 传给进程的环境变量。每项是 `{value: 字面量}` 或 `{secret: 密钥名}`，二选一。不能设置动态链接器变量（`LD_*`、`DYLD_*`，不分大小写） |
| `openapi` | http | 必填 | OpenAPI 3.x 文档在包内的相对路径（YAML 或 JSON，最大 8 MiB） |
| `contextAudience` | http | 无 | 要求平台签发真实员工上下文的目标audience；仅HTTP可用，需操作员call_context配置按origin许可，否则拒绝；身份不作为模型参数 |
| `baseUrl` | http | 文档 `servers` 的第一个绝对地址 | 接口的基地址，`http://` 或 `https://` 开头 |
| `url` | remote | 必填 | MCP server 的端点地址，带主机名，`https://` 开头（试用可用 `http://`）；端口须是合法数字；不能带用户名与口令，不能有空白与控制字符 |
| `auth` | http、remote | 无（不需要凭据） | 见下文「HTTP 连接器」「远端 MCP 连接器」 |
| `timeoutSeconds` | http、remote | `30` | 单次调用的超时，最大 600。另受平台的连接器超时约束，取小的 |

把另一种传输的字段写进来（比如 stdio 连接器写了 `openapi`、remote 连接器写了 `command`）会报错。

### `spec.evals[]`

用例名在包内不能重复。

| 字段 | 约束 | 说明 |
| --- | --- | --- |
| `name` | 必填，命名规则同包名 | |
| `entry` | 必填，必须在 `skills.entries` 里 | 用哪个入口 |
| `input` | 必填，非空 | 发给模型的那句话 |
| `expect.contains` | 字符串数组 | 回复必须包含的片段 |
| `expect.notContains` | 字符串数组 | 回复不得包含的片段 |
| `expect.maxTokens` | 正整数 | 本轮消耗的 token 上限 |

不写 `expect` 的用例只检查这一轮是否正常完成。

### `spec.ui`（可选）

随业务包同版本发布的前端插件（[ADR 0034](../decisions/0034-unified-plugins.md)）。资源放在包内 `dir` 目录，由 `GET /v1/plugins/ui/{package}/{version}/{path}` 以严格沙盒 CSP 托管。

| 字段 | 约束 | 说明 |
| --- | --- | --- |
| `dir` | 包内相对路径，默认 `ui` | 资源目录 |
| `plugins[].id` | 必填，命名规则同包名，包内不能重复 | |
| `plugins[].title` | 必填，1–80 字 | 给员工看的名字 |
| `plugins[].slot` | `header-pill`、`message-renderer`、`aux-tab`（默认）、`artifact-viewer`、`stage-skin` | 挂在哪里；`stage-skin` 是入口页上画管家与匠人的那块舞台（[ADR 0039](../decisions/0039-four-surfaces-and-stage.md)） |
| `plugins[].mode` | `declarative` 或 `sandbox_iframe`（默认） | `stage-skin` 只能是 `sandbox_iframe` |
| `plugins[].entry` | `dir` 内相对路径，默认 `index.html` | 入口页面，必须存在 |
| `plugins[].mimeTypes` | 字符串数组，不能重复 | `artifact-viewer` 按它匹配产物 |
| `plugins[].bridgePermissions` | `artifact.read`、`collection.read`、`collection.write`、`workspace.propose`、`stage.observe`、`stage.audit`，不能重复 | 插件能经宿主做的事。`stage-skin` 必须有 `stage.observe`（收到执行事实）；`stage.audit`（看某一步的入参与返回）要连同 `stage.observe` 一起声明；这两个只能给 `stage-skin` |

校验时会扫描 `dir` 下的 HTML、JS、CSS、SVG：单个文件不超过 512 KB；不得出现 `document.cookie`、`window.top`、`window.parent.document`、`eval(`、`new Function(`、外链 `<script src="http…">`，也不得自己发请求（`fetch`、`XMLHttpRequest`、`WebSocket`）——一切经宿主的 postMessage。舞台皮肤怎么写见 [写一个舞台皮肤](../guides/writing-stage-skins.md)。

### 密钥名

`env` 里的 `secret` 与 `auth.secret` 写的是密钥名，命名规则同包名。取值由租户管理员经 `PUT /v1/secrets/<名字>` 存进平台。平台自管的保留名（`im-outreach-hmac`）不能引用：发布时整包 `package_invalid`；服务端按清单取密钥统一经 `server/kernel/connectors/package_secrets.py` 的 `package_secret`，遇到保留名抛 `PermissionDeniedError`、不读保管库。

## 规则

- **多余的字段一律拒绝**：拼错的字段名在校验时报错。
- **只声明需求，不写实现细节**：模型只选档位；审批只选强度；凭据只写密钥名。skill 的 `model` 字段只在取值是档位名时生效。
- **工具可见性**：模型只看得到当前 skill 在 `tool_names` 里点名的连接器工具；内核自带的 `call_skill`、`read_skill` 总是可用，skill 声明了 `scripts` 就自动可用 `run_script`。
- **连接器工具名**：stdio 与 remote 连接器是 `mcp__<连接器名>__<工具名>`，HTTP 连接器是 `api__<连接器名>__<operationId>`；skill 在 `tool_names` 里按这个名字引用。引用了清单里没有的连接器、前缀与传输方式不符、或白名单之外的工具，校验不通过。
- **入口**：清单 `entries` 里的 skill 必须在 SKILL.md 里声明 `entry: true`。
- **显示名**：SKILL.md 可写 `display_name`（1–40 字单行），管家介绍匠人能做什么时用它；不填用 `name`。三处显示名（匠人、skill、工具）都只影响给员工看的文字，不参与授权、审批规则或工具调用。
- **版本**：发布后不可变，改动必须发新版本。不兼容的规范变更升 `apiVersion`。

## HTTP 连接器

企业里大量的内部接口不必逐个包成 MCP server：把 OpenAPI 文档放进业务包，声明一个 `transport: http` 的连接器，文档里每个 operation 就是一个工具。

| 项 | 规则 |
| --- | --- |
| 工具参数 | 路径、查询、头参数与请求体平铺成一个对象，请求体在 `body` 键下；`$ref` 已展开 |
| 副作用分类 | 逐 operation 声明优先；否则 GET / HEAD 是 `read`，其余用连接器的 `effect`（默认 `external`） |
| 凭据 | `auth.type`：`bearer`、`header`（配 `header`）、`query`（配 `name`）、`basic`（密钥取值形如 `用户:口令`）；取值只写密钥名。`header` 的头名限制与密钥取值的要求见下文「凭据头」 |
| 出口范围 | 主机由 `baseUrl`（或文档 `servers`）定死；路径参数整体转义；模型只能填声明过的参数 |
| 响应 | 不跟随重定向；4xx / 5xx 连同响应体交给模型并记为出错；响应体上限 1 MiB，非文本类型只给占位 |
| 不支持 | cookie 参数（忽略）、非 JSON 请求体、外部 `$ref`、`Authorization` 等由平台设置的头参数、需要换取令牌的 OAuth2 流程 |

接口很多时不会撑爆上下文：连接器声明多少 operation 都可以，模型只看得到当前 skill 在 `tool_names` 里点名的那几个。

限流、熔断、重试、双向 TLS 不在平台里做，交给企业已有的 API 网关。

平台不限制 `baseUrl` 可以指向哪里（包括内网地址）：出网范围靠部署的网络策略约束。~~设计理由见 ADR 0034。~~这是现状，与 [ADR 0034](../decisions/0034-unified-plugins.md) 第 5 条「出口约束写死在实现里」不一致，见[产品差距](../product-gap.md)。

## 远端 MCP 连接器

MCP server 已经部署在别处（企业自建或第三方提供），经 MCP Streamable HTTP 访问时，声明一个 `transport: remote` 的连接器，不必让平台起进程：

```yaml
connectors:
  - name: docs
    transport: remote
    url: https://mcp.example.com/mcp
    auth: {type: bearer, secret: docs-token}
    timeoutSeconds: 30
    tools:
      - {name: search, effect: read}
```

| 项 | 规则 |
| --- | --- |
| 字段 | `url` 必填；可选 `auth`、`timeoutSeconds`、`effect`、`tools`。不能写 `command`、`env`、`openapi`、`baseUrl` |
| 工具名 | 与 stdio 连接器一样是 `mcp__<连接器名>__<工具名>`，skill 在 `tool_names` 里按这个名字引用 |
| 地址 | 带主机名的 `https://` 地址；`http://` 只宜试用（凭据会明文经过网络）。地址里不能带用户名与口令，凭据写进 `auth` |
| 凭据 | `auth.type` 只支持放在请求头里的两种：`bearer`（`Authorization: Bearer <密钥>`）、`header`（配 `header` 头名，限制见下文「凭据头」）；取值只写密钥名，平台在每次请求发出时从保管库取出 |
| 校验提醒 | `http://` 地址又声明了 `auth`（凭据会明文经过网络）、地址带查询参数（不要把凭据放在地址里），`xuanpu validate` 各给一条提醒，不阻止发布 |
| 副作用分类 | 逐工具声明优先，否则用连接器的 `effect`（默认 `external`）；不采信 server 自己声称的只读标注 |
| 白名单 | `tools` 里声明的工具 server 必须提供，否则会话起不来；没声明的工具模型看不到 |
| 超时 | 单次调用按 `timeoutSeconds` 与平台的连接器超时取小的（握手与列工具也按它算）；超时的调用记为 `connector_timeout`，平台通知远端取消，但远端可能已经执行了 |
| 出口 | 请求从平台节点发出，不进沙盒；不跟随重定向，不读环境里的代理与证书配置。平台不限制 `url` 指向哪里（包括内网与云元数据地址），出网范围靠部署的网络策略约束 |
| 回包 | 交给模型与审计的文本（成功的结果与错误）都按凭据的明文脱敏 |
| 不支持 | OAuth 换取令牌；私有 CA 签发的证书；运行中增减工具（工具在组装运行时时定下，不监听 `tools/list_changed`）；server 发起的 elicitation、sampling、roots 请求（回 `-32601`） |
| 规范版本 | `xuanpu-spec` 2026.10.2.7 起认得 `transport: remote` 与上面的校验规则 |

远端 MCP 连接器与另外两种传输共用同一个闸门：白名单、审批、审计都一样。为什么直连、不经 MCP 网关，见 [ADR 0034](../decisions/0034-unified-plugins.md)。

## 凭据头

HTTP 连接器与远端 MCP 连接器把凭据放进请求头时，有共同的限制：

- `auth.header`（`type: header` 时的头名）不能是 `Authorization`（请用 `type: bearer`），也不能是协议、连接管理或 MCP 传输自己用的头：`Host`、`Content-Type`、`Content-Length`、`Accept`、`Transfer-Encoding`、`Connection`、`Keep-Alive`、`Proxy-Connection`、`TE`、`Trailer`、`Upgrade`、`Mcp-Session-Id`、`MCP-Protocol-Version`、`Last-Event-ID`。不分大小写，写了在校验时报错。
- 密钥的取值不能含换行（CR、LF）或空字符：这样的取值放进请求头会改写报文。调用时遇到这样的取值，请求不发出，报 `invalid_request`，错误里只有密钥名、没有取值。

## 归档

业务包以 zip 归档发布，清单在归档根下。

- 打包是确定性的：同样的内容总是得到逐字节相同的归档，归档的 SHA-256 是版本的指纹。
- 打包跳过 `.git`、`__pycache__`、`.venv`、`node_modules`、`.env`、`.DS_Store`；包里不允许符号链接。
- 解包把归档当作不可信输入：路径逃逸、符号链接、重复条目、体积超限、内容损坏都会被拒绝。
- 上限：归档 64 MiB，解包后 256 MiB，单文件 32 MiB，5000 个文件。

## 校验

`xuanpu validate <目录>` 做两层检查：清单本身是否合法；清单与包内容是否对得上（入口存在、工具引用有效）。发布时平台还会让内核实际加载一遍 skill。

## 统一插件清单 `plugin/1`（第三版，W4-0）

> 权威定义在 `spec/plugin.py`（清单）与 `spec/signing.py`（归档签名的数据结构与摘要）；依据 [ADR 0034](../decisions/0034-unified-plugins.md) 与[目标架构](../target-architecture.md)第 5 节。第三版开关关着时平台不读它，`xuanpu/v1` 业务包的一切行为不变。

连接、匠人、技能、皮肤、预见检测器与业务包都用同一种清单，放在归档根下的 `plugin.yaml`：

```yaml
id: example.search.web          # 点分小写；旧包名（support-desk）也合这个形状
version: 1.4.0                  # 语义化版本
kind: connection                # connection | artisan | skill | skin | detector | package
isolation: process              # data | process | remote | frontend
description: 搜网页、读网页
displayName: 网页搜索           # 或按语言给多个
contributes:
  tools: [web.search, web.read]
  observations: [web.page]
activation: [on_tool:web.search]
permissions:                    # 主人安装时逐项看见、逐项授予
  network: [api.search.example.com]   # 出口域名白名单：小写域名，不许 * 通配、不许 IP、不带协议端口路径
  memory.write: [observation]         # 只许写观测，不能直接写断言
  effects: []                         # 对外动作的种类；空表示没有
labels:
  trust: external               # 只能是 external：第三方插件读来的一律是外来内容
compat:
  kernel: ">=1.0 <2"
  spec: plugin/1                # xuanpu/v1 只出现在由旧业务包转来的清单上
artisan:                        # 只在 kind: artisan 时可给（原 artisan.yaml 的收发与联网工具）
  accepts: [text, docx]
  produces: [md]                # 缺省 [md]，至少一种
  tools: [web_search]           # 只收 web_search、web_read
package: {...}                  # 只在 kind: package 时给，且必给：内容就是 xuanpu/v1 清单的 spec
```

字段一律禁止多余的键。规则：

- `artisan` 只跟 `kind: artisan`；`package` 与 `kind: package` 互为必要；`compat.spec: xuanpu/v1` 只能是业务包。
- `PluginManifestV1.from_package_manifest(pkg)` 把既有 `xuanpu/v1` 清单无损转过来：`metadata` 的包名、版本、说明、显示名搬到顶层，`spec` 原样放进 `package`，`isolation` 定为 `process`（业务包的脚本与 MCP server 都跑在沙盒进程里），`compat.spec` 记 `xuanpu/v1`，`permissions` 留空——旧包的出网与副作用仍由 `package` 里的连接器与沙盒声明管，统一权限模型不替它编造白名单。`to_package_manifest()` 逐字段转回去（`examples/support-desk` 有测试锁着）。
- `parse_plugin_manifest(文本)` 两种清单都认：顶层有 `apiVersion` 的按 `xuanpu/v1` 解析再转。`read_plugin_manifest(归档字节)` 不解包，从归档根下读 `plugin.yaml`（没有就读 `xuanpu.yaml`），交回清单与清单原文字节；两份都在说不清以谁为准，拒收。`dump_plugin_manifest` 写回 YAML。

### 归档签名

官方市场上架的每个版本带一份 `ArchiveSignature`：`key_id`（32 字节原始公钥 SHA-256 的小写 hex，`key_id_for`）、`public_key`（`ed25519:` 加 base64url）、`archive_sha256`、`manifest_sha256`（64 位小写 hex）、`signed_at`（ISO 8601 UTC）、`issuer`（`lumorax_market` 或 `third_party`）、`eval_score`（官方随版本公开的评测分数，0..1，可空）、`signature`（Ed25519 签名的 base64url）。构造时核各字段形状。

- 被签的字节 `signing_bytes(签名)`：一行域前缀 `xuanpu/plugin-signature/1` 加去掉 `signature` 后其余字段的规范 JSON（键排序、无空白、UTF-8 原样）。改任何一个字段（包括评测分数）签名就对不上。
- `canonical_archive_digest(归档字节, 清单原文)`：域前缀 `xuanpu/plugin-archive/1`、归档 SHA-256、清单 SHA-256 再取 SHA-256，32 字节；任一边改 1 字节就变。市场索引、缓存与安装去重拿它作键。
- 规范包只依赖 `pydantic` 与 `pyyaml`，不验签。Ed25519 的签与验在平台侧 `server/kernel/plugins/trust.py`：`verify_archive_signature` 要求两个摘要、签名都对得上，且 `lumorax_market` 签发的必须是官方根公钥（配置 `v3.market.official_public_keys`）签的；根公钥表为空时一切官方验签都不过。
