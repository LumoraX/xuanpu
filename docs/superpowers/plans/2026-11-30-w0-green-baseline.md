# W0a 绿基线 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. 修真坏了的测试时另用 superpowers:systematic-debugging。

**Goal:** 单独检出、没有外部服务的机器上 `uv run pytest` 全绿，服务齐全的 CI 上带标记的用例也全绿，让第 1 波每条线都能用「全绿」判断自己有没有弄坏东西。

**Architecture:** 不加功能。按原因把红测试分四类（要外部服务、要仓外的东西、真的坏了、文档不全），每类用固定做法处理：标记加探测跳过、样本进仓、查根因修、补文档。

**Tech Stack:** pytest 标记与 `conftest.py` 探测、GitHub Actions 服务容器。

**Spec:** [`docs/superpowers/specs/2026-11-30-w0-green-baseline.md`](../specs/2026-11-30-w0-green-baseline.md)

## Global Constraints

- 不改测试的断言来迁就错的行为；确认测试本身写错时，提交说明里写明理由。
- 修代码只改让测试变绿所必需的最小范围；不顺手重构。
- 每个跳过都要带原因字符串，原因说清缺什么（例：「没有可用的 Postgres：未设置 XUANPU_TEST_PG_DSN，也没有 Docker」）。
- 只碰规范归属表里 W0a 名下的文件；与 W0b 并行，避开 `server/kernel/storage/**`、`server/api/app.py`、`server/kernel/config.py`。如果某个红测试的根因在这些文件里，记下来交给 W0b，不在本线改。

## Review Focus

1. **探测误判导致静默跳过**：CI 里明明开了 Postgres，探测失败就把整组跳过，表面全绿。CI 任务要在有服务时断言「带 `postgres` 标记的用例跳过数为 0」。（Task 1）
2. **挂住而不是失败**：要本机端口的用例在沙盒里挂住（moto）。探测必须在 2 秒内给出结论，并且整个测试会话设 `faulthandler_timeout`。（Task 1）
3. **修唤醒测试时改了时序却掩盖了竞态**：`CancelledError` 转 `TimeoutError`、`Invalid delay: NaN` 要找到根因，不能只放宽超时。修完连跑 20 遍不红。（Task 3）
4. **财务标记漏网**：`tests/finance` 之外引用财务代码的测试（例如 `tests/cli` 里的）也要一起标，否则默认运行仍会红。（Task 4）
5. **样本复制过时**：从 `../lumorax-catalog` 复制进来的样本要写明来源版本，免得日后仓外更新而仓内不知道。（Task 2）

---

### Task 1: 外部服务的标记与探测

**Files:**
- Modify: `pyproject.toml`（`[tool.pytest.ini_options]` 加 `markers` 与 `faulthandler_timeout = 300`）
- Create: `tests/conftest.py`（会话级探测：Postgres、Docker、本机端口、外网；按标记跳过）
- Modify: 出错的约 100 项所在的测试文件，加上对应标记；`tests/server/test_objectstore.py` 标 `local_port`
- Modify: `.github/workflows/ci.yml`（开 Postgres 服务；一个任务跑默认集，一个任务跑 `-m "postgres or docker or local_port"` 并断言跳过数为 0）
- Test: `tests/test_markers.py`

- [ ] **Step 1: 写失败的测试**

```python
def test_markers_registered(pytestconfig):
    registered = {m.split(":")[0] for m in pytestconfig.getini("markers")}
    assert {"postgres", "docker", "local_port", "network", "external_repo", "finance"} <= registered

def test_local_port_probe_is_fast():
    started = time.monotonic()
    probe_local_port()
    assert time.monotonic() - started < 2.0
```

- [ ] **Step 2:** 运行 `uv run pytest tests/test_markers.py -v`，预期 FAIL。
- [ ] **Step 3:** 实现探测（`probe_postgres()`、`probe_docker()`、`probe_local_port()`、`probe_network()`，各返回 `str | None`，None 表示可用，字符串是跳过原因）与 `pytest_collection_modifyitems` 钩子。逐个跑出错的文件，判断属于哪个标记，加上。
- [ ] **Step 4:** 在沙盒里跑 `uv run pytest -q`，预期出错数为 0；把仍失败的列表存进 `tests/BASELINE_FAILURES.txt`（临时文件，Task 5 删掉）。
- [ ] **Step 5:** 提交：`W0a：外部服务的测试标记与快速探测`。

### Task 2: 仓外依赖的样本进仓

**Files:**
- Create: `tests/fixtures/catalog/`（`test_travel_skills.py`、`test_demo_artisans.py`、`tests/server/test_marketplace.py`、`test_skill_assembly.py` 用到的最小样本），`tests/fixtures/catalog/SOURCE.md` 写来源仓库、提交号与日期
- Modify: 上面四个测试文件，改读仓内样本；样本确实复制不了的用例标 `external_repo`
- Test: 这四个文件本身

- [ ] **Step 1:** 在没有 `../lumorax-catalog` 的检出里运行这四个文件，记录失败。
- [ ] **Step 2:** 找出每个用例实际读到的文件，复制最小集合进 `tests/fixtures/catalog/`。
- [ ] **Step 3:** 改路径常量；再跑，预期 PASS 或带原因跳过。
- [ ] **Step 4:** 在有 `../lumorax-catalog` 的检出里再跑一次，结果相同。
- [ ] **Step 5:** 提交：`W0a：仓外目录的测试样本进仓`。

### Task 3: 管家测试的真故障

**Files:**
- Modify: 根因所在的代码（预计在 `server/contexts/steward/butler/{wakeup,wake_bus,wake_apply,session_queue,dispatcher}.py` 或 `groups/` 下），以及确实写错了的测试
- Test: `tests/server/butler/**`

按 superpowers:systematic-debugging 的四步走，每个根因一个子循环：

- [ ] **Step 1:** `uv run pytest tests/server/butler -q` 列出全部失败，按报错信息归组（`TimeoutError`、`Invalid delay: NaN`、断言不符……）。
- [ ] **Step 2:** 对每一组：先写一个只复现这一组根因的最小测试（放在对应测试文件里，名字以 `test_regression_` 开头），确认它红。
- [ ] **Step 3:** 修根因；该最小测试与这一组的原失败用例一起变绿。
- [ ] **Step 4:** `for i in $(seq 20); do uv run pytest tests/server/butler -q -x || break; done`，20 遍都绿。
- [ ] **Step 5:** 每个根因一次提交，说明里写清症状、根因、修法。

### Task 4: 财务冻结

**Files:**
- Create: `tests/finance/conftest.py`（整目录标 `finance`）
- Modify: `tests/` 下其他引用 `finance` 的测试，加 `finance` 标记
- Modify: `pyproject.toml`（`addopts` 加 `-m "not finance"`）
- Modify: `.github/workflows/ci.yml`（单独一个 `continue-on-error: true` 的财务任务）

- [ ] **Step 1:** `grep -rln "finance" tests --include=*.py | grep -v tests/finance` 找出全部引用。
- [ ] **Step 2:** 加标记与默认排除。
- [ ] **Step 3:** `uv run pytest -q` 不再收集任何财务用例；`uv run pytest -m finance -q` 仍能单独跑。
- [ ] **Step 4:** 在规划总览第 4 节财务那一行写明「测试默认不跑，等移仓」。
- [ ] **Step 5:** 提交：`W0a：财务冻结，测试默认不跑`。

### Task 5: 文档覆盖、其余真故障与收尾

**Files:**
- Modify: `docs/architecture/http-api.md`、`docs/guides/operations.md`、`docs/architecture/package-spec.md`、`docs/guides/audit-and-usage.md`（补 `tests/cli/test_examples_and_docs.py` 报缺的条目）
- Modify: `tests/BASELINE_FAILURES.txt` 里剩下的、不属于前几个任务的失败（`tests/cli/test_local_trial.py`、`test_serve.py`、`tests/server/identity/test_identity_disable.py` 等）所在的代码
- Create: `docs/guides/testing.md`
- Modify: `docs/roadmap.md`（删第 1 节第 11、12 条；第 10 条删掉与测试有关的部分）
- Delete: `tests/BASELINE_FAILURES.txt`

- [ ] **Step 1:** 跑 `uv run pytest tests/cli/test_examples_and_docs.py -v`，按报缺清单补文档，直到 PASS。
- [ ] **Step 2:** 对剩下的每一项失败重复 Task 3 的循环。
- [ ] **Step 3:** 写 `docs/guides/testing.md`：各标记的含义、本机怎么跑、CI 怎么跑、财务为什么默认不跑、`faulthandler_timeout` 的作用。
- [ ] **Step 4:** 在沙盒里跑 `uv run pytest -q`、门禁 ruff、mypy，全绿；贴出摘要行（例：`N passed, M skipped`）。
- [ ] **Step 5:** 提交：`W0a：测试全绿，补齐文档覆盖`，合并说明里贴三条命令的实际输出。
