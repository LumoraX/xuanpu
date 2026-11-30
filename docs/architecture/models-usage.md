# 模型与用量（L10）

第一版里，模型由**主人自己的密钥**驱动：主人在设置里填一把密钥，玄圃按这把密钥调模型，每次调用都过预算与闸门、记用量，月上限到了先停主动的活。设计见 [L10 设计稿](../superpowers/specs/2026-11-30-v1-l10-models-usage.md)，接口见[第一版接口](http-api.md#用量与模型密钥l10)，配置见[运维手册 `v1.usage`](../guides/operations.md#v1usage)。

代码在 `server/kernel/models/`（`providers.py`、`presets.yaml`、`keys.py`、`gateway.py`、`call_parts.py`（网关的错误类、事件分类与计量）、`metered.py`、`usage.py`、`budget_policy.py`、`events.py`、`forms.py`）、`server/composition/usage.py`、`server/kernel/config_sections/usage.py`、`server/api/v2/usage.py`。端口（`ModelGateway`、`UsageBudget`、`UsageMeter`、`MeteredModelClients`）在冻结的 `server/kernel/models/ports.py`。

## 一次调用的顺序

`OwnerModelGateway.metered_stream` 是唯一的路径；`complete`（折叠成一条回答）与给 taifeng 引擎用的计量客户端都走它。

1. `input_labels` 里有 `sensitivity="secret"` → `SecretInputRefused`，什么都不问；
2. 读主人的供应商配置；没配、或密钥被服务商拒过 → `ModelNotConfigured`；顺手清掉过了撤回窗口的上一把密钥（见下）；
3. 要联网搜索而这类供应商不支持 → `WebSearchUnsupported`；
4. 问用量预算（`UsageBudget.admit`），不放行 → `BudgetExceeded`（带当时的状态）；
5. 问闸门（`MODEL_CALL`），不是 `allow` → `ModelCallDenied`，不调供应商；
6. 检查 `base_url`：**每次调用**都按此刻的解析结果查，不过 → `BaseUrlRefused`；
7. 在出口这一刻才从 `SecretVault` 取密钥并比对文档里的密钥指纹（对不上 → `ModelProviderUnavailable`「模型密钥正在更换」，不调供应商），建 taifeng 客户端、按档位调用，逐条交出事件；
8. 结束时（成功、失败、取消）先记账（计量），再给闸门留痕（`gate.record`）。

细节：

- 供应商返回 401：把这把密钥标成 `rejected` 并追加 `models.KeyRejected`，抛 `ModelKeyRejected`；之后调用报 `ModelNotConfigured`，直到主人重填。
- 事件顺序：taifeng 的真客户端（`OpenAIResponsesClient`、`OpenAIChatClient`）在发 HTTP 请求之前就吐 `created`、`server_model`，HTTP 200 之后可能有 `rate_limits`，非 200 时先吐一条 `error` 再抛错。所以网关把 `created`、`server_model`、`rate_limits`、`prompt_cache`、`error` 算作前导事件：一次尝试的前导事件先留着，第一条内容事件（其余种类，如 `text_delta`、`tool_call_delta`、`reasoning_delta`、`normalized_output`、`completed`）来时一起交出。
- 429、5xx 与传输错误：**只有这次尝试还没出内容事件时**才重试一次（间隔 `v1.usage.provider_retry_delay_seconds`），失败那次的前导事件丢掉不交出；交出过内容之后出错不重试。不重试的失败照样先交出前导事件再抛错。每次尝试重置流里的错误状态，重试成功记 `ok`。
- 别的失败（`invalid_request`、`context_window` 等）抛 `ProviderCallFailed`（`ModelProviderUnavailable` 的子类，带 `failure_class` 与「服务商是否已受理」）。
- 流结束却没有 `completed` 事件，或流里带 `error` 事件 → 记 `failed`，`complete` 抛 `ProviderCallFailed`（`failure_class="unfinished"`），不把半截回答当成功交出去。
- 取消：交给供应商会话的是调用方令牌的子令牌（`parent.child("models.stream")`）；网关只取消这个子令牌，**不会取消调用方的令牌**（taifeng 引擎把这一轮的 `turn.cancel` 直接传进 `session(cancel=...)`，取消它会把整轮停掉）。调用方取消照样传到子令牌。记 `outcome=cancelled`；记账在屏蔽取消的作用域里做，取消时也记得下。消费方提前关流同理（没收到 `completed` 当取消）。
- 没收到用量的 `completed` 按请求大小估输入、输出记 0，并标 `estimated`。
- 密钥明文只在第 7 步交给客户端，不进日志、异常信息、事件、留痕与导出包。

## 密钥存放与隔离

- 密钥在平台保管库 `SecretVault`，`tenant_id=主人 id`，名字 `model-key`（当前）与 `model-key-prev`（上一把，供撤回）。
- 文档里只有：`kind`、`base_url`、`host`、三档模型名、`key_hint`（末 4 位）、`verified_at`、`key_state`（`valid` / `rejected` / `none`）、`key_digest`（密钥的 sha256 十六进制指纹，本地模型为空串；高熵的 API 密钥，指纹反推不出密钥）。
- 密钥指纹为什么要：写入是先提交文档、再写保管库，中间有一小段「文档已是新地址、保管库还是旧密钥」的窗口（反过来也一样）。网关取密钥时比对指纹，对不上就拒绝这次调用（闸门记 `failed`，不记用量，不连供应商），旧密钥不会发往新主机。回退与撤回恢复的是整份旧文档，指纹随之回去。
- 设置密钥（`models.set_key`）先用这把密钥在 `fast` 档发一次探测调用（`max_output_tokens=16`：OpenAI Responses 不收小于 16 的值；照样过闸、记 `owner_task` 用量），通过才保存。判定：
  - `provider_auth`（401/403）→ 密钥无效（`key_invalid`）；探测被拒不标记、不发 `KeyRejected`（还没存）；
  - 探测被输出上限截断（`response.incomplete`，`failure_class="context_window"`，推理模型常见），或服务商已受理请求（见过 `created`、`server_model`、`error` 以外的事件）之后才出错、没正常收尾 → **算通过**：密钥已过鉴权；
  - `invalid_request`（如模型名不存在，404/400）→ `invalid_config`「服务商不接受这次请求，请检查模型名与接口地址」；
  - 闸门不放行 → `call_denied`；限流、服务商内部、传输错误 → `provider_unavailable`。
- 撤回：`models.set_key` 交回的撤回句柄是 `models.restore_key{token}`，30 天内有效；令牌对不上（已被更新的配置盖过或过期）拒绝（`stale_undo`）。
- 上一把密钥的清理：撤回窗口（30 天）过了就删 `model-key-prev` 与 `previous`。查配置（`provider()`）与**每次模型调用**都会检查一次（一份文档的读），没人查配置时旧密钥也不会留过窗口。清理不碰当前配置，只删读到的那一份 `previous`（期间有新的保存就不删）；调用里清理失败记错误日志、不挡这次调用，下次再清。
- `models.remove_key` 同时删 `model-key` 与 `model-key-prev`，不带撤回（删了就是删了）；之后 `complete` 抛 `ModelNotConfigured`。
- 写入顺序：先在一个 `UnitOfWork` 里改文档并追加事件，再写保管库；保管库失败就把文档与保管库都改回去，并追加补偿事件。
- 本机模型：`openai_compatible` 指向回环地址时可以不填密钥，花费记 0（算有价格，不算「没价格」）。
- `base_url` 不能带用户名密码、查询参数或片段（`?api-key=…` 这类会随配置存进文档、进导出包），不合法 `invalid_config`。
- 出口检查：已知的云元数据地址（`169.254.169.254`、AWS IPv6 的 `fd00:ec2::254`、阿里云 `100.100.100.200`、AWS ECS 的 `169.254.170.2`）**任何时候都拒绝**，自托管也拒——`fd00:ec2::254` 是 IPv6 唯一本地地址，按地址类别只算「私有」，所以单列；`::ffff:a.b.c.d` 按其中的 IPv4 地址判。链路本地、未指定、组播、保留与其他非公网地址（如 `100.64.0.0/10`）一律拒绝。回环与私有地址云上拒绝，自托管打开 `allow_private_base_url` 后放行。

## 上限与降级

用途五种，按用途决定月上限接近时停不停：

| 用途 | `near_cap` | `over_cap` |
| --- | --- | --- |
| `PROACTIVE`（晨报、定时检查） | 停 | 停 |
| `VERIFICATION`（查证） | 停 | 停 |
| `OWNER_TASK`（主人交代的事） | 照常 | 照常 |
| `ONBOARDING` | 照常 | 照常 |
| `ARTISAN`（匠人干活） | 照常 | 照常 |

「停」就是 `BudgetExceeded`，理由写给主人看。

- 状态三种：`normal`、`near_cap`、`over_cap`。上限单位是美元估算或 token；到上限算超，到 `near_ratio`（默认 0.8，主人可改）算快到。改上限时不给 `near_ratio` 就沿用原来的比例（从没设过上限才用 0.8）。
- 状态宣布：追加 `usage.CapStateChanged`。`near_cap`、`over_cap` 每个月同一状态只宣布一次；变回 `normal` 一定宣布。这句话不算每日提醒次数（它和「等主人定的事」同一性质）。
- 「月」按主人档案里的时区算自然月。
- 没价格的模型：该次调用 `priced=false`，月汇总里 `priced` 为 `false`；当前配置里有任一档模型没价格时，按美元设上限被拒绝（改按 token 设）。反过来，已有按美元的上限时，`models.set_key`、`models.set_tier_models` 与撤回（`models.restore_key`）要换到有任一档没价格的配置，一律拒绝（`unpriced_model`，「先把上限改成按 token 设」），否则之后每次调用都记 0 美元，上限再也到不了、主动的活永远不停。`set_key` 在发验证调用之前就拒。回环上的本机模型不算没价格。
- 用途只增不删：月度文档里没有某个用途的桶（文档写于这个用途出现之前）时，记账补一个，查询给出全部当前用途。

## 集合

| 集合 | id | 内容 |
| --- | --- | --- |
| `models.provider` | `current` | 当前供应商配置（不含密钥） |
| `models.provider_prev` | `previous` | 上一份：`{token, body\|null, expires_at}`，供撤回 |
| `usage.cap` | `current` | 月上限：金额、单位、提醒比例 |
| `usage.month` | `YYYY-MM` | 当月汇总：总计、按用途、按日、搜索、未标价次数 |

金额存字符串（不丢精度）。

## 事件

| 事件 | 何时 |
| --- | --- |
| `usage.ModelCalled` | 每次连过供应商的调用（含失败、取消）：用途、档位、模型、token、花费估算、`priced`、`estimated`、结果、委托号 |
| `usage.SearchRecorded` | 一次独立搜索（经 `UsageMeter.record_search`，如 L5 接的非模型搜索） |
| `usage.CapSet` | 设、改、去掉月上限 |
| `usage.CapStateChanged` | 月状态跨阈值且该宣布 |
| `models.ProviderChanged` | 保存、恢复供应商配置 |
| `models.KeyRemoved` | 删除密钥（或回退到没配） |
| `models.KeyRejected` | 服务商 401，存过的密钥被标记失效 |

事件载荷只放引用与数字，`extra="forbid"`，没有密钥。

## 搜索计数

- 模型原生联网搜索：每次完成的 `web_search_call` 计入 `search.calls`，**花费留在这次调用的 `cost_estimate` 里**（预设里的 `search_per_thousand` 已折进去）。
- `search.cost_estimate` 只含独立搜索（经 `UsageMeter.record_search` 记的）。两者不重复计算。

## 价格是估算

`presets.yaml` 给每家供应商写默认地址、三档模型、每百万 token 的输入与输出价格、每千次搜索价，以及 `as_of` 日期。价格是估算，每次发版核一次 `as_of`；界面上花费一律标「估算」。预设里没有的模型（含 `openai_compatible` 主人自选的名字）无价格：`priced=false`，不猜。`ModelResponse.usage.cost_estimate` 的冻结类型不可空，无价格时给 0，账本里仍记 `null`。

## 交给 taifeng 引擎的错误（给 L8、L9）

计量客户端（`MeteredModelClients.client` 造的）的 `session(...).stream(request)` 不抛 taifeng 的 `LLMError`，而是抛 `ModelError` 的子类（玄圃的 `PlatformError`，带 `code` 与 `status`）：

| 异常 | 何时 | 调过供应商吗 |
| --- | --- | --- |
| `SecretInputRefused` | 造客户端时给的 `input_labels` 里有 `secret` | 没有，也不记用量 |
| `ModelNotConfigured` | 没配密钥、密钥被拒过、保管库里没有密钥 | 没有 |
| `WebSearchUnsupported` | 要联网搜索而这家不支持 | 没有 |
| `BudgetExceeded` | 用量预算不放行（带 `state`） | 没有 |
| `ModelCallDenied` | 闸门不放行（定义在 `call_parts.py`，`gateway` 再导出） | 没有 |
| `BaseUrlRefused` | 接口地址没过出口检查 | 没有 |
| `ModelKeyRejected` | 服务商拒了密钥（已标记失效、发 `KeyRejected`） | 调过 |
| `ModelProviderUnavailable` | 密钥正在更换（指纹对不上，没调）；或服务商出错、没正常收尾（`ProviderCallFailed` 子类，带 `failure_class`） | 视情况 |

另外未知档位抛 `ValueError`（`client()` 时就抛）。taifeng 引擎按它自己的规则处理非 `LLMError` 的异常；要按「暂时不可用」「要主人去配」区分的，接线时按上表捕获。

## 与旧路径的关系

旧路径一概不动，只在旧接口里用：`routing.py` 的 `GatewayModelClientFactory`（管理员配置的统一模型）、`budget.py` 的 `TaskModelClient`、`quota.py` 的 `QuotaGuard` 与 `/v1/usage`。新代码不引用它们；第一版开着而没配 `models` 段时，旧接口里要调模型的地方报 `model_not_configured`。

## 已知限制

- 计量客户端（`MeteredModelClients.client` 造的）不声明 taifeng 能力：造客户端时还不知道主人配的是哪一家，taifeng 按纯文本处理。
- `base_url` 的 DNS 检查与实际连接各解析一次，之间有时间差（理论上可被 DNS 重绑定利用）；检查已是每次调用做，没有钉住解析结果。
- 月汇总在乐观锁连续冲突 5 次后少记这一次：事件照常追加并记一条警告，事件日志里仍有，可重算。
- `ModelResponse.usage.cost_estimate` 在没价格时是 0（冻结类型），要区分「免费」与「未标价」看账本或月汇总的 `priced`。
- 与设计稿验收 2「验证失败时文档里什么都没多」的偏差：验证没通过时不存配置、不存密钥，但那次探测调用照样记一条 `owner_task` 用量（`usage.ModelCalled` 与月汇总）——它真的花了服务商的钱。多出来的只有用量文档与事件，没有任何密钥材料。
- 配置项叫 `v1.usage.allow_private_base_url`（设计稿正文写的是 `v1.l10.…`，以代码为准）。`xuanpu up`（自托管一键起服务）现在还不写这一项，自托管要接本机模型得手动打开；这是给 L2 的跨线事项。
- 交给供应商的子令牌挂在调用方令牌下，taifeng 的 `CancellationToken` 没有公开的解除父子关系的接口，所以一轮里每次调用都在这一轮的令牌下留一个已结束的子令牌，随这一轮结束一起释放。
