# 模型与用量（L10）

第一版里，模型由**主人自己的密钥**驱动：主人在设置里填一把密钥，玄圃按这把密钥调模型，每次调用都过预算与闸门、记用量，月上限到了先停主动的活。设计见 [L10 设计稿](../superpowers/specs/2026-11-30-v1-l10-models-usage.md)，接口见[第一版接口](http-api.md#用量与模型密钥l10)，配置见[运维手册 `v1.usage`](../guides/operations.md#v1usage)。

代码在 `server/kernel/models/`（`providers.py`、`presets.yaml`、`keys.py`、`gateway.py`、`metered.py`、`usage.py`、`budget_policy.py`、`events.py`、`forms.py`）、`server/composition/usage.py`、`server/kernel/config_sections/usage.py`、`server/api/v2/usage.py`。端口（`ModelGateway`、`UsageBudget`、`UsageMeter`、`MeteredModelClients`）在冻结的 `server/kernel/models/ports.py`。

## 一次调用的顺序

`OwnerModelGateway.metered_stream` 是唯一的路径；`complete`（折叠成一条回答）与给 taifeng 引擎用的计量客户端都走它。

1. `input_labels` 里有 `sensitivity="secret"` → `SecretInputRefused`，什么都不问；
2. 读主人的供应商配置；没配、或密钥被服务商拒过 → `ModelNotConfigured`；
3. 要联网搜索而这类供应商不支持 → `WebSearchUnsupported`；
4. 问用量预算（`UsageBudget.admit`），不放行 → `BudgetExceeded`（带当时的状态）；
5. 问闸门（`MODEL_CALL`），不是 `allow` → `ModelCallDenied`，不调供应商；
6. 检查 `base_url`：**每次调用**都按此刻的解析结果查，不过 → `BaseUrlRefused`；
7. 在出口这一刻才从 `SecretVault` 取密钥、建 taifeng 客户端、按档位调用，逐条交出事件；
8. 结束时（成功、失败、取消）先记账（计量），再给闸门留痕（`gate.record`）。

细节：

- 供应商返回 401：把这把密钥标成 `rejected` 并追加 `models.KeyRejected`，抛 `ModelKeyRejected`；之后调用报 `ModelNotConfigured`，直到主人重填。
- 429、5xx 与传输错误：**只有还没交出任何事件时**才重试一次（间隔 `v1.usage.provider_retry_delay_seconds`）；交出过事件之后出错不重试。
- 流结束却没有 `completed` 事件，或流里带 `error` 事件 → 记 `failed`，`complete` 抛 `ModelProviderUnavailable`，不把半截回答当成功交出去。
- 取消：置位 taifeng 的取消令牌，记 `outcome=cancelled`；记账在屏蔽取消的作用域里做，取消时也记得下。消费方提前关流同理（没收到 `completed` 当取消）。
- 没收到用量的 `completed` 按请求大小估输入、输出记 0，并标 `estimated`。
- 密钥明文只在第 7 步交给客户端，不进日志、异常信息、事件、留痕与导出包。

## 密钥存放与隔离

- 密钥在平台保管库 `SecretVault`，`tenant_id=主人 id`，名字 `model-key`（当前）与 `model-key-prev`（上一把，供撤回）。
- 文档里只有：`kind`、`base_url`、`host`、三档模型名、`key_hint`（末 4 位）、`verified_at`、`key_state`（`valid` / `rejected` / `none`）。
- 设置密钥（`models.set_key`）先用这把密钥在 `fast` 档发一次 1 token 的探测调用（照样过闸、记用量），通过才保存；探测被拒不标记、不发 `KeyRejected`（还没存）。
- 撤回：`models.set_key` 交回的撤回句柄是 `models.restore_key{token}`，30 天内有效；令牌对不上（已被更新的配置盖过或过期）拒绝（`stale_undo`）。
- `models.remove_key` 同时删 `model-key` 与 `model-key-prev`，不带撤回（删了就是删了）；之后 `complete` 抛 `ModelNotConfigured`。
- 写入顺序：先在一个 `UnitOfWork` 里改文档并追加事件，再写保管库；保管库失败就把文档与保管库都改回去，并追加补偿事件。
- 本机模型：`openai_compatible` 指向回环地址时可以不填密钥，花费记 0。
- 云上默认拒绝回环、私有与链路本地地址作为 `base_url`；自托管打开 `allow_private_base_url` 后允许回环与私有，链路本地（含云元数据）任何时候都拒绝。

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

- 状态三种：`normal`、`near_cap`、`over_cap`。上限单位是美元估算或 token；到上限算超，到 `near_ratio`（默认 0.8，主人可改）算快到。
- 状态宣布：追加 `usage.CapStateChanged`。`near_cap`、`over_cap` 每个月同一状态只宣布一次；变回 `normal` 一定宣布。这句话不算每日提醒次数（它和「等主人定的事」同一性质）。
- 「月」按主人档案里的时区算自然月。
- 没价格的模型：该次调用 `priced=false`，月汇总里 `priced` 为 `false`；当前配置里有任一档模型没价格时，按美元设上限被拒绝（改按 token 设）。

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

## 与旧路径的关系

旧路径一概不动，只在旧接口里用：`routing.py` 的 `GatewayModelClientFactory`（管理员配置的统一模型）、`budget.py` 的 `TaskModelClient`、`quota.py` 的 `QuotaGuard` 与 `/v1/usage`。新代码不引用它们；第一版开着而没配 `models` 段时，旧接口里要调模型的地方报 `model_not_configured`。

## 已知限制

- 计量客户端（`MeteredModelClients.client` 造的）不声明 taifeng 能力：造客户端时还不知道主人配的是哪一家，taifeng 按纯文本处理。
- `base_url` 的 DNS 检查与实际连接各解析一次，之间有时间差（理论上可被 DNS 重绑定利用）；检查已是每次调用做，没有钉住解析结果。
- 月汇总在乐观锁连续冲突 5 次后少记这一次：事件照常追加并记一条警告，事件日志里仍有，可重算。
- `ModelResponse.usage.cost_estimate` 在没价格时是 0（冻结类型），要区分「免费」与「未标价」看账本或月汇总的 `priced`。
