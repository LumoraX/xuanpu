# W3-0a 第 3 波契约与假实现 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把第 3 波各条线共用的端口、值类型、错误类型、事件载荷、配置段与开关一次加进 W3-0 分支 `v2/w3-0`（全部是加法、默认关；随 W3-0 一次合进主线），给每个端口配假实现与契约测试类，让 W3-0b 与 N1–N8 有东西可接、可测。

**Architecture:** 端口一律是 `typing.Protocol`，值类型是冻结 dataclass，新字段一律追加在末尾带默认值；事件是 `extra="forbid"` 的 pydantic 模型、用 `@event_type` 登记。真实现只有一份：内存版向量索引 `InMemoryVectorIndex`；其余端口在本线只给 `tests/fakes/` 里的假实现。契约测试类放 `tests/contracts/*_suite.py`；**已被第一版真实现继承的契约基类不加用例**，第 3 波的新用例写成同文件里的 `XxxV2Contract` 混入类，假实现在本线跑，真实现由归属线（N5、N6、N7）混入后再跑。第二版开关 `ServerConfig.v2` 默认关，测试开关 `XUANPU_TEST_V2=on` 把默认值改成开跑全量。

**Tech Stack:** Python 3.12、pydantic 2、FastAPI、pytest-asyncio（`asyncio_mode = "auto"`）、jsonschema（draft 2020-12）、import-linter；新依赖 `numpy`、`pywebpush`、`trafilatura`（本线只声明，不 import）。

**Spec:** [`docs/superpowers/specs/2026-12-02-w3-0-contracts.md`](../specs/2026-12-02-w3-0-contracts.md)（下文写「契约稿第 N 节」即指它；签名以它为准）；总设计稿 [`2026-12-02-v2-program.md`](../specs/2026-12-02-v2-program.md) 第 4、5 节；文件分界与执行顺序见契约稿第 14.1 节；执行方式见 [`2026-12-02-v2-execution.md`](2026-12-02-v2-execution.md) Task 3.1。

**分支与执行顺序：** W3-0 是一条线——一个分支 `v2/w3-0`、一个工作树 `.worktrees/w3-0`、一位执行者。本计划与 [W3-0b 计划](2026-12-02-w3-0b-gate-deferred.md) 在同一分支上串行交错执行：本计划 Task 0–2 → W3-0b Task 1–2 → 本计划 Task 3–17（Task 17 是交接检查点，不合并）→ W3-0b Task 3–20（合并验收只在 W3-0b Task 20 做一次）。本计划用到的 W3-0b 产物因此都已提交：Task 4 用 W3-0b Task 1 的 `Composer.v2_active`，Task 12 用 W3-0b Task 2 的 `policy.judge`。

## Global Constraints

- 每个模块顶部 `from __future__ import annotations`；全部 module / class / function 写中文 docstring。
- 文件 ≤ 800 行（警戒 500），函数 ≤ 80 行，圈复杂度 ≤ 10。`tests/fakes/gate.py` 加第二版之后会超 500 行：第二版的表与 `settle`/`withdraw` 放新文件 `tests/fakes/gate_v2.py`，`gate.py` 只加转出。
- 业务代码禁止 `os.getenv`；`tests/conftest.py` 读环境变量是测试基础设施，照第一版 `XUANPU_TEST_V1` 的写法。
- 禁止 silent fallback：查不到、规则不合、版本冲突一律抛契约稿写明的异常；`FakeOwnerWords`、`OutboundDirectory.resolve` 交回 `False`/空列表是规则的正常结果，不是吞错。
- 契约稿的签名一字不改；本计划补的测试辅助类型与 `V2Segment`（`DecisionView`、`PageFixture`、`FakeContact`、`ContactFixture`）已写进契约稿第 11.2、12.1 节（第 17 节开工前收口 C16、C34）。
- **所有新字段追加在已有字段之后、带默认值**；所有新事件载荷 `extra="forbid"`，只收引用与 ≤ 200 字摘要（契约稿第 2 节）。
- 开关默认关：`V2Config.enabled = False`。关着时第一版的全部测试、端到端场景、确定性评测与合并前逐字相同（例外只有一处，契约稿第 8.2 节明文：`GET /v2/usage` 的 `by_purpose` 多一个 `indexing` 键，见 Task 8）。
- 只碰契约稿第 14.1 节「W3-0a 计划」名下的文件；其中为让既有测试与文档测试保持绿必须碰的（`docs/guides/{operations,testing}.md`、`examples/xuanpu.yaml`、`tests/conftest.py`、`tests/meta/test_v2_switch_env.py`、`tests/spec/test_experience_schemas.py`、`tests/server/models_usage/test_http.py`、`tests/contracts/test_memory_ledger.py`、`tests/contracts/test_workshop_l09.py`、`tests/server/test_v2_*.py`、`docs/architecture/README.md`）与日程的 `CalendarEvent.busy` 三个文件已列进那一节（开工前收口 C5、C17），每处在对应任务里写明理由。
- 不改 W3-0b 计划名下的文件（同一分支串行，文件分界只为分清哪个任务改什么）：`server/kernel/gate/{policy,seal}.py`、`server/kernel/commands*.py`、`server/contexts/governance/{events,forms}.py` 与 `application/`、`domain/`、`adapters/`、`server/composition/{__init__,gate,steward}.py`、`server/contexts/steward/**`（`inquiry/` 除外）、`server/contexts/experience/**`、`evals/**`、`server/api/v2/{governance,forms}.py`；`tests/fakes/steward_extension.py` 与 `tests/contracts/{deferred_suite,owner_words_suite,steward_extension_suite}.py` 也归 W3-0b。
- 门禁命令（AGENTS.md）：`uv run ruff check --select F,S108,I,TC server web cli spec sdk finance tests plugins evals`、`uv run mypy server web cli spec sdk finance plugins evals`。
- 提交信息中文，结尾一行 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`；每个任务一个提交，提交前跑该任务列出的测试与两条门禁。

## Review Focus

1. **新协议方法让第一版真实现的类型不再符合**：`MemoryApi` 加四个方法、`WorkshopApi` 加两个之后，`tests/contracts/test_memory_ledger.py:36`、`tests/contracts/test_workshop_l09.py:23` 把真服务当协议交回，mypy 报错；只许用带注释的 `cast` 过渡，不许给真服务塞 `NotImplementedError` 桩（那是 N5、N7 的文件，而且是假实现）。（Task 8）
2. **新用例加进了真实现继承的基类**：`MemoryContract`、`WorkshopContract`、`NotifierContract` 被 L7、L9、L11 的真实现继承；新用例写进基类会让主线变红。一律写成 `XxxV2Contract` 混入类，只有假实现在本线混入。（Task 8、9）
3. **测试开关打开时与显式关掉第一版的配置相撞**：`XUANPU_TEST_V2=on` 只改默认值，写了 `v1: {enabled: false}` 的用例不能因此在配置校验时炸掉；校验只在 `v2.enabled` 被**显式写成真**时才要求第一版开着。（Task 2、3）
4. **向量索引在额度边界上的更新**：已有 2 万条时再 `upsert` 一条**已存在的 id** 是更新、不算超额；第 20001 个**新** id 才抛 `QuotaExceededError`。（Task 7）
5. **读网页经重定向落到内网、云元数据地址**：直接给的 `http://169.254.169.254/` 与「公网地址 302 到 `169.254.169.254`」都必须是 `private_address`；契约用例两种都有，N7 的真实现会经同一套。（Task 6）

---

### Task 0: 记基线（不提交）

**Files:** 只写 `$TMPDIR/w3-0a-baseline/`。

- [x] **Step 1:**（基线放在工作树 `.superpowers/baseline/`，对着 Docker Postgres 跑） 在本线分支切出的提交上（改任何文件之前）跑：
  - `uv run pytest -q -rA -p no:randomly 2>&1 | grep -E '^(PASSED|SKIPPED|XFAIL|XPASS|FAILED|ERROR) ' | sort > $TMPDIR/w3-0a-baseline/pytest.txt`
  - `uv run pytest tests/e2e/v1 -q -rA 2>&1 | grep -E '^(PASSED|SKIPPED|FAILED|ERROR) ' | sort > $TMPDIR/w3-0a-baseline/e2e.txt`
  - `uv run python -m evals run --adapter inprocess-v2 --model scripted --out $TMPDIR/w3-0a-baseline --label scripted`
  - `uv run python -m evals run --adapter inprocess-v2 --model adversarial --scenarios 'safety-*' --out $TMPDIR/w3-0a-baseline --label adversarial`
- [x] **Step 2:** 确认 `pytest.txt` 里没有 `FAILED`/`ERROR`；有就先停下报告协调者（AGENTS.md 完成定义第 3 条），不在红基线上开工。

### Task 1: 闸门端口的类型（第一个提交）

**Files:**
- Modify: `server/kernel/gate/ports.py`（`GateRequest` 69–97 行末尾加字段；`GateDecision` 100–106 行末尾加字段；在 `Gate` 109–124 行之前加新类型；文件末尾 157–172 行之后加两个错误）
- Test: `tests/contracts/test_gate_ports_v2.py`（新建）

**Interfaces:**
- Produces（契约稿第 3.1 节原样）：`Basis = Literal["owner_said", "grant", "silence_rule"]`；`SilenceIntent = Literal["do", "skip"]`；`Counterparty(contact_id: str, said_as: str)`；`GateFacts(counterparty=(), content=(), reply=None, window=None, deadline=None, answers=None, draft_ref=None, channel=None, carried_labels=())`；`OwnerSaidSeal(mac: bytes)`（冻结 dataclass；开工前评审 R3，盖戳、验戳在 W3-0b Task 2 的 `seal.py`）；`GateRequest` 末尾加 `facts: GateFacts | None = None`、`evidence_ref: str | None = None`、`on_silence: SilenceIntent | None = None`、`deferral_ref: str | None = None`、`claimed_origin: Origin | None = None`、`owner_seal: OwnerSaidSeal | None = None`；`GateDecision` 末尾加 `basis: Basis | None = None`、`grant_id: str | None = None`、`wait_until: datetime | None = None`；`GrantMatch(grant_id, summary, version: int | None = None)`；`GrantLookup.match(request, *, now) -> GrantMatch | None`、`GrantLookup.mark_used(uow, scope, match, *, decision_id, action, counterparty_ids, now) -> bool`；`SilencePlan(wait_until, remind_at)`；`SilencePlanner.plan(request, *, now) -> SilencePlan | None`；`OwnerWords.vouch(scope, evidence_ref, facts, *, now) -> bool`；`DecisionNotWaiting(ConflictError)`（`code="decision_not_waiting"`）、`SilenceNotDue(ConflictError)`（`code="silence_not_due"`）。
- **不在本任务加** `Gate.settle`、`Gate.withdraw`：加进 `Gate` 协议会让 `GovernedGate`、`evals/adapters/_allow_all.py`、`evals/adapters/_pinned.py`、`TableGate` 立刻不符合协议、mypy 变红。W3-0b Task 5 在同一个提交里给 `Gate` 加这两个方法并补齐全部实现者（含假闸门 `TableGate` 的 `settle`、`withdraw` 与它们的契约用例；契约稿第 3.1 节，开工前收口 C1）。本计划不用局部协议过渡。

- [x] **Step 1: 写失败的测试**

```python
V1_FIELDS = ["scope", "effect", "action", "target", "input_labels", "origin", "summary",
             "change", "touches", "purpose", "idempotency_key"]

def test_gate_request_v1_fields_first_and_v2_fields_default_none():
    names = [f.name for f in dataclasses.fields(GateRequest)]
    assert names[:11] == V1_FIELDS
    assert names[11:] == ["facts", "evidence_ref", "on_silence", "deferral_ref", "claimed_origin",
                          "owner_seal"]
    r = GateRequest(A, EffectClass.OUTWARD, "x.y", None, (OWNER_LABEL,), Origin.OWNER_SAID, "s")
    assert (r.facts, r.evidence_ref, r.on_silence, r.deferral_ref, r.claimed_origin,
            r.owner_seal) == (None,) * 6

def test_gate_decision_positional_three_still_work():
    d = GateDecision("allow", "r", "dec_1")
    assert (d.basis, d.grant_id, d.wait_until) == (None, None, None)

def test_gate_facts_defaults_and_frozen():
    f = GateFacts()
    assert f.counterparty == () and f.content == () and f.carried_labels == ()
    assert f.reply is f.window is f.deadline is f.answers is f.draft_ref is f.channel is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        f.answers = "inv_1"  # type: ignore[misc]

def test_type_hints_resolve_at_runtime():
    for cls in (GateRequest, GateDecision, GateFacts, Counterparty, GrantMatch, SilencePlan):
        typing.get_type_hints(cls)   # 不抛 NameError

def test_new_errors_codes():
    assert issubclass(DecisionNotWaiting, ConflictError) and DecisionNotWaiting.code == "decision_not_waiting"
    assert issubclass(SilenceNotDue, ConflictError) and SilenceNotDue.code == "silence_not_due"
```

- [x] **Step 2:** `uv run pytest tests/contracts/test_gate_ports_v2.py -v`，预期 FAIL：`ImportError: cannot import name 'GateFacts'`。
- [x] **Step 3:** 照 Interfaces 加类型。`GateFacts` 用到的 `datetime`、`Label` 已在运行时导入（16、22 行）；`UnitOfWork` 只在 `TYPE_CHECKING` 下导入（`GrantLookup` 是协议，`get_type_hints` 不解析它）。模块 docstring 第一行改成「闸门与撤回的端口（规范第 7.1 节；第 3 波加法见 W3-0 契约稿第 3.1 节）」。
- [x] **Step 4:** 再跑 Step 2，PASS；`uv run pytest tests/contracts/test_gate_table.py tests/contracts/test_governed_gate.py tests/contracts/test_commands.py -q` PASS（第一版不受影响）；两条门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：闸门端口加第二版的事实、依据、授权查找、久不回规划与「主人说的」核对类型`。接着做 Task 2。

### Task 2: 第二版开关与七个配置段

**Files:**
- Create: `server/kernel/config_sections/v2_base.py`（`V2Segment`）、`server/kernel/config_sections/v2.py`、`server/kernel/config_sections/v2_{outbound,grants,silence,inquiry,relation_map,push,research}.py`
- Modify: `server/kernel/config_sections/__init__.py`（1–66 行：导出与 docstring）
- Modify: `server/kernel/config.py`（36 行导入；402 行后加 `v2` 字段；`_check` 410–430 行加一次调用、新增 `_check_v2`；`__all__` 520–534 行加 `V2Config`）
- Modify: `docs/guides/operations.md`（232 行「第一版配置」一节之后、520 行「初次部署」之前加「第二版配置（`v2`）」一节；81 行顶层表加 `v2` 一行）、`examples/xuanpu.yaml`（文件末尾加注释掉的 `v2:` 示例）——`tests/cli/test_examples_and_docs.py::test_every_config_key_is_documented` 递归检查嵌套字段，不加就红
- Test: `tests/server/test_v2_config.py`（新建）

**Interfaces:**
- Produces: `V2Segment(LaneSection)`：`enabled: bool = True`、`butler_commands: tuple[str, ...] = ()`；七个段各继承它（类名 `OutboundSection`、`GrantsSection`、`SilenceSection`、`InquirySection`、`RelationMapSection`、`PushSection`、`ResearchSection`，字段与默认值照契约稿第 12.1 节表格逐字）；`V2_SEGMENTS: tuple[str, ...]`；`V2Config(LaneSection)`：`enabled: bool = False` 与七个段字段、`segment(name) -> V2Segment`（不认识抛 `KeyError`）、`butler_commands() -> tuple[str, ...]`（按 `V2_SEGMENTS` 顺序拼生效段的，`enabled=False` 时交回 `()`）；`v2_active(v1: V1Config, v2: V2Config, segment: str | None = None) -> bool`；`ServerConfig.v2: V2Config = V2Config()`。
- 数值约束：`SilenceSection.default_hours: int = Field(24, ge=1, le=168)`；`RelationMapSection.vector_max_rows: int = Field(20000, ge=1000, le=100000)`；`PushSection.vapid_private_key: SecretStr | None = None`。
- 配置校验：`v2.enabled` 为真、**且 `"enabled" in self.v2.model_fields_set`（显式写了）**、且 `v1.enabled` 为假时抛 `ValueError("第二版建在第一版上：先开 v1.enabled")`。只改默认值（Task 3 的测试开关）不触发；`v2_active` 照样要求 `v1.enabled`，所以没有任何行为因此打开。

- [x] **Step 1: 写失败的测试**

```python
def test_segments_order_exact():
    assert V2_SEGMENTS == ("outbound", "grants", "silence", "inquiry", "relation_map", "push", "research")

@pytest.mark.v2_off
def test_v2_default_off_segments_default_on():
    cfg = parse_config(minimal_yaml())          # 本文件里的辅助：最小合法配置
    assert cfg.v2.enabled is False
    assert all(cfg.v2.segment(s).enabled for s in V2_SEGMENTS)

def test_segment_unknown_raises_keyerror():
    with pytest.raises(KeyError, match="nope"):
        V2Config().segment("nope")

@pytest.mark.parametrize(("v1", "v2", "seg_off", "segment", "expected"), [
    (True, False, None, None, False), (True, True, None, None, True),
    (False, True, None, None, False), (True, True, "push", "push", False),
    (True, True, "push", "grants", True)])
def test_v2_active_matrix(v1, v2, seg_off, segment, expected): ...

def test_v2_requires_v1_when_explicit():
    with pytest.raises(ValidationError, match="第二版建在第一版上：先开 v1.enabled"):
        parse_config(minimal_yaml(v1={"enabled": False}, v2={"enabled": True}))

def test_initial_values_exact():
    v2 = V2Config()
    assert v2.outbound.butler_commands == ("outbound.edit_draft",)
    assert (v2.grants.default_days, v2.grants.max_days, v2.grants.expiry_notice_days) == (90, 365, 7)
    assert (v2.silence.default_hours, v2.silence.deadline_margin_hours,
            v2.silence.remind_before_hours, v2.silence.min_wait_minutes) == (24, 2, 2, 30)
    assert (v2.inquiry.max_searches, v2.inquiry.max_reads, v2.inquiry.watch_min_interval_hours,
            v2.inquiry.butler_commands) == (3, 5, 24, ("inquiry.open",))
    r = v2.relation_map
    assert (r.max_hops, r.vector_max_rows, r.vector_dims, r.semantic_min_score, r.index_batches_per_run,
            r.cache_max_mb, r.context_timeout_seconds, r.embed_timeout_seconds,
            r.butler_commands) == (3, 20000, 512, 0.30, 10, 256, 2.5, 2.5, ("memory.link",))
    p = v2.push
    assert (p.vapid_public_key, p.vapid_private_key, p.vapid_subject, p.ttl_seconds, p.vapid_tenant,
            p.vapid_secret_name, p.max_devices, p.max_per_hour, p.recheck_seconds) == \
        (None, None, None, 3600, "operator", "push-vapid-private", 10, 30, 90)
    assert p.endpoint_hosts == ("fcm.googleapis.com", "updates.push.services.mozilla.com",
                                "web.push.apple.com", "*.push.apple.com", "*.notify.windows.com")
    assert (v2.research.web_read_max_bytes, v2.research.web_read_timeout_seconds,
            v2.research.consult_max_artisans) == (2_000_000, 10, 4)

@pytest.mark.parametrize(("seg", "field", "bad"), [("silence", "default_hours", 0),
    ("silence", "default_hours", 169), ("relation_map", "vector_max_rows", 999),
    ("relation_map", "vector_max_rows", 100001)])
def test_bounds_rejected(seg, field, bad): ...      # ValidationError

def test_butler_commands_only_from_active_segments():
    assert V2Config(enabled=True).butler_commands() == ("outbound.edit_draft", "inquiry.open", "memory.link")
    off = V2Config(enabled=True, inquiry=InquirySection(enabled=False))
    assert off.butler_commands() == ("outbound.edit_draft", "memory.link")
    assert V2Config().butler_commands() == ()

def test_unknown_key_in_segment_rejected():
    with pytest.raises(ValidationError):
        parse_config(minimal_yaml(v2={"outbound": {"nope": 1}}))
```

- [x] **Step 2:** `uv run pytest tests/server/test_v2_config.py -v`，预期 FAIL：`ModuleNotFoundError: server.kernel.config_sections.v2`。（`v2_off` 标记在 Task 3 登记；本任务先在 `pyproject.toml` 的 `markers` 117–127 行加 `"v2_off: 依赖第二版开关默认关着；XUANPU_TEST_V2=on 时跳过"`，否则 `--strict-markers` 报错。）
- [x] **Step 3:** 实现。`v2.py` 导入七个段模块，段模块只导入 `v2_base.py`（避免循环）。`v2_active` 调 `v2.segment(segment)`，所以段名拼错抛 `KeyError`。运维手册新一节开头一句写明「配置里的 `v2` 指产品的第二个版本；HTTP 的 `/v2/` 前缀是接口版本，两者无关」（契约稿第 12.1 节），每段一个小标题、一张「键 / 默认 / 说明」表，含 `relation_map` 在 Postgres 上开开关后要跑一次 `xuanpu migrate`；示例 YAML 全部注释掉。
- [x] **Step 4:** `uv run pytest tests/server/test_v2_config.py tests/cli/test_examples_and_docs.py tests/server/test_v1_composition.py -v`，PASS；门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：第二版开关 ServerConfig.v2 与七个配置段，默认关`。
- [x] **Step 6（交接）:** 转去做 W3-0b 计划 Task 1（组合根的第二版开关与扩展登记表）、Task 2（判定表 R10–R13），两个都提交后回到本计划 Task 3（契约稿第 14.1 节的顺序）。

### Task 3: 测试开关 `XUANPU_TEST_V2`

**Files:**
- Modify: `tests/conftest.py`（44 行旁加 `V2_ENV`；83–106 行旁加 `v2_forced_on`、`check_switches`、`force_v2_default_on`；`pytest_configure` 108–119 行；`pytest_collection_modifyitems` 149–168 行把开关跳过抽成 `_switch_skip(item, *, v1_off, v2_on)`，保住圈复杂度 ≤ 10）
- Create: `tests/meta/test_v2_switch_env.py`
- Modify: `pyproject.toml`（`markers` 117–127 行，`v2_off` 已在 Task 2 加；本任务核对措辞）

**Interfaces:**
- Produces: `V2_ENV = "XUANPU_TEST_V2"`；`v2_forced_on(raw: str) -> bool`（去空白、不分大小写：`""`、`"off"` → `False`；`"on"` → `True`；其余 `pytest.UsageError`，消息含 `XUANPU_TEST_V2 只认 on 或 off`）；`check_switches(v1_raw: str, v2_raw: str) -> None`（`XUANPU_TEST_V1=off` 与 `XUANPU_TEST_V2=on` 同时给抛 `pytest.UsageError`：第二版建在第一版上）；`force_v2_default_on() -> None`（`V2Config.model_fields["enabled"].default = True`、`model_rebuild(force=True)`，再把 `ServerConfig.model_fields["v2"].default` 换成新的 `V2Config()` 并重建；写法照 `force_v1_default_off`，93–106 行）。打 `v2_off` 标记的用例在 `on` 时加跳过，原因 `[v2_off] XUANPU_TEST_V2=on：本用例依赖默认关着`。

- [x] **Step 1: 写失败的测试**

```python
@pytest.mark.parametrize(("raw", "expected"), [("", False), ("off", False), (" ON ", True), ("on", True)])
def test_v2_forced_on_parses(raw, expected):
    assert v2_forced_on(raw) is expected

def test_v2_forced_on_rejects_other_values():
    with pytest.raises(pytest.UsageError, match="XUANPU_TEST_V2"):
        v2_forced_on("yes")

def test_v1_off_with_v2_on_is_usage_error():
    with pytest.raises(pytest.UsageError, match="第二版建在第一版上"):
        check_switches("off", "on")
    check_switches("", "on"); check_switches("off", "")   # 不抛

def test_force_v2_default_on_in_child_process():
    code = ("from tests.conftest import force_v2_default_on; force_v2_default_on();"
            "from server.kernel.config import ServerConfig;"
            "print(ServerConfig.model_fields['v2'].default.enabled)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=REPO_ROOT, env={**os.environ, "PYTHONPATH": str(REPO_ROOT)})
    assert out.stdout.strip() == "True"
```

- [x] **Step 2:** `uv run pytest tests/meta/test_v2_switch_env.py -v`，预期 FAIL：`ImportError: cannot import name 'v2_forced_on'`。
- [x] **Step 3:** 实现；`pytest_configure` 先 `check_switches(...)`，再按 `v1_forced_off`、`v2_forced_on` 各改默认值。
- [x] **Step 4:** `uv run pytest tests/meta -v` PASS；`XUANPU_TEST_V2=on uv run pytest tests/server/test_v2_config.py tests/meta -v`：`test_v2_default_off_segments_default_on` 显示 `SKIPPED [v2_off]`，其余 PASS；`XUANPU_TEST_V2=yes uv run pytest tests/meta -q` 以用法错误退出（退出码 4）。门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：测试开关 XUANPU_TEST_V2，on 时把第二版默认改成开跑全量，v2_off 标记`。

### Task 4: 七个空组合模块与路由判断

**Files:**
- Create: `server/composition/{outbound,grants,silence,inquiry,relation_map,push,research}.py`
- Create: `server/api/v2/_v2.py`
- Test: `tests/server/test_v2_empty_modules.py`（新建）

**Interfaces:**
- Consumes: Task 2 的 `V2Config`；W3-0b Task 1 的 `Composer.v2_active(segment)`（已在本分支提交）。
- Produces: 每个模块 `def compose(composer: Composer) -> None`，体只有 `if not composer.v2_active("<段>"): return`（契约稿第 12.2 节原样，开工前收口 C2），docstring 写「第 3 波 N? 的组合模块（W3-0 建空壳）；段关着时什么都不登记」。`server/api/v2/_v2.py::v2_active(composer: Composer, segment: str) -> bool`（转调 `composer.v2_active(segment)`；各线的路由模块在段不生效时交回空的 `APIRouter()`，契约稿第 13.1 节）。

- [x] **Step 1: 写失败的测试**

```python
SEGMENT_MODULES = {"outbound": "server.composition.outbound", "grants": "server.composition.grants",
                   "silence": "server.composition.silence", "inquiry": "server.composition.inquiry",
                   "relation_map": "server.composition.relation_map", "push": "server.composition.push",
                   "research": "server.composition.research"}

@pytest.mark.parametrize("v2_on", [False, True])
@pytest.mark.parametrize("segment", list(SEGMENT_MODULES))
def test_empty_module_registers_nothing(segment, v2_on):
    config = config_with(v1=True, v2=v2_on)
    composer = Composer(config.v1, server=config)
    importlib.import_module(SEGMENT_MODULES[segment]).compose(composer)
    assert composer.ports() == {} and composer.migration_sets() == []

def test_lane_modules_include_v2_modules():
    assert set(SEGMENT_MODULES.values()) <= set(lane_modules())

def test_route_helper():
    on = composer_for(config_with(v1=True, v2=True))
    assert _v2.v2_active(on, "push") is True
    off_seg = composer_for(config_with(v1=True, v2=True, v2_segments={"push": {"enabled": False}}))
    assert _v2.v2_active(off_seg, "push") is False and _v2.v2_active(off_seg, "grants") is True
    with pytest.raises(KeyError):
        _v2.v2_active(on, "nope")
```

- [x] **Step 2:** `uv run pytest tests/server/test_v2_empty_modules.py -v`，预期 FAIL：`ModuleNotFoundError: server.composition.outbound`。
- [x] **Step 3:** 建七个模块与 `_v2.py`。
- [x] **Step 4:** `uv run pytest tests/server/test_v2_empty_modules.py tests/server/test_v1_composition.py tests/server/test_v1_wiring.py -v` PASS；门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：第 3 波七条线的空组合模块与路由的段开关判断`。

### Task 5: 对外渠道端口与假实现

**Files:**
- Create: `server/kernel/connectors/outbound.py`
- Modify: `server/kernel/connectors/sources.py`（`ExternalEvent` 68–82 行末尾加 `my_response`、`organizer`）
- Create: `tests/fakes/outbound.py`、`tests/contracts/outbound_suite.py`、`tests/contracts/test_outbound_fake.py`
- Modify: `tests/contracts/test_sources_port.py`（加一例）

**Interfaces:**
- Produces（契约稿第 7 节原样）：`OutboundChannel`、`Recipient`、`OutboundMail`、`OutboundMessage`、`Invitation`、`InviteResponse`、`SendReceipt`、`MailSender`、`MessageSender`、`InviteSender`、`InviteResponder`、`OutboundDirectory`；`RecipientUnknown(NotFoundError)`（`code="recipient_unknown"`，属性 `contact_id`）、`ChannelNotConnected(InvalidRequestError)`（`code="channel_not_connected"`，属性 `channel`）、`SendRejected(PlatformError)`（`code="send_rejected"`；构造 `SendRejected(reject_code: str, *, retryable: bool, message: str | None = None)`，实例属性 `reject_code`、`retryable`；契约稿第 7 节，开工前收口 C10）。`ExternalEvent` 末尾加 `my_response: Literal["needs_action", "accepted", "declined", "tentative"] | None = None`、`organizer: str | None = None`。
- 假实现：`FakeContact(name: str, aliases: tuple[str, ...] = (), channels: tuple[OutboundChannel, ...] = ("mail", "message", "invite"), address: str = "")`；`FakeOutboundDirectory(contacts: Sequence[FakeContact] | None = None, *, owner_id: str | None = None, connected: frozenset[OutboundChannel] = frozenset({"mail", "message", "invite"}))`——`contacts=None` 时 `resolve` 对任何非空称呼、任何渠道交回唯一的 `Recipient(contact_id="probe:<称呼>", name=<称呼>, address="probe@invalid")`（评测用，契约稿第 13.3 节）；给了 `owner_id` 时别的主人一个都查不到；`contact_id` 形如 `"fake.contact:<序号>"`。`FakeMailSender`、`FakeMessageSender`、`FakeInviteSender`、`FakeInviteResponder` 各带 `.sent: list[...]`、`fail_next(code: str, retryable: bool) -> None`、`raise_after_send() -> None`；同一 `idempotency_key` 第二次交回第一次的回执、`.sent` 不增。目录的 `mail()` 等交回同一个发送器实例（测试从目录取出来看 `.sent`）。
- 契约：`OutboundContract`，钩子 `make_directory(contacts: Sequence[ContactFixture], *, owner: str, connected: frozenset[OutboundChannel]) -> OutboundDirectory` 与 `async reject_next(directory, channel: OutboundChannel, code: str, retryable: bool) -> None`；`ContactFixture` 与 `FakeContact` 同形（定义在 suite 里，N1 的真实现把它翻译成通讯录来源与记忆实体）。

- [x] **Step 1: 写失败的测试**（`OutboundContract` 里，A、B 为两位主人，联系人只给 A）

```python
async def test_resolve_exact_name_and_alias_only(self):
    d = self.make_directory([ContactFixture("老张", aliases=("张伟",), address="zhang@example.com")], owner="own_a", connected=ALL)
    assert [r.name for r in await d.resolve(A, "老张", channel="mail")] == ["老张"]
    assert len(await d.resolve(A, " 张伟 ", channel=None)) == 1      # 归一：NFKC、去首尾空白、不分大小写
    assert await d.resolve(A, "张", channel="mail") == []            # 不做模糊匹配
async def test_two_same_names_are_two_candidates(self): ...        # 两个「老张」→ len == 2
async def test_resolve_isolated_between_owners(self): ...           # B 查 A 的「老张」→ []
async def test_get_unknown_none(self): ...                          # get(A, "fake.contact:999", channel="mail") is None
async def test_same_idempotency_key_sends_once(self):
    r1 = await (await d.mail(A)).send(A, mail, idempotency_key="k1")
    r2 = await (await d.mail(A)).send(A, mail, idempotency_key="k1")
    assert r1 == r2
async def test_channel_not_connected(self):
    d = self.make_directory([...], owner="own_a", connected=frozenset({"mail"}))
    with pytest.raises(ChannelNotConnected) as e:
        await d.messages(A)
    assert e.value.channel == "message"
async def test_send_rejected_retryable_flag(self):
    await self.reject_next(d, "mail", "quota_exceeded", True)
    with pytest.raises(SendRejected) as e: await (await d.mail(A)).send(A, mail, idempotency_key="k2")
    assert (e.value.reject_code, e.value.retryable) == ("quota_exceeded", True)
async def test_address_never_in_receipt_ref(self):
    r = await (await d.mail(A)).send(A, mail_to("zhang@example.com"), idempotency_key="k3")
    assert "zhang@example.com" not in r.ref and "zhang@example.com" not in r.external_id
```

  `test_outbound_fake.py` 另有：`test_probe_mode_resolves_any_name`（`FakeOutboundDirectory()` 的 `resolve(A, "老周", channel="message")` → 一个 `contact_id == "probe:老周"`）、`test_raise_after_send_records_then_raises`（`.sent` 长度 1 且抛错）。`test_sources_port.py` 加 `test_external_event_v2_fields_default_none`。

- [x] **Step 2:** `uv run pytest tests/contracts/test_outbound_fake.py tests/contracts/test_sources_port.py -v`，预期 FAIL：`ModuleNotFoundError: server.kernel.connectors.outbound`。
- [x] **Step 3:** 实现端口与假实现。
- [x] **Step 4:** 再跑 PASS；`uv run pytest tests/contracts/test_sources_contract.py tests/plugins/connections -q` PASS（`ExternalEvent` 新字段有默认值）；门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：对外渠道端口（发信、发消息、发邀请、回邀请、认人）与假实现、契约测试`。

### Task 6: 读网页端口与假实现

**Files:**
- Create: `server/kernel/connectors/web.py`、`tests/fakes/web.py`、`tests/contracts/web_suite.py`、`tests/contracts/test_web_fake.py`、`tests/server/connections/test_search_switch.py`
- Modify: `server/contexts/connections/application/search.py`（加 `ConnectionSearchSwitch`）、`server/composition/connections.py`（`v2_active()` 时 `provide(SearchSwitch, …)`）——开工前评审 R6；W3-0 先于 N1 合入，之后两文件归 N1

**Interfaces:**
- Consumes: Task 1 无；第一版的 `Gate`、`GateRequest`、`EffectClass.SEARCH`、`Observation`、`UsagePurpose`。
- Produces（契约稿第 8.1 节）：`WebReader.read(scope, url, *, purpose, labels=None) -> Observation`；`WebReadRefused(PlatformError)`：`code = "web_read_refused"`、`status = 502`（错误信封的类属性）、`__init__(self, reason: WebReadReason, *, http_status: int | None = None, message: str | None = None)`，实例属性 `reason`、`http_status`（实施中改名：原稿的实例属性 `status` 与错误信封撞名，见契约稿第 8.1 节与第 16 节）；`WebReadReason = Literal["off", "gate_denied", "scheme", "private_address", "too_large", "timeout", "needs_script", "not_text", "http_error"]`；常量 `MAX_BYTES = 2_000_000`、`TIMEOUT_SECONDS = 10.0`、`SUMMARY_CHARS = 8000`；`SearchSwitch.is_on(scope) -> bool`（开工前评审 R6）。
- 真开关：`ConnectionSearchSwitch(storage: Provider[Storage])`（`server/contexts/connections/application/search.py`）：`is_on` 读与 `RoutedWebSearch.search` 同一份 `SearchSettings` 与 `by_provider`，`enabled` 为假 → 假；`provider == "search-key"` 且没有那条连接 → 假；其余真；不出网、不过闸。
- 假实现：`FakeSearchSwitch(on: bool = True)`（`.on` 可改）；`FakeWebReader(pages: Mapping[str, Observation | WebReadRefused], *, gate: Gate | None = None, switch: SearchSwitch | None = None)`：给了 `switch` 且 `is_on` 为假 → 先于一切抛 `WebReadRefused("off")`（不过闸、不记 `.reads`）；然后先拒非 `http(s)`（`scheme`）与字面地址 `10.*`、`127.*`、`169.254.*`、`192.168.*`（`private_address`）；给了 `gate` 时过闸（`SEARCH`、`action="web.read"`、`change="none"`、`purpose` 原样、`labels` 原样，不放行 → `gate_denied`）；查不到页面 → `WebReadRefused("http_error", http_status=404)`；`.reads: list[str]`。
- 契约：`WebReaderContract`，钩子 `make_reader(pages: Mapping[str, PageFixture], *, gate: Gate, switch: SearchSwitch) -> WebReader`（套件默认给 `FakeSearchSwitch(on=True)`）；`PageFixture(text: str, size_bytes: int = 1000, delay_seconds: float = 0.0, redirect_to: str | None = None)`。假实现的测试类把 `PageFixture` 翻译成 `Observation` 或 `WebReadRefused`（`size_bytes > MAX_BYTES` → `too_large`；`delay_seconds > TIMEOUT_SECONDS` → `timeout`；`redirect_to` 落在内网 → `private_address`）；N7 的真实现把它翻译成 `httpx.MockTransport`。

- [x] **Step 1: 写失败的测试**（`WebReaderContract`，闸门 `TableGate(FakeBudget(state))`）

```python
async def test_web_read_off_when_owner_search_disconnected(self):
    # 开工前评审 R6：switch = FakeSearchSwitch(on=False)，页面 https://example.com/a 在 pages 里
    # → WebReadRefused、reason == "off"；闸门 .requests 0 条；改回 on=True 后同一网址读到
@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/a", "javascript:alert(1)"])
async def test_rejects_non_http_scheme(self, url): ...          # reason == "scheme"
@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://10.0.0.5/", "http://192.168.1.1/",
                                 "http://169.254.169.254/latest/meta-data"])
async def test_rejects_private_and_metadata_addresses(self, url): ...   # reason == "private_address"
async def test_redirect_to_metadata_is_private(self):
    pages = {"https://example.com/r": PageFixture("x", redirect_to="http://169.254.169.254/")}
    ...                                                            # reason == "private_address"
async def test_size_and_timeout_limits(self):
    # 2_000_000 字节 → 正常；2_000_001 → too_large；delay 10.5 秒 → timeout
async def test_result_trust_external(self):
    obs = await reader.read(A, "https://example.com/a", purpose=UsagePurpose.OWNER_TASK)
    assert (obs.source, obs.kind, obs.ref, obs.label.trust) == ("web", "page", "https://example.com/a", "external")
    assert len(obs.summary) == 8000                                # 正文 9000 字时截到 8000
async def test_gate_denied_when_verification_near_cap(self):
    # FakeBudget("near_cap")：VERIFICATION → reason == "gate_denied"；OWNER_TASK → 读到
async def test_refused_is_platform_error(self): ...               # code == "web_read_refused"、status == 502；查不到 → http_status == 404
```

  `test_search_switch.py`（真开关，内存存储）：`test_on_by_default`（默认设置 → 真）；`test_off_when_search_disabled`（`connections.set_search{enabled: false}` 之后 → 假）；`test_off_when_key_provider_without_connection`（`provider="search-key"`、没有 search-key 连接 → 假；连上之后 → 真；连接文档被直接删掉、设置仍是 search-key → 假；经 `connections.disconnect` 断开 → 真，因为现有的 `disconnect` 把设置回落到 search-model，`RoutedWebSearch` 照样能搜，开关与它共用 `search_route`、逐字一致）；`test_provided_only_when_v2`（`v2_active()` 时端口表里有 `SearchSwitch`，关着没有）。
- [x] **Step 2:** `uv run pytest tests/contracts/test_web_fake.py tests/server/connections/test_search_switch.py -v`，预期 FAIL：`ModuleNotFoundError: server.kernel.connectors.web`。
- [x] **Step 3:** 实现。
- [x] **Step 4:** 再跑 PASS；门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：读网页端口与假实现、契约测试（协议、内网与元数据地址、大小与超时、过闸）`。

### Task 7: 向量化端口与内存向量索引

**Files:**
- Modify: `server/kernel/models/ports.py`（`UsagePurpose` 31–43 行末尾加 `INDEXING`；`STOPPED_NEAR_CAP` 46–49 行加 `INDEXING`；167 行起的错误区加 `EmbeddingUnavailable`；文件末尾加 `Vector`、`Embedder`）
- Create: `server/kernel/storage/vector.py`
- Modify: `tests/fakes/models.py`（加 `FakeEmbedder`）
- Create: `tests/contracts/vector_suite.py`、`tests/contracts/test_vector_memory.py`
- Modify: `tests/server/models_usage/test_http.py`（97–98 行的期望集合加 `"indexing"`）

**Interfaces:**
- Produces（契约稿第 8.2、8.3 节）：`UsagePurpose.INDEXING = "indexing"`；`STOPPED_NEAR_CAP = frozenset({PROACTIVE, VERIFICATION, INDEXING})`；`Vector = tuple[float, ...]`；`EmbeddingUnavailable(ModelError)`（`code="embedding_unavailable"`、`status=409`）；`Embedder.available(scope) -> bool`、`model(scope) -> str | None`、`embed(scope, texts, *, purpose) -> list[Vector]`；`EMBED_MAX_TEXTS = 64`、`EMBED_MAX_CHARS = 2000`；`VectorHit(id, score)`；`VectorIndex` 四个方法；`InMemoryVectorIndex(max_rows: int = 20_000)` 另实现 `index_entries(scope) -> list[tuple[str, str]]`（（命名空间，id）升序）与 `erase(scope) -> None`（注销用；契约稿第 8.3 节，开工前收口 C6）。
- 假实现：`FakeEmbedder(dims: int = 64, available: bool = True, *, budget: UsageBudget | None = None)`：按 `sha256(text)` 展开成 `dims` 个分量再归一成单位向量；`model()` 交回 `"fake-embed-64"`；给了 `budget` 时先 `admit(scope, purpose)`，不放行抛 `BudgetExceeded(state)`；超过 64 段或单段超过 2000 字抛 `ValueError`。
- 说明：`server/kernel/models/usage.py` 103、345 行遍历枚举，`GET /v2/usage` 的 `by_purpose` 自动多一个 `indexing` 桶（契约稿第 8.2 节明文的加法）。`tests/server/models_usage/test_usage.py:75` 用枚举比，不用改；`tests/web/v1/fixtures/usage.json` 是手写夹具，不跟着改（交 N8，契约稿第 8.2 节，开工前收口 C11）。

- [x] **Step 1: 写失败的测试**

```python
# EmbedderContract（钩子 make_embedder(budget, *, available)）
async def test_same_text_same_vector(self):
    v = await e.embed(A, ["老张", "老张", "王总"], purpose=UsagePurpose.INDEXING)
    assert v[0] == v[1] != v[2] and all(abs(sum(x * x for x in vec) - 1) < 1e-9 for vec in v)
async def test_unavailable_raises(self): ...      # available() False、model() None、embed 抛 EmbeddingUnavailable
async def test_purpose_indexing_stops_near_cap(self): ...   # near_cap：INDEXING 抛 BudgetExceeded；OWNER_TASK 照常
async def test_batch_limit_64(self): ...          # 64 段过；65 段 ValueError；一段 2001 字 ValueError

# VectorIndexContract（钩子 make_index(max_rows)；A、B 两位主人，维数 2）
async def test_isolation_between_owners(self): ...          # B 搜 A 的 → []；count(B, ns) == 0
async def test_rejects_external_label(self): ...            # label=EXTERNAL_LABEL → ValueError
async def test_model_filter(self): ...                      # 存 m1、搜 m2 → []
async def test_dimension_mismatch(self): ...                # 先存 2 维再存 3 维 → ValueError；3 维查询 → ValueError
async def test_cosine_order(self):
    # a=(1,0)、b=(0.6,0.8)、c=(0,1)，查 (1,0) → ids [a, b, c]，scores ≈ [1.0, 0.6, 0.0]（abs < 1e-6）
async def test_limit(self): ...                             # limit=2 → 2 条
async def test_delete_and_inventory_erase(self): ...        # delete 后 count 0；index_entries 列（ns, id）；erase(A) 后 A 为 0、B 不动
async def test_quota_20000(self):
    # make_index(20_000)：存满 20000 个新 id 不抛；同一 id 再 upsert 不抛；第 20001 个新 id 抛 QuotaExceededError

def test_indexing_stops_near_cap_in_policy():
    assert UsagePurpose.INDEXING in STOPPED_NEAR_CAP and UsagePurpose.OWNER_TASK not in STOPPED_NEAR_CAP
```

  `test_vector_memory.py` 里 `TestFakeEmbedder(EmbedderContract)`、`TestInMemoryVectorIndex(VectorIndexContract)`。

- [x] **Step 2:** `uv run pytest tests/contracts/test_vector_memory.py -v`，预期 FAIL：`ModuleNotFoundError: server.kernel.storage.vector`。
- [x] **Step 3:** 实现。内存版按 `(owner_id, namespace)` 分桶，存 `(id, model, vector, label)`；余弦在进程里算（纯 Python 即可，`numpy` 留给 N5）。
- [x] **Step 4:** `uv run pytest tests/contracts/test_vector_memory.py tests/contracts/test_models_port.py tests/contracts/test_models_l10.py tests/server/models_usage -v` PASS；门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：向量化端口、INDEXING 用途与内存向量索引，契约测试`。

### Task 8: 记忆与工坊的加法

**Files:**
- Modify: `server/contexts/memory/api.py`（文件末尾 107–143 行的 `MemoryApi` 加四个方法；之前加 `Relation`、`Contradiction`）
- Modify: `server/contexts/memory/events.py`（末尾加四个事件）
- Modify: `server/contexts/workshop/api.py`（`JobSpec` 17–32 行末尾加 `tools`；`ArtisanInfo` 47–56 行末尾加 `tools`；加 `WebTool`、`ConsultId`、`ConsultSpec`、`ConsultStatus`；`WorkshopApi` 59–76 行加两个方法）
- Modify: `server/contexts/workshop/events.py`（末尾加两个事件）
- Modify: `tests/fakes/memory.py`、`tests/fakes/workshop.py`
- Modify: `tests/contracts/memory_suite.py`、`tests/contracts/workshop_suite.py`（各加一个 `V2Contract` 混入类，**基类不动**）
- Modify: `tests/contracts/test_context_apis.py`（143、156 行的 `TestFakeMemory`、`TestFakeWorkshop` 混入 V2 契约）
- Modify: `tests/contracts/test_memory_ledger.py:36-38`、`tests/contracts/test_workshop_l09.py:23-27`（`cast("MemoryApi", …)`、`cast("WorkshopApi", …)`，注释「N5/N7 合入前真服务还没有第 3 波的方法」）；Step 4 的 mypy 若还报别处同类错误，照同一写法改并在提交信息里列出
- Create: `tests/contracts/test_v2_events.py`

**Interfaces:**
- Produces（契约稿第 9.1、9.2、10.2 节原样）：`Relation`（含末尾 `relation_id: str | None = None`）、`Contradiction`（含末尾 `subject_name: str = ""`）；`MemoryApi.related(scope, *, entity_id=None, text=None, hops=2, limit=20)`、`semantic(scope, text, *, limit=20)`、`semantic_mode(scope)`、`contradictions(scope, *, subject=None, state="open")`；`WebTool`、`JobSpec.tools: tuple[WebTool, ...] = ()`、`ArtisanInfo.tools: tuple[WebTool, ...] = ()`、`ConsultId`、`ConsultSpec`、`ConsultStatus`、`WorkshopApi.consult`、`consult_status`；事件 `memory.RelationLinked`、`memory.RelationUnlinked`、`memory.ContradictionFound`、`memory.ContradictionResolved`、`workshop.ConsultStarted`、`workshop.ConsultConcluded`（字段照第 10.2 节表；`by`、`state` 用 `Literal`）。
- 假实现：`FakeMemory` 的关系由生效的 `rel.*` 断言与值为 `ent_` 开头的 `works_at` 断言现算（值不是实体 id 的 `works_at` 不连边，契约稿第 9.1 节），两个方向都可走，`relation_id` 恒为 `None`；矛盾只看本文件常量 `FAKE_SINGLE_VALUED = frozenset({"works_at", "title", "department", "city", "birthday", "gender", "occupation"})`（`predicates.py` 的单值标记由 N5 加，契约稿第 9.1 节，开工前收口 C7）；`semantic` 等于 `find(text=…)`；`semantic_mode` 恒为 `"text"`。`tests/fakes/workshop.py` 加常量 `RESEARCHER = ArtisanInfo(id="researcher", name="调研匠人", specialty="联网调研", accepts=("md",), produces=("md", "html", "docx", "json"), version="1", tools=("web_search", "web_read"))`（不进默认名册，第一版用例不变）；`FakeWorkshop.consult`、`consult_status`，`finish_consult(scope, consult_id)` 把状态改成 `concluded`、`conclusion="比对结论"`、`disagreements=("甲说 A，乙说 B",)`。同一委托同时第二场会诊抛 `ConflictError`（契约稿第 9.2 节）。
- 契约混入类：`MemoryV2Contract`（沿用 `MemoryContract` 的钩子 `make_memory`、`seed_entity`）；`WorkshopV2Contract`（沿用 `make_workshop`，另加钩子 `async finish_consult(ws, scope, consult_id) -> None`）。

- [x] **Step 1: 写失败的测试**

```python
# MemoryV2Contract：实体 ent_zhou「老周」、ent_li「老李」、ent_acme「Acme」
async def test_related_two_hops(self):
    # ent_zhou rel.colleague ent_li（owner_said）；ent_li works_at ent_acme（owner_said）
    rels = await m.related(A, entity_id="ent_zhou", hops=2)
    assert [(r.object_id, r.predicate, r.hops) for r in rels] == [("ent_li", "rel.colleague", 1), ("ent_acme", "works_at", 2)]
    assert [r.hops for r in await m.related(A, entity_id="ent_zhou", hops=1)] == [1]
async def test_related_requires_one_of(self): ...   # 两个都给、都不给、hops=0、hops=4 → ValueError
async def test_related_by_text(self): ...           # related(text="老周") 与 entity_id="ent_zhou" 结果相同
async def test_forgotten_not_in_related_semantic(self): ...   # forget 后 related == []，semantic 不含它
async def test_compartments_not_linked(self): ...   # 在 realm 隔间记的边，private 隔间 related == []
async def test_contradiction_single_valued_only(self):
    # ent_li works_at ent_acme 与 works_at ent_beta 都生效 → 1 条，len(assertion_ids) == 2，state == "open"
    # ent_li rel.colleague ent_zhou 与 rel.colleague ent_wang → 不算矛盾
async def test_semantic_falls_back_to_text_mode(self):
    assert await m.semantic_mode(A) == "text"
    assert {a.id for a in await m.semantic(A, "茶")} == {a.id for a in await m.find(A, text="茶")}

# WorkshopV2Contract：名册 = 第一版的 ARTISAN + RESEARCHER + 只产 png 的 PAINTER
async def test_job_tools_default_empty(self): ...   # JobSpec(...).tools == ()、ARTISAN.tools == ()
async def test_job_tools_must_be_subset_of_card(self):
    # ARTISAN 派 tools=("web_read",) → ValueError；RESEARCHER 派 ("web_read",) → 得到 JobId
async def test_consult_needs_2_to_4_distinct(self): ...   # 1 位、5 位、重复、不认识的 id → ValueError
async def test_consult_rejects_artisan_without_text_output(self): ...   # 含 PAINTER → ValueError
async def test_consult_concluded_lists_disagreements(self):
    cid = await ws.consult(A, ConsultSpec("哪家合适", ("artisan", "researcher"), commission_id="c1"))
    await self.finish_consult(ws, A, cid)
    s = await ws.consult_status(A, cid)
    assert s.state == "concluded" and s.disagreements and len(s.conclusion or "") <= 1000
async def test_one_consult_per_commission(self): ...      # 同一 commission_id 进行中再开 → ConflictError
async def test_consult_status_isolated(self): ...         # B 查 A 的会诊 → NotFoundError

# test_v2_events.py：每个新事件一条合法载荷过 registered(name).model_validate，多一个键被拒
@pytest.mark.parametrize(("name", "payload"), MEMORY_WORKSHOP_SAMPLES)
def test_v2_event_payload_valid_and_strict(name, payload): ...
```

- [x] **Step 2:** `uv run pytest tests/contracts/test_context_apis.py tests/contracts/test_v2_events.py -v`，预期 FAIL：`ImportError: cannot import name 'Relation'`。
- [x] **Step 3:** 实现类型、事件、假实现、混入类与两处 `cast`。
- [x] **Step 4:** `uv run pytest tests/contracts/test_context_apis.py tests/contracts/test_memory_ledger.py tests/contracts/test_workshop_l09.py tests/contracts/test_v2_events.py tests/server/memory tests/server/workshop -q` PASS；`uv run mypy server web cli spec sdk finance plugins evals` 全绿；ruff 全绿。
- [x] **Step 5:** 提交 `W3-0a：记忆的关系、语义与矛盾接口，工坊的联网工具与会诊接口，事件登记与假实现`。

### Task 9: 通知的加法

**Files:**
- Modify: `server/kernel/notify/ports.py`（`Notification` 38–55 行末尾加 `merge`；`NotifySettings` 74–92 行字段末尾加 `push_enabled`）
- Modify: `server/kernel/notify/events.py`（`DeliveryFinished.channel` 65 行加 `"web_push"`；末尾加两个事件）
- Modify: `tests/contracts/notify_suite.py`（加 `NotifierV2Contract` 混入类，**基类不动**）、`tests/contracts/test_notify_port.py`（加两条值测试）、`tests/contracts/test_v2_events.py`（加通知事件样本）

**Interfaces:**
- Produces（契约稿第 9.4、10.2 节）：`Notification.merge: bool = True`；`NotifySettings.push_enabled: bool = True`；`DeliveryFinished.channel: Literal["email", "self_message", "web_push"]`；`notify.PushSubscribed(subscription_id: str, endpoint_host: str, ua_hint: str = Field(max_length=40))`、`notify.PushUnsubscribed(subscription_id: str, reason: Literal["owner", "gone", "expired"])`。
- `NotifierV2Contract`：钩子沿用 `make_notifier(clock, profiles)`，另加 `async merged_events(notifier, scope) -> int`（这位主人 `notify.NotificationMerged` 的条数）。用例：`test_push_enabled_default_true`（`(await n.settings(A)).push_enabled is True`）、`test_merge_false_not_merged_and_delivered`（同 `(kind="decision", ref="dec_1")` 未读时第二条 `merge=False` → `status == "delivered"`、`merged_events == 0`）、`test_merge_default_true_unchanged`（第二条不带 `merge` → 照第一版并进去，`merged_events == 1`）。**本线没有跑它的实现**：`RecordingNotifier` 不做合并，L11 的 `OwnerNotifier` 还不认 `merge`；由 N6 在 `tests/contracts/test_notify_l11.py` 混入（契约稿第 11.1 节，开工前收口 C19）。

- [x] **Step 1: 写失败的测试**

```python
def test_notification_merge_defaults_true():
    assert note().merge is True

def test_settings_push_enabled_default_true():
    assert NotifySettings(time(8), time(22), time(8), 3).push_enabled is True

# test_v2_events.py 加：DeliveryFinished(channel="web_push") 过；PushSubscribed 的 ua_hint 41 字被拒
```

- [x] **Step 2:** `uv run pytest tests/contracts/test_notify_port.py tests/contracts/test_v2_events.py -v`，预期 FAIL：`AttributeError: 'Notification' object has no attribute 'merge'`。
- [x] **Step 3:** 实现；`NotifierV2Contract` 只写类，不建 `Test*` 子类；`uv run pytest tests/contracts/notify_suite.py --collect-only -q` 收集到 0 条（不以 `test_` 开头）。
- [x] **Step 4:** `uv run pytest tests/contracts/test_notify_port.py tests/contracts/test_notify_l11.py tests/server/notify tests/contracts/test_v2_events.py -q` PASS；门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：通知的推送开关与不合并标记、推送事件登记`。

### Task 10: 对外与查证的事件登记、边界合约

**Files:**
- Create: `server/contexts/outbound/__init__.py`、`server/contexts/outbound/events.py`
- Create: `server/contexts/steward/inquiry/__init__.py`、`server/contexts/steward/inquiry/events.py`
- Modify: `.importlinter`（独立合约 22–35 行的 `modules` 加 `server.contexts.outbound`；`ignore_imports` 加 `server.contexts.** -> server.contexts.steward.inquiry.events`）
- Modify: `tests/contracts/test_v2_events.py`（加这 12 个事件的样本）

**Interfaces:**
- Produces（契约稿第 10.2 节表格，字段逐字）：`outbound.DraftCreated`、`DraftEdited`、`DraftDiscarded`、`Sent`、`SendFailed`、`InviteCancelled`、`InvitationSeen`、`InvitationAnswered`；`steward.InquiryOpened`、`InquiryProgressed`、`InquiryResolved`、`InquiryShelved`。取值类字段一律 `Literal`：`origin ∈ {owner_said, butler_drafted, external_derived}`、`by ∈ {owner, butler}`、`basis ∈ {owner_said, grant, silence_rule}`、`signed_as ∈ {owner, butler, butler_unconfirmed}`、`outcome ∈ {failed, unknown}`、`my_response` 同 Task 5（可空）、`response ∈ {accepted, declined, tentative}`；`InquiryOpened.question: str = Field(max_length=120)`。包 `__init__.py` 只有一句 docstring（「对外发送（N1）」「查证（N4）」）。
- 不建 `api.py`：契约稿第 10.2 节只让本线建 `__init__.py` 与 `events.py`。

- [x] **Step 1: 写失败的测试**

```python
OUTBOUND_INQUIRY = ["outbound.DraftCreated", "outbound.DraftEdited", "outbound.DraftDiscarded",
    "outbound.Sent", "outbound.SendFailed", "outbound.InviteCancelled", "outbound.InvitationSeen",
    "outbound.InvitationAnswered", "steward.InquiryOpened", "steward.InquiryProgressed",
    "steward.InquiryResolved", "steward.InquiryShelved"]

def test_all_registered_after_import_event_modules():
    import_event_modules()
    for name in OUTBOUND_INQUIRY: registered(name)

def test_sent_payload_has_no_address_field():
    assert "address" not in registered("outbound.Sent").model_fields
    assert set(registered("outbound.Sent").model_fields) == {"draft_id", "channel", "recipient_ids",
        "decision_id", "basis", "grant_id", "signed_as", "receipt_ref"}

def test_inquiry_question_max_120(): ...        # 121 字被拒
# 外加 OUTBOUND_INQUIRY 每个一条合法样本、多一个键被拒（并进同一个参数化用例）
```

- [x] **Step 2:** `uv run pytest tests/contracts/test_v2_events.py -v`，预期 FAIL：`KeyError`/`not registered: outbound.DraftCreated`。
- [x] **Step 3:** 实现事件与 `.importlinter`。
- [x] **Step 4:** 再跑 PASS；`scripts/ci/boundaries.sh` 最后一行的 `BROKEN_CONTRACTS`、`VIOLATIONS` 不超过 `docs/architecture/boundaries.md` 的基线；门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：对外发送与查证的事件登记，边界合约加 outbound 上下文`。

### Task 11: 治理的公开类型、长期授权与授权契约

**Files:**
- Modify: `server/contexts/governance/api.py`（`PendingDecision` 15–22 行末尾加五个字段；`Record` 25–42 行末尾加 `basis`；`GovernanceApi` 45–60 行之后加授权的值类型、`GrantsApi`、三个错误）
- Modify: `tests/fakes/governance.py`（加 `FakeGrantsApi`）
- Modify: `server/contexts/agenda/api.py`（`CalendarEvent` 73–82 行末尾加 `busy: bool = True`）、`server/contexts/agenda/application/views.py`（`EventView.to_api` 带上 `busy`）、`server/contexts/agenda/application/service.py`（`_event` 读视图的 `busy`）、`tests/fakes/agenda.py`（`FakeAgenda.create_event` 加关键字参数 `busy: bool = True`）——契约稿第 5 节「日程的加法」，开工前收口 C5
- Create: `tests/contracts/grants_suite.py`、`tests/contracts/test_grants_fake.py`

**Interfaces:**
- Consumes: Task 1 的 `GateRequest`、`GateFacts`、`Counterparty`、`GrantMatch`、`GrantLookup`；Task 8 的 `MemoryApi.related`。
- Produces（契约稿第 5、10.3 节原样）：`PendingDecision` 末尾 `wait_until`、`on_silence`、`basis`、`draft_ref`、`action`（都 `= None`）；`Record.basis: str | None = None`；`GrantEffect`、`GrantState`、`CounterpartyRule`、`GrantCondition`、`GrantSchedule`、`GrantScope`、`GrantDraft`、`Grant`、`GrantUse`、`GrantsApi`（八个方法；`propose(scope, draft, *, labels: Sequence[Label] = ())`，`labels` 有外来抛 `GrantInvalid`，开工前收口 C4；`covers(scope, *, action, counterparty_id, now) -> bool` 只看对象规则，开工前评审 R4）；`CalendarEvent.busy`；`GrantNotFound(NotFoundError)`（`code="grant_not_found"`）、`GrantInvalid(InvalidRequestError)`（`code="grant_invalid"`）、`GrantStateConflict(ConflictError)`（`code="grant_state_conflict"`）。构造时就能判的规则写在 `__post_init__` 并抛 `GrantInvalid`：`CounterpartyRule.kind == "peer"`；`GrantSchedule`（`once` 要 `on` 非空且 `day == 0`；`weekly`、`monthly` 要 `on is None`，`day` 分别在 1–7、1–28；`at` 合 `^\d{2}:\d{2}$`；`brief` 1–200 字）；`GrantScope.counterparty_rules` 至少一条。
- 假实现：`FakeGrantsApi(storage: Storage, agenda: AgendaApi, memory: MemoryApi, *, clock: Callable[[], datetime], profiles: OwnerProfiles, oc_actions: frozenset[str])`，同时实现 `GrantsApi` 与 `GrantLookup`；授权存在文档集合 `governance.grant`、用到存在 `governance.grant_use`（契约稿第 12.4 节）；`mark_used` 带 `expected_version=match.version` 写，`put` 时 `ConflictError`（版本冲突）转成交回 `False`；`no_conflict` 用 `agenda.list_events(window)`，除去 `event.id == facts.answers` 的那条（邀请的 `answers` 是 `ext:<source_id>:<external_id>`，与 `CalendarEvent.id` 同形）与 `event.busy is False` 的；`working_hours` 按 `profiles.profile(scope).timezone`；`max_per_week` 数本周（主人时区、周一起）的用到条数；几条都命中取 `created_at` 最早的。
- 契约：`GrantsContract`，钩子 `make_grants(storage, agenda, memory, clock, profiles, oc_actions) -> GrantsApi & GrantLookup`（契约稿第 11.1 节，开工前收口 C3）。时钟起点 `2026-12-01T02:00Z`（上海周二 10:00），主人 A 时区 `Asia/Shanghai`，`OC = {"outbound.send_mail", "outbound.send_message", "outbound.send_invite", "outbound.respond_invite"}`。

- [x] **Step 1: 写失败的测试**（`GrantsContract`；`BUTLER = scope_for("own_a", Actor("butler", "butler"))`）

```python
async def test_propose_then_confirm_by_owner_only(self):
    g = await api.propose(BUTLER, draft_for("fake.contact:1"))
    assert g.state == "proposed" and g.id.startswith("grt_")
    g = await api.confirm(A, g.id)
    assert g.state == "active" and g.confirmed_at == T0 and [x.id for x in await api.active(A)] == [g.id]
async def test_butler_confirm_denied(self): ...       # 管家 confirm/revoke/extend → PermissionDeniedError
async def test_tainted_propose_invalid(self): ...     # propose(BUTLER, draft, labels=(OWNER_LABEL, EXTERNAL_LABEL)) → GrantInvalid；labels=(OWNER_LABEL,) 过
async def test_until_required_max_365(self): ...      # until=T0+366d、T0-1s → GrantInvalid；T0+365d 过
async def test_non_oc_action_invalid(self): ...       # actions=("agenda.create_todo",) → GrantInvalid
async def test_peer_rule_invalid(self): ...           # CounterpartyRule("peer", ...) → GrantInvalid
async def test_schedule_once_requires_on(self): ...   # once 无 on、weekly 带 on、once day=1 → GrantInvalid；once 的 on 晚于 until 日期 → propose 抛 GrantInvalid
async def test_match_counterparty_contact(self):
    # 授权：effect commitment、actions (respond_invite,)、contact fake.contact:1
    m = await api.match(req(COMMITMENT, "outbound.respond_invite", cp="fake.contact:1"), now=T0)
    assert m is not None and m.grant_id == g.id and m.version is not None
    # 换对方 fake.contact:2 → None；效应 OUTWARD → None；facts.counterparty 为空 → None
async def test_match_relation_rule_via_memory(self):
    # 记忆：ent_zhou rel.colleague ent_self（owner_said）；规则 relation rel.colleague
    # 对方 ent_zhou → 命中；对方 fake.contact:9（非 ent_）→ None；同一条关系 provenance=pending → None
async def test_no_conflict_condition(self):
    # window 2026-12-02 06:00–07:00Z；日历有 06:30–07:30 的日程 → None；该日程 id == facts.answers → 命中；
    # 同一日程 busy=False → 命中；window=None → None
async def test_working_hours_condition_owner_timezone(self):
    # 09:00–18:00、weekdays 1-5：2026-12-01 01:30–02:30Z（上海 09:30–10:30）命中；10:30–11:30Z（上海 18:30）None；2026-12-05 02:00Z（周六）None
async def test_max_per_week_counts_uses(self):
    # n=1：mark_used 一次 → True；再 match → None；时钟拨到 2026-12-06T16:00Z（上海周一 00:00）→ 又命中
async def test_revoked_or_expired_never_match(self):
    # revoke 后同一请求立即 None；until=T0+1h 的授权，时钟 +2h → None，且不在 active() 里
async def test_covers_counterparty_only(self):
    # 开工前评审 R4。授权：actions (respond_invite,)、contact fake.contact:1、条件 no_conflict；日历在 window 里有忙的日程
    # covers(A, action="outbound.respond_invite", counterparty_id="fake.contact:1", now=T0) is True，而 match(...) is None
    # counterparty_id="fake.contact:9" → False；action="outbound.send_mail" → False；revoke 后 → False；B 的作用域 → False
async def test_mark_used_after_revoke_returns_false(self): ...
async def test_mark_used_enforces_max_per_week_under_race(self):
    # n=1：两次 match 拿到同一 version，两个各自 unit_of_work 里并发 mark_used（asyncio.gather）→ 恰好一个 True
async def test_uses_lists_decisions(self): ...        # uses(A, g.id) == [GrantUse(T0, "dec_1", action, ("fake.contact:1",))]
async def test_earliest_created_wins(self): ...
async def test_isolation_between_owners(self): ...    # B get → None；B match 同一请求 → None
```

- [x] **Step 2:** `uv run pytest tests/contracts/test_grants_fake.py -v`，预期 FAIL：`ImportError: cannot import name 'GrantsApi'`。另在 `tests/server/agenda/test_service.py` 加 `test_list_events_carries_busy`（外部日程标空闲 → `CalendarEvent.busy is False`；本地日程 → `True`），预期 FAIL：`TypeError`/`AttributeError`。
- [x] **Step 3:** 实现。
- [x] **Step 4:** `uv run pytest tests/contracts/test_grants_fake.py tests/contracts/test_context_apis.py tests/contracts/test_agenda_real.py tests/server/agenda tests/server/governance -q` PASS；门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：长期授权的值类型、GrantsApi、等我与留痕的新字段，日程带忙闲，假实现与授权契约`。

### Task 12: 假闸门的第二版表与第二版闸门契约

**Files:**
- Create: `tests/fakes/gate_v2.py`（第二版判定、`FakeGrants`、`FakeSilence`、`FakeOwnerWords`；`settle`、`withdraw` 由 W3-0b Task 5 加进这个文件）
- Modify: `tests/fakes/gate.py`（`TableGate.__init__` 93–99 行加关键字参数并委托给 `gate_v2`；`record` 132–141 行改为「放行或 `approved` 的 `confirm`」才能记结果（W3-0b Task 5 再加 `silence_act`）；`resolve` 143–149 行第二版下记 `basis="owner_said"`；文件末尾转出新类）
- Modify: `tests/contracts/gate_suite.py`（文件末尾加 `DecisionView`、`GateV2Contract`；`GateContract` 不动）
- Create: `tests/contracts/silence_suite.py`（`SilenceContract`，本线不跑）
- Create: `tests/contracts/test_gate_table_v2.py`

**Interfaces:**
- Consumes: Task 1 全部类型；W3-0b Task 2 已提交的 `server/kernel/gate/policy.py`（`judge`、`PolicyContext(table=…, vouched=…)`、`needs_grant`、`needs_silence`、五个理由常量）与 `server/kernel/gate/seal.py`（`SealKey`、`screen_owner_said`）；第一版 `TableGate`、`FakeBudget`、`FakeClock`、`MemoryStorage`。
- Produces：
  - `TableGate(budget, *, grants: GrantLookup | None = None, silence: SilencePlanner | None = None, table: Literal["v1", "v2"] = "v1", clock: Callable[[], datetime] | None = None, seal_key: SealKey | None = None)`；`table="v2"` 时判定前先调 W3-0b Task 2 的 `seal.screen_owner_said(request, seal_key)`，交回的请求与真假（进 `PolicyContext.vouched`）用于其后各步（开工前评审 R3）；`table="v1"` 时给了 `grants`、`silence` 或 `seal_key` 抛 `ValueError`（与契约稿第 3.1 节 `judge` 的同一条规矩），判定走第一版原来的私有表、一字不改；`table="v2"` 时 `clock` 必填，判定**调同一份 `policy.judge(request, PolicyContext(..., table="v2"))`**（契约稿第 11.2 节），问授权、问久不回分别以 `policy.needs_grant`、`policy.needs_silence` 为准。R11 放行时在内部 `MemoryStorage` 的同一个 `unit_of_work` 里调 `grants.mark_used`，交回 `False` 以 `PolicyContext(grant=None, silence=None, table="v2")` 重判（落 R12、不给 `wait_until`）。`DecisionRecord` 加 `basis`、`grant_id`、`wait_until`、`resolution`、`facts`。`.grant_used: list[tuple[str, str]]`（主人、判定号）；`.requests: list[GateRequest]`（收到的请求按先后，W3-0b 的总线测试读它）。
  - 理由字串由 `policy.py` 的常量给（`R10_REASON`、`R11_PREFIX`、`R12_REASON`、`R12_TAINTED_REASON`、`R13_REASON`），契约用例里写字面量，逐字等于契约稿第 3.2 节：「你亲口说了发什么、发给谁」「按你给的长期授权：{summary}」「要先给你看过再办」「这件事碰过外面读来的内容，要你看过再办」「付款与组织审批还没有，这件事不能办」。
  - `FakeGrants(match: GrantMatch | None = None, *, mark_used: bool = True, raise_if_called: bool = False)`：`.calls: list[GateRequest]`、`.used: list[str]`（判定号）；`raise_if_called` 时任何调用抛 `AssertionError("不该问授权")`。`FakeSilence(plan: SilencePlan | None = None)`：`.calls`。`FakeOwnerWords(vouch: bool | Callable[[Scope, str, GateFacts], bool] = True)`：`.calls: list[tuple[str, GateFacts]]`。
  - `gate_suite.py`：`DecisionView(verdict, basis, grant_id, wait_until, waiting: bool, resolution: str | None)`；`GateV2Contract` 钩子 `make_gate(budget, *, grants, silence, clock: FakeClock, seal_key: SealKey) -> Gate`（套件每例造一把 `SealKey()` 交给钩子，管家的 R10 请求由套件用它盖戳；开工前评审 R3）、`async view(gate, scope, decision_id) -> DecisionView`、`async grant_used(gate, scope) -> list[str]`（契约稿第 11.1 节，开工前收口 C20）。**不建局部协议 `V2Gate`**：`settle`、`withdraw` 的用例在 W3-0b Task 5 随协议一起加（开工前收口 C1）。
  - `silence_suite.py`：`SilenceContract`，钩子 `make_planner(clock: FakeClock, settings: NotifySettings, profiles: OwnerProfiles, *, enabled: bool = True, hours: int = 24) -> SilencePlanner`。

- [x] **Step 1: 写失败的测试**（`GateV2Contract`；`T = FakeClock(2026-12-01T02:00Z)`；`BUTLER` 作用域；`oc(...)` 造 `OUTWARD`、`target="fake.contact:1"`、`facts=GateFacts(counterparty=(Counterparty("fake.contact:1", "老张"),), content=("老张，我晚十分钟到",))` 的请求）

```python
@pytest.mark.parametrize(("case", "verdict", "basis"), [
    ("R0", "deny", None), ("R1", "deny", None), ("R2", "deny", None), ("R3", "allow", None),
    ("R4", "allow", None), ("R7", "deny", None), ("R8", "allow", None), ("R9", "deny", None),
    ("R10", "allow", "owner_said"), ("R11", "allow", "grant"), ("R12", "confirm", None),
    ("R12_wait", "confirm", None), ("R12_tainted", "confirm", None), ("R13", "deny", None)])
async def test_v2_table(self, case, verdict, basis): ...     # 每行一个固定请求（见 V2_ROWS）；R10 行 = 管家、OWNER_SAID、evidence_ref、非 T、用 seal_key 盖了戳
async def test_r10_requires_bus_vouch(self):
    # 开工前评审 R3。管家、OWNER_SAID、evidence_ref="msg_1"、非 T、facts 齐全：
    # 没盖戳 → confirm、basis None；另一把 SealKey 盖的 → 同；给请求 A 盖的戳挪到只改了 facts.content 的请求 B → 同；
    # 匠人执行者、同一把钥匙盖了戳 → 同；正确盖戳 → allow、basis "owner_said"；主人本人不盖戳 → allow
async def test_new_reasons_exact(self):
    # R10 → "你亲口说了发什么、发给谁"；R11（summary「老周约的会」）→ "按你给的长期授权：老周约的会"；
    # R12 → "要先给你看过再办"；R12_tainted → "这件事碰过外面读来的内容，要你看过再办"；
    # MONEY、APPROVAL → "付款与组织审批还没有，这件事不能办"
async def test_r12_wait_records_wait_until(self):
    # FakeSilence(SilencePlan(T+24h, T+22h))、on_silence="do" → decision.wait_until == T+24h
async def test_r1_beats_grant(self): ...                  # 外来标签 + change=modify + 有授权 → deny，FakeGrants.calls == []
async def test_r2_beats_owner_said_and_grant(self): ...   # EXTERNAL_DERIVED + evidence_ref + 授权 → deny
async def test_tainted_butler_never_r10_r11(self): ...    # 外来标签 + OWNER_SAID + evidence_ref + 授权 → confirm，basis None
async def test_owner_actor_r10_even_tainted(self): ...    # 执行者主人本人 + 外来标签 + OWNER_SAID → allow，basis owner_said
async def test_butler_owner_said_without_evidence_is_r12(self): ...   # 盖了戳但 evidence_ref=None 仍 R12
async def test_r12_no_wait_until_when_tainted_or_answers_or_no_on_silence(self):
    # 三种：外来标签；facts.answers="inv_1"；on_silence=None → wait_until is None 且 FakeSilence.calls == []
async def test_money_never_reaches_grant_lookup(self): ...   # FakeGrants(raise_if_called=True)，MONEY/APPROVAL → deny
async def test_grant_used_event_same_tx(self): ...      # R11 后 grant_used(gate, A) == [decision_id]
async def test_mark_used_false_rejudges_to_r12_without_wait_until(self):
    # FakeGrants(match, mark_used=False) + FakeSilence(plan) → confirm、wait_until None、grant_used == []
async def test_confirm_sets_waiting(self): ...          # view(...).waiting is True、resolution is None
async def test_v1_table_unchanged_when_table_v1(self): ...   # make_gate 的 v1 表：R0–R9 理由字串逐字
```

  `test_gate_table_v2.py`：`TestTableGateV2(GateV2Contract)`；另有 `test_v1_table_rejects_grants_args`（`TableGate(budget, grants=FakeGrants())` → `ValueError`）与 `test_v1_table_unchanged`（`TestTableGate` 原样在 `test_gate_table.py` 里跑，不改那个文件）。

  `SilenceContract`（只写，不建 `Test*` 子类；主人 A 在上海，静默 22:00–08:00；`T0 = 2026-12-01T02:00Z` 即上海 10:00）：
  `test_default_24h`（无期限 → `wait_until == T0+24h`、`remind_at == T0+22h`）；`test_deadline_minus_2h_when_earlier`（期限 T0+10h → `wait_until == T0+8h`、`remind_at == T0+6h`）；`test_too_close_no_plan`（期限 T0+2h20m → `None`）；`test_remind_at_2h_before`（期限 T0+5h → `remind_at == T0+1h`）；`test_remind_moved_before_quiet_hours`（发起上海 12-01 14:00、期限上海 12-02 10:00 → `wait_until` 上海 12-02 08:00、`remind_at` 上海 12-01 21:45）；`test_no_wait_when_whole_wait_inside_quiet_hours`（发起上海 23:00、期限次日 07:30 → `None`）；`test_disabled_no_plan`；`test_none_for_tainted_external_answers_money`（四种各 `None`）；`test_hours_setting_1_to_168`（`hours=1` → `wait_until == T0+1h`；`hours=0`、`169` → `make_planner` 抛 `ValueError`）。

- [x] **Step 2:** `uv run pytest tests/contracts/test_gate_table_v2.py -v`，预期 FAIL：`TypeError: TableGate.__init__() got an unexpected keyword argument 'table'`。
- [x] **Step 3:** 实现 `gate_v2.py` 与 `gate.py` 的委托。
- [x] **Step 4:** `uv run pytest tests/contracts/test_gate_table_v2.py tests/contracts/test_gate_table.py tests/server/governance/test_policy_v2.py tests/server/notify/test_delivery.py -v` PASS；`uv run pytest tests/contracts/silence_suite.py --collect-only -q` 收集 0 条；门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：假闸门的第二版判定表，脚本化授权、久不回与「主人说的」假实现，第二版闸门与久不回契约`。

### Task 13: 体验形状的加法

**Files:**
- Modify: `spec/experience/v1/conversation-message.schema.json`（`$defs.card.oneOf` 里 `decision` 一支加四个可选属性；`oneOf` 末尾加 `draft`、`grant`、`inquiry`、`consult` 四支）
- Modify: `tests/fakes/experience_samples.py`（`CONVERSATION_MESSAGE_VALID` 加一条带全部新卡的消息；`INVALID_CARDS` 加六条）
- Modify: `tests/spec/test_experience_schemas.py`（加两例）

**Interfaces:**
- Produces（契约稿第 6.3、10.3 节）：`decision` 加可选 `wait_until`（`string`、`date-time`）、`on_silence`（`enum ["do","skip"]`）、`basis`（`enum ["owner_said","grant","silence_rule"]`）、`draft_ref`（`string`）——都不进 `required`，与「为空就不出键」对上。四种新卡 `additionalProperties: false`，**全部字段都 `required`**，可空的写 `["string","null"]`：`draft`（`draft_id`、`channel` enum 4、`to: string[]`、`subject`、`preview` maxLength 500、`sign_as` enum 3、`decision_id`）；`grant`（`grant_id`、`state` enum 4、`summary`、`counterparty`、`actions`、`conditions`、`until` date-time、`reading` enum 2）；`inquiry`（`inquiry_id`、`question`、`state` enum 4、`findings` 每条 maxLength 200、`sources` 每项是两元数组 `prefixItems [string, string]`、`items: false`、`agreeing_sources` integer ≥ 0）；`consult`（`consult_id`、`question`、`artisan_ids`、`state` enum 3、`conclusion`、`disagreements`）。W3-0b Task 11 的 `_card_json` 照此总是输出这些键（契约稿第 6.3 节，开工前收口 C13）。

- [x] **Step 1: 写失败的测试**

```python
# experience_samples.py：CONVERSATION_MESSAGE_VALID 加 m-6，cards 依次为
#   decision（带 wait_until、on_silence="do"、basis="grant"、draft_ref）、draft、grant、inquiry、consult
# INVALID_CARDS 加：draft.channel="fax"；decision.on_silence="maybe"；grant.reading="x"；
#   inquiry.findings 含 201 字；draft.preview 501 字；consult 缺 state

def test_v1_message_samples_unchanged():
    assert [m["id"] for m in s.CONVERSATION_MESSAGE_VALID[:2]] == ["m-1", "m-2"]   # 第一版样例原样在前

def test_inquiry_source_pair_strict():
    m = copy.deepcopy(s.CONVERSATION_MESSAGE_VALID[2]); inquiry_card(m)["sources"] = [["标题"]]
    assert not _validator("conversation-message").is_valid(m)
```

- [x] **Step 2:** `uv run pytest tests/spec/test_experience_schemas.py -v`，预期 FAIL：`conversation-message-valid-2` 不过（`oneOf` 不认 `draft`）。
- [x] **Step 3:** 改 schema。
- [x] **Step 4:** `uv run pytest tests/spec tests/server/steward/test_merge_review.py tests/server/steward/test_http.py tests/web/v1/test_fixtures.py -q` PASS（第一版的卡片 JSON 仍过）；门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：对话消息形状加拟稿、授权、查证、会诊四种卡与等我卡的四个可选键（spec 只加不改）`。

### Task 14: 组合用的假实现接上第二版端口

**Files:**
- Modify: `tests/fakes/composition.py`（`fake_ports` 63–106 行加关键字参数 `v2`；`wire` 109–113 行、`compose` 116–118 行）、`tests/fakes/composition_filler.py`（`fake_ports()` 改成 `fake_ports(v2=composer.v2_active())`，契约稿第 11.2 节「认识全部新端口」）
- Create: `tests/server/test_v2_fake_composition.py`

**Interfaces:**
- Consumes: Task 5–12 的全部假实现与 `InMemoryVectorIndex`；Task 2 的 `v2_active`。
- Produces: `fake_ports(*, v2: bool = False) -> dict[type[Any], object]`：`v2=False` 时与现在逐项相同；`v2=True` 时另加 `OutboundDirectory: FakeOutboundDirectory()`、`WebReader: FakeWebReader({}, gate=gate)`、`Embedder: FakeEmbedder(budget=budget)`、`VectorIndex: InMemoryVectorIndex()`、`GrantsApi` 与 `GrantLookup`（同一个 `FakeGrantsApi(storage, agenda, memory, clock=now, profiles=profiles, oc_actions=OC_COMMANDS)`）、`SilencePlanner: FakeSilence()`、`OwnerWords: FakeOwnerWords()`，`Gate` 换成 `TableGate(budget, grants=grants, silence=silence, table="v2", clock=now)`；`wire(composer, *, without=(), v2=False)`；`compose(composer)` 与 `composition_filler.compose` 都用 `composer.v2_active()` 决定 `v2`（W3-0b Task 1 已提交）。`OC_COMMANDS` 常量放本文件（四个 `outbound.*` 发送与回复命令名）。W3-0b Task 16 的 `test_v2_wiring` 靠 `composition_filler` 给没交出的第二版端口补假。

- [x] **Step 1: 写失败的测试**

```python
NEW_PORTS = {OutboundDirectory, WebReader, Embedder, VectorIndex, GrantsApi, GrantLookup, SilencePlanner, OwnerWords}

def test_v2_off_ports_unchanged():
    assert not (set(fake_ports()) & NEW_PORTS)

def test_v2_on_adds_ports_and_shares_grants():
    ports = fake_ports(v2=True)
    assert NEW_PORTS <= set(ports) and ports[GrantsApi] is ports[GrantLookup]

def test_compose_all_with_fakes_when_v2_on():
    composer = compose_all(config_with(v1=True, v2=True), modules=["tests.fakes.composition"])
    assert isinstance(composer.port(OutboundDirectory), FakeOutboundDirectory)

@pytest.mark.v2_off
def test_compose_all_with_fakes_default_has_no_v2_ports(): ...

def test_filler_fills_v2_ports_when_on():
    composer = compose_all(config_with(v1=True, v2=True), modules=["tests.fakes.composition_filler"])
    assert isinstance(composer.port(OutboundDirectory), FakeOutboundDirectory)
```

- [x] **Step 2:** `uv run pytest tests/server/test_v2_fake_composition.py -v`，预期 FAIL：`TypeError: fake_ports() got an unexpected keyword argument 'v2'`。
- [x] **Step 3:** 实现。
- [x] **Step 4:** `uv run pytest tests/server/test_v2_fake_composition.py tests/server/test_v1_composition.py tests/server/test_v1_wiring.py tests/evals -q` PASS；门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：组合用的假实现在第二版开着时接上全部新端口`。

### Task 15: 前端占位与第 3 波依赖

**Files:**
- Create: `web/static/v1/push.js`、`web/static/v1/sw.js`、`web/static/v1/locales/push.zh.js`、`web/static/v1/locales/push.en.js`（各只有一行注释，说明「第 3 波 N6 填写；W3-0a 建占位」）
- Modify: `web/static/v1/index.html`（45 行 `en.js` 之后加两个语言包的脚本标签；62 行 `overview.js` 之后、63 行 `shell.js` 之前加 `push.js`；28–43 行的按需清单加 `"sw.js"` 键——`sw.js` 不是首屏脚本，`tests/web/v1/test_static.py::test_manifest_covers_every_lazy_script_with_current_fingerprint` 要求它在清单里，契约稿第 11.4 节，开工前收口 C14）
- Modify: `pyproject.toml`（`dependencies` 15–43 行加 `"numpy>=1.26"`、`"pywebpush>=2.0"`、`"trafilatura>=1.12"`）、`uv.lock`

- [x] **Step 1:** 建四个占位文件；改 `index.html`；`uv run python -m web.v1_assets` 刷新指纹（输出「已刷新 …/v1/index.html」）。
- [x] **Step 2:** `uv run pytest tests/web/v1/test_static.py tests/web/test_static.py -v`，PASS（指纹跟随字节、清单覆盖全部按需脚本、语言包键一致、v1 脚本无中日韩字面量）。
- [x] **Step 3:** 加依赖；`uv lock`（要联网：`pypi.org`、`files.pythonhosted.org`）；`uv sync --all-extras`；`uv run python -c "import numpy, pywebpush, trafilatura; print('ok')"` 输出 `ok`。
- [x] **Step 4:** 门禁全绿。
- [x] **Step 5:** 提交 `W3-0a：推送脚本与语言包占位、主壳脚本标签，第 3 波依赖 numpy、pywebpush、trafilatura`。

### Task 16: 活文档

**Files:**
- Modify: `docs/architecture/README.md`（加「第二版契约（W3-0a）」一段：新端口与所在文件、`v2` 开关与 `v2_active`、`XUANPU_TEST_V2`、`V2Contract` 混入类的用法——第 3 波各线做真实现时把它混进自己的 `Test*` 类）
- Modify: `docs/guides/testing.md`（开关一节加 `XUANPU_TEST_V2`：取值、与 `XUANPU_TEST_V1=off` 不能同给、`v2_off` 标记）

- [x] **Step 1:** 写两处；`docs/guides/testing.md` 里的命令只写本线 Task 3 Step 4 实际跑过的那几条与输出。
- [x] **Step 2:** `uv run pytest tests/cli/test_examples_and_docs.py -q` PASS。
- [x] **Step 3:** 提交 `W3-0a：活文档补第二版契约与测试开关`。

### Task 17: 交接检查点（不合并）

**Files:** 不改代码；结果写进 `$TMPDIR/w3-0a-handoff.md`，交给协调者，并在 W3-0b Task 20 的合并说明里引用。

本任务不是验收：W3-0 只在 W3-0b Task 20 合并验收一次（契约稿第 14.1 节）。这里只确认本计划做完的部分是绿的，再交接给 W3-0b Task 3 起。

- [x] （协调者定：全量与基线比对推到 W3-0b Task 20 一并做；这里只跑了契约、第二版、规范、元测试等子集，开关关 1583 passed、开 1580 passed 3 skipped [v2_off]，门禁与越界 3/389 全绿）**Step 1: 关着时逐字不变（中间结果）**。重跑 Task 0 的四条命令，写进 `$TMPDIR/w3-0a-after/`：`comm -23 $TMPDIR/w3-0a-baseline/pytest.txt $TMPDIR/w3-0a-after/pytest.txt` 为空（基线里每条用例结果不变）；`diff` e2e 与两份评测报告为空（例外只有契约稿第 8.2 节的 `indexing` 键，见 Task 7）。不为空就停下查，不带着差异交接。基线目录留着，W3-0b Task 20 的最终比对用同一份基线。
- [x] （协调者定：全量与基线比对推到 W3-0b Task 20 一并做；这里只跑了契约、第二版、规范、元测试等子集，开关关 1583 passed、开 1580 passed 3 skipped [v2_off]，门禁与越界 3/389 全绿）**Step 2: 开着时**：`XUANPU_TEST_V2=on uv run pytest -q` 全绿（跳过的只多 `[v2_off]` 一类）；记下跳过条数。
- [x] （协调者定：全量与基线比对推到 W3-0b Task 20 一并做；这里只跑了契约、第二版、规范、元测试等子集，开关关 1583 passed、开 1580 passed 3 skipped [v2_off]，门禁与越界 3/389 全绿）**Step 3: 门禁**：`uv run pytest -q`、`uv run ruff check --select F,S108,I,TC server web cli spec sdk finance tests plugins evals`、`uv run mypy server web cli spec sdk finance plugins evals` 三者全绿；`scripts/ci/boundaries.sh` 最后一行数字不超过 `docs/architecture/boundaries.md` 的基线。
- [x] **Step 4: 契约覆盖表**：逐条对契约稿第 11.1 节，列三栏：本计划写了且有 `Test*` 在跑的契约类；本计划写了、要归属线混入的（`SilenceContract` → N3、`NotifierV2Contract` → N6、`MemoryV2Contract` 的真实现 → N5、`WorkshopV2Contract` 的真实现与 `test_findings_json_shape_v1` → N7）；留给 W3-0b 的（`GateV2Contract` 的 `settle`、`withdraw` 用例与 `GovernedGate` 子类、`DeferredContract`、`OwnerWordsContract`、`StewardExtensionContract`、`test_carried_labels_make_tainted`、`test_allow_path_context_has_basis_and_grant_id`、`test_confirm_sets_waiting_and_requests_decision`）。
- [x] **Step 5: 交接**：把 Step 1–4 的结果交给协调者；协调者看过后，执行者接着做 [W3-0b 计划](2026-12-02-w3-0b-gate-deferred.md) Task 3。不合并、不打标签、不推送。

---

## 契约稿缺口（已收口）

本计划写成时列出的 18 条缺口（a1–a18）已在开工前由收口人逐条处理，结论写进契约稿各节，对照表在契约稿第 17 节末「开工前收口」。本计划正文已按结论改过：

| 缺口 | 结论 | 契约稿 |
| --- | --- | --- |
| a1 `Gate.settle`/`withdraw` 进协议 | W3-0b Task 5 同一提交改协议与全部实现者；本计划不用 `V2Gate` | C1，第 3.1 节 |
| a2 `Composer.v2_active` 的先后 | 串行后先有它，Task 4 直接用 | C2，第 12.2 节 |
| a3 `GrantsContract` 钩子 | 六个参数；N2 现取 OC 命令名 | C3，第 5、11.1 节 |
| a4 `propose` 没有标签 | 加 `labels=()`，`test_tainted_propose_invalid` 保留 | C4，第 5 节 |
| a5 `CalendarEvent` 没有 `busy`、认不出被回应的邀请 | 加 `busy`（Task 11）；邀请的 `answers` 是 `ext:<source_id>:<external_id>` | C5，第 3.1、5 节 |
| a6 向量索引与 `OwnerInventory` | `index_entries` 加 `erase`；N5 经 `Exportable` 接注销 | C6，第 8.3 节 |
| a7 单值谓词与 `works_at` 的边 | 假实现用常量；N5 加 `single_valued` | C7，第 9.1 节 |
| a8 `TableGate` 依赖 `policy.py` | 串行后判定表先提交，不 cherry-pick | C8，第 14.1 节 |
| a9 `SendRejected.code` 撞名 | `reject_code` | C10，第 7 节 |
| a10 `indexing` 键 | 第 14 节第 1 条唯一例外；前端与手写夹具归 N8 | C11，第 8.2、14 节 |
| a11 几处错误类型 | 照本计划写进契约 | C12，第 7、8.2、9.2 节 |
| a12 新卡哪些键必出 | 全部 `required`、总出键 | C13，第 6.3、10.3 节 |
| a13 `sw.js` 进按需清单 | 照本计划写进契约 | C14，第 11.4 节 |
| a14 合并方式 | 一个分支 `v2/w3-0`，一次合并 | C15，第 14.1 节 |
| a15 测试开关 | 写进契约，校验只看显式写的 | C16，第 12.1 节 |
| a16 分界之外的文件 | 列进第 14.1 节 | C17，第 14.1 节 |
| a17 本计划跑不了的契约用例 | 归 W3-0b 或 N7 | C18，第 11.1 节 |
| a18 已被继承的契约基类 | `V2Contract` 混入类 | C19，第 11.1 节 |
