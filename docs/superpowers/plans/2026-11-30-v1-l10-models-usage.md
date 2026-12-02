# L10 模型与用量 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 做真的 `ModelGateway`、`UsageBudget`、`UsageMeter`、`MeteredModelClients`：每位主人用自己的模型密钥，用量按用途记、按主人时区的自然月汇总，快到上限时先停主动工作与查证，主人交代的事永远照办。

**Architecture:** 全部机制在 `server/kernel/models/`（只懂「主人、用途、上限」，不懂业务）；数据用 W0b 的文档存储与事件日志（不写迁移），密钥存平台端口 `SecretVault`（`tenant_id` 传 `owner_id`）。供应商客户端只用 `taifeng.__all__` 里的 `OpenAIResponsesClient`、`OpenAIChatClient`，经一个可替换的「出口」`ProviderEgress` 造出来，测试换成假的出口，不打真网。组合模块 `server/composition/usage.py` 把它们接上；`/v2/usage`、`/v2/models/*` 在 `server/api/v2/usage.py`，写操作一律经命令总线。

**Tech Stack:** Python 3.12、pydantic v2、anyio、taifeng（`OpenAIResponsesClient`、`OpenAIChatClient`、`TieredModelClient` 已在 `routing.py`）、PyYAML、FastAPI、pytest（`asyncio_mode=auto`）。

**Spec:** [`docs/superpowers/specs/2026-11-30-v1-l10-models-usage.md`](../specs/2026-11-30-v1-l10-models-usage.md)；冻结契约 [W0b 第 7.2 节](../specs/2026-11-30-w0-contracts.md#72-模型网关与用量真实现l10)。

## Global Constraints

- 只改：`server/kernel/models/**`（`ports.py` 除外）、`server/kernel/quota.py`、`server/api/v2/usage.py`、`server/api/audit_usage.py`、`server/kernel/config_sections/usage.py`、`server/composition/usage.py`、`tests/server/models_usage/**`、`tests/contracts/` 下新建的文件、`docs/architecture/` 与 `docs/guides/` 里描述本线的段落、本设计稿第 8 节末尾、`docs/roadmap.md` 本线那一行。
- 不改 `server/kernel/models/ports.py`（冻结）；不改 `routing.py`、`budget.py`（旧路径用）；新代码不引用 `budget.py`。
- 不 import 任何 `server.contexts.*`；只 import `taifeng.__all__` 里的名字。
- 每个模块顶部 `from __future__ import annotations`；全部 module/class/function 中文 docstring；文件 ≤ 800 行（警戒 500）、函数 ≤ 80 行；禁止 silent fallback；不用 `os.getenv`。
- 事件 payload 模型 `model_config = ConfigDict(extra="forbid")`，只放引用与数字；密钥明文不进文档、事件、日志、留痕、导出包、任何响应。
- 金额用 `Decimal`，存进文档与事件时写成字符串（JSON 不丢精度）。
- 测试里不打真网、不调真模型：供应商一律是 `tests/server/models_usage/fake_provider.py` 的 `FakeEgress`；主机名解析一律注入。
- 档位 `fast`、`balanced`、`deep`；用途五种 `owner_task`、`proactive`、`verification`、`artisan`、`onboarding`；状态 `normal`、`near_cap`、`over_cap`；提醒比例默认 `0.8`。
- 集合：`models.provider`（id `current`）、`models.provider_prev`（id `previous`）、`usage.cap`（id `current`）、`usage.month`（id `YYYY-MM`）。保管库名：`model-key`、`model-key-prev`。
- 事件：`usage.ModelCalled`、`usage.SearchRecorded`、`usage.CapSet`、`usage.CapStateChanged`、`models.ProviderChanged`、`models.KeyRemoved`、`models.KeyRejected`。
- commit message 中文，末尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`；git add/commit 用沙盒外执行。
- Python 用 `/Volumes/ExternalSSD/Codes/LuramoX/xuanpu/.venv/bin/python -m pytest …`（在工作树根目录跑）。

## Review Focus

1. **用量文档并发冲突**：同一主人并发两次 `complete`，两次都要记进当月汇总（乐观锁重试），`calls` 等于 2 —— Task 2 的 `test_concurrent_calls_both_counted`。
2. **月初与时区**：主人在 `Asia/Shanghai`，UTC 11 月 30 日 16:00 之后的调用属于 12 月；12 月状态从 `normal` 起、上月宣布过的状态在新月会重新宣布 —— Task 2 的 `test_month_boundary_follows_owner_timezone`。
3. **密钥原文泄漏**：验证失败、401、配置读取、导出、`GET /v2/models/provider`、`GET /v2/forms`、事件与文档里都搜不到密钥原文 —— Task 6、Task 7 的 `test_key_never_leaks`。
4. **调用中途被取消**：取消后立刻停读、仍记一条 `outcome=cancelled` 的用量，闸门记 `failed`，取消照常往上抛 —— Task 4 的 `test_cancel_mid_stream_records_cancelled`。
5. **换过两次密钥后撤回第一次**：撤回令牌已不是当前那份，返回 `ok=False` 并说清楚，不把错的密钥恢复回去 —— Task 6 的 `test_stale_undo_of_set_key_refused`。

---

## 文件结构

| 文件 | 职责 |
| --- | --- |
| `server/kernel/config_sections/usage.py` | `v1.usage` 段：`allow_private_base_url`、`provider_retry_delay_seconds` |
| `server/kernel/models/presets.yaml` | 每家的三档默认模型、价格、搜索价、`as_of` |
| `server/kernel/models/providers.py` | 预设读取、估价、`ProviderConfig`、`base_url` 出口检查、`ProviderEgress` 与 `TaifengEgress` |
| `server/kernel/models/events.py` | 七种事件的 payload 模型 |
| `server/kernel/models/usage.py` | `UsageLedger`：上限文档、月度汇总、记一次调用 / 一次搜索、状态跨阈值发事件；`LedgerMeter`（`UsageMeter`） |
| `server/kernel/models/budget_policy.py` | `state_of`、`MonthlyBudget`（`UsageBudget`） |
| `server/kernel/models/keys.py` | `ProviderSettings`：供应商文档 + 保管库里的密钥（存、换、撤回、删、过期清理）；`UsageExportable` |
| `server/kernel/models/gateway.py` | `OwnerModelGateway`（`ModelGateway`）：一次调用的全过程、验证密钥、共享的计量流 `metered_stream` |
| `server/kernel/models/metered.py` | `OwnerMeteredClients`（`MeteredModelClients`） |
| `server/kernel/models/forms.py` | 命令 `models.set_key`、`models.restore_key`、`models.set_tier_models`、`models.remove_key`、`usage.set_cap`；查询 `usage.month`、`models.provider` |
| `server/composition/usage.py` | 接线：要的端口、交出的四个端口、命令、查询、导出 |
| `server/api/v2/usage.py` | 四条 HTTP 接口 |
| `tests/server/models_usage/` | 本线测试与假出口 |
| `tests/contracts/meter_suite.py`、`tests/contracts/test_models_l10.py` | 新的 `UsageMeterContract`；真实现跑三套契约 |

---

### Task 1: 配置段、价格预设、出口与供应商客户端

**Files:**
- Modify: `server/kernel/config_sections/usage.py`
- Create: `server/kernel/models/presets.yaml`, `server/kernel/models/providers.py`
- Create: `tests/server/models_usage/__init__.py`（空）, `tests/server/models_usage/fake_provider.py`, `tests/server/models_usage/test_providers.py`

**Interfaces:**
- Produces（`server/kernel/config_sections/usage.py`）：`UsageSection(LaneSection)`：`allow_private_base_url: bool = False`（自托管写 `true`，允许回环与私有地址，接本机模型）；`provider_retry_delay_seconds: float = 1.0`（429 / 5xx 重试前等多久，`ge=0`）。
- Produces（`providers.py`）：
  - `ProviderKind = Literal["openai", "openai_compatible"]`；`TIERS: tuple[str, ...] = ("fast", "balanced", "deep")`。
  - `@dataclass(frozen=True) class Price: input_per_million: Decimal; output_per_million: Decimal`。
  - `@dataclass(frozen=True) class ProviderPreset: kind: ProviderKind; display_name: str; base_url: str | None; models: Mapping[str, str]; prices: Mapping[str, Price]; search_per_thousand: Decimal | None; as_of: date`。
  - `def load_presets(path: Path | None = None) -> Mapping[ProviderKind, ProviderPreset]`（缺省读同目录 `presets.yaml`；格式错抛 `ValueError`）。
  - `def estimate_cost(preset: ProviderPreset, model: str, *, input_tokens: int, output_tokens: int, search_calls: int = 0) -> Decimal | None`：模型不在 `prices` 里返回 `None`；本机模型（`ProviderConfig.local`）调用方直接记 `Decimal(0)`。
  - `@dataclass(frozen=True) class ProviderConfig: kind: ProviderKind; base_url: str; models: Mapping[str, str]`，属性 `host -> str`、方法 `is_loopback() -> bool`（主机是 IP 字面量回环或 `localhost`）。
  - `def provider_config(kind: ProviderKind, *, base_url: str | None, models: Mapping[str, str] | None, presets: Mapping[ProviderKind, ProviderPreset]) -> ProviderConfig`：`openai` 用预设地址、缺的档位取预设；`openai_compatible` 必须给 `base_url` 与至少 `balanced`，缺的档位用 `balanced` 的模型；不合法抛 `InvalidRequestError`。
  - `class BaseUrlRefused(ModelError)`：`code = "model_base_url_refused"`，`status = 422`。
  - `Resolver = Callable[[str], Awaitable[list[str]]]`；`async def system_resolve(host: str) -> list[str]`（`anyio.getaddrinfo`）。
  - `async def check_base_url(base_url: str, *, allow_private: bool, resolve: Resolver) -> None`：scheme 只许 `https`，`allow_private` 时另许 `http`；主机是 IP 字面量就直接判，否则解析后**每个**地址都判；链路本地（含 `169.254.169.254`）、未指定、组播、保留地址一律拒；回环与私有地址只在 `allow_private` 时放行；拒绝抛 `BaseUrlRefused`，理由不含解析出的地址以外的东西。
  - `class ProviderEgress(Protocol)`：`async def resolve(self, host: str) -> list[str]`；`def build(self, config: ProviderConfig, api_key: str) -> taifeng.ModelClient`（返回按档位路由的客户端，`session(cancel=..., model=<档位>)` 选档位）；`def supports_web_search(self, kind: ProviderKind) -> bool`。
  - `class TaifengEgress`：`__init__(self, *, resolve: Resolver = system_resolve, timeout_seconds: float = 300.0)`；`build` 用 `routing.TieredModelClient` + `TierBinding`，`openai` → `taifeng.OpenAIResponsesClient`，`openai_compatible` → `taifeng.OpenAIChatClient`，默认档位 `balanced`；`supports_web_search` 只读对应客户端类的 `capabilities.supports_web_search`（不看模型名或域名）。
- Produces（`tests/server/models_usage/fake_provider.py`，后面的任务都用）：
  - `class FakeEgress`：实现 `ProviderEgress`；`__init__(self, *, hosts: Mapping[str, list[str]] | None = None, web_search: Mapping[str, bool] | None = None)`（缺省 `openai=True`、`openai_compatible=False`）；`script: list[FakeTurn]`；`calls: list[FakeCall]`（`api_key`、`kind`、`base_url`、`model`、`request: taifeng.ApiRequest`）；`reads: int`（流里已交出的事件数）。`resolve` 查 `hosts`，没有就抛 `AssertionError`（测试漏写）。
  - `@dataclass class FakeTurn`：`text: str = "好"`；`input_tokens: int = 10`；`output_tokens: int = 5`；`citations: tuple[str, ...] = ()`；`search_calls: int = 0`；`error: str | None = None`（`"auth"`、`"rate_limit"`、`"server"`）；`hang_after_first: bool = False`（交出第一条文字后等取消令牌）。
  - 错误用 `taifeng.LLMError` 的测试内子类，只设 `failure_class`（`provider_auth`、`provider_rate_limit`、`provider_internal`）。
  - 事件用 `taifeng.ResponseEvent(kind=..., data=...)` 造：`text_delta{text}`、`web_search_call{call_id,status:"completed"}`、`web_search_citations{citations:[{url,title}]}`、`completed{usage: taifeng.TokenUsage(...).model_dump()}`。

- [ ] **Step 1: 写失败的测试** `tests/server/models_usage/test_providers.py`：
  - `test_presets_load_with_three_tiers_and_as_of`：`load_presets()["openai"].models` 的键是 `{"fast","balanced","deep"}`，每个模型都在 `prices` 里，`as_of` 是 `date`；`openai_compatible` 的 `models` 为空、`base_url is None`。
  - `test_estimate_cost`：用一个手造的 `ProviderPreset`（输入 2、输出 8 美元每百万，搜索 10 美元每千次），`estimate_cost(p, "m", input_tokens=1_000_000, output_tokens=500_000, search_calls=2) == Decimal("6.02")`；未知模型返回 `None`。
  - `test_provider_config_rules`：`openai` 不给模型时三档取预设；`openai_compatible` 不给 `base_url` 抛 `InvalidRequestError`；只给 `{"balanced": "qwen"}` 时三档都是 `qwen`。
  - `test_base_url_refused_in_cloud`（参数化 `https://169.254.169.254/v1`、`https://10.0.0.1/v1`、`https://127.0.0.1/v1`、`https://metadata.internal/v1`（解析到 `169.254.169.254`）、`http://api.example.com/v1`）：`allow_private=False` 时抛 `BaseUrlRefused`。
  - `test_base_url_selfhost_allows_loopback`：`allow_private=True` 时 `http://127.0.0.1:11434/v1` 通过，`https://169.254.169.254/v1` 仍拒绝；`https://api.example.com/v1`（解析到 `93.184.216.34`）两种配置都通过；解析出多个地址里只要有一个私有就拒（cloud）。
  - `test_taifeng_egress_builds_by_kind`：`TaifengEgress().build(openai_cfg, "sk-x")` 的 `capabilities.supports_web_search is True`；`openai_compatible` 的是 `False`（模型名带 `search` 也是 `False`）；`supports_web_search("openai_compatible") is False`；`build` 不发任何网络请求。
- [ ] **Step 2: 跑测试确认失败**：`… -m pytest tests/server/models_usage/test_providers.py -q -p no:cacheprovider` → ImportError。
- [ ] **Step 3: 实现** 配置段、`presets.yaml`（`openai`：`fast`/`balanced`/`deep` 三个模型及价格、`search_per_thousand`、`as_of: 2026-11-30`、`display_name: OpenAI`；`openai_compatible`：`display_name: OpenAI 兼容接口`、无模型无价格）、`providers.py`、`fake_provider.py`。价格表头注释写明「估算，每次发版核一次 as_of」。
- [ ] **Step 4: 跑测试确认通过**；再跑 `ruff check --select F,S108,I,TC` 与 `mypy` 这几个文件。
- [ ] **Step 5: 提交** `L10：模型供应商预设、出口检查与 taifeng 客户端`。

### Task 2: 事件、用量账本、月上限与预算

**Files:**
- Create: `server/kernel/models/events.py`, `server/kernel/models/usage.py`, `server/kernel/models/budget_policy.py`
- Create: `tests/contracts/meter_suite.py`, `tests/contracts/test_models_l10.py`（本任务先放预算与计量两套）
- Create: `tests/server/models_usage/conftest.py`, `tests/server/models_usage/test_usage.py`

**Interfaces:**
- Consumes: Task 1 的 `TIERS`。
- Produces（`events.py`，全部 `extra="forbid"`，用 `@event_type` 登记）：
  - `ModelCalled`（`usage.ModelCalled`）：`purpose: str`、`tier: str`、`provider: str`、`model: str`、`input_tokens: int`、`output_tokens: int`、`search_calls: int`、`cost_estimate: str | None`、`priced: bool`、`estimated: bool`、`outcome: Literal["ok","failed","cancelled"]`、`commission_id: str | None`。
  - `SearchRecorded`（`usage.SearchRecorded`）：`purpose`、`provider`、`calls: int`、`cost_estimate: str | None`、`commission_id: str | None`。
  - `CapSet`（`usage.CapSet`）：`amount: str | None`、`unit: Literal["usd","tokens"] | None`、`near_ratio: str | None`。
  - `CapStateChanged`（`usage.CapStateChanged`）：字段 `from_: str = Field(alias="from")`（`populate_by_name=True`，序列化别名与校验别名相同）、`to: str`、`month: str`、`spent: str`、`cap: str`。
  - `ProviderChanged`（`models.ProviderChanged`）：`provider: str`、`models: dict[str, str]`；`KeyRemoved`（`models.KeyRemoved`）：无字段；`KeyRejected`（`models.KeyRejected`）：`provider: str`。
- Produces（`usage.py`）：
  - `CapUnit = Literal["usd", "tokens"]`；`@dataclass(frozen=True) class Cap: amount: Decimal; unit: CapUnit; near_ratio: Decimal = Decimal("0.8")`（`0 < near_ratio < 1`、`amount > 0`，否则 `ValueError`）。
  - `@dataclass(frozen=True) class CallRecord: purpose: UsagePurpose; tier: str; provider: str; model: str; input_tokens: int; output_tokens: int; search_calls: int; cost_estimate: Decimal | None; outcome: Literal["ok","failed","cancelled"]; estimated: bool; commission_id: str | None`。
  - `class UsageLedger`：`__init__(self, storage: Storage, profiles: OwnerProfiles, *, clock: Callable[[], datetime])`；
    - `async def month_key(self, scope: Scope, at: datetime | None = None) -> str`（主人时区的 `YYYY-MM`）；
    - `async def cap(self, scope) -> Cap | None`；`async def set_cap(self, scope, cap: Cap | None) -> Cap | None`（返回旧的；同一事务里写 `usage.cap`、追加 `CapSet`、按新上限重算当月状态并在变化时追加 `CapStateChanged`）；
    - `async def record_call(self, scope, record: CallRecord) -> None`；`async def record_search(self, scope, *, purpose, provider, calls=1, cost_estimate, commission_id=None) -> None`（`calls < 1` 抛 `ValueError`）；
    - `async def spent(self, scope) -> tuple[str, Decimal, int]`（当月 key、已花美元、已用 token）；`async def state(self, scope) -> BudgetState`；
    - `async def month(self, scope, month: str | None = None) -> dict[str, Any]`：HTTP 形状 `{month, timezone, state, cap{amount, unit, near_ratio}|null, totals{input_tokens, output_tokens, calls, cost_estimate}, by_purpose{五种用途各同 totals 形状}, search{calls, cost_estimate}, by_day[{date, input_tokens, output_tokens, calls, cost_estimate}], priced}`；金额是字符串；`month` 不是 `YYYY-MM` 抛 `InvalidRequestError`。
  - 月度文档的写法：一次调用或搜索在一个 `UnitOfWork` 里读改写 `usage.month/<月>`（`expected_version`）、追加事件、状态跨阈值时追加 `CapStateChanged`；`VersionConflict` 重试，共 5 次；5 次都冲突就只追加事件并 `logger.warning`（不吞：日志写明主人与月份，汇总少这一次，第 7 节第 7 问）。
  - 计费：`totals.cost_estimate` 与 `by_purpose[*].cost_estimate` 都包含搜索花费；`calls` 与 token 只算模型调用；`search` 是搜索的单列。`priced` 为本月所有调用都有价格。
  - 状态宣布：月度文档里存 `state` 与 `announced: list[str]`；状态变了就更新 `state`；变到 `normal`，或变到本月还没宣布过的 `near_cap` / `over_cap` 时追加 `CapStateChanged` 并记进 `announced`。新月份的文档从空开始。
  - `class LedgerMeter`：`__init__(self, ledger: UsageLedger)`；`record_search` 转给账本（满足 `UsageMeter`）。
- Produces（`budget_policy.py`）：
  - `def state_of(*, spent_usd: Decimal, spent_tokens: int, cap: Cap | None) -> BudgetState`：没上限 `normal`；`usd` 按美元、`tokens` 按 token；`>= amount` 为 `over_cap`，`>= amount * near_ratio` 为 `near_cap`。
  - `class MonthlyBudget`：`__init__(self, ledger: UsageLedger)`；`admit(scope, purpose) -> BudgetVerdict`、`state(scope) -> BudgetState`（满足 `UsageBudget`）；理由：`near_cap` / `over_cap` 停的用途用「本月用量快到上限 / 已超上限，主动的工作和查证先停下，你交代的事照常办」，放行的写「用量正常」或「这类用途不受用量上限影响」。
- Produces（`tests/contracts/meter_suite.py`）：`class UsageMeterContract`：钩子 `async def make_meter(self) -> UsageMeter` 与 `async def searches(self, meter, scope) -> list[tuple[str, str, int]]`（用途、供应商、次数）；用例 `test_record_and_isolation`（A 记 2 次、B 读不到）、`test_calls_must_be_positive`（`calls=0` 抛 `ValueError`）。
- Produces（`tests/server/models_usage/conftest.py`）：夹具 `clock`（`FakeClock(datetime(2026, 11, 20, 1, 0, tzinfo=UTC))`）、`storage`（`MemoryStorage(clock=lambda: clock.now)`）、`profiles`（`FakeOwnerProfiles()`，默认 `Asia/Shanghai`）、`ledger`、`budget`。并导入 `server.kernel.models.events`。

- [ ] **Step 1: 写失败的测试**
  - `tests/contracts/test_models_l10.py`：`TestMonthlyBudget(UsageBudgetContract)`——`make_budget(state)` 设上限 10 美元，`near_cap` 时记一笔 8 美元的调用、`over_cap` 时 10 美元；`TestFakeMeter(UsageMeterContract)`（读 `FakeMeter.searches`）与 `TestLedgerMeter(UsageMeterContract)`（读 `ledger.month(...)` 的 `search.calls` 与 `usage.SearchRecorded` 事件）。
  - `test_usage.py`：
    - `test_by_purpose_sums_to_totals`：五种用途各记一次，再记一次搜索（0.01 美元）；`by_purpose` 各字段之和等于 `totals`；`events` 里 `usage.ModelCalled` 恰好 5 条。
    - `test_near_cap_announced_once_then_over_cap`（验收 5）：上限 10 美元、比例 0.8；记 7.9 → `normal`；再记 0.1 → `near_cap`，`CapStateChanged{from: normal, to: near_cap}` 恰好一条；再记两笔 0.5 → 仍只有一条 `near_cap`；`budget.admit(PROACTIVE)`、`VERIFICATION` 不放行，`OWNER_TASK`、`ONBOARDING`、`ARTISAN` 放行；累计到 10 → 一条 `to: over_cap`，`OWNER_TASK` 仍放行。
    - `test_raising_cap_resumes_proactive`（验收 6 的账本部分）：上述 `near_cap` 之后 `set_cap(20)` → 状态 `normal`、发 `to: normal`、`PROACTIVE` 放行；`set_cap(10)` → 回 `near_cap`，不再发 `near_cap`（本月已宣布）。
    - `test_month_boundary_follows_owner_timezone`（验收 7）：时钟 `2026-11-30T15:59:00Z` 记一笔 → 键 `2026-11`；推进到 `16:00:00Z` 后记一笔 → `2026-12`，`state` 为 `normal`，`month(scope)` 取本月是 `2026-12`、`month(scope, "2026-11")` 里有前一笔。
    - `test_token_cap_and_unpriced`：上限 `tokens` 1000；一次 `cost_estimate=None`、600+200 token 的调用 → `near_cap`，`priced is False`。
    - `test_concurrent_calls_both_counted`：`anyio` 任务组里并发 `record_call` 两次 → `totals.calls == 2`。
    - `test_owner_isolation`：A 的用量 B 看不到。
- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现** `events.py`、`usage.py`、`budget_policy.py`、`meter_suite.py`、`conftest.py`。
- [ ] **Step 4: 跑测试确认通过**（`tests/server/models_usage tests/contracts/test_models_l10.py tests/contracts/test_models_port.py`），ruff、mypy。
- [ ] **Step 5: 提交** `L10：用量账本、月上限与预算`。

### Task 3: 密钥与供应商配置

**Files:**
- Create: `server/kernel/models/keys.py`
- Create: `tests/server/models_usage/test_keys.py`

**Interfaces:**
- Consumes: Task 1 的 `ProviderConfig`、`ProviderPreset`、`load_presets`；Task 2 的 `ProviderChanged`、`KeyRemoved`、`KeyRejected`。
- Produces（`keys.py`）：
  - 常量 `KEY_NAME = "model-key"`、`PREV_KEY_NAME = "model-key-prev"`、`UNDO_WINDOW = timedelta(days=30)`。
  - `@dataclass(frozen=True) class StoredProvider: kind: ProviderKind; base_url: str; models: Mapping[str, str]; key_hint: str | None; verified_at: datetime; key_state: Literal["valid", "rejected", "none"]`；`config` 属性给出 `ProviderConfig`。文档 `models.provider/current` 存这些字段（`base_url` 全址与 `base_url_host` 都存——全址里没有凭据；`base_url` 带用户名口令的在 Task 1 的 `provider_config` 里就拒）。
  - `def key_hint(api_key: str) -> str`：`"sk-…a1b2"` 形状——前缀取到第一个 `-`（含）为止，最多 3 个字符，加 `…` 加末 4 位；不足 8 位的只给 `…` 加末 2 位。
  - `class ProviderSettings`：`__init__(self, storage: Storage, vault: SecretVault, presets: Mapping[ProviderKind, ProviderPreset], *, clock: Callable[[], datetime])`；
    - `async def current(self, scope) -> StoredProvider | None`；
    - `async def api_key(self, scope, stored: StoredProvider) -> str`（`key_state == "none"` 返回 `""`；保管库里没有抛 `ModelNotConfigured`）；
    - `async def info(self, scope) -> ProviderInfo`（没配 `configured=False`；`display_name` 取预设；`supports_web_search` 由调用方传入的函数算——签名 `info(scope, *, supports_web_search: Callable[[ProviderKind], bool])`）；
    - `async def save(self, scope, config: ProviderConfig, api_key: str | None) -> str`：把当前密钥复制到 `model-key-prev`、当前文档复制进 `models.provider_prev/previous`（`{token, body|null, expires_at}`），写新密钥（`api_key` 为空时删 `model-key`，`key_state="none"`）与新文档，追加 `ProviderChanged`；返回撤回令牌 `new_id("mkundo")`；
    - `async def restore(self, scope, token: str) -> bool`：令牌不是 `previous` 里那个返回 `False`；否则恢复旧密钥与旧文档（旧的是 `null` 就删密钥与文档），删 `model-key-prev` 与 `previous`，追加 `ProviderChanged`（或删光时 `KeyRemoved`）；
    - `async def set_models(self, scope, models: Mapping[str, str]) -> Mapping[str, str]`（返回旧的；没配抛 `ModelNotConfigured`；未知档位抛 `InvalidRequestError`；追加 `ProviderChanged`）；
    - `async def mark_rejected(self, scope) -> None`（`key_state="rejected"`，追加 `KeyRejected`）；
    - `async def remove(self, scope) -> bool`（删 `model-key`、`model-key-prev`、两份文档，追加 `KeyRemoved`；没配返回 `False`）；
    - `async def purge_expired(self, scope) -> None`（`previous.expires_at <= now` 时删 `model-key-prev` 与 `previous`）。
  - 写文档与追加事件在同一 `UnitOfWork`；保管库写在文档事务**之后**、失败时把文档改回（不留半截）——顺序在 docstring 里写明。
  - `class UsageExportable`：`name = "usage"`；`__init__(self, vault: Lazy-like getter)`——用 `Callable[[], SecretVault]`；`export` 什么都不写（文档与事件由 W0b 通用导出覆盖，密钥不导出——docstring 写明）；`erase` 删本主人的 `model-key` 与 `model-key-prev`。

- [ ] **Step 1: 写失败的测试** `test_keys.py`：
  - `test_save_then_info_shows_only_hint`：`save(openai, "sk-proj-abcdef1234")` → `info().key_hint == "sk-…1234"`、`configured`、`models` 三档；`models.provider` 文档的 JSON 里没有 `abcdef1234`。
  - `test_owner_isolation_of_keys`（验收 3 的密钥部分）：A、B 各存一把，`api_key(A)` 与 `api_key(B)` 各是各的；`vault` 的 `tenant_id` 就是 `owner_id`。
  - `test_restore_previous_and_first_time`：第一次 `save` 的令牌 `restore` → 回到没配（两把钥匙、两份文档都没了）；有旧配置时 `restore` → 旧密钥、旧模型回来，`model-key-prev` 删掉。
  - `test_stale_restore_refused`：`save` 两次，用第一次的令牌 `restore` 返回 `False`，当前密钥不变。
  - `test_remove_deletes_both_keys`（验收 12 的密钥部分）：`remove` 后 `vault.names(owner)` 里没有 `model-key`、`model-key-prev`；事件里有 `models.KeyRemoved`。
  - `test_purge_after_undo_window`：`save` 两次后推进 30 天 + 1 秒，`purge_expired` 删掉 `model-key-prev`。
  - `test_local_model_without_key`：`openai_compatible` + `http://127.0.0.1:11434/v1` + `api_key=None` → `key_state="none"`，`api_key()` 为 `""`，保管库里没有 `model-key`。
  - `test_erase_removes_vault_entries`：`UsageExportable.erase` 后两个名字都没了。
- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现 `keys.py`。**
- [ ] **Step 4: 跑测试确认通过**，ruff、mypy。
- [ ] **Step 5: 提交** `L10：主人自己的模型密钥与供应商配置`。

### Task 4: 模型网关

**Files:**
- Create: `server/kernel/models/gateway.py`
- Create: `tests/server/models_usage/test_gateway.py`
- Modify: `tests/contracts/test_models_l10.py`（加 `TestOwnerModelGateway(ModelGatewayContract)`）

**Interfaces:**
- Consumes: Task 1 `ProviderEgress`、`check_base_url`、`estimate_cost`、`BaseUrlRefused`；Task 2 `UsageLedger`、`CallRecord`；Task 3 `ProviderSettings`、`StoredProvider`；冻结端口 `Gate`、`GateRequest`、`EffectClass.MODEL_CALL`、`Origin`、`UsageBudget`、`refuse_secret_inputs` 与全部错误类型。
- Produces（`gateway.py`）：
  - `class ModelCallDenied(ModelError)`：`code = "model_call_denied"`，`status = 403`（闸门不放行；第 8 节契约变更请求 1）。
  - `class OwnerModelGateway`：`__init__(self, *, settings: ProviderSettings, ledger: UsageLedger, budget: UsageBudget, gate: Gate, egress: ProviderEgress, presets: Mapping[ProviderKind, ProviderPreset], allow_private_base_url: bool, retry_delay_seconds: float = 1.0)`；
    - `async def complete(self, scope, request: ModelRequest, *, purpose, commission_id=None) -> ModelResponse`：把 `ModelRequest` 换成 `taifeng.ApiRequest`（`messages`、`tools`（`name`、`description`、`input_schema`）、`max_output_tokens`、`web_search=WebSearchConfig()` 当 `request.web_search`；`model` 先填档位名，由 `TieredModelClient` 钉成真模型），再折叠 `metered_stream` 的事件：`text_delta` 拼 `text`，`tool_call_done` 进 `tool_calls`（`{call_id,name,arguments}`），`web_search_citations` 的 `url` 进 `citations`；`usage` 用账本记下的那一条（没价格时 `cost_estimate=Decimal(0)`——冻结类型不可空，第 8 节契约变更请求 2）。
    - `async def provider(self, scope) -> ProviderInfo`（先 `purge_expired`）。
    - `async def verify(self, scope, config: ProviderConfig, api_key: str) -> None`：用这把密钥在 `fast` 档发一次 `max_output_tokens=1` 的调用，计入 `OWNER_TASK`，照样过闸、记用量；401 抛 `ModelKeyRejected`（不标记、不发 `KeyRejected`——还没存）。
    - `def metered_stream(self, scope, api_request: taifeng.ApiRequest, *, tier: str, purpose: UsagePurpose, commission_id: str | None, labels: tuple[Label, ...], cancel: taifeng.CancellationToken) -> AsyncIterator[taifeng.ResponseEvent]`：一次调用的全过程，`complete` 与 Task 5 共用。
  - 一次调用的顺序（设计稿第 5.2 节）：① `labels` 里有 secret → `SecretInputRefused`（什么都不问）；② 读 `StoredProvider`，没有或 `key_state=="rejected"` → `ModelNotConfigured`（后者说明「密钥被服务商拒绝，请重新填」）；③ `web_search` 而 `egress.supports_web_search(kind)` 为假 → `WebSearchUnsupported`；④ `budget.admit` 不放行 → `BudgetExceeded(state, reason)`；⑤ `gate.decide(GateRequest(scope, MODEL_CALL, "models.complete", "self", labels, origin, f"调用模型（{tier}）", change="none", purpose=purpose))`，`origin` 主人本人是 `OWNER_SAID`、其余 `BUTLER_DRAFTED`；不是 `allow` 抛 `ModelCallDenied(reason)`，不调供应商；⑥ `check_base_url(stored.base_url, allow_private=..., resolve=egress.resolve)`，拒绝时 `gate.record(failed)` 后抛 `BaseUrlRefused`；⑦ 取密钥、`egress.build`、`session(cancel=cancel, model=tier)`、`stream`，逐条交出事件并累计 `input/output_tokens`（`completed.usage`）、`search_calls`（`web_search_call` 里 `status=="completed"` 的不同 `call_id`）；⑧ `finally`：记账（`record_call`），然后 `gate.record`（成功 `done`，其余 `failed`），取消时在 `anyio.CancelScope(shield=True)` 里记。
  - 错误分类按 `taifeng.LLMError.failure_class`：`provider_auth` → `settings.mark_rejected` 后抛 `ModelKeyRejected`（`verify` 时不标记）；`provider_rate_limit`、`provider_internal`、`provider_transport` 且**还没交出过事件** → 等 `retry_delay_seconds` 重试一次，仍失败抛 `ModelProviderUnavailable`；其余 `LLMError` 抛 `ModelProviderUnavailable`（保留 `__cause__`）。错误信息里不带密钥与 `base_url`。
  - 用量没收到时（失败或取消前没有 `completed`）：`input_tokens` 按请求 JSON 长度 ÷ 4 估、`output_tokens=0`、`estimated=True`。花费：本机模型（`openai_compatible` 且回环）记 `Decimal(0)`；否则 `estimate_cost(...)`。
  - 取消：外层任务被取消时，先 `cancel.cancel()` 再把取消往上抛；`outcome="cancelled"`。

- [ ] **Step 1: 写失败的测试** `test_gateway.py`（夹具：`settings`、`TableGate(budget)`、`FakeEgress`、`OwnerModelGateway(..., retry_delay_seconds=0)`；Task 3 的 `save` 预先存密钥）：
  - `test_unconfigured`（验收 1）：`complete` 抛 `ModelNotConfigured`；`provider().configured is False`。
  - `test_each_owner_uses_own_key`（验收 3）：A、B 各存一把，各调一次，`egress.calls[i].api_key` 分别是 A、B 的。
  - `test_complete_records_one_model_called`（验收 4）：一次 `complete` 后 `usage.ModelCalled` 恰好 1 条，`purpose`、`tier`、`model`、token 与 `FakeTurn` 一致，`commission_id` 也在信封上；`response.usage.input_tokens == 10`。
  - `test_gate_decide_and_record_once`（验收 11）：一次 `complete` 恰好一次 `MODEL_CALL` 判定、一次 `record(done)`；换一个总是 `deny` 的闸门，`egress.calls == []`，抛 `ModelCallDenied`。
  - `test_web_search_capability`（验收 8）：`openai_compatible`、模型名 `qwen-search`：`provider().supports_web_search is False`，`web_search=True` 抛 `WebSearchUnsupported`；`openai` 的 `FakeTurn(citations=("https://a.example",), search_calls=1)` → `response.citations == ["https://a.example"]`，账本 `search.calls == 1`。
  - `test_key_rejected_marks_and_emits`：`FakeTurn(error="auth")` → `ModelKeyRejected`，事件有 `models.KeyRejected`，之后 `complete` 抛 `ModelNotConfigured`。
  - `test_rate_limit_retried_once`：脚本 `[rate_limit, ok]` → 成功、`len(egress.calls) == 2`；`[server, server]` → `ModelProviderUnavailable`，记一条 `outcome=failed`、`estimated=True` 的用量。
  - `test_cancel_mid_stream_records_cancelled`（验收 10）：`FakeTurn(hang_after_first=True)`，任务组里 0.05 秒后取消；1 秒内结束、`egress.reads` 不再增长；`usage.ModelCalled` 一条 `outcome=cancelled`；闸门记 `failed`。
  - `test_base_url_checked_each_call`（验收 9 的调用侧）：云上配置、`openai_compatible` 的 `base_url` 主机此刻解析到 `10.0.0.1` → `BaseUrlRefused`，`egress.calls == []`。
  - `test_near_cap_owner_task_still_served`：`FakeBudget("near_cap")` 下 `PROACTIVE` 抛 `BudgetExceeded(state="near_cap")` 且 `egress.calls == []`，`OWNER_TASK` 照常。
  - `test_key_never_leaks_in_logs`（`caplog` 全级别）：一次成功、一次 401 后，日志全文没有密钥原文。
  - 契约：`TestOwnerModelGateway(ModelGatewayContract)`——`make_gateway` 是同步的，返回一个测试内的薄包装：第一次被 `await` 时用 Task 3 的 `save` 存好 `openai`（`web_search=True`）或 `openai_compatible`（`False`）配置，再转给真网关；`configured=False` 时什么都不存。
- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现 `gateway.py`**（`metered_stream` 拆成准入 `_admit`、调用 `_attempts`、记账 `_settle` 几个 ≤ 80 行的函数）。
- [ ] **Step 4: 跑测试确认通过**，ruff、mypy。
- [ ] **Step 5: 提交** `L10：按主人密钥调用的模型网关`。

### Task 5: 给 taifeng 引擎用的计量客户端

**Files:**
- Create: `server/kernel/models/metered.py`
- Create: `tests/server/models_usage/test_metered.py`

**Interfaces:**
- Consumes: Task 4 的 `OwnerModelGateway.metered_stream`。
- Produces（`metered.py`）：
  - `class OwnerMeteredClients`：`__init__(self, gateway: OwnerModelGateway)`；`def client(self, scope, *, tier: str, purpose: UsagePurpose, commission_id: str | None = None, input_labels: tuple[Label, ...] = ()) -> taifeng.ModelClient`（`tier` 不在 `TIERS` 抛 `ValueError`）。多出的 `input_labels` 是加法（第 8 节契约变更请求 3）。类与方法的 docstring 写明：`input_labels` 里有 `sensitivity="secret"` 时，造出的客户端每次 `stream` 在问预算、过闸、调用之前就抛 `SecretInputRefused`，什么都不发、不记用量（W0b 第 7.2 节）。
  - 内部 `_MeteredClient.session(*, cancel, model=None)` 不做 IO；`model` 是档位名就用它，否则用 `client()` 给的档位；`_MeteredSession.stream(request)` 委托 `metered_stream`。客户端不声明 `capabilities`（taifeng 按纯文本处理；造客户端时还不知道主人配的是哪家——遗留问题记进报告）。

- [ ] **Step 1: 写失败的测试** `test_metered.py`：
  - `test_stream_passes_events_and_meters`：`async with client.session(cancel=CancellationToken()) as s:` 收到 `text_delta` 与 `completed`；账本记一条 `ModelCalled`，`purpose`、`commission_id` 对得上。
  - `test_secret_labels_refused_before_budget`：`input_labels=(SECRET,)`，`stream` 抛 `SecretInputRefused`，`budget.asked == []`、`egress.calls == []`、没有用量事件。
  - `test_skill_tier_override`：`session(model="deep")` 时 `egress.calls[0].model` 是 `deep` 档的模型；`session(model="gpt-whatever")` 用 `client()` 给的档位。
  - `test_budget_refusal`：`FakeBudget("near_cap")` 与 `PROACTIVE` → `BudgetExceeded`。
- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现 `metered.py`。**
- [ ] **Step 4: 跑测试确认通过**，ruff、mypy。
- [ ] **Step 5: 提交** `L10：给 taifeng 引擎用的计量客户端`。

### Task 6: 命令、查询与组合模块

**Files:**
- Create: `server/kernel/models/forms.py`
- Modify: `server/composition/usage.py`
- Create: `tests/server/models_usage/composition_fake_egress.py`, `tests/server/models_usage/test_commands.py`

**Interfaces:**
- Consumes: Task 1–5 的全部；冻结的 `CommandSpec`、`QuerySpec`、`form_from_model`、`UndoRegistry`、`CommandResult`、`EffectClass.OWNER_DOMAIN`。
- Produces（`forms.py`）：`@dataclass(frozen=True) class UsageServices: settings: ProviderSettings; ledger: UsageLedger; gateway: OwnerModelGateway; undo: UndoRegistry`；`def commands(services: Callable[[], UsageServices]) -> list[CommandSpec]`；`def queries(services: Callable[[], UsageServices]) -> list[QuerySpec]`。全部命令 `effect=OWNER_DOMAIN`、`section="settings"`、`touches=frozenset({"setting"})`、中英标题与字段文案齐全：

  | 命令 | 入参模型字段 | `change` | 撤回 |
  | --- | --- | --- | --- |
  | `models.set_key` | `provider: Literal["openai","openai_compatible"]`、`api_key: SecretStr | None = None`、`base_url: str | None = None`、`fast_model`、`balanced_model`、`deep_model: str | None = None` | `modify` | `UndoRegistry.register(command="models.restore_key", inverse={"token": 令牌}, summary="恢复上一份模型密钥与配置")` |
  | `models.restore_key` | `token: str` | `modify`，`undoable=False`（撤回用的反向命令） | — |
  | `models.set_tier_models` | 三个可空的 `*_model` | `modify` | 反向是 `models.set_tier_models` 带旧值 |
  | `models.remove_key` | 无字段 | `delete`，`undoable=False` | 不带：主人明说删掉密钥就删干净（设计稿第 4 节） |
  | `usage.set_cap` | `amount: Decimal | None`、`unit: Literal["usd","tokens"] = "usd"`、`near_ratio: Decimal = Decimal("0.8")` | `modify` | 反向是 `usage.set_cap` 带旧值（旧的没有则 `amount=None`） |

  - `models.set_key` 处理：`provider_config(...)`；`api_key` 为空且不是回环上的 `openai_compatible` → `ok=False`「要填密钥」；先 `check_base_url`，再 `gateway.verify`；`BaseUrlRefused`、`ModelKeyRejected` → `CommandResult(ok=False, data={"error": "key_invalid"|"base_url_refused"}, reason=...)`，`ModelProviderUnavailable` → `data={"error": "provider_unavailable"}`；成功才 `settings.save`，`data` 是 `ProviderInfo` 的字段（无密钥）。
  - `usage.set_cap`：`unit="usd"` 而当前供应商的某档模型没价格 → `ok=False`「这个模型没有价格，上限只能按 token 设」；`data` 是新上限。
  - 查询：`usage.month`（参数 `month: str | None`）返回 `ledger.month`；`models.provider` 返回 `ProviderInfo` 的字典。
- Produces（`server/composition/usage.py`）：`compose(composer)`：读 `UsageSection`；`require` `Storage`、`SecretVault`、`Gate`、`OwnerProfiles`、`UndoRegistry`；`ProviderEgress` 已有人交出（测试）就 `require` 它，否则 `provide(ProviderEgress, TaifengEgress())`；用一个只建一次的 `_Services` 在第一次用到时造全部真实现；`provide` `ModelGateway`、`UsageBudget`、`UsageMeter`、`MeteredModelClients` 为委托给 `_Services` 的薄外壳；登记 `commands`、`queries`、`UsageExportable`。不声明迁移集合。
- Produces（`tests/server/models_usage/composition_fake_egress.py`）：`compose(composer)`：`provide(ProviderEgress, FakeEgress(...))`（放在模块清单第一个）。

- [ ] **Step 1: 写失败的测试** `test_commands.py`（`compose_all(config, modules=["tests.server.models_usage.composition_fake_egress", "server.composition.usage", "tests.fakes.composition_filler"])`，`v1.enabled`、`test_auth` 开着；经 `CommandBus.dispatch` 调）：
  - `test_set_key_verifies_then_stores`（验收 2）：成功时假出口收到一次 `max_output_tokens=1` 的调用、`data["key_hint"]` 是末 4 位；`FakeTurn(error="auth")` 时 `ok=False`、`data["error"]=="key_invalid"`，保管库 `names` 为空、`models.provider` 文档不存在。
  - `test_key_never_leaks`（验收 2）：成功设置后，主人全部文档的 JSON、全部事件的 JSON、`bus.forms("zh")`、`bus.query("models.provider")`、`UsageExportable` 与 `CoreExportable`… 这里用 `DocumentExportable(storage, ...)` 导出到内存 sink 的全部字节、闸门的判定记录 `repr`、`caplog.text`，都不含密钥原文。
  - `test_cap_undo_restores_previous`（验收 6）：`usage.set_cap{amount: 10}` → 记 8 美元 → `near_cap`；`set_cap{amount: 20}` → `normal`、`PROACTIVE` 放行；撤回第二次 → 上限回到 10。
  - `test_set_key_undo_and_stale_undo_refused`：设 A 钥、再设 B 钥，撤回第二次 → 回到 A 钥；设 C 钥后撤回更早那次的令牌（直接 `dispatch("models.restore_key", {"token": 旧})`）→ `ok=False`，当前仍是 C。
  - `test_remove_key`（验收 12）：`models.remove_key` 后 `model-key`、`model-key-prev` 都没了，`ModelGateway.complete` 抛 `ModelNotConfigured`。
  - `test_every_command_has_form_and_effect`（验收 13）：五条命令都在 `bus.forms("zh")` 与 `("en")` 里，`api_key` 的控件是 `secret`，`effect` 都是 `owner_domain`；`models.remove_key` 的 `undoable is False`。
  - `test_usd_cap_refused_when_unpriced`：`openai_compatible` 配置下 `usage.set_cap{amount: 5, unit: "usd"}` → `ok=False`。
  - 再跑 `tests/server/test_v1_wiring.py`：全部真组合模块 + 补齐假实现，收尾成功。
- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现 `forms.py`、组合模块与测试组合模块。**
- [ ] **Step 4: 跑测试确认通过**（含 `tests/server/test_v1_wiring.py tests/server/test_v1_composition.py`），ruff、mypy。
- [ ] **Step 5: 提交** `L10：密钥、档位与上限的命令与组合接线`。

### Task 7: HTTP 接口

**Files:**
- Create: `server/api/v2/usage.py`
- Create: `tests/server/models_usage/test_http.py`

**Interfaces:**
- Consumes: Task 6 的命令与查询（经 `CommandBus`）。
- Produces（`server/api/v2/usage.py`）：`router(composer) -> APIRouter`：
  - `GET /usage?month=YYYY-MM` → `CommandBus.query("usage.month", {month})` 的原样形状；
  - `PUT /usage/cap` 请求体 `{amount: number|null, unit: "usd"|"tokens", near_ratio?: number}`（多余字段 400）→ `dispatch("usage.set_cap")`；`ok=False` → 409 `{"error": {"code": "cap_refused", "message": reason}}`；成功返回 `{"cap": …, "undo": {undo_id, expires_at}}`；
  - `PUT /models/key` 请求体 `{provider, api_key, base_url?, models?{fast, balanced, deep}}` → `dispatch("models.set_key")`（`models` 拆成三个 `*_model`）；`data.error` 为 `key_invalid` 或 `base_url_refused` → 422 `{"error": {"code": …, "message": "密钥无效"|reason}}`；`provider_unavailable` → 503；成功返回 `ProviderInfo` 的字段加 `undo`；
  - `GET /models/provider` → `ProviderInfo` 的字段。
  - 主人本人以外的执行者不会来这里（`require_scope` 只签主人）。

- [ ] **Step 1: 写失败的测试** `test_http.py`（与 `tests/server/test_v2_file_refs.py` 同样的 `world` + `create_app` 装法，模块清单同 Task 6）：
  - `test_provider_unconfigured_then_configured`：`GET /v2/models/provider` 先 `configured:false`；`PUT /v2/models/key` 成功 200，响应与随后的 `GET` 里只有 `key_hint`，全文不含密钥原文。
  - `test_bad_key_is_422_and_nothing_stored`（验收 2）：假出口回 401 → 422、`error.code == "key_invalid"`；随后 `GET /v2/models/provider` 仍 `configured:false`。
  - `test_usage_shape_and_cap`：`PUT /v2/usage/cap {amount: 10, unit: "usd"}` 200；`GET /v2/usage` 含全部键（`month, timezone, state, cap, totals, by_purpose, search, by_day, priced`），`by_purpose` 五个键齐；`GET /v2/usage?month=2026-13` 400；`PUT /v2/usage/cap {amount: null}` 去掉上限后 `cap is null`。
  - `test_v2_closed_is_404`：开关关着时四条都是 404。
- [ ] **Step 2: 跑测试确认失败。**
- [ ] **Step 3: 实现 `server/api/v2/usage.py`。**
- [ ] **Step 4: 跑测试确认通过**；再跑 `tests/cli/test_examples_and_docs.py::test_every_v2_route_is_documented`（预期失败，Task 8 补文档后通过）。
- [ ] **Step 5: 提交** `L10：/v2/usage 与 /v2/models 接口`。

### Task 8: 文档与收尾

**Files:**
- Create: `docs/architecture/models-usage.md`
- Modify: `docs/architecture/README.md`（「第一版底座」列表加一条，链到新文档）、`docs/architecture/http-api.md`（「第一版接口 `/v2`」下加「用量与模型密钥」小节，四条接口）、`docs/guides/operations.md`（`#### v1.usage` 小节：两个键的表）、`docs/superpowers/specs/2026-11-30-v1-l10-models-usage.md`（第 8 节末尾「契约变更请求（第 1 波）」）

**Interfaces:**
- Consumes: 全部任务的实际行为（文档里写的命令输出必须是实际跑出来的）。

- [ ] **Step 1:** 写 `models-usage.md`：一次调用的顺序、密钥存放与隔离、上限与降级表、事件表、集合表、价格表 `as_of` 与「估算」、与旧路径（`routing.py`、`budget.py`、`quota.py`、`/v1/usage`）的关系、已知限制（计量客户端不声明能力；`base_url` 检查与真正连接之间的解析时间差；汇总冲突 5 次后只记事件）。
- [ ] **Step 2:** 设计稿第 8 节末尾写契约变更请求（第 1 波）：① `ports.py` 加 `ModelCallDenied`；② `Usage.cost_estimate` 改 `Decimal | None`（无价格时现在只能给 0）；③ `MeteredModelClients.client` 加 `input_labels: tuple[Label, ...] = ()`；④ 产品差距登记「每位主人一把数据密钥」（设计稿第 7 节第 5 问）。
- [ ] **Step 3:** 跑 `tests/cli/test_examples_and_docs.py` → 通过。
- [ ] **Step 4:** 跑完成定义（见 lane 环境说明）：全量默认测试、Postgres 标记测试、门禁 ruff、mypy、边界报告 ≤ 3/389。
- [ ] **Step 5: 提交** `L10：模型与用量的架构文档、接口文档与运维配置`。
