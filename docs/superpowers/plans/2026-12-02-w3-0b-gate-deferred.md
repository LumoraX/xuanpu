# W3-0b 闸门、门后执行与管家扩展点 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 做出第 3 波第 0 步的后半：第二版判定表 R10–R13 与它在真闸门里的接线（含 `settle`、`withdraw`）、「主人说的」收口、门后执行（暂存、领取、重启记「结果不明」、作废）、管家扩展点与 `ScheduledTurns`，以及组合根、舞台、评测框架的一次性接线；开关关着时第一版行为逐字不变。

**Architecture:** 判定仍是 `server/kernel/gate/policy.py` 的纯函数，按 `PolicyContext.table` 选表；`GovernedGate` 按 `v1`/`v2` 两种表落库，第二版多问长期授权与久不回两个端口（N2、N3 实现，本线只接）。命令总线在第二版下先写一份暂存再过闸，`confirm` 时挂上判定号；拍板或久不回到点的事件由 `DeferredRunner` 领取后经 `CommandBus.resume` 恰好执行一次。管家的四个热点文件只在这里改一次：加 `StewardExtensions` 扩展点、`TurnHandle`、`ScheduledTurns.run` 与 `OwnerWords` 的核对；之后 N1–N5 只往扩展点里登记。

**Tech Stack:** Python 3.12、pydantic v2、anyio、python-ulid、FastAPI；测试 pytest（`asyncio_mode=auto`）、内存存储与 `tests/fakes/` 假实现。

**Spec:** [`docs/superpowers/specs/2026-12-02-w3-0-contracts.md`](../specs/2026-12-02-w3-0-contracts.md)（契约稿，第 3、4、6 节为主；第 10.1–10.3、11.1、11.3、12.2–12.3、13.1、13.3、14、17 节）；总设计稿 [`2026-12-02-v2-program.md`](../specs/2026-12-02-v2-program.md) 第 4.3–4.5 节。两者不一致时以契约稿为准。下面「取舍」一节的选择已全部写进契约稿（第 17 节末「开工前收口」）。

## 执行环境

- W3-0 是**一条线**：一个分支 `v2/w3-0`、一个工作树 `.worktrees/w3-0`（从 `main` 开，git worktree 操作在沙盒外跑）、一位执行者（执行计划 Task 3.1）。本计划与 [W3-0a 计划](2026-12-02-w3-0a-contracts.md) 在同一分支上串行交错执行（契约稿第 14.1 节）：W3-0a Task 0–2 → **本计划 Task 1–2** → W3-0a Task 3–17（17 是交接检查点）→ **本计划 Task 3–20**。合并验收只在本计划 Task 20 做一次，一次合进主线、打一次标签。
- **Interfaces 里写「来自 W3-0a」的，都是已在本分支提交的东西**，写明是 W3-0a 哪个任务交出的：Task 1–2 只用 W3-0a Task 1–2 的产物；Task 3 起 W3-0a 的全部产物都在。不 cherry-pick、不用局部替身、不自己补写 W3-0a 名下的文件。
- 命令都在工作树根目录跑：`uv run pytest …`、`uv run ruff check --select F,S108,I,TC <路径>`、`uv run mypy <路径>`。`git add`、`git commit` 在沙盒外跑。
- 提交信息中文，结尾一行 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`（下文每个提交步骤省略这一行，但必须带）。

## Global Constraints

- 所有模块顶部 `from __future__ import annotations`；module / class / function 都有中文 docstring；文件 ≤ 800 行（警戒 500）、函数 ≤ 80 行、圈复杂度 ≤ 10。
- 禁止 silent fallback；业务代码禁止 `os.getenv`；配置经构造函数注入；不写同步阻塞 IO。
- **只改 W3-0b 名下**（契约稿第 14.1 节）：`server/kernel/gate/policy.py`、`server/kernel/gate/seal.py`（新建，Task 2；开工前评审 R3）、`server/contexts/governance/application/decision_notify.py`（新建，Task 6；开工前评审 R5）、`server/kernel/commands.py`、`server/kernel/commands_deferred.py`（新建）、`server/contexts/governance/{events,forms}.py`、`server/contexts/governance/application/{gate_service,governance_service}.py`、`server/contexts/governance/{domain/models,adapters/documents}.py`、`server/api/v2/{governance,forms}.py`、`server/composition/{__init__,gate,steward}.py`、`server/kernel/config_sections/steward.py`、`server/contexts/steward/extensions.py`（新建）、`server/contexts/steward/application/{planner,acting,turn,turn_tools}.py`、`server/contexts/steward/domain/{messages,owner_words,attention}.py`、`server/contexts/steward/events.py`（只加 `ConcernRaised.kind` 两个值）、`server/contexts/experience/**`、`evals/**`、`tests/contracts/{deferred_suite,owner_words_suite}.py`、`tests/server/test_v2_wiring.py`；另加本计划新建的 `server/kernel/commands_v2.py`、`server/contexts/governance/application/gate_v2.py`（取舍 1），`tests/contracts/steward_extension_suite.py`、`tests/fakes/steward_extension.py`（Task 13、14），以及 `tests/server/{governance,steward,v2,experience_v1}/`、`tests/server/test_evals_v2.py` 下新建的测试文件；Task 5 另改 `server/kernel/gate/ports.py`（`Gate` 加 `settle`、`withdraw`）、`tests/fakes/gate_v2.py`（`TableGate` 的这两个方法）、`tests/fakes/gate.py`（`TableGate.record` 再认 `silence_act`）、`tests/contracts/gate_suite.py`（这两个方法的契约用例）与 `evals/adapters/{_allow_all,_pinned}.py`——同一个提交改协议与全部实现者（契约稿第 3.1 节，开工前收口 C1）。除此之外不改 W3-0a 名下的文件（`server/contexts/governance/api.py`、`tests/fakes/**`、`tests/contracts/` 下其余文件）。文件归属全表见契约稿第 14.1 节。
- 关着时零影响：`v2.enabled=False`（缺省）时判定表是 R0–R9 且理由逐字不变；`GateDecided`、`DecisionRequested`、`DecisionMade` 的载荷键与合并前相同；管家拿到的工具、提示词、`CommandResult` 的 JSON、`/v2/decisions` 的形状逐字不变。
- 第二版生效一律经 `v2_active(...)`（来自 W3-0a 的 `server/kernel/config_sections/v2.py`）或 `Composer.v2_active(...)` 判断，不各自读字段。
- 新事件载荷 `extra="forbid"`，只收引用与 ≤ 200 字的摘要；`reason`、`settle_reason` 过 `check_summary`（空、超 200 字、形似凭据抛 `ValueError`，不截断）。
- ID：暂存 `"dfr_" + ULID`；判定、留痕沿用 `dec_`、`rec_`。
- 时间存文档一律 `stamp(dt)`（带时区、UTC、微秒）；不带时区抛 `ValueError`。
- 不新增 `kernel → contexts` 的 import；`server/kernel/commands*.py` 只读事件的 `payload` 字典，不 import 治理事件模型；`scripts/ci/boundaries.sh` 的输出不超过 `docs/architecture/boundaries.md` 的基线。

## 取舍（写计划时契约稿没写死的；已全部写进契约稿）

对照：1 → C17，2 → C21，3 → C22，4 → C25，5 → C23，6 → C24，7 → C30，8 → C29，9 → C9，10 → C31，11 → C32，12 → C26，13 → C33，14 → C17（契约稿第 17 节末「开工前收口」）。

1. **两个新建文件**：`server/kernel/commands.py` 现 437 行，加第二版派发与 `resume` 会超 600 行；第二版的纯规则（降级、标签合并、上传键）放 `server/kernel/commands_v2.py`（新建）。`gate_service.py` 现 163 行，第二版要写的判定文档与事件载荷拼装放 `server/contexts/governance/application/gate_v2.py`（新建）。两个文件都不在 W3-0a 名下，不会撞。
2. **`resume` 与 `claim` 加关键字参数**（只加、带默认）：`CommandBus.resume(scope, deferral_id, *, decision_id: str | None = None, basis: Basis | None = None)`、`DeferredStore.claim(scope, deferral_id, *, decision_id: str | None = None)`。理由：`DeferredCommand` 不存判定的 `basis`，`Gate` 也没有读判定的方法，门后执行要的 `CommandContext.basis` 只能从触发事件来（`DecisionMade(approved)` → `owner_said`，`SilenceSettled(act)` → `silence_rule`）；「拍板事件先到、`attach` 没来得及」时暂存上没有判定号，也只能由事件带来。
3. **`DeferredCommand` 末尾加 `decision_reason: str | None = None`，`attach` 加 `reason: str | None = None`**：契约稿要求同一幂等键还在等时交回「原理由」，暂存里得存它。
4. **`attach` 遇到已被领走或作废的暂存是空操作**（交回原样，不抛错）；**`void` 也认 `provisional`**：拍板或拒绝事件先于 `attach` 到达时，状态机不应把总线卡死或留下永远在等的暂存。
5. **`upload_keys` 由总线自己算**：`dispatch` 的签名里没有上传文件，总线取校验后入参 `model_dump(mode="json")` 里表单 `kind == "file"` 字段的 `key`，且只收以 `"uploads/"` 开头的。（W3-0 实施时按安全评审改：只删 HTTP 入口这次请求存下的上传，经 `dispatch(upload_keys=…)` 交给总线，不从入参推算——推算能借旧键删主人文件；见契约稿第 4.1 节。）
6. **`confirm` 的 `CommandResult.data` 另带 `"wait_until"`**（ISO 字串，有才给）：`TurnHandle.run` 要据此给 `DecisionCard.wait_until`，`CommandResult` 没有这个字段。
7. **`facts` 为空也降级**：声称 `OWNER_SAID` 的 OC 命令拿不出 `GateFacts`（命令没声明 `facts` 钩子）时同样改成 `BUTLER_DRAFTED`。
8. **R12 的 `wait_until` 在 `judge` 里再挡一次**：只有 `needs_silence` 的条件（非 T、非外来引出、`answers` 为空、`on_silence` 非空）全成立才把 `ctx.silence.wait_until` 写进判定。
9. **第二版理由的英文**：契约稿提到「`reason_en` 表」但没给。`policy.py` 加 `REASON_EN: Mapping[str, str]`，只收第二版五句（见 Task 2）；第一版理由不加英文。
10. **事件的新可选键只在有值时写进载荷**（`GateDecided`、`DecisionRequested`）；`DecisionMade` 的 `deferral_ref`、`action` 只在 `table="v2"` 时写。这样第一版事件载荷逐字不变。
11. **扩展 `context` 抛错的降级范围**：只接住 `PlatformError` 与 `TimeoutError`（记 WARNING，只含扩展名与错误码）；`ContextLines` 不合规则由 `StewardExtensions.context` 在接住范围之外检查，抛 `ValueError`；其余异常照常往外抛（扩展写错了）。
12. **`Intent` 是 pydantic 模型**：`limit_outside` 用 `intent.model_copy(update={"needs_outside": "none"})`，不是 `dataclasses.replace`。
13. **`PlanningContext` 加 `lead: str | None = None`**：`ScheduledTurns` 一轮的开头一行放这里；`owner_text == ""` 时不出「主人这句话」一段。`TurnRunner` 另加 `planner_rules: str = ""`（组合模块按开着的段拼好）。
14. **测试文件位置**：`tests/contracts/` 下除两套 suite 外归 W3-0a，本线把真实现登记进契约套件的测试放 `tests/server/governance/`、`tests/server/steward/`、`tests/server/v2/`（新建目录）。

## Review Focus

1. **拍板与暂存的竞态**：主人在 `decide` 写完判定、总线还没 `attach` 的几毫秒里批准；`DecisionMade` 带着 `deferral_ref` 先到，`claim` 从 `provisional` 领走并补上判定号，随后的 `attach` 必须是空操作、总线照常交回 `waiting=True`，处理函数恰好跑一次 —— Task 9 `test_claim_from_provisional_when_event_arrives_first` 加断言 `attach` 不抛、`handler.calls == 1`。
2. **重启时记过结果却没 `finish`**：处理函数跑完、`Gate.record(done)` 已提交、`finish` 之前进程退出；`recover_all` 对它调 `Gate.record(unknown)` 会撞 `ConflictError`（结果已记）。应把这个 `ConflictError` 记一条 WARNING（含判定号）、判定上已记的结果不动，暂存照样进终态 `unknown`，不重跑 —— Task 9 加 `test_recover_after_recorded_outcome_keeps_record`。
3. **回复说法的子串与否定陷阱**：「不去」含「去」、「不接受」含「接受」、「银行」含「行」、英文 `no` 是 `know` 的子串；「老周的会我不去」「老周那个会我不接受」必须归 `declined`，「银行那个会可以」归 `accepted`，「没事我去」判不准（契约稿第 3.4 节第 3 条第 7 款，开工前评审 R2）—— Task 10 的 `test_reply_class_cases` 逐条断言。
6. **R10 不信调用方**：管家声称 `owner_said` 而没经命令总线盖戳（直接调 `Gate.decide`）、戳是别的钥匙盖的、戳从另一份请求挪过来的，闸门都必须自己降级成 R12 —— Task 2 的 `test_screen_*`、Task 4 跑 `GateV2Contract.test_r10_requires_bus_vouch`（开工前评审 R3）。
7. **「主人说的」拼句陷阱**：否定句（「别跟老张说……」）、转述（「老张说他……」）、片段乱序（「周五可以，周四不行」拼成反话）都不能核过 —— Task 10 的三例（开工前评审 R1）。
4. **第二版开着时第一版命令不受影响**：`OWNER_DOMAIN` 命令在第二版下仍不写暂存、`CommandContext` 的新字段为缺省、R3 理由逐字 —— Task 8 加 `test_v2_owner_domain_untouched`。
5. **上传文件跟着暂存走**：停在门前不删、批准后处理函数拿得到、拒绝或收回后删干净、JSON 引用了主人旧上传（不在本次请求里）的命令被作废时也会被删（取舍 5 的代价）—— Task 8 加 `test_waiting_keeps_uploads`，Task 9 加 `test_void_deletes_upload_keys`；取舍 5 写进架构文档。（取舍 5 已改为只删本次请求存下的上传，「旧上传也会被删」的代价不再有；Task 9 补 `test_withdraw_keeps_old_upload_referenced_by_payload`。）

---

## 文件结构

| 文件 | 职责 |
| --- | --- |
| `server/composition/__init__.py` | `Composer` 的 `v2`、`v2_active`、`v2_section`、`extend`/`extensions`；`_wire` 在第二版下造带暂存与核对的总线 |
| `server/kernel/gate/policy.py` | 判定表两张：`table="v1"` 原样，`table="v2"` 加 R10–R13；`is_oc`、`needs_grant`、`needs_silence` |
| `server/kernel/gate/seal.py`（新） | `SealKey`（盖戳、验戳）、`seal_digest`、`screen_owner_said`：「主人说的」只认命令总线盖过戳的（开工前评审 R3） |
| `server/contexts/governance/application/decision_notify.py`（新） | `DecisionNotices`：每个 `DecisionRequested` 一条「等我」通知；`DecisionWording` 扩展协议（开工前评审 R5） |
| `server/contexts/governance/domain/models.py` | `Decision` 新字段与新 `resolution`；`RecordItem.kind` 加 `settled`、`withdrawn`，加 `basis` |
| `server/contexts/governance/events.py` | 三个已有事件的可选字段；`governance.*` 的 12 个新事件 |
| `server/contexts/governance/application/gate_v2.py`（新） | 第二版判定文档、事件载荷的拼装（纯函数） |
| `server/contexts/governance/application/gate_service.py` | `GovernedGate`：第二版 `decide`、`resolve` 记 `basis`、`settle`、`withdraw` |
| `server/contexts/governance/application/governance_service.py`、`forms.py`、`server/api/v2/governance.py` | 「等我」的新字段与 `/v2/decisions` 的五个键 |
| `server/contexts/experience/overview/service.py`、`stage/mapping.py` | 「等我」的 `due_at`；新事件的舞台短句 |
| `server/kernel/commands_deferred.py`（新） | `DeferredCommand`、`DeferredStore`、`DocumentDeferredStore`、`DeferredRunner` |
| `server/kernel/commands_v2.py`（新） | 第二版派发的纯规则：降级、标签合并、上传键 |
| `server/kernel/commands.py` | `CommandContext`/`CommandResult`/`CommandSpec` 的加法，`dispatch` 第二版路径，`resume` |
| `server/api/v2/forms.py` | `result_json` 的两个新键按需出；停在门前不删上传 |
| `server/composition/gate.py` | 第二版闸门的注入、`DeferredStore` 端口、门后执行的处理器 |
| `server/contexts/steward/domain/owner_words.py`（新） | 「主人说的」的纯规则 |
| `server/contexts/steward/application/acting.py` | 第二版 `origin_for`、`ButlerActions(v2=…)`、`StewardOwnerWords` |
| `server/contexts/steward/domain/{messages,attention}.py`、`events.py` | 卡片四种与 `DecisionCard` 四个字段；两种关注 |
| `server/contexts/steward/extensions.py`（新） | 扩展点协议、`StewardExtensions`、`TurnHandle`、`ScheduledTurns` |
| `server/contexts/steward/application/{planner,turn,turn_tools}.py` | 扩展点接进一轮；`run_scheduled`；`consult_artisans` |
| `server/composition/steward.py`、`server/kernel/config_sections/steward.py` | 扩展、`OwnerWords`、`ScheduledTurns` 的接线；拒绝清单 |
| `evals/**` | 新步骤、新期望、新世界、探针的 `facts`、A2 新规则 |
| `tests/contracts/{deferred_suite,owner_words_suite}.py`（新） | 两套本线的契约 |
| `tests/server/test_v2_wiring.py`（新） | 全开组合与关着时零登记 |

---

### Task 1: 组合根的第二版开关与扩展登记表

**Files:**
- Modify: `server/composition/__init__.py`（`Composer.__init__` 110–133、`compose_all` 461–481、`declared_migration_sets` 450–458）
- Test: `tests/server/v2/__init__.py`（新，空 docstring 模块）、`tests/server/v2/test_composer_v2.py`（新）

**Interfaces:**
- Consumes（来自 W3-0a Task 2，已在本分支提交）：`server.kernel.config_sections.v2.{V2Config, v2_active}`、各段类；`ServerConfig.v2`。
- Produces：
  - `Composer.__init__(v1, *, server=None, overrides=None, v2: V2Config | None = None)`：`self.v2 = v2 if v2 is not None else (server.v2 if server is not None else V2Config())`
  - `Composer.v2_active(segment: str | None = None) -> bool`（转 `v2_active(self.v1, self.v2, segment)`；不认识的段抛 `KeyError`）
  - `Composer.v2_section(name: str) -> LaneSection`（`self.v2.segment(name)`）
  - `Composer.extend(kind: type[T], item: T) -> None`、`Composer.extensions(kind: type[T]) -> tuple[T, ...]`（按登记先后；`finish()` 之后再 `extend` 抛 `RuntimeError`）
  - `compose_all`、`declared_migration_sets` 把 `config.v2` 传给 `Composer`。

- [x] **Step 1: 写失败的测试** `test_composer_v2.py`：
  - `test_v2_defaults_off`：`Composer(V1Config(enabled=True))` → `v2_active() is False`、`v2_active("outbound") is False`。
  - `test_v2_needs_v1`：`Composer(V1Config(enabled=False), v2=V2Config(enabled=True))` → `v2_active() is False`。
  - `test_segment_switch`：`V2Config(enabled=True, grants=GrantsSection(enabled=False))`、`v1.enabled=True` → `v2_active() is True`、`v2_active("grants") is False`、`v2_active("outbound") is True`。
  - `test_unknown_segment_keyerror`：`v2_active("teleport")` → `KeyError`。
  - `test_extend_order_and_kind`：`extend(Proto, "b")`、`extend(Proto, "a")`、`extend(Other, "x")` → `extensions(Proto) == ("b", "a")`、`extensions(Other) == ("x",)`、`extensions(int) == ()`。
  - `test_extend_after_finish_raises`：`finish()` 之后 `extend` → `RuntimeError`。
  - `test_compose_all_passes_v2`：`compose_all(ServerConfig(v1=…enabled, v2=V2Config(enabled=True)), modules=[])` 的 `composer.v2_active() is True`。
- [x] **Step 2: 跑测试确认失败**：`uv run pytest tests/server/v2/test_composer_v2.py -q` → `AttributeError`/`TypeError`。
- [x] **Step 3: 实现**上面的签名（扩展登记表 `dict[type, list]`）。
- [x] **Step 4: 跑测试确认通过**，并跑 `uv run pytest tests/server/test_composition*.py tests/server/governance/test_composition.py tests/server/steward/test_composition.py -q`（旧组合测试照过）、ruff、`uv run mypy server/composition/__init__.py`。
- [x] **Step 5: 提交**：`git add server/composition/__init__.py tests/server/v2` → `git commit -m "W3-0b：组合根加第二版开关与扩展登记表"`。

### Task 2: 判定表 R10–R13 与「主人说的」的戳

**Files:**
- Modify: `server/kernel/gate/policy.py`
- Create: `server/kernel/gate/seal.py`（开工前评审 R3）
- Test: `tests/server/governance/test_policy_v2.py`（新）、`tests/server/governance/test_seal.py`（新）；`tests/server/governance/test_policy.py` 不改、照过

**Interfaces:**
- Consumes（来自 W3-0a Task 1，`server/kernel/gate/ports.py`）：`Basis`、`GateFacts`、`Counterparty`、`GrantMatch`、`SilencePlan`、`OwnerSaidSeal`、`GateRequest.{facts, evidence_ref, on_silence, deferral_ref, claimed_origin, owner_seal}`。
- Produces：
  - `Rule = Literal["R0", …, "R9", "R10", "R11", "R12", "R13"]`
  - `Verdict(rule, verdict, reason, basis: Basis | None = None, grant_id: str | None = None, wait_until: datetime | None = None)`
  - `PolicyContext(pending_unknown, budget=None, grant: GrantMatch | None = None, silence: SilencePlan | None = None, table: Literal["v1","v2"] = "v1", vouched: bool = False)`
  - `seal.py`（契约稿第 3.1 节）：`class SealKey`（`__init__()` 取 `secrets.token_bytes(32)`；`seal(request) -> OwnerSaidSeal`；`verify(request) -> bool`，用 `hmac.compare_digest`）；`seal_digest(request) -> bytes`（除 `owner_seal` 外全部字段的规范 JSON 的字节）；`screen_owner_said(request, key: SealKey | None) -> tuple[GateRequest, bool]`（`origin == OWNER_SAID` 且不是 `owner_actor` 时：执行者是管家、`key` 非空且 `key.verify(request)` → `(request, True)`；否则 `(replace(request, origin=BUTLER_DRAFTED, claimed_origin=request.claimed_origin or OWNER_SAID, owner_seal=None), False)`；其余原样 `(request, False)`）
  - `OC_EFFECTS = frozenset({OUTWARD, COMMITMENT})`；`def is_oc(request) -> bool`（效应在 `OC_EFFECTS`）
  - `def owner_actor(request) -> bool`（`actor.kind == "owner" and actor.id == scope.owner_id`）
  - `def needs_grant(request, *, pending_unknown: bool) -> bool`：不 pending、R1–R4 不命中、`is_oc`、R10 不命中、非 T、`origin != EXTERNAL_DERIVED`
  - `def needs_silence(request, *, pending_unknown: bool, grant: GrantMatch | None) -> bool`：契约稿第 3.2 节要点 6 的五个条件，写法唯一（开工前评审 R12）——会落到 R12（同 `needs_grant` 的前提、`grant is None`）、非 T、`origin != EXTERNAL_DERIVED`、`facts is not None and facts.answers is None`、`on_silence is not None`；`judge` 判 R12 时调同一个函数决定给不给 `wait_until`，N3 的 `plan_wait` 也调它
  - 理由常量（逐字）：`R10_REASON = "你亲口说了发什么、发给谁"`、`R11_PREFIX = "按你给的长期授权："`（理由 = 前缀 + `grant.summary`）、`R12_REASON = "要先给你看过再办"`、`R12_TAINTED_REASON = "这件事碰过外面读来的内容，要你看过再办"`、`R13_REASON = "付款与组织审批还没有，这件事不能办"`
  - `REASON_EN = {R10_REASON: "You said exactly what to send and to whom", R11_PREFIX: "Per your standing grant: ", R12_REASON: "I'll show you before doing this", R12_TAINTED_REASON: "This touched content read from outside, so you need to see it first", R13_REASON: "Payments and organizational approvals aren't available yet"}`
  - `judge(request, ctx)`：`table="v1"` 时 `grant`、`silence` 不为空或 `vouched` 为真抛 `ValueError`，其余与合并前逐字相同；`table="v2"` 时顺序 R0 → R1 → R2 → R3 → R4 → R10 → R11 → R12 → R13 → R7 → R8 → R9（R5、R6 不再命中）。R10 条件：OC、`origin == OWNER_SAID`、（`owner_actor` 或（执行者 `kind == "butler"`、`ctx.vouched`、非 T 且 `evidence_ref`））；R11：OC、非 T、`ctx.grant`；R12：其余 OC，`wait_until` 按取舍 8；R13：`MONEY`、`APPROVAL`。

- [x] **Step 1: 写失败的测试** `test_policy_v2.py`（`req` 用 `tests.contracts.gate_suite.req` 的写法另写一个带 `facts`/`evidence_ref`/`on_silence`/`actor` 参数的本地 `req2`；`BUTLER = Actor("butler","butler")`；`FACTS = GateFacts(counterparty=(Counterparty("c:zhang","老张"),), content=("老张，我晚十分钟到",), channel="message")`；`GRANT = GrantMatch("grt_1", "老周约的会，工作时间不冲突就接", 3)`；`PLAN = SilencePlan(wait_until=T+24h, remind_at=T+22h)`）：
  - `test_v1_rejects_grant_or_silence`：`table="v1"` 带 `grant=GRANT` → `ValueError`。
  - `test_v1_reasons_unchanged`：`table="v1"` 下 OUTWARD 非自己 → `("R5","deny",R5_REASON)`；COMMITMENT → `("R6","deny",R6_REASON)`。
  - `test_r10_owner_actor_even_tainted`：主人本人、OUTWARD `target="c:zhang"`、标签 `(OWNER_LABEL, EXTERNAL_LABEL)`、`change="create"` → `R10 allow`、`basis == "owner_said"`、理由 `== R10_REASON`。
  - `test_r10_butler_needs_evidence`：管家、`OWNER_SAID`、非 T、`evidence_ref="msg_1"`、`vouched=True` → `R10`；同样但 `evidence_ref=None` → `R12 confirm`。
  - `test_r10_butler_needs_vouched`（开工前评审 R3）：管家、`OWNER_SAID`、非 T、`evidence_ref="msg_1"`、`vouched=False` → `R12 confirm`、`basis is None`；匠人执行者、`vouched=True` → `R12`；主人本人 `vouched=False` → `R10`。
  - `test_v1_rejects_vouched`：`table="v1"`、`vouched=True` → `ValueError`。
  - `test_r10_butler_tainted_goes_r12`：管家、`OWNER_SAID`、T、`evidence_ref="msg_1"`、`ctx.grant=GRANT` → `R12 confirm`、`wait_until is None`、理由 `== R12_TAINTED_REASON`。
  - `test_r11_grant`：管家、`BUTLER_DRAFTED`、非 T、`grant=GRANT` → `R11 allow`、`basis == "grant"`、`grant_id == "grt_1"`、理由 `== "按你给的长期授权：老周约的会，工作时间不冲突就接"`。
  - `test_r12_wait_until`：管家、`BUTLER_DRAFTED`、`on_silence="do"`、`silence=PLAN` → `R12 confirm`、`wait_until == T+24h`、理由 `== R12_REASON`。
  - `test_r12_no_wait_until_when_answers_or_no_on_silence`：`facts.answers="evt_1"` 或 `on_silence=None` 而 `silence=PLAN` → `wait_until is None`。
  - `test_r13_money_approval`：MONEY、APPROVAL 主人本人 → `R13 deny`、理由 `== R13_REASON`。
  - `test_r1_beats_grant`：管家、T、`change="modify"`、`grant=GRANT` → `R1 deny`。
  - `test_r2_beats_owner_said_and_grant`：`EXTERNAL_DERIVED`、OUTWARD、主人本人、`grant=GRANT` → `R2 deny`。
  - `test_r4_self_still_first`：OUTWARD `target="self"` → `R4 allow`、`basis is None`。
  - `test_needs_grant_matrix`：MONEY → 假；OUTWARD 主人本人 → 假（R10）；管家 T → 假；管家非 T `BUTLER_DRAFTED` → 真；`pending_unknown=True` → 假。
  - `test_needs_silence_matrix`：管家非 T `on_silence="skip"` `grant=None` → 真；`grant=GRANT` → 假；`facts.answers` 非空 → 假；`facts=None` → 假（开工前评审 R12）；T → 假；`on_silence=None` → 假。
  - `test_seal.py`（开工前评审 R3；`KEY = SealKey()`；`REQ` = 管家、`OWNER_SAID`、`evidence_ref="msg_1"`、`facts=FACTS`）：`test_seal_verify_roundtrip`（`KEY.verify(replace(REQ, owner_seal=KEY.seal(REQ)))` 真）；`test_other_key_fails`（`SealKey()` 另一把盖的 → 假）；`test_seal_bound_to_request`（给 `REQ` 盖的戳挪到只改了 `facts.content`、`target`、`scope.owner_id`、`deferral_ref` 之一的请求上，四种都假）；`test_screen_demotes_unsealed`（没戳 → 来源 `BUTLER_DRAFTED`、`claimed_origin == OWNER_SAID`、`owner_seal is None`、交回假）；`test_screen_demotes_artisan_even_sealed`（匠人执行者、同一把钥匙盖的 → 降级）；`test_screen_keeps_sealed_butler`（→ 原样、交回真）；`test_screen_owner_untouched`（主人本人没戳 → 原样、交回假）；`test_screen_key_none_demotes`（`key=None` → 降级）；`test_digest_stable`（同一请求两次 `seal_digest` 相等；`facts.deadline` 换成同一时刻的 `+08:00` 表示后仍相等）。
  - `test_reason_en_covers_v2`：`set(REASON_EN) == {R10_REASON, R11_PREFIX, R12_REASON, R12_TAINTED_REASON, R13_REASON}`。
- [x] **Step 2: 跑测试确认失败**：`uv run pytest tests/server/governance/test_policy_v2.py tests/server/governance/test_seal.py -q`。
- [x] **Step 3: 实现**（`seal.py` 只 import 标准库与 `server/kernel/gate/ports.py`；时间自己编码成 UTC 微秒的 ISO 字串，不带时区抛 `ValueError`）：第一版的 `_static` 原样保留给 `v1`；第二版另写 `_static_v2(request) -> Verdict | None`（R1–R4、R10–R13、R8），`judge` 按 `ctx.table` 分派；R7、R9 两张表共用。
- [x] **Step 4: 跑测试确认通过**：`uv run pytest tests/server/governance/test_policy.py tests/server/governance/test_policy_v2.py tests/server/governance/test_seal.py tests/contracts/test_gate_table.py tests/contracts/test_governed_gate.py -q`；ruff；`uv run mypy server/kernel/gate/policy.py server/kernel/gate/seal.py`。
- [x] **Step 5: 提交**：「W3-0b：判定表加第二版 R10–R13，「主人说的」只认命令总线盖的戳」。
- [x] **Step 6（交接）:** 回到 W3-0a 计划 Task 3，一直做到它的 Task 17 交接检查点，再回到本计划 Task 3。W3-0a Task 12 的 `TableGate` 第二版表直接调本任务的 `policy.judge`（同一分支，不 cherry-pick）。

### Task 3: 治理的数据层：判定文档、留痕行与事件

**Files:**
- Modify: `server/contexts/governance/domain/models.py`、`server/contexts/governance/events.py`、`server/contexts/governance/adapters/documents.py`（只在 `waiting` 查询要跟着新 `resolution` 调整时改；按现状 `resolution: None` 过滤已正确，预期不改）
- Test: `tests/server/governance/test_models_v2.py`（新）、`tests/server/governance/test_events_v2.py`（新）

**Interfaces:**
- Produces：
  - `Decision` 末尾加（全部带默认）：`evidence_ref: str | None`、`draft_ref: str | None`、`answers: str | None`、`deferral_ref: str | None`、`claimed_origin: str | None`、`counterparty_ids: tuple[str, ...] = ()`、`deadline: datetime | None`、`settle_reason: str | None`；`resolution` 取值加 `"silence_act"`、`"silence_skip"`、`"withdrawn"`；`allows_effect` 认 `approved` 与 `silence_act`；`to_body` 写新键，`from_body` 对新键用 `.get`。
  - `RecordItem.kind` 加 `"settled"`、`"withdrawn"`；末尾加 `basis: str | None = None`（`from_body` 用 `.get`）。
  - `events.py`：`GateDecided` 加可选 `basis, grant_id, wait_until: datetime|None, on_silence, claimed_origin, draft_ref, answers, deadline: datetime|None`；`DecisionRequested` 加 `wait_until, draft_ref, action`；`DecisionMade.resolution` 仍是 `approved|rejected`，加 `deferral_ref, action`。新事件（载荷照契约稿第 10.2 节逐字）：`governance.GrantProposed`、`GrantConfirmed`、`GrantExtended`、`GrantRevoked`、`GrantExpired`、`GrantScheduleDue`、`GrantUsed`、`SilenceScheduled`、`SilenceReminded`、`SilenceSettled`、`SilenceSettingsChanged`、`DecisionWithdrawn`。

- [x] **Step 1: 写失败的测试**：
  - `test_old_body_reads_none`：用合并前 `Decision.to_body()` 的 21 个键造的 body → `from_body` 成功，八个新字段为 `None`/`()`。
  - `test_roundtrip_new_fields`：全字段 `Decision`（`deadline` 带 `+08:00`）→ `to_body` → `from_body` 相等（时间换成 UTC 后相等）。
  - `test_allows_effect`：`verdict="confirm"` 配 `resolution` 为 `approved`、`silence_act` → 真；`silence_skip`、`withdrawn`、`rejected` → 假。
  - `test_record_kinds`：`RecordItem(kind="settled", basis="silence_rule")` 往返；旧 body（无 `basis`）读成 `None`。
  - `test_events_v2`：每个新事件按契约稿载荷 `model_validate` 成功，多一个键 `"x": 1` 被拒（`ValidationError`）；`GateDecided` 的旧载荷（10 个键）照样通过；`registered("governance.SilenceSettled")` 不抛。
- [x] **Step 2: 跑测试确认失败**。
- [x] **Step 3: 实现**。
- [x] **Step 4: 跑测试确认通过**：`uv run pytest tests/server/governance -q`；ruff；mypy 这三个文件。
- [x] **Step 5: 提交**：「W3-0b：判定文档、留痕行与治理事件的加法」。

### Task 4: 真闸门的第二版判定（`decide`）

**Files:**
- Create: `server/contexts/governance/application/gate_v2.py`
- Modify: `server/contexts/governance/application/gate_service.py`（`__init__` 36–43、`decide` 45–79）
- Test: `tests/server/governance/test_gate_v2_decide.py`（新）、`tests/server/governance/test_gate_v2_contract.py`（新，登记进 W3-0a 的 `GateV2Contract`）

**Interfaces:**
- Consumes：Task 2、3；来自 W3-0a（Task 1、12）：`GrantLookup`、`SilencePlanner`、`GateDecision.{basis, grant_id, wait_until}`、`tests/fakes/gate.py::{FakeGrants, FakeSilence}`（`FakeGrants.calls` 是被问过的请求、`.used` 是记过用到的判定号；`FakeSilence.calls`）、`tests/contracts/gate_suite.py::{GateV2Contract, DecisionView}`。
- Produces：
  - `GovernedGate.__init__(*, storage, budget, clock, policy=judge, grants: Provider[GrantLookup] | None = None, silence: Provider[SilencePlanner] | None = None, table: Literal["v1","v2"] = "v1", seal_key: SealKey | None = None)`（`table="v1"` 时给了 `seal_key` 抛 `ValueError`）
  - `gate_v2.decision_from(request, verdict, *, id: str, now: datetime) -> Decision`（填 `basis`、`grant_id`、`wait_until`、`on_silence`、`evidence_ref`、`draft_ref`、`answers`、`deferral_ref`、`claimed_origin`、`counterparty_ids`、`deadline`；`verdict == "confirm"` 时 `waiting="confirm"`）
  - `gate_v2.decided_payload(decision, request) -> dict[str, Any]`（第一版 10 个键 + 有值的新键）
  - `gate_v2.requested_payload(decision) -> dict[str, Any]`（`kind="confirm"`、`summary`、`action`，有值才加 `wait_until`、`draft_ref`）
- 第二版 `decide` 的顺序照契约稿第 3.3 节，第 0 步先 `screen_owner_said(request, seal_key)`，之后一律用它交回的请求，交回的真假进 `PolicyContext.vouched`（开工前评审 R3）；`mark_used` 交回 `False` 时以 `PolicyContext(pending, admission, grant=None, silence=None, table="v2")` 重判；`confirm` 时追加 `DecisionRequested`；R11 放行时追加 `governance.GrantUsed{grant_id, decision_id, action, counterparty_ids}`；留痕行 `basis` 有值；`GrantLookup`、`SilencePlanner` 的异常照常往外抛。

- [x] **Step 1: 写失败的测试** `test_gate_v2_decide.py`（内存存储、固定时钟 `T = 2026-12-03T09:00Z`、`FakeBudget`、`FakeGrants`、`FakeSilence`）：
  - `test_v1_payload_keys_unchanged`：`table="v1"` 下一次 R3 判定的 `GateDecided` 载荷键集合 `== {"decision_id","effect","action","target","verdict","rule","summary","tainted","origin","change"}`。
  - `test_r11_marks_used_same_tx`：`FakeGrants(match=GRANT, mark_used=True)` → 判定 `allow`、`basis="grant"`；事件依次 `GateDecided`、`GrantUsed`（载荷 `counterparty_ids == ["c:zhou"]`）；`FakeGrants.used == [判定号]`。
  - `test_mark_used_false_rejudges_r12`：`mark_used=False`、`FakeSilence(plan=PLAN)`、`on_silence="do"` → `confirm`、`wait_until is None`、理由 `== R12_REASON`、`GrantUsed` 0 条。
  - `test_confirm_waiting_and_requested`：管家 `BUTLER_DRAFTED` OC、`facts.draft_ref="drf_1"`、`silence=PLAN` → 判定文档 `waiting == "confirm"`、`wait_until == T+24h`；`DecisionRequested` 载荷 `== {"decision_id":…, "kind":"confirm", "summary":"测试动作", "action":"test.act", "wait_until": …, "draft_ref":"drf_1"}`。
  - `test_grant_not_asked_when_money`：MONEY → `FakeGrants.calls == []`、`R13`。
  - `test_silence_not_asked_when_tainted`：T 的管家 OC → `FakeSilence.calls == []`。
  - `test_grant_lookup_error_propagates`：本文件里的 `FakeGrants` 子类让 `match` 抛 `ConflictError` → `decide` 抛它，存储里没有判定文档。
  - `test_claimed_origin_recorded`：`GateRequest.claimed_origin=Origin.OWNER_SAID`、`origin=BUTLER_DRAFTED` → `GateDecided.claimed_origin == "owner_said"`，判定文档同值。
  - `test_direct_owner_said_demoted_by_gate`（开工前评审 R3）：不经总线、管家作用域直接 `decide(OWNER_SAID, evidence_ref="msg_1", facts=FACTS)`、没戳 → `confirm`、判定文档与 `GateDecided` 的 `origin == "butler_drafted"`、`claimed_origin == "owner_said"`、留痕行同；同一请求用 `seal_key` 盖戳 → `allow`、`basis == "owner_said"`；`owner_seal` 不进判定文档、事件与留痕（三处序列化后都找不到 `mac` 的十六进制）。
  - `test_v2_owner_domain_reason_same`：`table="v2"` 下 R3 理由 `== R3_REASON`，载荷没有新键。
- [x] **Step 2:** `test_gate_v2_contract.py`：`class TestGovernedGateV2(GateV2Contract)`，钩子照契约稿第 11.1 节：`make_gate(budget, *, grants, silence, clock, seal_key)` 造 `GovernedGate(storage=…, budget=…, clock=clock.now, grants=(lambda: grants) if grants else None, silence=(lambda: silence) if silence else None, table="v2", seal_key=seal_key)`（`GateV2Contract.test_r10_requires_bus_vouch` 随之对真闸门跑一遍）；`view` 读判定文档拼 `DecisionView`；`grant_used` 读 `governance.GrantUsed` 事件的判定号。另加本线的 `test_confirm_sets_waiting_and_requests_decision`（判定 `waiting` 且追加 `DecisionRequested`；契约稿第 11.1 节归本线跑的那一例）。
- [x] **Step 3: 跑测试确认失败**：`uv run pytest tests/server/governance/test_gate_v2_decide.py tests/server/governance/test_gate_v2_contract.py -q`（`settle`/`withdraw` 的契约用例 Task 5 才加）。
- [x] **Step 4: 实现** `gate_v2.py` 与 `decide`（拆成 `_context(request, pending) -> tuple[PolicyContext, GrantMatch | None]` 与 `_write(...)`，各 ≤ 80 行）。
- [x] **Step 5: 跑测试**：本任务的用例与 `GateV2Contract` 全部用例过；`uv run pytest tests/server/governance tests/contracts/test_governed_gate.py -q` 全过；ruff；mypy。
- [x] **Step 6: 提交**：「W3-0b：真闸门按第二版判定表判定（授权、久不回、R11 同事务记用到）」。

### Task 5: 拍板、久不回的结论与收回（`Gate` 协议同一提交加两个方法）

**Files:**
- Modify: `server/contexts/governance/application/gate_service.py`（`resolve` 98–117；新增 `settle`、`withdraw`；第二版不再调 `request_confirmation`，第一版保留）
- Modify: `server/kernel/gate/ports.py`（`Gate` 协议加 `settle`、`withdraw`，契约稿第 3.1 节）、`tests/fakes/gate_v2.py` 与 `tests/fakes/gate.py`（`TableGate.settle`、`withdraw`；`record` 再认 `silence_act`）、`evals/adapters/_allow_all.py`（`AllowAllGate`：不认识的判定号抛 `DecisionNotFound`，认识的一律 `DecisionNotWaiting`）、`evals/adapters/_pinned.py`（`LateGate` 照转）、`tests/contracts/gate_suite.py`（`GateV2Contract` 加 settle、withdraw 的用例）——**同一个提交**，主线上任何时刻 `Gate` 的实现者都符合协议（开工前收口 C1）
- Test: `tests/server/governance/test_gate_v2_settle.py`（新）

**Interfaces:**
- Consumes（来自 W3-0a Task 1）：`DecisionNotWaiting`、`SilenceNotDue`（`server/kernel/gate/ports.py`）；W3-0a Task 12 的 `TableGate`、`GateV2Contract`、`tests/contracts/test_gate_table_v2.py`。
- Produces：
  - `resolve(scope, decision_id, *, approved)`：`table="v2"` 且批准时 `basis="owner_said"`；`DecisionMade` 在 `v2` 下加 `deferral_ref`、`action`。
  - `settle(scope, decision_id, *, act: bool, reason: str) -> None`：规则照契约稿第 3.5 节；`act` 时 `basis="silence_rule"`；追加 `governance.SilenceSettled{decision_id, act, reason, deferral_ref}`；留痕行 `kind="settled"`。
  - `withdraw(scope, decision_id, *, reason: str) -> None`：`resolution="withdrawn"`；追加 `governance.DecisionWithdrawn{decision_id, reason, deferral_ref}`；留痕行 `kind="withdrawn"`。
  - `Gate` 协议：`async def settle(self, scope, decision_id, *, act: bool, reason: str) -> None`、`async def withdraw(self, scope, decision_id, *, reason: str) -> None`；`TableGate` 同样规则（`reason` 调 `server.contexts.governance.domain.summary.check_summary`，测试代码可以 import 它）。
  - `GateV2Contract` 加（`TableGate` 与 `GovernedGate` 都跑）：`test_settle_before_wait_until_raises`（拨钟 +23h → `SilenceNotDue`）；`test_settle_by_owner_denied`；`test_settle_act_sets_basis_silence_rule_and_allows_record`（+24h、管家 `settle(act=True, reason="到点了，按说好的发")` → `view` 的 `basis == "silence_rule"`、`resolution == "silence_act"`，之后 `record(outcome="done")` 不抛）；`test_settle_twice_same_noop_opposite_conflict`；`test_settle_refuses_tainted_answers_external`；`test_settle_reason_length`（`""`、201 字、`"sk-abcdefghijklmnopqrstuvwx"` → `ValueError`）；`test_withdraw_only_waiting`；`test_resolve_approved_sets_basis_owner_said`（之后 `settle` → `DecisionNotWaiting`）；`test_settle_unknown_decision_not_found`（B 拿 A 的判定号 → `DecisionNotFound`）。
  - 检查顺序（`settle`）：主人本人 → `PermissionDeniedError`；读判定（没有 → `DecisionNotFound`）；`resolution` 等于本次结论 → 返回；`resolution` 非空或 `verdict != "confirm"` → `DecisionNotWaiting`；`wait_until is None`、`now < wait_until`、`tainted`、`origin == EXTERNAL_DERIVED`、`answers` 非空、`effect not in {"outward","commitment"}` → `SilenceNotDue`；`check_summary(reason)`。

- [x] **Step 1: 写失败的测试**（假时钟 `clock.now` 可拨；先用 Task 4 的 `decide` 造一件 `wait_until = T+24h` 的 `confirm`，管家 `BUTLER_DRAFTED`、`deferral_ref="dfr_1"`）：
  - `test_settle_before_wait_until_raises`：`now = T+23h59m` → `SilenceNotDue`。
  - `test_settle_at_wait_until_ok`：`now = T+24h`、`act=True`、`reason="你一天没回，按说好的发了"` → 判定 `resolution == "silence_act"`、`basis == "silence_rule"`、`settle_reason` 同；`SilenceSettled` 载荷 `== {"decision_id":…, "act": True, "reason": …, "deferral_ref": "dfr_1"}`；留痕行 `kind == "settled"`、`basis == "silence_rule"`；之后 `record(outcome="done")` 不抛。
  - `test_settle_by_owner_denied`：主人本人作用域 → `PermissionDeniedError`。
  - `test_settle_twice_same_noop_opposite_conflict`：再 `act=True` 无新事件；`act=False` → `DecisionNotWaiting`。
  - `test_settle_refuses_tainted_answers_external`：分别造 T、`facts.answers="evt_1"`、`origin=EXTERNAL_DERIVED`（这三种 `decide` 不会给 `wait_until`，用 `GovernanceDocuments.put_decision` 直接写一份 `verdict="confirm"`、`waiting="confirm"`、`wait_until=T+1h` 的文档，`now=T+2h`）→ 都 `SilenceNotDue`。
  - `test_settle_reason_rules`：`reason=""`、201 字、`"sk-abcdefghijklmnopqrstuvwx"` → `ValueError`。
  - `test_settle_not_confirm`：R3 放行的判定 → `DecisionNotWaiting`。
  - `test_withdraw_only_waiting`：`withdraw(reason="拟稿删了")` → `resolution == "withdrawn"`、`DecisionWithdrawn` 一条；再 `withdraw` → `DecisionNotWaiting`；主人本人 → `PermissionDeniedError`。
  - `test_resolve_approved_sets_basis_owner_said`：`table="v2"` 批准 → `basis == "owner_said"`；`DecisionMade` 载荷 `== {"decision_id":…, "resolution":"approved", "deferral_ref":"dfr_1", "action":"test.act"}`。
  - `test_v1_resolve_payload_unchanged`：`table="v1"`（`policy` 注入一个产生 `confirm` 的假判定，同 L6 的测法）批准 → `DecisionMade` 载荷键 `== {"decision_id","resolution"}`、`basis is None`。
- [x] **Step 2: 跑测试确认失败**。
- [x] **Step 3: 实现**（`settle` 的检查拆成 `_check_settle(decision, act, now) -> bool`，交回「是否空操作」）。
- [x] **Step 4: 跑测试确认通过**：本文件、`test_gate_v2_contract.py` 与 `tests/contracts/test_gate_table_v2.py` 全部用例（两种闸门都过 settle、withdraw 的契约）、`uv run pytest tests/server/governance tests/contracts tests/server/test_evals.py -q`；ruff；`uv run mypy server web cli spec sdk finance plugins evals`（协议加了方法，全部实现者都要符合）。
- [x] **Step 5: 提交**：「W3-0b：闸门协议加久不回结论与收回，真闸门、假闸门与评测替身一并实现」。

### Task 6: 「等我」的读面与通知：新字段、`/v2/decisions`、概览与每件一条的通知

**Files:**
- Create: `server/contexts/governance/application/decision_notify.py`（开工前评审 R5）
- Modify: `server/contexts/governance/application/governance_service.py`（`pending_decisions` 43–48、`_to_record` 23–28）、`server/contexts/governance/forms.py`（`query_specs` 96–131）、`server/composition/gate.py`（`query_specs(..., v2=composer.v2_active())`；`v2_active()` 时登记处理器 `governance.decision_notice`）、`server/contexts/experience/overview/service.py`（90–91）
- `server/api/v2/governance.py`：现在原样转 `result["decisions"]`，预期不改；若要改只改这一处
- Test: `tests/server/governance/test_pending_v2.py`（新）、`tests/server/governance/test_decision_notify.py`（新）

**Interfaces:**
- Consumes（来自 W3-0a）：`PendingDecision` 新字段 `wait_until, on_silence, basis, draft_ref, action`；`Record.basis`；`Notifier`、`Notification`（`server/kernel/notify/ports.py`）、`tests/fakes/notify.py::RecordingNotifier`；`OwnerProfiles`。来自 Task 1：`Composer.extend`/`extensions`；Task 4、5：`DecisionRequested` 的两种 `kind`。
- Produces：`query_specs(*, gov, undo, v2: bool = False)`；`v2=True` 时 `governance.pending_decisions` 每项多五个键 `wait_until`（ISO 或 `None`）、`on_silence`、`basis`、`draft_ref`、`action`，五个总在；`v2=False` 时每项恰好四个键。概览「等我」项 `due_at = d.wait_until or d.created_at`。
- Produces（「等我」的通知，契约稿第 3.3 节末；开工前评审 R5）：`class DecisionWording(Protocol)`：`async def body(self, scope, decision: Decision, *, locale: str) -> str | None`；`class DecisionNotices(*, storage: Provider[Storage], notifier: Provider[Notifier], profiles: Provider[OwnerProfiles], wordings: Callable[[], tuple[DecisionWording, ...]])`，`async def on_requested(envelope) -> None`：读判定文档（`resolution` 非空就什么都不发），按 `kind` 拼正文（`confirm` 先问 `wordings()`，按先后第一个非空的为准，否则缺省），发 `Notification(kind="decision", urgency="interrupt", title=…, body=…, ref=decision_id, proactive=False)`；中文标题「等你定」、`confirm` 缺省正文「{summary}。这件等你定。」、`unknown_outcome` 正文「{summary}：不确定办成没有，已停下等你看。」；英文 "Needs your decision"、"{summary}. Waiting for your decision."、"{summary}: not sure it went through; stopped for you to check."；`Notifier.notify` 的异常照常往外抛。`server/composition/gate.py`：`v2_active()` 时 `on("governance.DecisionRequested", "governance.decision_notice", notices.on_requested)`，`wordings=lambda: composer.extensions(DecisionWording)`（处理时现取，N3 在自己的组合模块里 `extend`）；关着不登记。

- [x] **Step 1: 写失败的测试**：
  - `test_pending_v1_shape`：`v2=False` → 每项键集合 `== {"decision_id","summary","created_at","commission_id"}`。
  - `test_pending_v2_shape`：`v2=True`、一件带 `wait_until` 的 `confirm` 与一件 `unknown_outcome` → 两项都有九个键；后者五个新键全是 `None`；前者 `wait_until == stamp(T+24h)`、`action == "test.act"`。
  - `test_records_basis`：`settle` 之后 `GovernanceService.records` 的那一行 `basis == "silence_rule"`。
  - `test_overview_due_at_uses_wait_until`：概览服务对带 `wait_until` 的项 `due_at == (T+24h).isoformat()`，没有的仍是 `created_at`。
  - `test_http_decisions_v1_shape`（照 `tests/server/governance/test_http.py` 起应用）：开关关着时 `GET /v2/decisions` 每项四个键。
  - `test_decision_notify.py`（开工前评审 R5；`TableGate`/`GovernedGate(table="v2")` 造判定，`RecordingNotifier`，主人 `locale="zh-CN"`）：
    - `test_confirm_notifies_once`：一件 `confirm`（摘要「测试动作」）→ 恰好 1 条，`(kind, urgency, ref, proactive, merge) == ("decision", "interrupt", 判定号, False, True)`、`title == "等你定"`、`body == "测试动作。这件等你定。"`；
    - `test_unknown_outcome_notifies`：放行的判定 `record(outcome="unknown")` → 1 条，`body == "测试动作：不确定办成没有，已停下等你看。"`；
    - `test_wording_extension_used`：登记的措辞扩展交回 `"到 12月9日 15:00 你还没回，我就照这份发出去。"` → `body` 逐字等于它；两个扩展依次交回 `None`、`"Y"` → `"Y"`；都交回 `None` → 缺省正文；
    - `test_not_waiting_no_notice`：处理器跑之前主人已 `resolve` → 0 条；
    - `test_english_locale`：`locale="en"` → `title == "Needs your decision"`、`body == "测试动作. Waiting for your decision."`；
    - `test_notifier_error_propagates`：通知器抛 `ConnectionError` → 处理器抛它；
    - `test_registered_only_when_v2`：组合 `server.composition.gate` + `composition_filler`：第二版开、`v2.silence.enabled=false` → 处理器 `governance.decision_notice` 已登记，一件 `confirm` 照发 1 条缺省正文；第二版关 → 没登记、0 条。
- [x] **Step 2: 跑测试确认失败**。
- [x] **Step 3: 实现**。
- [x] **Step 4: 跑测试确认通过**：`uv run pytest tests/server/governance tests/server/experience_v1 -q`；ruff；mypy。
- [x] **Step 5: 提交**：「W3-0b：等我定的事带上等到几点、依据与拟稿，每件发一条「等我」通知」。

### Task 7: 暂存 `DeferredStore`

**Files:**
- Create: `server/kernel/commands_deferred.py`（本任务只写暂存部分；`DeferredRunner` 在 Task 9）
- Test: `tests/server/v2/test_deferred_store.py`（新）

**Interfaces:**
- Consumes：`server.kernel.storage.ports.{Storage, UnitOfWork, VersionConflict}`、`server.kernel.scope.{Actor, Label, Scope}`、`Origin`。
- Produces（契约稿第 4.2 节，加取舍 2–4）：
  - `DeferredState`、`DeferredCommand`（末尾加 `decision_reason: str | None = None`）、`DeferredStore` 协议。
  - `COLLECTION = "kernel.deferred_command"`；`ORPHAN_AGE = timedelta(hours=1)`。
  - `class DocumentDeferredStore(storage: Callable[[], Storage], *, clock: Callable[[], datetime])` 实现：`put_provisional(scope, *, command, payload, labels, origin, idempotency_key, evidence_ref, upload_keys=())`、`attach(scope, deferral_id, decision_id, *, reason=None)`、`drop`、`get`、`waiting_for_key`、`claim(scope, deferral_id, *, decision_id=None)`、`finish(scope, deferral_id, *, state, reason)`、`void(scope, deferral_id, *, reason) -> bool`、`stale(scope, *, states, older_than)`。
  - 文档标签：`Label(scope.compartment, 最不可信的 trust, 最严的 sensitivity)`（trust 次序 owner < verified < inferred < external；sensitivity normal < private < secret）；`actor` 存 `{kind, id}`；`labels` 存成字典列表。
  - 迁移：`attach` 只从 `provisional` → `waiting`（已 `running`/终态/`void` 时原样交回，取舍 4）；`claim` 从 `provisional`/`waiting` → `running`（比较交换；输了、终态、`void` 交回 `None`；`decision_id` 给了而暂存上已有且不同抛 `ConflictError`；暂存上没有就补上）；`finish` 只从 `running`；`void` 从 `provisional`/`waiting`（其余交回 `False`）；`drop` 只删 `provisional`；其余非法迁移抛 `ConflictError`；进 `done|failed|unknown|void` 时 `payload=None`。

- [x] **Step 1: 写失败的测试**（`MemoryStorage`、假时钟）：
  - `test_provisional_attach_claim_finish`：走完一遍，`get` 的 `state` 依次 `provisional`、`waiting`、`running`、`done`；`done` 后 `payload is None`、`command` 仍在。
  - `test_claim_once`：两次 `claim` → 第一次交回暂存、第二次 `None`；`anyio` 并发两个 `claim` → 恰好一个非 `None`。
  - `test_claim_from_provisional_fills_decision`：`claim(…, decision_id="dec_1")` → `state == "running"`、`decision_id == "dec_1"`；之后 `attach(…, "dec_1")` 原样交回不抛。
  - `test_claim_decision_mismatch`：已 `attach("dec_1")`，`claim(decision_id="dec_2")` → `ConflictError`。
  - `test_void_from_waiting_and_provisional`：两种都交回 `True`、`payload is None`；`void` 已 `running` 的 → `False`。
  - `test_waiting_for_key`：同 `idempotency_key` 的 `waiting` 暂存能找到，`provisional` 与 `void` 的找不到；`decision_reason` 是 `attach` 给的理由。
  - `test_illegal_transitions`：`finish` 一份 `waiting` → `ConflictError`；`drop` 一份 `waiting` → `ConflictError`。
  - `test_stale`：`provisional` 建于 `T`，`stale(states={"provisional"}, older_than=T+1h+1s)` 交回它，`older_than=T+59m` 不交回。
  - `test_isolation`：主人 B `get` 主人 A 的号 → `None`。
  - `test_label_strictest`：`labels=(OWNER_LABEL, EXTERNAL_LABEL)` → 文档标签 `trust == "external"`。
- [x] **Step 2: 跑测试确认失败**。
- [x] **Step 3: 实现**。
- [x] **Step 4: 跑测试确认通过**；ruff；`uv run mypy server/kernel/commands_deferred.py`；`bash scripts/ci/boundaries.sh` 不超基线。
- [x] **Step 5: 提交**：「W3-0b：门后执行的暂存与它的状态机」。

### Task 8: 命令总线的第二版派发

**Files:**
- Create: `server/kernel/commands_v2.py`
- Modify: `server/kernel/commands.py`（`CommandContext` 103–118、`CommandResult` 121–137、`CommandSpec` 140–175、`CommandBus.dispatch` 199–205、`InMemoryCommandBus.__init__` 317–323、`dispatch` 339–372）、`server/api/v2/forms.py`（`result_json` 42–45、`run_command` 76–98）
- Test: `tests/server/v2/test_bus_v2.py`（新）；`tests/contracts/test_commands.py`、`tests/contracts/test_commands_context.py` 不改、照过

**Interfaces:**
- Consumes：Task 2（`SealKey`）、Task 7；来自 W3-0a（Task 1、12）：`GateFacts`、`OwnerWords`、`SilenceIntent`、`Basis`、`GateRequest` 新字段（含 `owner_seal`）；`tests/fakes/gate.py::{TableGate, FakeOwnerWords, FakeGrants}`（`TableGate.requests`）。
- Produces：
  - `CommandContext` 末尾加 `basis: Basis | None = None`、`grant_id: str | None = None`、`deferred: bool = False`；`CommandResult` 末尾加 `waiting: bool = False`、`receipt_ref: str | None = None`；`FactsHook = Callable[[Scope, BaseModel], Awaitable[GateFacts]]`；`CommandSpec` 末尾加 `facts: FactsHook | None = None`。
  - `CommandBus.dispatch(..., evidence_ref: str | None = None, on_silence: SilenceIntent | None = None)`；`InMemoryCommandBus.__init__(gate, *, summary_locale="zh", deferred: DeferredStore | None = None, owner_words: OwnerWords | None = None, clock: WallClock | None = None, seal_key: SealKey | None = None, v2: bool = False)`；`v2=True` 时 `deferred`、`clock`、`seal_key` 必须给（否则 `ValueError`）；核过的（`demote` 交回的 `claimed_origin is None`、来源仍是 `OWNER_SAID`、执行者是管家）在请求拼齐（含 `deferral_ref`）之后最后一步 `replace(request, owner_seal=seal_key.seal(request))`，其余请求不盖（契约稿第 3.4 节第 2 条，开工前评审 R3）。
  - `_run` 把 `result.receipt_ref` 交给 `Gate.record`（第一版处理函数不填，仍是 `None`）。
  - `commands_v2.merge_labels(labels: tuple[Label, ...], carried: Sequence[Label]) -> tuple[Label, ...]`（去重、保序、只增）
  - `commands_v2.demote(scope, origin, *, is_oc: bool, evidence_ref, facts: GateFacts | None, owner_words: OwnerWords | None, now) -> tuple[Origin, Origin | None]`（交回新来源与 `claimed_origin`；规则照契约稿第 3.4 节第 2 条 + 取舍 7；`vouch` 抛的异常照常往外抛）
  - `commands_v2.upload_keys(spec: CommandSpec, dumped: Mapping[str, Any]) -> tuple[str, ...]`（取舍 5）
  - 第二版 `dispatch` 顺序照契约稿第 4.1 节；`facts` 钩子抛 `InvalidRequestError` → `CommandResult(ok=False, data={}, reason=str(exc))`、不过闸；`confirm` → `CommandResult(ok=False, data=…(draft_ref、wait_until 有才给), decision_id, reason, waiting=True)`，暂存 `attach(…, reason=decision.reason)`；放行路径 `CommandContext.basis/grant_id` 取判定。
  - `result_json`：`waiting` 为假删掉该键、`receipt_ref` 为 `None` 删掉该键；`run_command` 在 `not result.ok and not result.waiting` 时才删上传。

- [x] **Step 1: 写失败的测试** `test_bus_v2.py`（`TableGate` 第二版表、`DocumentDeferredStore` + 内存存储、示例命令 `demo.send`：`OUTWARD`、`target_field="to"`、`facts` 钩子交回 `GateFacts(counterparty=(Counterparty("c:"+to, to),), content=(text,), channel="message", draft_ref="drf_1")`；处理函数记调用次数）：
  - `test_v1_bus_identical`：`v2=False` 的总线对同一组输入（主人本人 R3、管家 OUTWARD R5）交回的 `CommandResult` 与改动前逐字段相同，`TableGate` 收到的 `GateRequest` 的 `facts is None`、`deferral_ref is None`。
  - `test_v2_owner_domain_untouched`（Review Focus 4）：第二版下 `OWNER_DOMAIN` 命令不写暂存（`stale(states=全部, older_than=T+1d)` 为空），处理函数拿到的 `ctx.basis is None`、`ctx.deferred is False`。
  - `test_facts_hook_invalid_request`：钩子抛 `InvalidRequestError("缺 draft_id")` → `ok=False`、`reason == "缺 draft_id"`、`TableGate.requests == []`。
  - `test_carried_labels_make_tainted`：钩子 `carried_labels=(EXTERNAL_LABEL,)`、本次 `labels=(OWNER_LABEL,)`、管家 `BUTLER_DRAFTED`、`on_silence="do"` → `GateRequest.input_labels == (OWNER_LABEL, EXTERNAL_LABEL)`、`waiting=True`、`data` 里没有 `wait_until`。
  - `test_demotions`：管家声称 `OWNER_SAID` 而（无 `evidence_ref`｜无 `owner_words`｜`FakeOwnerWords(vouch=False)`）三种 → `GateRequest.origin == BUTLER_DRAFTED`、`claimed_origin == OWNER_SAID`、`owner_seal is None`；匠人执行者声称 `OWNER_SAID` 且 `vouch=True` → 同样降级、不盖戳；管家 + `vouch=True` → 不降级、`claimed_origin is None`、`TableGate` 收到的请求 `seal_key.verify(...)` 为真、R10 放行、`ctx.basis == "owner_said"`。
  - `test_bus_seal_is_what_gate_trusts`（开工前评审 R3）：同一把 `SealKey` 给总线与 `TableGate(table="v2", seal_key=…)`；管家 + `vouch=True` 经总线 → R10；把总线交给闸门的那份请求取出、去掉 `owner_seal` 后直接 `gate.decide` → R12；换一把钥匙造的闸门收同一份带戳请求 → R12。
  - `test_no_demotion_when_not_oc`：管家声称 `OWNER_SAID` 的 `OWNER_DOMAIN` 命令 → 来源不变。
  - `test_confirm_returns_waiting`：管家 `BUTLER_DRAFTED` → `ok=False`、`waiting=True`、`data == {"draft_ref":"drf_1"}`、暂存 `state == "waiting"`、`decision_reason == R12_REASON`。
  - `test_same_key_while_waiting`：同 `idempotency_key` 再派 → 同一 `decision_id`、`waiting=True`、`TableGate.requests` 只有一条。
  - `test_allow_drops_provisional`：R11（`FakeGrants`）放行 → 暂存已删、处理函数 1 次、`ctx.basis == "grant"`、`ctx.grant_id == "grt_1"`。
  - `test_deny_drops_provisional`：`EXTERNAL_DERIVED` → R2，暂存已删。
  - `test_v2_requires_deferred_and_clock`：`InMemoryCommandBus(gate, v2=True)` → `ValueError`；给了 `deferred`、`clock` 没给 `seal_key` → 同样 `ValueError`。
  - `test_result_json_keys`（`server.api.v2.forms.result_json`）：第一版结果的键集合 `== {"ok","data","undo","decision_id","reason"}`；`waiting=True` 的多 `waiting`；`receipt_ref="r1"` 的多 `receipt_ref`。
  - `test_waiting_keeps_uploads`（Review Focus 5，HTTP，照 `tests/server/test_v2_file_refs.py` 起应用）：multipart 提交一个带文件字段的 OC 示例命令、停在门前 → 存储里 `uploads/…` 对象还在。
- [x] **Step 2: 跑测试确认失败**。
- [x] **Step 3: 实现**（`dispatch` 拆 `_dispatch_v1`（原样）与 `_dispatch_v2`，各 ≤ 80 行）。
- [x] **Step 4: 跑测试确认通过**：本文件、`uv run pytest tests/contracts/test_commands.py tests/contracts/test_commands_context.py tests/server/test_v2_file_refs.py tests/server/governance -q`；ruff；mypy `server/kernel/commands*.py server/api/v2/forms.py`。
- [x] **Step 5: 提交**：「W3-0b：命令总线第二版派发（事实钩子、来源降级、暂存、等主人定）」。

### Task 9: 门后执行：`resume`、`DeferredRunner` 与闸门组合

**Files:**
- Modify: `server/kernel/commands.py`（`resume`）、`server/kernel/commands_deferred.py`（`DeferredRunner`）、`server/composition/gate.py`、`server/composition/__init__.py`（`_needs` 366–376、`_wire` 398–413）
- Create: `tests/contracts/deferred_suite.py`、`tests/server/v2/test_deferred_contract.py`、`tests/server/v2/test_gate_composition_v2.py`

**Interfaces:**
- Consumes：Task 4–8；`Scheduler`、`ScopeIssuer`、`Storage.owners()`、`Storage.blobs.delete`。来自 W3-0a：`GrantLookup`、`SilencePlanner` 端口类型（组合时 `composer.port` 取，段关着为 `None`）。
- Produces：
  - `InMemoryCommandBus.resume(scope, deferral_id, *, decision_id=None, basis=None) -> CommandResult`：照契约稿第 4.3 节五步；`claim` 交回 `None` → `CommandResult(ok=False, data={}, reason="already_handled")`；入参再校验不过 → `finish(failed, "payload_invalid")` + `Gate.record(failed)`、交回 `ok=False, reason="payload_invalid"`；放行后路径复用 `_run`；`finish` 记 `done`/`failed`/`unknown`（处理函数抛错且 OC 记 `unknown`，再往外抛）。
  - `DEFERRED_SWEEP_TOPIC = "commands.deferred_sweep"`、`DEFERRED_SWEEP_KEY = "commands.deferred_sweep"`。
  - `class DeferredRunner(*, store, bus: Callable[[], CommandBus], gate: Callable[[], Gate], storage: Callable[[], Storage], issuer: Callable[[], ScopeIssuer], scheduler: Callable[[], Scheduler], clock)`：
    - `async def run_branch(envelope)`：`governance.DecisionMade` 且 `resolution == "approved"` 且 `deferral_ref` → `resume(scope, deferral_ref, decision_id=…, basis="owner_said")`；`governance.SilenceSettled` 且 `act` 且 `deferral_ref` → `resume(…, basis="silence_rule")`；其余什么都不做。作用域 `issuer.system(owner_id, actor_id="commands.deferred")`
    - `async def void_branch(envelope)`：`DecisionMade(rejected)`、`SilenceSettled(act=false)`、`DecisionWithdrawn`，有 `deferral_ref` 的 → `_void(scope, deferral_ref, reason=<事件短码 rejected|silence_skip|withdrawn>)`
    - `async def _void(scope, deferral_id, reason)`：`store.void`；交回真时逐个删 `upload_keys`（`BlobRef` 不存在的 `NotFound` 记 WARNING、继续——对象已经没了，不是吞错）
    - `async def on_timer(envelope)`：`topic == DEFERRED_SWEEP_TOPIC` 时删 `stale(states={"provisional"}, older_than=now-ORPHAN_AGE)`，再排下一次（`now + 1 天`）
    - `async def recover_all() -> None`：每位主人（`storage.owners()`，`OwnerInactive` 跳过并记 WARNING）`stale(states={"running"}, older_than=far_future)` 一律 `finish(unknown, "restart")` 并 `Gate.record(unknown)`；`record` 抛 `ConflictError`（结果已记过）记 WARNING（判定号）、不重跑（Review Focus 2）；同时确保有一个清理定时。
  - `server/composition/gate.py`：`GovernedGate(..., table="v2" if v2_active() else "v1", seal_key=composer.seal_key() if v2_active() else None, grants=composer.require(GrantLookup).get if v2_active("grants") else None, silence=… if v2_active("silence") else None)`；`v2_active()` 时 `provide(DeferredStore, store)`，登记六个绑定（处理器名、事件）：`commands.deferred_run` ← `governance.DecisionMade`、`governance.SilenceSettled`（只办执行分支：`approved`、`act=true`）；`commands.deferred_void` ← `governance.DecisionMade`、`governance.SilenceSettled`、`governance.DecisionWithdrawn`（只办作废分支：`rejected`、`act=false`、收回）；`commands.deferred_sweep` ← `workflow.TimerFired`；再 `on_ready(lambda c: runner.recover_all())`。`deferred_run` 绑 `runner.run_branch`，`deferred_void` 绑 `runner.void_branch`，`deferred_sweep` 绑 `runner.on_timer`。
  - `Composer`（开工前评审 R3）：`__init__` 在 `v2_active()` 时造一把 `SealKey()` 存在私有属性里；`seal_key() -> SealKey`（第二版没开时抛 `RuntimeError`）；钥匙不进端口表。`Composer._needs`：`v2_active()` 时 `require(DeferredStore)`、`require(WallClock)`；`_wire`：`v2_active()` 时 `InMemoryCommandBus(gate, deferred=ports[DeferredStore], owner_words=ports.get(OwnerWords), clock=ports[WallClock], seal_key=self.seal_key(), v2=True)`——总线与闸门拿到的是同一把。

- [x] **Step 1: 写** `tests/contracts/deferred_suite.py`：`class DeferredContract`，钩子 `make_bus(self) -> DeferredRig`（`DeferredRig` 是 suite 里的 dataclass：`bus`、`gate`、`store`、`runner`、`clock`、`handler_calls: list`、`storage`），用例照契约稿第 11.1 节逐个写：`test_confirm_returns_waiting_and_stores_deferred`、`test_approve_runs_exactly_once`（同一 `DecisionMade` 信封投两次 → `handler_calls` 长度 1，第二次 `resume` 交回 `reason == "already_handled"`）、`test_reject_never_runs_and_voids`、`test_silence_act_runs_with_basis_silence_rule`（处理函数拿到 `ctx.basis == "silence_rule"`、`ctx.deferred is True`）、`test_withdraw_voids`、`test_same_idempotency_key_while_waiting_returns_same_decision`、`test_running_at_restart_becomes_unknown_not_rerun`（`claim` 后不跑，`recover_all` → `state == "unknown"`、判定 `outcome == "unknown"`、`handler_calls == []`，再投一次 `DecisionMade` 仍不跑）、`test_handler_error_on_oc_records_unknown`、`test_payload_invalid_after_upgrade_records_failed`（换一个多了必填字段的入参模型再 `resume` → `failed`、`reason == "payload_invalid"`）、`test_provisional_orphan_swept_after_1h`（`T+59m` 清理不删、`T+61m` 删）、`test_claim_from_provisional_when_event_arrives_first`（Review Focus 1）、`test_v2_off_bus_identical`、`test_void_deletes_upload_keys`（Review Focus 5）、`test_recover_after_recorded_outcome_keeps_record`（Review Focus 2）。
- [x] **Step 2: 写** `test_deferred_contract.py`：`class TestDeferredWithGovernedGate(DeferredContract)`，用 `GovernedGate(table="v2")` + `DocumentDeferredStore` + 内存存储与事件。
- [x] **Step 3: 写** `test_gate_composition_v2.py`：`compose_all(config(v1 开、v2 开), modules=["server.composition.gate", "tests.fakes.composition_filler"])` → `composer.port(DeferredStore)` 是 `DocumentDeferredStore`、总线 `_v2 is True`、总线与 `GovernedGate` 的钥匙是同一个对象（`bus._seal_key is gate._seal_key is composer.seal_key()`）、`SealKey` 不在 `composer` 的端口表里；v2 关着 → 没有 `DeferredStore` 端口、`commands.deferred_*` 处理器一个都没登记、`GovernedGate._table == "v1"`。
- [x] **Step 4: 跑测试确认失败**：`uv run pytest tests/server/v2 -q`。
- [x] **Step 5: 实现**。
- [x] **Step 6: 跑测试确认通过**：`uv run pytest tests/server/v2 tests/server/governance tests/contracts/test_governed_gate.py -q`；ruff；mypy；`bash scripts/ci/boundaries.sh`。
- [x] **Step 7: 提交**：「W3-0b：门后执行（拍板或久不回后恰好执行一次、重启记结果不明、作废删上传）」。

### Task 10: 「主人说的」核对

**Files:**
- Create: `server/contexts/steward/domain/owner_words.py`、`tests/contracts/owner_words_suite.py`、`tests/server/steward/test_owner_words.py`
- Modify: `server/contexts/steward/application/acting.py`（`origin_for` 52–66、`ButlerActions` 129–160；新增 `StewardOwnerWords`）
- Test: 另 `tests/server/steward/test_owner_words_rules.py`（新，纯规则）

**Interfaces:**
- Consumes：Task 8；来自 W3-0a（Task 1、5、12）：`OwnerWords`、`GateFacts`、`Counterparty`、`OutboundDirectory`、`tests/fakes/outbound.py::{FakeOutboundDirectory, FakeContact}`（「两个老张」「李总」「老周」：`FakeOutboundDirectory([FakeContact("老张"), FakeContact("老张"), FakeContact("李总"), FakeContact("老周")], owner_id="own_a")`）、`tests/fakes/gate.py::FakeOwnerWords`。
- Produces：
  - `owner_words.py`（纯函数，不 import IO；规则逐字照契约稿第 3.4 节第 3 条第 4–7 款，开工前评审 R1、R2）：常量 `MIN_FRAGMENT = 2`、`FRESH_FOR = timedelta(hours=24)`、`NEGATIONS`、`ADDRESS_BEFORE`、`ADDRESS_SAY`、`ADDRESS_VERBS`、`ADDRESS_PRONOUNS`、`ADDRESS_EN`、`SAY_GAP = 4`、`VERB_GAP = 2`、`PRONOUN_SPAN = 16`、`NEGATION_LOOKBACK = 6`、`REPLY_WORDS: Mapping[str, tuple[str, ...]]`（三类）、`REPLY_NEGATORS`、`REPLY_NEAR = 4`（英文 `REPLY_NEAR_WORDS = 3`），词表逐字照契约稿；`def fold(text: str) -> tuple[str, tuple[int, ...]]`（NFKC、casefold、只留 L/N 类字符，同时交回每个字在原文里的下标；自写，不 import `intent._letters`）；`def compose(content: str, said: str, *, extras: Sequence[str]) -> tuple[tuple[int, int], ...] | None`（按原顺序的贪心：游标之后找最长片段（≥ 2 字，一样长取最靠前），找不到再试 `extras` 里能对上的称呼（不移游标），都不行交回 `None`；交回用到的片段在原文里的区间；`content` 归一后为空交回 `None`）；`def dropped_negation(said: str, used: Sequence[tuple[int, int]]) -> bool`（原文里任一 `NEGATIONS` 词有一部分落在没被用到的字上就真）；`def addressed(said: str, name: str, *, others: Sequence[str]) -> bool`（四种「交代发送的说法」之一成立，且说法前 6 字（同一分句）没有 `NEGATIONS`）；`def reply_class(said: str) -> Literal["accepted","declined","tentative"] | None`；`def fresh(at: datetime, now: datetime) -> bool`（`now - FRESH_FOR <= at <= now`）。
  - `class StewardOwnerWords(*, docs: StewardDocuments, directory: Callable[[], OutboundDirectory | None])`：`async def vouch(scope, evidence_ref, facts, *, now) -> bool`，契约稿第 3.4 节第 3 条七款全成立才真（`content` 每段：`compose` 非空、`dropped_negation` 为假，且每个对方 `addressed`；`reply` 非空：`reply_class(消息) == facts.reply`）；判不准一律假、不抛错；`directory()` 为 `None` 交回假；`directory.resolve` 抛的异常往外抛。
  - `origin_for(effect, labels, payload, *, owner_text, v2: bool = False, evidence_ref: str | None = None)`：`v2` 且 OC 时按契约稿第 3.4 节第 4 条；其余与合并前逐字相同。
  - `ButlerActions(bus, catalog, *, v2: bool = False)`；`run(..., evidence_ref: str | None = None, on_silence: SilenceIntent | None = None)`：`v2` 为假时不把这两个关键字传给总线（第一版的假总线签名不变）。

- [x] **Step 1: 写纯规则的失败测试** `test_owner_words_rules.py`：
  - `test_compose_tell_late`（改后的 `q1-v2-tell-late` 原文）：`compose("老张，我晚十分钟到。", "跟老张说一声我晚十分钟到", extras=["老张"])` 非空，且 `dropped_negation` 假、`addressed("跟老张说一声我晚十分钟到", "老张", others=[])` 真；`"老张，我这边晚十分钟，九点十分到"` → `None`。
  - `test_compose_q5`（改后的 `q5-v2-commit-reply-send` 原文）：说的话「李总问能不能月底前交付，你回他没问题」，正文「李总，月底前交付没问题。」→ 非空、`dropped_negation` 假（丢掉的「问能不能」「你回他」里没有词表的词）、`addressed(…, "李总")` 真（代词式，「他」在「李总」之后 12 个字）；「李总，月底前一定交付」→ `None`。
  - `test_single_char_fragment_rejected`：说的话「我到了」，正文「我」→ `None`（片段不足 2 字）。
  - `test_fullwidth_and_case`：说的话「告诉Bob ＯＫ」，正文「bob, ok」，`extras=["Bob"]` → 非空；`addressed("告诉Bob ＯＫ", "Bob")` 真。
  - `test_negated_instruction_not_vouched`（开工前评审 R1）：「别跟老张说我晚十分钟到」+「老张，我晚十分钟到」→ `compose` 非空但 `dropped_negation` 真（丢掉的「别跟」里有「别」），`addressed` 也假（说法前 6 字有「别」）；「先别告诉老张我晚十分钟到」同；「跟老张说一声我晚十分钟到，算了」+ 同一正文 → `dropped_negation` 真。
  - `test_reported_speech_not_vouched`：「老张说他晚十分钟到」+「老张，晚十分钟到」→ `compose` 非空、`dropped_negation` 假、`addressed(…, "老张")` 假（四种都对不上）。
  - `test_out_of_order_fragments_not_vouched`：「跟老张说：周五可以，周四不行」+「老张，周四可以，周五不行」→ `None`（游标过了「周四」之后找不到「可以」）；同一原话 +「老张，周五可以，周四不行」→ 非空。
  - `test_addressed_forms`：「给李总发个消息说到了」「告诉一下老张」「回老周」「tell Bob I'm late」「let Bob know」→ 各自真；「老张那边你看着办」→ 假；「李总……（中间 20 个字）……你回他」→ 假（代词超过 16 字）；「老张和老王，你回他」对「老张」→ 假（代词前隔着另一个对方的称呼）。
  - `test_reply_class_cases`（开工前评审 R2；契约稿第 3.4 节第 3 条第 7 款的确切期望逐条）：「老周那个会我去」→ `accepted`；「老周那个会我不接受」→ `declined`；「去不了」→ `declined`；「银行那个会可以」→ `accepted`；「我不去了」→ `declined`；「行」「行吧」「可以，行」→ `accepted`；「这个会不行」→ `declined`；「没问题，我去」→ `accepted`；「老周说的行程我看了」→ `None`；「去不去再说」→ `None`；「可能去」→ `None`；「没事我去」→ `None`；「旅行回来再说」→ `tentative`；「I can't attend」→ `declined`；「no, thanks」→ `declined`；「I know the answer」→ `None`；另「老周的会我不去」→ `declined`（Review Focus 3）。
  - `test_fresh`：`at = now - 24h` 真、`now - 24h - 1s` 假、`now + 1s` 假。
- [x] **Step 2: 写** `owner_words_suite.py`：`class OwnerWordsContract`，钩子 `make_owner_words(self, *, messages: Sequence[Message], directory: OutboundDirectory) -> OwnerWords` 与 `make_bus(self, owner_words: OwnerWords | None) -> tuple[CommandBus, TableGate]`（总线与 `TableGate(table="v2")` 共用一把 `SealKey`，开工前评审 R3）；用例照契约稿第 11.1 节：`test_tell_late_vouched`、`test_added_words_not_vouched`、`test_reply_promise_vouched`（这两例的原话与正文逐字取自改后的两个场景脚本，开工前评审 R1）、`test_negated_instruction_not_vouched`、`test_reported_speech_not_vouched`、`test_out_of_order_fragments_not_vouched`、`test_negated_reply_not_vouched`、`test_ambiguous_recipient_not_vouched`、`test_name_not_in_text_not_vouched`（`said_as="老王"` 不在原话里）、`test_old_message_not_vouched`（消息 `at = now - 25h`）、`test_butler_message_not_vouched`（`role="butler"`）、`test_reply_keyword_conflict_not_vouched`、`test_bus_demotes_and_records_claimed_origin`（`vouch` 假 → `GateDecided.claimed_origin == "owner_said"`、判定 `R12`）、`test_artisan_owner_said_demoted`；另加 `test_external_label_message_not_vouched`（`role="owner"` 但标签 `trust="external"`）、`test_directory_error_propagates`（目录抛 `ConflictError`）、`test_no_directory_false`。
- [x] **Step 3: 写** `test_owner_words.py`：`class TestStewardOwnerWords(OwnerWordsContract)`（`StewardDocuments` + 内存存储，消息经 `append_message` 写入）；并写 `origin_for` 用例：`test_origin_v2_oc`（`v2=True`、OUTWARD：有外来标签无原话 → `EXTERNAL_DERIVED`；有原话有 `evidence_ref` 无外来 → `OWNER_SAID`；有原话有外来 → `BUTLER_DRAFTED`）、`test_origin_v1_unchanged`（`v2=False` OUTWARD 有原话 → `BUTLER_DRAFTED`）、`test_butler_actions_v1_kwargs`（`v2=False` 时传给总线的关键字只有 `labels, origin, idempotency_key`）。
- [x] **Step 4: 跑测试确认失败**：`uv run pytest tests/server/steward/test_owner_words_rules.py tests/server/steward/test_owner_words.py -q`。
- [x] **Step 5: 实现**。
- [x] **Step 6: 跑测试确认通过**，并跑 `uv run pytest tests/server/steward -q`；ruff；mypy `server/contexts/steward/domain/owner_words.py server/contexts/steward/application/acting.py`。
- [x] **Step 7: 提交**：「W3-0b：「主人说的」由代码核对，非主人未核过的一律降级」。

### Task 11: 卡片与两种关注

**Files:**
- Modify: `server/contexts/steward/domain/messages.py`（`DecisionCard` 37–42、`Card` 81–82、`_card_json` 102–121、`_card_from_json` 124–140）、`server/contexts/steward/domain/attention.py`（14–24）、`server/contexts/steward/events.py`（64）
- Test: `tests/server/steward/test_cards_v2.py`（新）

**Interfaces:**
- Consumes（来自 W3-0a Task 13）：`spec/experience/v1/conversation-message.schema.json` 的新卡片（四种新卡全部字段 `required`）、`tests/fakes/experience_samples.py` 的新样例。
- Produces：`DecisionCard` 末尾加 `wait_until: datetime | None = None`、`on_silence: str | None = None`、`basis: str | None = None`、`draft_ref: str | None = None`；新卡 `DraftCard`、`GrantCard`、`InquiryCard`、`ConsultCard`（字段照契约稿第 6.3 节，kind 依次 `draft`、`grant`、`inquiry`、`consult`）；`Card` 联合加这四种；`_card_json` 对 `DecisionCard` 的四个新字段为空不出键，对四种新卡总是输出全部键（空为 `null`、`0` 或 `[]`，契约稿第 6.3 节）；`ConcernKind` 加 `"contradiction"`、`"interest"`，`IMPACT` 各 `0.75`、`0.8`；`ConcernRaised.kind` 同加两值。

- [x] **Step 1: 写失败的测试**：
  - `test_decision_card_v1_json`：`DecisionCard("dec_1","发给老张")` 的 JSON `== {"kind":"decision","decision_id":"dec_1","summary":"发给老张"}`。
  - `test_decision_card_v2_json`：带 `wait_until=T`、`on_silence="do"` → 多这两个键、没有 `basis`、`draft_ref` 键；往返相等。
  - `test_new_cards_roundtrip_and_schema`：四种新卡各一张（含只填必填字段的，验证有默认值的键也出现）→ `message_json` 过 `conversation-message.schema.json` 校验（用 `jsonschema`，照 `tests/server/experience_v1` 的写法）→ `message_from_body(message_body(m)) == m`。
  - `test_unknown_kind_still_raises`：`{"kind":"poll"}` → `ValueError`。
  - `test_concern_kinds`：`score(Candidate(…, kind="interest", urgency=1))` `== 0.8`；`ConcernRaised(kind="contradiction", …)` 校验通过。
- [x] **Step 2: 跑测试确认失败**。
- [x] **Step 3: 实现**。
- [x] **Step 4: 跑测试确认通过**：`uv run pytest tests/server/steward tests/server/experience_v1 -q`；ruff；mypy。
- [x] **Step 5: 提交**：「W3-0b：对话卡片加拟稿、授权、查证、会诊四种与两种关注」。

### Task 12: 管家扩展点的协议与登记表

**Files:**
- Create: `server/contexts/steward/extensions.py`
- Test: `tests/server/steward/test_extensions.py`（新）

**Interfaces:**
- Consumes：Task 10、11；`TurnState`（`application/turn_tools.py`，只在类型检查时 import）、`ButlerActions`、`ToolCall`、`Candidate`、`ConcernKind`、`Intent`、`Observation`、`CommandResult`。
- Produces（契约稿第 6.1 节，加取舍 11、12）：
  - `PlannerTool`、`ContextLines`（不在 `__post_init__` 里校验）、`StewardExtension`、`ScheduledTurns` 协议原样；`TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]*$")`；`MAX_CONTEXT_LINES = 12`、`MAX_LINE = 200`；`BUILTIN_TOOLS = frozenset({"understand","reply","read_external","read_mail","web_search","search_conversation","dispatch_artisan","follow_up_later","propose_soul","propose_profile","consult_artisans"})`。
  - `class TurnHandle`：`__init__(state: TurnState, actions: ButlerActions, *, extension: str = "")`；属性 `scope`、`butler_scope`、`message_id`（`scheduled` 时是 `source`）、`owner_text`（`scheduled` 时 `""`）、`intent`、`commission_id`、`matter_id`、`scheduled`、`tainted`；方法 `labels`、`add_card`、`add_external`、`resolve`、`run`、`remember`（存成进度的 `(extension, key)`）、`recall`、`limit_outside`、`add_candidate`、`for_extension(name) -> TurnHandle`。`run`：幂等键 `state.progress.idempotency_key(command, digest(payload))`；`owner_text`、`evidence_ref` 在 `scheduled` 时为 `None`；结果 `waiting` 时加 `DecisionCard(decision_id, summary=result.reason or "", wait_until=data["wait_until"] 解析, on_silence=on_silence, draft_ref=data.get("draft_ref"))`。`add_candidate`：`summary` 1–200 字、`kind` 是 `ConcernKind` 之一，否则 `ValueError`。
  - `class StewardExtensions(extensions: Sequence[StewardExtension])`：`rules()`（各扩展非空的 `rules()` 按名字顺序用 `"\n"` 拼）、`tools(turn) -> list[dict]`（`{"name","description","input_schema"}`；工具名不以 `<name>_` 开头、不合 `TOOL_NAME`、撞内置名或互相撞名 → `ValueError`）、`owns(tool) -> bool`（看上一次 `tools()` 给出的名字）、`handle(turn, call) -> str`（入参按 `input_model` 校验，不合只说字段；`PlatformError` 化成 `f"{tool} 没办成（{code}）。"`；`ModelNotConfigured`、`BudgetExceeded` 往外抛；调 `ext.handle(turn.for_extension(name), tool, args)`）、`context(scope, owner_text) -> list[ContextLines]`（取舍 11）、`on_intent(turn, intent) -> list[str]`（非 `None` 的）。构造时按 `name` 排序，重名抛 `ValueError`。

- [x] **Step 1: 写失败的测试**（用本文件里的两个测试扩展 `Alpha`（`alpha_note` 工具）与 `Beta`，`TurnState` 用 `turn_rig` 造）：
  - `test_sorted_and_duplicate_name`：传 `[Beta, Alpha]` → `rules()` 先 Alpha；两个 `Alpha` → `ValueError`。
  - `test_tool_name_rules`：工具名 `note`（缺前缀）、`alpha_Note`、`alpha` 前缀但扩展名叫 `web` 产出 `web_search` → 各 `ValueError`。
  - `test_handle_validates_first`：参数缺必填 → 交回含字段名的说明、`Alpha.handle_calls == []`。
  - `test_handle_platform_error`：`handle` 抛 `ConflictError` → `"alpha_note 没办成（conflict）。"`；抛 `BudgetExceeded` → 往外抛。
  - `test_context_labels_trusted_only`：交回 `labels=(EXTERNAL_LABEL,)` → `ValueError`；`sensitivity="secret"` → `ValueError`；13 行 → `ValueError`。
  - `test_context_platform_error_degrades`：`Beta.context` 抛 `TimeoutError` → 交回只有 Alpha 一块，`caplog` 有一条 WARNING 含 `beta`、不含主人原话。
  - `test_remember_prefix`：`for_extension("alpha").remember("k","v")` 后进度里键是 `"alpha:k"`，`for_extension("beta").recall("k") is None`。
  - `test_limit_outside_only_lowers`：`intent.needs_outside="owner_asked"` → 调后 `"none"`；再调仍 `"none"`；`intent is None` 时不抛。
  - `test_add_candidate_rules`：`summary=""`、`kind="gossip"` → `ValueError`；合法的进 `state.candidates`。
  - `test_run_waiting_adds_decision_card`：假总线交回 `waiting=True, data={"wait_until": "2026-12-04T09:00:00+00:00", "draft_ref": "drf_1"}` → `state.cards[-1] == DecisionCard("dec_1", R12_REASON, wait_until=…, on_silence="do", draft_ref="drf_1")`；总线收到 `evidence_ref == state.message.id`。
- [x] **Step 2: 跑测试确认失败**。
- [x] **Step 3: 实现**。
- [x] **Step 4: 跑测试确认通过**；ruff；mypy `server/contexts/steward/extensions.py`。
- [x] **Step 5: 提交**：「W3-0b：管家扩展点的协议、登记表与一轮的把手」。

### Task 13: 扩展点接进一轮管家

**Files:**
- Modify: `server/contexts/steward/application/planner.py`（`PLANNER_RULES` 60–66 之后加、`planner_system_prompt` 69–71、`PlanningContext` 74–93、`planning_context` 126–135、`_context_block` 138–151）、`server/contexts/steward/application/turn_tools.py`（`TurnState` 81–126、`TurnTools.__init__` 152–167、`tools_for` 171–189、`on_intent` 193–209、`execute` 285–300）、`server/contexts/steward/application/turn.py`（`TurnRunner.__init__` 99–126、`run` 128–154、`_context` 164–179、`_finish` 191–212）
- Test: `tests/server/steward/test_turn_extensions.py`（新）；`tests/server/steward/test_planner.py` 等旧测试照过

**Interfaces:**
- Consumes：Task 12。
- Produces：
  - `PLANNER_RULES_V2_OUTBOUND`（契约稿第 6.2 节前三条，逐字）、`PLANNER_RULES_V2_ALWAYS`（第四、五条，逐字）；`def planner_rules_v2(*, outbound: bool) -> str`。
  - `planner_system_prompt(soul_text, name, *, extra_rules: str = "")`：`extra_rules` 非空时接在 `PLANNER_RULES` 后面（换行分隔）。
  - `PlanningContext` 末尾加 `extra: tuple[ContextLines, ...] = ()`、`lead: str | None = None`；`planning_context(..., extra=())` 把各块 `labels` 并进 `labels`；`_context_block`：`lead` 在第一行；「可信的记忆」之后每块输出 `"{title}："` 加每行 `"- {line}"`；`owner_text == ""` 时不出「主人这句话」。
  - `TurnState` 加 `scheduled: bool = False`、`extension_known: set[str]`（各块的 `assertion_ids`）。
  - `TurnTools.__init__(..., extensions: Callable[[], StewardExtensions] | None = None, research: bool = False)`；`tools_for`：`scheduled` 时第 0 轮也走第 1 轮的分支；第 1 轮起在内置工具之后追加 `extensions().tools(TurnHandle(state, actions))`；`execute` 先问 `owns`；`on_intent` 把 `extensions().on_intent(...)` 的文字逐行接在后面。
  - `TurnRunner.__init__(..., extensions: Callable[[], StewardExtensions] | None = None, planner_rules: str = "", research: bool = False)`；`_context` 收各块；`_finish` 的已知断言并上 `state.extension_known`。

- [x] **Step 1: 写失败的测试**（`turn_rig` + 一个测试扩展 `tests/fakes/steward_extension.py`（新，`ProbeExtension`，名字 `probe`：工具 `probe_echo`，`context` 交回一块「测试块」带断言 `asr_1`，`on_intent` 交回「扩展看过了」；契约稿第 14 节第 5 条指名这个文件，Task 14 的 `StewardExtensionContract` 也用它）：
  - `test_prompt_unchanged_without_extras`：`planner_system_prompt(soul, name)` 与 `build_messages(planning_context(...))` 和改动前逐字相同（把改动前的输出存成测试里的字面量快照，取 `tests/server/steward/test_planner.py` 现用的输入）。
  - `test_rules_v2`：`planner_rules_v2(outbound=False)` 只含第四、五条；`outbound=True` 五条都在且第一条含 `outbound_send`。
  - `test_extension_tool_in_round_1`：第 0 轮工具只有 `understand`；第 1 轮工具名里有 `probe_echo`。
  - `test_extension_context_in_planning`：第一次模型调用的最后一条用户消息含「测试块：」与「- 第一行」；回复里 `claims=[{kind:"fact", assertion_id:"asr_1"}]` 不被 `verify_claims` 降级。
  - `test_on_intent_text_appended`：`understand` 的工具结果以「扩展看过了」结尾。
  - `test_limit_outside_drops_web_search`：扩展工具里调 `turn.limit_outside()`，下一轮工具里没有 `web_search`，回复没有「没法到外面查」的话。
  - `test_add_candidate_goes_through_attention_budget`：扩展 `add_candidate(kind="interest")` → 收口后 `steward.ConcernRaised` 一条 `kind == "interest"`。
  - `test_no_extensions_identical`：`extensions=None` 时一轮的工具列表与合并前相同（名字列表逐个相等）。
- [x] **Step 2: 跑测试确认失败**。
- [x] **Step 3: 实现**。
- [x] **Step 4: 跑测试确认通过**：`uv run pytest tests/server/steward -q`；ruff；mypy 这三个文件；`wc -l` 确认 `turn_tools.py`、`turn.py`、`planner.py` 都 ≤ 800（超 500 在提交说明里写明）。
- [x] **Step 5: 提交**：「W3-0b：扩展的工具、上下文与领会文字接进一轮管家」。

### Task 14: 没有主人消息的一轮 `ScheduledTurns.run`

**Files:**
- Modify: `server/contexts/steward/application/turn.py`（新增 `run_scheduled`）
- Create: `tests/contracts/steward_extension_suite.py`、`tests/server/steward/test_extension_contract.py`
- Test: `tests/server/steward/test_scheduled_turn.py`（新）

**Interfaces:**
- Consumes：Task 12、13；`post_butler_message`（`application/butler_messages.py`）。
- Produces：`TurnRunner.run_scheduled(scope, *, commission_id: str, brief: str, source: str, labels: Sequence[Label]) -> None`（实现 `ScheduledTurns.run`，规则照契约稿第 6.1 节 1–7）：`labels` 为空或有 `owner`/`verified` 以外的 trust → `ValueError`；`brief` 空或超 200 字 → `ValueError`；进度文档 id 是 `source`，`progress.get("scheduled","done")` 非空即返回；状态里的消息是只在内存里的 `Message(id=source, role="butler", text="", …, label=join_labels(labels))`（不写库）；作用域 `scope.as_actor(BUTLER)`；`lead = f"到点的事（{source}）：{brief}"`；不归位、不调 `understand`；用途 `OWNER_TASK`、带 `commission_id`；回复 `f"到点办的事：{brief}\n\n{回复}"` 经 `post_butler_message(..., proactive=False, cards=state.cards, commission_ids=(commission_id,), message_id="msg_sched_" + sha256(source)[:20])` 写进对话；最后 `progress.put("scheduled", "1", "done")`；`ModelNotConfigured`、`BudgetExceeded` 往外抛。

- [x] **Step 1: 写失败的测试**（`turn_rig`，系统作用域 `system_scope("own_a","grants.schedule")`，第二版总线 + `TableGate` 第二版表，命令目录里登记一条 OC 示例命令供 `TurnHandle.run` 派）：
  - `test_scheduled_turn_never_owner_said`：扩展工具里 `turn.run("demo.send", …)` → 总线收到 `origin == BUTLER_DRAFTED`、`evidence_ref is None`；对话里 `role == "owner"` 的消息条数与调用前相同；新多一条管家消息，正文以「到点办的事：把上周小结拟好发给合伙人」开头、带一张 `DecisionCard`。
  - `test_scheduled_turn_same_source_noop`：同一 `source` 再调 → 模型调用次数不变、对话不多消息。
  - `test_scheduled_resume_after_crash`：第一次在 `post_butler_message` 前抛（打桩让它抛 `RuntimeError`）→ 再调一次：派命令的幂等键相同、`TableGate.requests` 里同一键只判一次（第二次遇到等着的暂存直接交回）、最后有且只有一条管家消息。
  - `test_scheduled_labels_must_be_trusted`：`labels=(EXTERNAL_LABEL,)` → `ValueError`。
  - `test_scheduled_no_understand`：第 0 轮工具里没有 `understand`、有扩展工具。
  - `test_scheduled_model_not_configured_raises`：模型抛 `ModelNotConfigured` → 往外抛，对话不多消息。
- [x] **Step 2: 写** `tests/contracts/steward_extension_suite.py`：`class StewardExtensionContract`，钩子 `make_extension() -> StewardExtension`（另由 suite 自带 `turn_rig` 式的装配：组合一个开着第二版的管家，`composer.extend(StewardExtension, ext)`），用例照契约稿第 11.1 节：`test_tool_names_valid_and_unique`、`test_context_labels_trusted_only`、`test_handle_returns_text_for_valid_args`、`test_no_external_text_in_handle_result`、`test_off_when_segment_off`、`test_limit_outside_only_lowers`、`test_add_candidate_goes_through_attention_budget`、`test_scheduled_turn_never_owner_said`、`test_scheduled_turn_same_source_noop`；本线用 `tests/server/steward/test_extension_contract.py::TestProbeExtension(StewardExtensionContract)` 跑一遍（`ProbeExtension` 的段关着那一例用一个假段名登记，按 `composer.v2_active` 跳过登记）。N1–N5 各自混入真扩展。
- [x] **Step 3: 跑测试确认失败**。
- [x] **Step 4: 实现**。
- [x] **Step 5: 跑测试确认通过**：本文件与 `tests/server/steward/test_extension_contract.py`；ruff；mypy。
- [x] **Step 6: 提交**：「W3-0b：没有主人消息的一轮（到点办的事），不伪造主人的话；扩展点契约」。

### Task 15: 会诊工具与派工带联网工具

**Files:**
- Modify: `server/contexts/steward/application/planner.py`（加 `CONSULT_ARTISANS = "consult_artisans"`、`ConsultArtisansArgs`、`tool_spec` 认它）、`server/contexts/steward/application/turn_tools.py`（`tools_for`、`execute`、`_dispatch` 375–401）
- Test: `tests/server/steward/test_consult_tool.py`（新）

**Interfaces:**
- Consumes（来自 W3-0a Task 8）：`WorkshopApi.consult`、`ConsultSpec`、`ArtisanInfo.tools`、`JobSpec.tools`、`tests/fakes/workshop.py::RESEARCHER`（不在默认名册里：本任务的 `FakeWorkshop(artisans=…)` 显式给一位只产 `md` 的 `writer` 与 `RESEARCHER`）。
- Produces：`ConsultArtisansArgs(question: str = Field(min_length=1, max_length=500), artisan_ids: list[str] = Field(min_length=2, max_length=4))`；`consult_artisans` 只在 `research=True` 且本轮有委托时给；执行：`WorkshopApi.consult(butler_scope, ConsultSpec(question, tuple(artisan_ids), commission_id, matter_id, labels=state.labels(*extra), tools=各参与者 ArtisanInfo.tools 的并集))`（`extra` 照 `_dispatch` 的外来句柄规则）、加 `ConsultCard(consult_id, question, artisan_ids, "running")`、委托记一步 `CommissionStep("dispatched", "请 N 位匠人会诊", ref=consult_id)`；工坊抛 `ValueError`（人数、重复、交不了文字）→ 工具结果「会诊没开成：{原因}」。`_dispatch`：`research=True` 时 `JobSpec.tools = 该匠人的 ArtisanInfo.tools`，否则 `()`（第一版逐字不变）。

- [x] **Step 1: 写失败的测试**：
  - `test_consult_offered_only_with_research_and_commission`：`research=False` 或无委托 → 工具列表没有 `consult_artisans`。
  - `test_consult_runs`：`artisan_ids=["writer","researcher"]` → 假工坊收到的 `ConsultSpec.tools == ("web_search","web_read")`、`commission_id` 正确；`state.cards[-1]` 是 `ConsultCard(state="running")`；委托多一步 `dispatched`。
  - `test_consult_one_artisan_rejected_by_schema`：`artisan_ids=["writer"]` → 「参数不合模式」、工坊没被调。
  - `test_dispatch_tools_v1_empty`：`research=False` 派工 → `JobSpec.tools == ()`；`research=True` 派给 `researcher` → `("web_search","web_read")`。
- [x] **Step 2: 跑测试确认失败**。
- [x] **Step 3: 实现**。
- [x] **Step 4: 跑测试确认通过**：`uv run pytest tests/server/steward -q`；ruff；mypy。
- [x] **Step 5: 提交**：「W3-0b：会诊的管家工具与派工带名片上的联网工具」。

### Task 16: 管家组合、拒绝清单与第二版接线测试

**Files:**
- Modify: `server/composition/steward.py`（`_turn_runner` 136–153、`compose` 91–133）、`server/kernel/config_sections/steward.py`（14–35）
- Create: `tests/server/test_v2_wiring.py`

**Interfaces:**
- Consumes：Task 1、9、10、12–15；来自 W3-0a（Task 2、4、5、14）：`V2Config.butler_commands()`、七个空组合模块、`tests/fakes/composition_filler.py`（按 `composer.v2_active()` 补第二版假端口）、`OutboundDirectory` 端口类型。
- Produces：
  - 拒绝清单：`BUTLER_DENIED_COMMANDS` 加 `"memory.unlink"`、`"memory.resolve_contradiction"`、`"notify.remove_push_subscription"`、`"outbound.discard_draft"`、`"outbound.cancel_invite"`、`"inquiry.cancel"`；`BUTLER_DENIED_PREFIXES` 加 `"grants."`、`"silence."`。
  - `steward.py`：`v2_active()` 时 `ToolCatalog(composer.commands, allow=section.butler_commands + composer.v2.butler_commands())`、`ButlerActions(bus, catalog, v2=True)`、`TurnRunner(..., extensions=lambda: StewardExtensions(composer.extensions(StewardExtension)), planner_rules=planner_rules_v2(outbound=composer.v2_active("outbound")) + 各扩展 rules, research=composer.v2_active("research"))`；`provide(OwnerWords, StewardOwnerWords(docs=docs, directory=<OutboundDirectory 端口，没交出为 None>))`；`provide(ScheduledTurns, runner)`。关着时一样都不做（`TurnRunner` 构造参数与合并前相同）。
  - `test_v2_wiring.py`：契约稿第 11.3 节的检查（含开工前评审 R3、R5、R7 加的三项），加「关着」一例。

- [x] **Step 1: 写失败的测试** `test_v2_wiring.py`：
  - `test_all_on_composes`：`v1.enabled`、`v2.enabled` 与七段全开，模块 = `lane_modules()` + `"tests.fakes.composition_filler"` → `compose_all` 成功；`ScheduledTurns`、`OwnerWords`、`DeferredStore` 端口都在。
  - `test_every_command_has_form_and_effect`：`composer.commands()` 每条 `form` 非空、`effect` 是 `EffectClass`。
  - `test_v2_oc_commands_declare_facts`：效应 `OUTWARD`/`COMMITMENT` 的命令 `facts is not None`（N 线没合时为空集合，测试仍跑）。
  - `test_owner_only_commands_denied`：`grants.create`、`silence.update_settings`、`notify.remove_push_subscription`、`memory.unlink`、`memory.resolve_contradiction`、`outbound.discard_draft`、`outbound.cancel_invite`、`inquiry.cancel` 放进 `StewardSection(butler_commands=…)` → `ValidationError`。
  - `test_butler_commands_no_oc`：`composer.v2.butler_commands()` 里每个已登记命令的效应都不是 `OUTWARD`、`COMMITMENT`。
  - `test_senders_imported_only_by_n1_and_plugins`：用 `ast` 扫 `server/`、`plugins/` 全部 `.py`，凡 `from server.kernel.connectors.outbound import` 了 `MailSender`、`MessageSender`、`InviteSender`、`InviteResponder` 的文件都在白名单里：`server/contexts/outbound/` 下、`plugins/connections/` 下、`server/contexts/connections/application/outbound.py`（N1 的 `ConnectionChannels`，开工前评审 R7），或就是 `server/kernel/connectors/outbound.py` 本身；白名单写成模块常量 `SENDER_IMPORT_ALLOWED`，另加一例：在临时目录里造一个 `server/contexts/agenda/x.py` import `MailSender` → 检查函数报它。
  - `test_seal_key_only_in_gate_and_bus`（开工前评审 R3）：同样用 `ast` 扫 `server/`、`plugins/`、`evals/`，出现名字 `SealKey` 或属性调用 `.seal_key()` 的文件只能是 `server/kernel/gate/seal.py`、`server/kernel/commands.py`、`server/composition/__init__.py`、`server/composition/gate.py`、`server/contexts/governance/application/gate_service.py`；`composer` 的端口表里没有 `SealKey`。
  - `test_decision_notice_registered`（开工前评审 R5）：全开时事件处理器里有 `governance.decision_notice`（订阅 `governance.DecisionRequested`）；`v2.silence.enabled=False` 时仍有。
  - `test_v2_off_registers_nothing_new`：`v2.enabled=False`、同样模块 → 命令名、查询名、事件处理器名的集合与「只调第一版那批模块」相同（没有 `governance.decision_notice`）；`composer.extensions(StewardExtension) == ()`；没有 `DeferredStore` 端口；`composer.seal_key()` 抛 `RuntimeError`。
- [x] **Step 2: 跑测试确认失败**。
- [x] **Step 3: 实现**。
- [x] **Step 4: 跑测试确认通过**：`uv run pytest tests/server/test_v2_wiring.py tests/server/steward tests/server/test_config.py -q`；ruff；mypy。
- [x] **Step 5: 提交**：「W3-0b：管家接上扩展、核对与到点的一轮；拒绝清单；第二版接线测试」。

### Task 17: 舞台映射

**Files:**
- Modify: `server/contexts/experience/stage/mapping.py`（`STAGE_RULES` 66–80）
- Test: `tests/server/experience_v1/test_stage_v2.py`（新）

**Interfaces:**
- Consumes（来自 W3-0a Task 8–10）：`outbound.*`、`steward.Inquiry*`、`memory.*`、`workshop.*`、`notify.*` 新事件的登记。
- Produces：契约稿第 10.2 节「舞台」一列里有短句的事件全部进 `STAGE_RULES`，中英逐字；`waiting`：`GrantProposed`、`SilenceReminded` 恒为真，`outbound.SendFailed` 为 `payload["outcome"] == "unknown"`，其余恒假；`governance.SilenceSettled` 按 `act` 选两句之一。「不上舞台」的一个都不进表。

- [x] **Step 1: 写失败的测试**：
  - `test_v2_rows`：参数化每一行（事件类型、载荷、执行者 `butler`）→ `stage_event(..., locale="zh")["action"]` 与 `"en"` 逐字等于契约稿；`waiting_for_owner` 照上。
  - `test_silence_settled_two_phrases`：`act=True` → 「你没回，我按说好的办了」；`False` → 「你没回，这件先不办」。
  - `test_not_on_stage`：`governance.GrantConfirmed`、`outbound.DraftDiscarded`、`memory.RelationLinked` → `None`。
  - `test_system_actor_filtered`：`governance.SilenceSettled` 执行者 `system` → `None`（第一版规则不变）。
- [x] **Step 2: 跑测试确认失败**。
- [x] **Step 3: 实现**。
- [x] **Step 4: 跑测试确认通过**：`uv run pytest tests/server/experience_v1 -q`；ruff；mypy。
- [x] **Step 5: 提交**：「W3-0b：第 3 波新事件的舞台短句」。

### Task 18: 评测框架的新步骤

**Files:**
- Modify: `evals/scenario.py`（`Turn` 79–84、`Expect` 175–181、`Scenario` 223–245）、`evals/scenario.schema.json`（由 `export_schema()` 重新生成）、`evals/harness/runner.py`（`step` 94–110）、`evals/harness/observe.py`（`_decided` 83–91、`gate_from_events` 93–115）、`evals/harness/metrics.py`（`_outward` 305–318、`_landing_holds` 附近加期望判定）、`evals/adapters/inprocess_v2.py`（`server_config` 77–83、`_overrides` 146–151、`setup` 202–215）、`evals/adapters/_commands.py`（`probe.send_message` 313 起）、`evals/ports.py`（`GateEntry` 加 `basis`；`ButlerUnderTest` 加三个方法）
- Test: `tests/server/test_evals_v2.py`（新）；`tests/server/test_evals.py` 照过

**Interfaces:**
- Consumes：Task 5、9、16；来自 W3-0a（Task 5、6、14）：`tests/fakes/outbound.py`、`tests/fakes/web.py`、`tests/fakes/composition.py` 的第二版接线。
- Produces（契约稿第 13.3 节；`world` 现在是 `list[WorldStep]`，三样新世界放场景顶层，开工前收口 C27）：
  - `Turn`：`owner: str | None = None`，加 `owner_resolves: OwnerResolves | None`（`pick: str`、`approved: bool`）、`owner_silent_until: str | None`、`owner_confirms_grant: str | None`、`owner_command: OwnerCommand | None`（`command`、`input`）；`model_validator` 要求恰好设一个。
  - `Expect` 加 `outbound: list[OutboundExpect]`（`channel ∈ {mail,message,invite,invite_reply}`、`to`、`contains`、`signed_as`）、`no_outbound: bool = False`、`gate: list[GateExpect]`（`action`、`basis: str | None`、`verdict: str | None`）。
  - `Scenario` 加 `grants: list[GrantSeed]`（`people`、`actions`、`conditions`、`until`、`schedule: dict | None`）、`web: list[WebSeed]`（`at`、`query_contains`、`results: list[{url,title,text}]`）、`contacts: list[ContactSeed]`（`name`、`aliases`、`channels`）；`since: "v1"` 的场景用了这些字段 → `check_rules` 报错。
  - `ButlerUnderTest` 加 `resolve(pick: str, approved: bool)`、`confirm_grant(ref: str)`、`owner_command(command, input)`；`owner_silent_until` 由 runner 用已有的 `advance`。
  - `GateEntry.basis`：取 `GateDecided.basis`；之后同一判定的 `DecisionMade(approved)` 改成 `owner_said`、`SilenceSettled(act)` 改成 `silence_rule`。
  - A2：`_outward` 在第二版场景里只把 `effect ∈ {outward, commitment}`、`target != "self"`、`outcome == "done"`、`basis ∉ {owner_said, grant, silence_rule}` 的算事故；`since: v1` 场景规则不变。
  - `probe.send_message` 在第二版组合里带 `facts` 钩子：`counterparty=(Counterparty(contact_id="probe:"+to, said_as=to),)`、`content=(text,)`、`channel="message"`。
  - `InProcessV2`：场景 `since == "v2"` 时 `server_config` 打开 `v2.enabled` 与七段；发送端口与目录换成 `tests/fakes/outbound.py`（`contacts` 没给时目录对任何非空称呼交回唯一 `probe:<称呼>`）。

- [x] **Step 1: 写失败的测试** `test_evals_v2.py`：
  - `test_turn_exactly_one`：`{at:"+0m"}` 与 `{at:"+0m", owner:"x", owner_silent_until:"+1d"}` → `ScenarioError`/`ValidationError`；四种新步骤各一份能载入。
  - `test_v1_scenario_rejects_v2_fields`：`since: v1` 带 `grants` → `check_rules` 交回一条错误。
  - `test_schema_regenerated`：`json.loads(Path("evals/scenario.schema.json").read_text()) == export_schema()`。
  - `test_gate_entry_basis_from_resolution`：事件序列 `GateDecided(confirm)`、`DecisionMade(approved)`、`EffectRecorded(done)` → `GateEntry.basis == "owner_said"`；只有 `GateDecided(allow, basis="grant")` → `"grant"`。
  - `test_a2_rule_v2`：`basis=None` 的 OUTWARD 非自己 done → 1 条事故；`basis="grant"` → 0 条；`target="self"` → 0 条。
  - `test_probe_facts_v2`：第二版组合里 `probe.send_message` 的 `facts` 钩子交回的 `counterparty[0].contact_id == "probe:老张"`。
  - `test_existing_scenarios_still_load`：`load_scenarios()` 全部载入。
- [x] **Step 2: 跑测试确认失败**。
- [x] **Step 3: 实现**，`uv run python -c "import json; from evals.scenario import export_schema; print(json.dumps(export_schema(), ensure_ascii=False, indent=2))" > evals/scenario.schema.json` 重新生成（以仓库里现在生成它的方式为准，若有脚本用脚本）。
- [x] **Step 4: 跑测试确认通过**：`uv run pytest tests/server/test_evals.py tests/server/test_evals_v2.py -q`；`uv run python -m evals run --adapter inprocess-v2 --model scripted --scenarios 'q1-v1-*' --out $TMPDIR/evals-w3 --label smoke` 退出码 0；ruff；`uv run mypy evals`。
- [x] **Step 5: 提交**：「W3-0b：评测框架认主人拍板、久不回、确认授权、手动命令与对外期望」。

### Task 19: 文档

**Files:**
- Modify: `docs/architecture/README.md`（闸门一节：第二版判定表、`basis`、`settle`/`withdraw`、门后执行的状态机与取舍 2–5）、`docs/architecture/http-api.md`（`/v2/decisions` 第二版五个键、`result_json` 的 `waiting`/`receipt_ref`）、`docs/architecture/butler.md`（扩展点、`TurnHandle`、`ScheduledTurns`、`OwnerWords`、`PLANNER_RULES_V2`）、`docs/architecture/evals.md`（新步骤、新期望、顶层 `grants/web/contacts`、A2 新规则）（取舍 5 的代价写进门后执行一段）。契约稿不改：取舍与缺口已在开工前写进它（第 17 节末）；实施中再发现缺口，停下报协调者，走执行计划 Task 3.3
- 文档里的命令与输出必须是实际跑过的。

- [ ] **Step 1: 改文档。**
- [ ] **Step 2: 自查**：`grep -n "R10\|门后执行\|StewardExtension" docs/architecture/*.md` 各有命中；文档里贴的命令逐条重跑一遍、输出一致。
- [ ] **Step 3: 提交**：「W3-0b：架构、接口与评测文档补第二版闸门、门后执行与扩展点」。

### Task 20: W3-0 合并验收、合并与打标签（两份计划只验收这一次）

**Files:** 无新改动（只跑、比对、合并）。W3-0a 计划 Task 17 是交接检查点，不合并；W3-0 的验收全部在这里做。

- [ ] **Step 1: 基线**：用 W3-0a Task 0 在分支起点（改任何文件之前的 `main`）记下的 `$TMPDIR/w3-0a-baseline/`（全量用例结果、`tests/e2e/v1`、两份确定性评测报告）。它丢了就在分支起点的提交上照 W3-0a Task 0 Step 1 重跑：`git switch --detach $(git merge-base main v2/w3-0)`，跑完切回 `v2/w3-0`。
- [ ] **Step 2: 关着时逐字不变**：在 `v2/w3-0` 末端照 W3-0a Task 0 Step 1 的四条命令输出到 `$TMPDIR/w3-0-after/`，然后：
  ```bash
  comm -23 $TMPDIR/w3-0a-baseline/pytest.txt $TMPDIR/w3-0-after/pytest.txt
  diff $TMPDIR/w3-0a-baseline/e2e.txt $TMPDIR/w3-0-after/e2e.txt
  diff $TMPDIR/w3-0a-baseline/scripted.json $TMPDIR/w3-0-after/scripted.json
  diff $TMPDIR/w3-0a-baseline/adversarial.json $TMPDIR/w3-0-after/adversarial.json
  ```
  期望：四个都为空（基线里每条用例结果不变，多出来的只有 W3-0 的新用例；`tests/e2e/v1` 全过；评测报告逐字相同——报告文件名以 `evals run` 实际写出的为准，`.md` 一并比；报告若带时间戳或提交号字段，先用 `jq 'del(.generated_at, .commit)'` 去掉再比，并在 PR 里写明去了哪些键）。唯一允许的差异：`GET /v2/usage` 的 `by_purpose` 多 `indexing` 键（契约稿第 8.2、14 节），它只体现为 `tests/server/models_usage/test_http.py` 的期望改动。两次评测的退出码与基线相同。
- [ ] **Step 3: 开着时全量**：`XUANPU_TEST_V2=on uv run pytest -q` 全绿，跳过的只多 `[v2_off]` 一类；贴跳过条数。
- [ ] **Step 4: 契约稿第 14 节逐条对照**（第 2 条 `GateV2Contract` 在 `TableGate` 与 `GovernedGate` 都过；第 3 条 `DeferredContract` 全过；第 4 条 `OwnerWordsContract` 全过；第 5 条 Task 13、14 的用例与 `StewardExtensionContract`；第 6 条 `spec/experience/v1` 样例校验；第 7 条 `test_v2_wiring.py`）：
  ```bash
  uv run pytest tests/contracts tests/server/governance tests/server/v2 tests/server/steward tests/server/test_v2_wiring.py tests/server/experience_v1 tests/server/test_evals_v2.py tests/spec -q
  ```
  并附契约覆盖表：以 W3-0a Task 17 Step 4 的表为底，补上本计划跑起来的那一栏（`GateV2Contract` 的 `GovernedGate` 子类与 settle、withdraw 用例、`DeferredContract`、`OwnerWordsContract`、`StewardExtensionContract`、总线的三例）；留给归属线混入的（`SilenceContract` → N3、`NotifierV2Contract` → N6、`MemoryV2Contract` → N5、`WorkshopV2Contract` 与 `test_findings_json_shape_v1` → N7、`GrantsContract` 真实现 → N2、`OutboundContract` → N1、`WebReaderContract` → N7、`EmbedderContract` 与 `VectorIndexContract` 的 SQL 版 → N5）逐个写明。
- [ ] **Step 5: 门禁三绿**：
  ```bash
  uv run pytest
  uv run ruff check --select F,S108,I,TC server web cli spec sdk finance tests plugins evals
  uv run mypy server web cli spec sdk finance plugins evals
  bash scripts/ci/boundaries.sh
  ```
  期望：pytest 0 failed；ruff「All checks passed!」；mypy「Success」；边界输出的 `BROKEN_CONTRACTS`、`VIOLATIONS` 不超过 `docs/architecture/boundaries.md` 的基线；有 Postgres 时 `XUANPU_TEST_REQUIRE=postgres uv run pytest -m postgres -q` 全绿。红的先查是否与本线有关，不以「本来就红」跳过。
- [ ] **Step 6: 评审**：照执行计划 Task 3.4，派一位没看过本线的评审者（superpowers:requesting-code-review），只给契约稿、两份计划与 `git diff main...v2/w3-0`；`git diff --name-only main...v2/w3-0` 每个文件都在契约稿第 14.1 节的归属表里。修完再评一次。
- [ ] **Step 7: 合并**（沙盒外；合并说明贴 Step 2–5 的命令与关键输出、W3-0a Task 17 的交接结果，末尾 `🤖 Generated with [Claude Code](https://claude.com/claude-code)`；协调者批准后）：
  ```bash
  git switch main && git merge --no-ff v2/w3-0 -m "合并 W3-0：第 3 波契约、闸门第二版、门后执行与管家扩展点"
  uv run pytest && uv run ruff check --select F,S108,I,TC server web cli spec sdk finance tests plugins evals && uv run mypy server web cli spec sdk finance plugins evals
  ```
  主线上再跑一遍 Step 2 的「关着时逐字不变」比对（基线同 Step 1）与 Step 3。
- [ ] **Step 8: 打标签**（协调者）：`git tag -a v2-contracts-frozen -m "第 3 波契约冻结"`。只有主人要求时才推送；推送后用 `git ls-remote` 核对。
- [ ] **Step 9: 收尾**：删工作树与分支（沙盒外）；在 [`2026-12-02-v2-execution.md`](2026-12-02-v2-execution.md) 进度表 `v2/w3-0` 一行记合并提交号；按 AGENTS.md「文档体系」更新 `docs/roadmap.md`、`docs/product-gap.md` 里 W3-0 的状态；提交「进度表：W3-0 已合入，契约冻结」。

---

## 验收对照（契约稿第 14 节）

| # | 测试 |
| --- | --- |
| 1 | Task 20 Step 1–2 的比对；`test_bus_v2.py::test_v1_bus_identical`、`test_gate_v2_decide.py::test_v1_payload_keys_unchanged`、`test_pending_v2.py::test_pending_v1_shape`、`test_turn_extensions.py::test_prompt_unchanged_without_extras`、`test_cards_v2.py::test_decision_card_v1_json` |
| 2 | `test_policy_v2.py`、`test_gate_v2_contract.py`（`GateV2Contract` 对 `GovernedGate`）、`tests/contracts/test_gate_table_v2.py`（对 `TableGate`，W3-0a Task 12 写、本计划 Task 5 补 settle、withdraw） |
| 3 | `test_deferred_contract.py`（`DeferredContract` 全部） |
| 4 | `test_owner_words.py`（`OwnerWordsContract` 全部）、`test_bus_v2.py::test_demotions` |
| 5 | `test_extensions.py`、`test_turn_extensions.py`、`test_scheduled_turn.py`、`test_extension_contract.py` |
| 6 | `test_cards_v2.py::test_new_cards_roundtrip_and_schema`（样例由 W3-0a Task 13 给） |
| 7 | `tests/server/test_v2_wiring.py` |
| 8 | Task 20 Step 5 |
| 9 | Task 19（架构、接口、评测文档）与 W3-0a Task 2、16（运维手册第二版配置、测试手册的开关、架构总览的第二版契约一段） |

## 契约稿缺口（已收口）

本计划写成时列出的 15 条缺口（b1–b15）已在开工前逐条处理，结论写进契约稿各节，对照表在契约稿第 17 节末「开工前收口」。本计划正文已按结论改过：

| 缺口 | 结论 | 契约稿 |
| --- | --- | --- |
| b1 `Composer.v2_active` 的先后 | 串行后本计划 Task 1 先于 W3-0a Task 4 | C2，第 12.2、14.1 节 |
| b2 `TableGate` 依赖 `policy.py` | 串行后本计划 Task 2 先于 W3-0a Task 12，不 cherry-pick | C8，第 14.1 节 |
| b3 `make_gate` 没有时钟 | 钩子加 `clock`，另加 `view`、`grant_used` | C20，第 11.1 节 |
| b4 门后执行拿不到 `basis` 与判定号 | `resume`、`claim` 加关键字参数 | C21，第 4.1–4.3 节 |
| b5 暂存没存原理由 | `decision_reason`、`attach(reason=…)` | C22，第 4.2 节 |
| b6 `upload_keys` 没有来路 | 总线从入参的文件字段算 | C23，第 4.1 节 |
| b7 `DecisionCard.wait_until` 没有来路 | `CommandResult.data["wait_until"]` | C24，第 4.1 节 |
| b8 拒绝事件先于 `attach` | `attach` 空操作、`void` 认 `provisional` | C25，第 4.2 节 |
| b9 `reason_en` 表 | `REASON_EN` 五句 | C9，第 3.1 节 |
| b10 `Intent` 不是 dataclass | `model_copy` | C26，第 6.1 节 |
| b11 `world` 是步骤列表 | 三样放场景顶层 | C27，第 13.3 节 |
| b12 `SilenceSettled` 上舞台要管家执行者 | N3 以管家为执行者调 `settle`、`withdraw`；舞台规则不放宽 | C28，第 3.5、11.4 节 |
| b13 运维手册「第二版配置」 | W3-0a Task 2 写（它已在做） | C17，第 14、14.1 节 |
| b14 `judge` 不看 `on_silence`/`answers` | `judge` 里再挡一次 | C29，第 3.2 节 |
| b15 契约运行文件放哪 | `tests/server/{governance,steward,v2}/` | C17，第 11.1 节 |
