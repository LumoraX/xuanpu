# L10 模型与用量

> 属于[第一个版本总设计稿](2026-11-30-v1-program.md)的第 1 波。依据：[产品目标](../../product.md)第 2、3、5 节、[目标架构第 2 节](../../target-architecture.md)（`models/` 模型网关）、[ADR 0031](../../decisions/0031-server-and-clients.md) 第 7 条、[ADR 0034](../../decisions/0034-unified-plugins.md) 第 3 条、[ADR 0035](../../decisions/0035-gates-labels-and-records.md) 第 1、6 条、[W0b 契约第 7.2 节](2026-11-30-w0-contracts.md#72-模型网关与用量真实现l10)。日期 2026-11-30。
>
> 本线做真的 `ModelGateway`：每位主人用自己的模型密钥，在用哪一家看得到、换得了；用量按类别记，按月设上限，快到上限时按产品目标的顺序降级。

## 1. 产品依据

- 「**模型** | 管家和匠人的脑子。起步阶段都由主人填自己的模型密钥，云服务上也一样；云服务自带模型，等收费方式定了再加。自托管时也可以用本机的模型。可以换，换了记忆与数据不动；在用哪一家，主人看得到。选哪个模型是主人的事，效果也由主人自己负责；素养的度量在团队评测用的模型上量」（第 2 节）
- 「**预装的连接只有一项**：基础的联网搜索，预先装好、默认打开。它用的是模型自带的联网搜索，走主人自己的密钥；模型不带搜索时，主人另接一家。主人可以关，也可以换。」（第 3 节）
- 「模型的钱走主人自己的密钥。用了多少、花在哪类事上，主人看得到。」（第 5 节）
- 「主人可以设每月上限。快到上限时管家先说，并且先停掉没人交代的主动工作（晨报、定时检查、查证），主人交代的事照办。」（第 5 节）
- 「主人自己设的提醒、交代过的事的回报、对主人承诺的跟进、等主人定的事，不算在每天三次的主动提醒里，也不因为上限停掉。」（第 5 节）
- 「发给模型的只有办这件事用得到的内容。」（第 5 节）
- 第 6 节第一版清单：「看用量、设上限」。

## 2. 范围

**做**

1. `ModelGateway` 真实现：按主人取密钥、建客户端、调用、计量、过闸、留痕。
2. 主人自己的密钥（BYOK）：填、验、换、删；密钥只以引用存在保管库里。
3. 供应商：第一版两种，`openai`（Responses 协议）与 `openai_compatible`（Chat 协议，填 `base_url`，覆盖各家兼容接口与自托管时的本机模型）。三个档位（`fast`、`balanced`、`deep`）各对应一个模型，有默认，主人可改。
4. 用量按类别（`UsagePurpose`）记，按主人时区的自然月汇总；每月上限与降级顺序（第 5.4 节）。
5. 模型自带联网搜索的能力标记，供 L5 的预装搜索用。

**不做**

- 云服务自带模型与收费（产品目标第 8 节第 1 问）。
- 按模型名猜能力；自建协议适配器（只用 `taifeng.__all__` 里的 `OpenAIChatClient`、`OpenAIResponsesClient`）。
- 每位主人一把数据密钥的信封加密（ADR 0035 第 6 条后半；`server/kernel/secrets.py` 不归本线，见第 7 节第 5 问）。
- 搜索本身、搜索开关、另接一家搜索（L5）；对主人说「快到上限了」的措辞与时机（L8，本线发事件）。
- 旧的 `/v1/usage`（`server/api/audit_usage.py`）与租户每日上限 `server/kernel/quota.py::QuotaGuard`：原样保留给旧路径。

## 3. 消费的契约

| 契约 | 文件 | 测试时用 |
| --- | --- | --- |
| `Scope`、`Label` | `server/kernel/scope.py` | `tests/fakes/scope.py::scope_for` |
| `ModelGateway`、`ModelRequest`、`ModelResponse`、`UsagePurpose`、`ProviderInfo` | `server/kernel/models/ports.py`（W0b，本线不改） | 契约测试 `tests/contracts/test_models.py` |
| `Storage`、`UnitOfWork`、`EventAppender` | `server/kernel/storage/ports.py` | W0b 内存版 |
| `Gate`、`GateRequest`、`EffectClass.MODEL_CALL`、`UndoRegistry` | `server/kernel/gate/ports.py` | `tests/fakes/` 的闸门假版 |
| `SecretVault`（现有协议，L5 请求 1 进组合根） | `server/kernel/secrets.py` | `tests/fakes/secrets.py` |
| `OwnerProfiles`（时区，L1 请求 2） | `server/kernel/owner/ports.py` | `tests/fakes/owner.py` |
| `CommandBus`、`FormSpec` | `server/kernel/commands.py` | W0b 内存总线 |

模型供应商在测试里用一个本地的假 OpenAI 兼容服务（`httpx.MockTransport`），不打真网。

## 4. 产出

**端口**

- `ModelGateway`：`server/kernel/models/gateway.py::OwnerModelGateway`，登记进契约测试，与 `ScriptedModel` 跑同一套。
- `UsageBudget`、`UsageMeter`（第 8 节请求 2）：给 L6 的闸门与 L5 的非模型搜索用。

**事件**

| 类型 | 何时 | payload（只放引用与数字） |
| --- | --- | --- |
| `usage.ModelCalled` | 每次调用结束 | `purpose`、`tier`、`provider`、`model`、`input_tokens`、`output_tokens`、`search_calls`、`cost_estimate`、`outcome`、`commission_id` |
| `usage.CapSet` | 设、改、去掉上限 | `amount`、`unit`、`near_ratio` |
| `usage.CapStateChanged` | 状态在 `normal`、`near_cap`、`over_cap` 之间变化 | `from`、`to`、`month`、`spent`、`cap` |
| `models.ProviderChanged` | 换供应商、换档位模型 | `provider`、`models` |
| `models.KeyRemoved` | 删密钥 | — |
| `models.KeyRejected` | 供应商拒绝密钥（401） | `provider` |

**命令与表单**（「更多」→ 设置）

| 命令 | 效应 | 撤回 |
| --- | --- | --- |
| `models.set_key`（供应商、密钥、`base_url`） | `OWNER_DOMAIN` | 带：恢复上一份配置与密钥；上一份密钥以 `model-key-prev` 留在保管库，撤回期满或删密钥时删掉 |
| `models.set_tier_models` | `OWNER_DOMAIN` | 带 |
| `models.remove_key` | `OWNER_DOMAIN` | 不带：主人明说删掉密钥，就删干净 |
| `usage.set_cap`（金额或 token 数、提醒比例） | `OWNER_DOMAIN` | 带 |

查询：`usage.month`、`models.provider`。密钥字段用遮蔽控件，任何响应都不回显（第 8 节请求 6）。

**HTTP**（与 W0b 第 9 节一致）

| 接口 | 形状 |
| --- | --- |
| `GET /v2/usage?month=YYYY-MM` | `{month, timezone, state, cap{amount, unit, near_ratio}\|null, totals{input_tokens, output_tokens, calls, cost_estimate}, by_purpose{owner_task, proactive, verification, artisan, onboarding}, search{calls, cost_estimate}, by_day[], priced}`；不给 `month` 取本月 |
| `PUT /v2/usage/cap` | `{amount: number\|null, unit: "usd"\|"tokens", near_ratio?: number}`；`null` 去掉上限；经命令总线 `usage.set_cap` |
| `PUT /v2/models/key` | `{provider, api_key, base_url?, models?{fast, balanced, deep}}`；先验后存；返回 `ProviderInfo`，不含密钥；经命令总线 `models.set_key` |
| `GET /v2/models/provider` | `ProviderInfo` |

**Exportable**：`usage`。用量、上限、供应商配置都是文档，由 W0b 的通用导出覆盖；密钥不导出。`erase` 删保管库里本主人的 `model-key` 与 `model-key-prev`。

## 5. 设计

### 5.1 复用与替换

| 现有 | 处理 |
| --- | --- |
| `server/kernel/models/routing.py`：`ModelProfile`、`TieredModelClient`、`_PinnedSession` | 复用：按档位选客户端、把模型名钉死 |
| `routing.py::GatewayModelClientFactory`（按配置文件里的平台网关、全部租户共用或按租户取 `api_key_secret`） | 留给旧路径；新路径用 `OwnerClientFactory`，按主人取密钥与 `base_url` |
| `server/kernel/models/budget.py::TaskModelClient`（派工的每任务 token 预算，依赖 `contexts/workshop/work_tasks`） | 不动、不扩：它已是一处 `kernel` 对 `contexts` 的反向依赖，新代码不引用它 |
| `server/kernel/quota.py::QuotaGuard`（租户每日 token、活动会话数） | 留给旧路径；新路径的月上限在 `usage.py` |
| `server/api/audit_usage.py`（`/v1/audit`、`/v1/usage`，租户管理员） | 不改；它只给计数、不给内容 |

新文件都在 `server/kernel/models/`：`gateway.py`、`providers.py`、`presets.yaml`、`keys.py`、`usage.py`、`budget_policy.py`、`forms.py`、`events.py`；接口在 `server/api/v2/usage.py`；接线在 `server/composition/` 下本线的文件。

### 5.2 一次调用

`complete(scope, request, purpose=..., commission_id=...)`：

1. 读主人的供应商配置（文档 `models.provider`）；没有就抛 `ModelNotConfigured`。
2. `budget_policy.admit(scope, purpose)`（第 5.4 节）；该停时抛 `BudgetExceeded`。
3. `Gate.decide(GateRequest(effect=MODEL_CALL, action="models.complete", target="self", input_labels=..., origin=..., summary="调用模型（<档位>）"))`；`deny` 时抛出，不调供应商。
4. 在出口这一刻从 `SecretVault.get(tenant_id=owner_id, "model-key")` 取明文，建 taifeng 客户端，经 `TieredModelClient` 按档位调用；明文不进日志、事件、留痕。调用可取消：上层取消时把 `taifeng.CancellationToken` 置位。
5. 汇总流事件：`text`、`tool_calls`、`web_search_citations` → `citations`；`completed` 里的 `usage` → `input_tokens`、`output_tokens`；按 `presets.yaml` 估算花费。
6. 一个 `UnitOfWork` 里：更新当月用量文档（乐观锁，冲突重试至多 5 次）并追加 `usage.ModelCalled`；状态跨过阈值时同一事务里追加 `usage.CapStateChanged`。然后 `Gate.record(outcome)`。
7. 供应商返回 401：标记密钥失效、发 `models.KeyRejected`，抛 `ModelKeyRejected`；429 与 5xx 退避重试一次，仍失败抛 `ModelProviderUnavailable`。取消或失败时，收到了供应商的用量就照记，没收到就按请求大小估一个输入量并标 `estimated`。

`ModelResponse.usage` 带 `input_tokens`、`output_tokens`、`cost_estimate`（无价格时为 `null`）。

### 5.3 密钥与供应商

- 密钥存在现有 `SecretVault`，`tenant_id` 参数传 `owner_id`（与 L5 存连接令牌的做法相同）；名字 `model-key`。`EncryptedVault` 的附加认证数据是 `tenant_id` 加名字，密文挪到别的主人名下解不开，所以按主人隔离，不需要改冻结的契约。Postgres 上密文表对租户表有外键，由 L1 的影子租户（`tenant_id == owner_id`）满足。
- `PUT /v2/models/key` 先用这把密钥做一次最小调用（`max_output_tokens=1`，计入 `owner_task`）；失败返回 `422`「密钥无效」并且什么都不存。成功后才写保管库与文档。文档里只存 `provider`、`base_url` 的主机名、各档位模型、`key_hint`（末 4 位）、`verified_at`。
- `base_url` 是主人填的，服务端会去连它。云上默认拒绝解析到回环、私有、链路本地地址（含 `169.254.169.254`）的 `base_url`，每次连接按解析结果检查；自托管（`xuanpu up` 写的配置）允许回环，才能接本机模型。配置项 `v1.l10.allow_private_base_url`。
- 本机模型：`openai_compatible` 且 `base_url` 在回环地址上时，密钥可以为空；花费记 0。
- 能不能用模型自带搜索：只看 taifeng 客户端声明的 `ModelCapabilities.supports_web_search`，不按模型名或域名推断（taifeng 的规矩）。`supports_web_search(info)` 返回它；`request.web_search=True` 而供应商不支持时抛 `WebSearchUnsupported`，L5 据此提示主人另接一家。
- `presets.yaml`：每家的三档默认模型、每百万 token 的输入输出价格、每千次搜索的价格，带 `as_of` 日期；界面上花费一律写「估算」。主人用了表里没有的模型，`priced=false`，上限只能按 token 设。

### 5.4 上限与降级顺序

当月状态由「已花 / 上限」算出：低于提醒比例为 `normal`；到提醒比例（默认 80%）为 `near_cap`；到 100% 为 `over_cap`。没设上限永远是 `normal`。月份按主人时区（`OwnerProfiles`）的自然月。

| 用途 | `normal` | `near_cap` | `over_cap` |
| --- | --- | --- | --- |
| `OWNER_TASK` 主人交代的事 | 办 | 办 | 办 |
| `ONBOARDING` 认识主人的对话 | 办 | 办 | 办 |
| `ARTISAN` 匠人（第一版只接主人交代的委托） | 办 | 办 | 办 |
| `PROACTIVE` 晨报、定时检查 | 办 | **停**，抛 `BudgetExceeded` | 停 |
| `VERIFICATION` 查证 | 办 | **停** | 停 |

- 「快到上限时管家先说」：进入 `near_cap` 时发一次 `usage.CapStateChanged{to: near_cap}`，由 L8 在对话里说、经 L11 通知；进入 `over_cap` 时再发一次。同一个月同一状态只发一次。主人提高上限或到了下个月，状态回到 `normal`，主动工作恢复。
- 不因上限停掉的四样：主人自己设的提醒（到点只发确定性的通知，不调模型，ADR 0033 第 7 条）；交代过的事的回报、对主人承诺的跟进、等主人定的事，调模型时一律用 `OWNER_TASK` 并带 `commission_id`。这是对调用方的规则，第 8 节请求 7 请 L8 对齐。
- 主人交代的事在 `over_cap` 时照办，不设硬停；用量页显示超出多少。

### 5.5 存储

全部用 W0b 的文档存储，不写迁移（`usage` 集合留空）：

| 集合 | id | 内容 |
| --- | --- | --- |
| `models.provider` | `current` | 供应商、`base_url` 主机、各档位模型、`key_hint`、`verified_at`、`key_state` |
| `usage.cap` | `current` | `amount`、`unit`、`near_ratio` |
| `usage.month` | `YYYY-MM` | 按用途与按天的 token、次数、花费；当月状态；本月已发过哪些状态事件 |

## 6. 验收

1. 没填密钥：`complete` 抛 `ModelNotConfigured`；`provider()` 返回 `configured=false`。
2. 填密钥：假服务收到一次验证调用；假服务回 401 时返回 `422`，保管库与文档里都没有新东西。成功后在任何文档、事件、日志、留痕、导出包里都搜不到密钥原文；`GET /v2/models/provider` 只有末 4 位。
3. 主人 A、B 各填一把密钥：A 的调用里假服务看到的是 A 的密钥，B 的是 B 的。
4. 每次 `complete` 产生恰好一条 `usage.ModelCalled`；`by_purpose` 各项之和等于 `totals`。
5. 设上限 10 美元、提醒比例 80%：累计到 8 美元时发且只发一次 `CapStateChanged{to: near_cap}`；之后 `PROACTIVE`、`VERIFICATION` 抛 `BudgetExceeded`，`OWNER_TASK`、`ONBOARDING`、`ARTISAN` 照常；到 10 美元时发一次 `to: over_cap`，`OWNER_TASK` 仍然照常。
6. 把上限提到 20 美元：状态回 `normal`，`PROACTIVE` 恢复；撤回这次修改，上限回到 10 美元。
7. 主人时区 `Asia/Shanghai`：`2026-11-30T16:00:00Z` 之后的调用记进 `2026-12`，状态重新从 `normal` 开始。
8. `openai_compatible` 供应商即使模型名里带 search，`supports_web_search` 也是 `false`；对它发 `web_search=True` 抛 `WebSearchUnsupported`；`openai` 供应商的搜索结果来源进 `citations`。
9. 云上配置拒绝 `base_url` 解析到 `169.254.169.254`、`10.0.0.1`、`127.0.0.1`；自托管配置允许 `127.0.0.1` 且可以不填密钥。
10. 调用中途取消：1 秒内不再向假服务读数据；这次调用仍记一条 `outcome=cancelled` 的用量。
11. 每次 `complete` 恰好一次 `Gate.decide(effect=MODEL_CALL)` 与一次 `Gate.record`；闸门 `deny` 时假服务没有收到请求。
12. 删密钥：保管库里 `model-key` 与 `model-key-prev` 都没有了，之后 `complete` 抛 `ModelNotConfigured`。
13. 每个命令都有表单、声明了效应；`models.remove_key` 不带撤回的理由写在本文。

## 7. 风险与开放问题

| # | 问题 | 建议的默认 |
| --- | --- | --- |
| 1 | 「快到上限」是多少 | 80%，主人可改 |
| 2 | 上限用什么单位 | 美元估算；表里没有价格的模型改按 token |
| 3 | 快到上限的那句话算不算每天三次 | 不算：产品要求它一定要说，和「等主人定的事」同一性质 |
| 4 | Anthropic、Gemini 等没有 taifeng 原生客户端 | 第一版走它们的 OpenAI 兼容接口；要原生协议回 taifeng 立项（红线 5） |
| 5 | ADR 0035 第 6 条「每位主人一把数据密钥」没做 | `EncryptedVault` 现在用全局主密钥加附加认证数据；信封加密归 `server/kernel/secrets.py`，不在第一版任何一条线名下，登记进产品差距 |
| 6 | 价格表过期 | 每次发版核一次 `as_of`；花费一律标「估算」 |
| 7 | 用量文档在高并发下冲突 | 一位主人的并发调用很少；冲突重试 5 次仍失败就只记事件、下次调用时由事件补齐汇总 |
| 8 | 管家的运行时（taifeng 引擎）要的是 `taifeng.ModelClient`，不是 `complete` | 提供计量过的客户端（第 8 节请求 5），L8、L9 可以不再各写适配器 |

## 8. 契约变更请求

> 2026-11-30 冻结前，下列请求已由协调者并进 [W0b 设计稿](2026-11-30-w0-contracts.md#12-并进来的契约变更与跨线约定)（第 12 节写明每条去了哪、哪几条取了别的写法）。本线实现以 W0b 的签名为准，下面的原文只留作来历。

都是加法：

1. **`GateRequest` 加 `purpose: UsagePurpose | None = None`**（`server/kernel/gate/ports.py`）。W0b 判定表里「`MODEL_CALL`、`SEARCH` 超月上限且是主动工作时 `deny`」要知道用途，现在的字段里没有。
2. **`server/kernel/models/ports.py` 加两个协议**：`UsageBudget.admit(scope, purpose) -> BudgetVerdict(allowed: bool, state: Literal["normal", "near_cap", "over_cap"], reason: str)`；`UsageMeter.record_search(scope, *, purpose: UsagePurpose, provider: str, calls: int = 1, cost_estimate: Decimal | None, commission_id: str | None = None) -> None`。L6 的闸门用前者，L5 接非模型搜索时用后者。假版放 `tests/fakes/models.py`。
3. **`ModelRequest` 加 `input_labels: tuple[Label, ...] = ()`**：网关据此填 `GateRequest.input_labels`，闸门才能判定「`secret` 的数据不发给模型」。
4. **写明 `ProviderInfo` 的字段**：`configured: bool`、`provider: str | None`、`display_name: str | None`、`models: Mapping[str, str]`、`supports_web_search: bool`、`key_hint: str | None`、`base_url_host: str | None`。`provider()` 在没配密钥时返回 `configured=False`，不抛错（L1 请求 7 相同）。
5. **加 `MeteredModelClients.client(scope, *, tier, purpose, commission_id=None) -> taifeng.ModelClient`**：返回一个每次 `stream` 都先过预算与闸门、结束后记用量的客户端。L9 第 5 节自己写适配器的做法也可以照旧。
6. **`spec/forms/v1.schema.json` 加控件 `secret`**：输入时遮蔽，表单的查询结果里永远不回显取值。
7. **对 L8 的澄清（不改签名）**：L8 设计稿写「晨报与跟进用 `PROACTIVE`」。按产品目标第 5 节，对主人承诺的跟进、交代过的事的回报、等主人定的事不因上限停掉，应当用 `OWNER_TASK` 并带 `commission_id`；只有晨报、定时检查用 `PROACTIVE`，查证用 `VERIFICATION`。建议写进 `UsagePurpose` 的文档字符串。
8. **错误类型**（`server/kernel/models/ports.py`）：在 `ModelNotConfigured`、`BudgetExceeded` 之外加 `ModelKeyRejected`、`ModelProviderUnavailable`、`WebSearchUnsupported`，共用基类 `ModelError`；`BudgetExceeded` 带 `state`。

### 契约变更请求（第 1 波）

本线实现中发现的、需要协调者在第 1 波合并时处理的契约问题（本线没有改冻结文件）：

1. **`server/kernel/models/ports.py` 加 `ModelCallDenied`**（闸门不放行这次模型调用，`ModelError` 子类，`code = "model_call_denied"`，`status = 403`）。今天它定义在 `server/kernel/models/call_parts.py`（`gateway.py` 再导出），调用方要抓它只能 import 网关实现的模块；应移进端口模块，网关改为从那里导入。
2. **`Usage.cost_estimate` 改 `Decimal | None`**。模型没有价格时现在只能报 0（冻结类型不可空），和「真的免费」分不开；账本里仍记 `null`，月汇总里 `priced=false`。
3. **`MeteredModelClients.client` 加 `input_labels: tuple[Label, ...] = ()`**。造客户端时就要知道这次喂的数据标签，才能在每次 `stream` 里拒绝 `secret`。`OwnerMeteredClients` 已按加法实现（带默认值，不破坏现有调用方）；协议本身要补上这个参数。
4. **产品差距登记「每位主人一把数据密钥」**：ADR 0035 第 6 条要求信封加密、每位主人一把数据密钥；现在 `EncryptedVault` 用全局主密钥加附加认证数据（本文第 7 节第 5 问）。主人的模型密钥目前靠这一层保护。该项在 `docs/product-gap.md` 里登记，归 `server/kernel/secrets.py`，不属于第一版任何一条线。
5. **W0b 的测试缺陷，本线已就地修正**：`tests/server/test_v1_wiring.py` 用了 `RenderedForm.name`，应为 `.command`；任何注册了命令的线都会让这条测试失败。
6. **终审记下的偏差与跨线事项（不改冻结文件）**：
   - 验收 2 写「验证失败时文档里什么都没多」。实现上不存配置、不存密钥，但那次探测调用照样记一条 `owner_task` 用量（它真的花了钱）；多出的只有用量文档与事件，没有密钥材料。
   - 第 5.3 节写配置项 `v1.l10.allow_private_base_url`，代码里是 `v1.usage.allow_private_base_url`（配置段按组合模块名 `usage` 起）。`xuanpu up` 还不写这一项，归 L2 处理。
   - 探测调用的输出上限从 1 改为 16（OpenAI Responses 不收小于 16）；被截断（`context_window`）或服务商受理后才出错都算验证通过，只有 `provider_auth` 算密钥无效。
