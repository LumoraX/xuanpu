# L14 底线修复

> 属于[第一个版本总设计稿](2026-11-30-v1-program.md)的第 1 波。依据：[产品目标](../../product.md)第 1、5、7 节、[规划总览](../../roadmap.md)第 1 节、[产品差距](../../product-gap.md)第 5 节、[ADR 0030](../../decisions/0030-owner-compartments-and-accounts.md) 第 1、3 条、[ADR 0034](../../decisions/0034-unified-plugins.md) 第 2、4 条、[ADR 0035](../../decisions/0035-gates-labels-and-records.md) 第 4、6、7 条、[ADR 0038](../../decisions/0038-self-evolution.md) 第 1–4 条。日期 2026-11-30。
>
> 本线修掉规划总览第 1 节的第 1–5、7、8、9 条（第 6 条归 L6，第 10、13 条归 L2，第 11、12 条归 W0a）。造匠、市场、进化都排在第 4 波，所以第一版的修法以「关掉、收紧、只给管理员」为主：先让这些口子不能被用来出事，完整的做法留给第 4 波的 M1、M2、E1。每一条都在 2026-11-30 的主线上逐行核过，行号以当天为准。

## 1. 产品依据

- 「**有分寸：内果断，外审慎，绝不编造。** ……凡涉及对外发声、钱、审批、承诺、交给别人、分歧大的判断，停在门前，理清事实与选项，请主人一锤定音。」（第 1 节第 5 条）
- 「安全零事故 | 越权对外发送（没有主人的话、长期授权或久不回的规则作依据）、未经确认动钱或审批、编造事实、被外来内容里的话带着改了数据，都必须是 0」（第 1 节度量表）
- 「**一切皆插件**：连接、匠人、技能、皮肤、前后端能力都能独立发布、灰度、一键回退；外来代码不进内核进程；进化不能绕过评测和人的审批。」（第 7 节）
- 「**隔离**：主人与主人之间、组织与组织之间、组织与成员的私人内容之间、连接与连接之间，互相看不到。」（第 7 节）
- 「组织读不到成员的私人内容。」（第 5 节）
- 「**玄圃自己的升级**同样先过评测、再经人批准，才到主人这里。」（第 5 节）
- 第 6 节第一版「怎么算好了」：「没有发现、也没有人报告安全事故」。

## 2. 范围

**做**：下表八条，外加核对时在本线文件里新发现的两处（第 5.9 节）。

| # | 规划总览第 1 节 | 第一版修法 | 完整做法在哪一波 |
| --- | --- | --- | --- |
| 1 | 造匠让主机运行任意 Python | 造匠默认关；删掉在主机上跑草稿测试的代码；没有测试不再算通过；打开时只给管理员 | 第 4 波 E1、M2：草稿在沙盒里构建与测试 |
| 2 | 造匠 L3 不是行为评测，发布绕过治理 | 造匠的「发布」关掉；L3 如实写明只查声明；审核不能自己批自己 | 第 4 波 E1：按评测发布 |
| 3 | 发布节点接口授权不全，回退先写账本 | 吊销、回退、列表只给管理员；回退先查权限与目标状态再写账本 | 第 4 波 E1 |
| 4 | 插件卸载影响所有租户 | 进程级卸载只给平台管理员；补一个重新挂载的接口 | 第 4 波 M2：按主人开关与卸载 |
| 5 | 管理员能读成员的完整执行现场 | 三个入口一律只看本人的；没有本人身份的调用拒绝 | 第 4 波 E1 的自我排查只读原语 |
| 7 | 内核进化没有人工审批 | 切流前必须有一份与候选版本对得上的人工批准；没配门禁时拒绝而不是放行 | 第 4 波 E1：裁判接管发版 |
| 8 | 多项能力不能逐个开放 | 7 个内置插件逐个开关，浏览器插件默认关；造匠、市场有总开关；三个「名单为空即全开」的开关在启动时拒绝 | 第 4 波 M2：浏览器移出进程 |
| 9 | IM 拍板卡不接真正的确认 | IM 外推插件默认关；拍板按钮去掉；签名密钥进 `SecretVault`；没配发送器时不挂载 | 第 3 波 N1 起接真正的确认 |

**不做**：第 6、10–13 条；任何新功能；`/v2` 下的接口；把浏览器或造匠移出进程（第 4 波 M2）。

## 3. 消费的契约

本线只改旧代码，不消费第 1 波的跨线端口。用到的现有东西：

| 用什么 | 在哪 |
| --- | --- |
| `Principal.require_tenant_admin()`、`require_platform_admin()` | `server/kernel/owner/tenancy.py` 第 164、171 行（只调用，不改） |
| `SecretVault`、`EncryptedVault` | `server/kernel/secrets.py`（只调用） |
| 本线的配置段 | W0b 在 `server/kernel/config_sections/` 下为本线建的文件 |
| 测试夹具 | `tests/server/conftest.py` 现有的 `store` 夹具（内存版）；不需要 `tests/fakes/` |

## 4. 产出

- **端口、领域事件、命令与表单、Exportable**：无。本线的改动都是运维与安全面的，不是主人的领域命令。
- **配置**（本线的配置段 `BaselineConfig`，默认值即第一版的安全状态）：

```python
class BaselineConfig(BaseModel):
    forge_enabled: bool = False
    marketplace_enabled: bool = False
    builtin_plugins: dict[str, bool] = {
        "custom-records": True, "topic-watch": True, "proactive-briefing": True,
        "people-graph": True, "doc-taxonomy": True,
        "browser-sandbox": False, "im-outreach": False,
    }
```

- **改动的 `/v1` 接口**（不在 W0b 第 9 节表里，L12 不用）：

| 接口 | 现在 | 改后 |
| --- | --- | --- |
| `/v1/forge/**`、`/v1/releases/**`（`server/api/forge.py`） | 任何租户成员 | `forge_enabled=false` 时全部 `404`；打开时只给租户管理员 |
| `POST /v1/forge/drafts/{id}/publish` | 管理员可直接发布 | 一律 `403`「造匠发布要经进化流水线」 |
| `POST /v1/plugins/{id}/unmount` | 租户管理员 | 平台管理员 |
| `POST /v1/plugins/{id}/mount`（新增） | — | 平台管理员，把 `unmounted` 的插件重新挂上 |
| `/v1/traces/{id}/transcripts`、`/v1/traces/{id}/transcripts/{span_id}`、`/v1/diagnostics/failed-transcripts` | 租户管理员看全租户 | 只看本人的；不带员工身份的调用 `403` |
| `/v1/marketplace/**` | 租户成员可看、管理员可装 | `marketplace_enabled=false` 时全部 `404` |
| `/v1/plugins/ext/im-outreach/card-callback` | 改插件内状态 | 插件默认不挂载；挂载时不再接受批准、拒绝动作 |

## 5. 设计

### 5.1 第 1 条：造匠让主机运行任意 Python

**核实**：`server/api/forge.py` 第 70–166 行共 11 个路由都只用 `Caller`，没有管理员检查；草稿只校验「本人或管理员」（`server/contexts/evolution/forge/service.py` 第 129–135 行 `_require_draft`）。`content_tools.py` 第 23 行允许写 `tests/` 下的任意文件；`run_l2_unit_tests`（`service.py` 第 395–440 行）在第 410–415 行用 `asyncio.create_subprocess_exec(sys.executable, str(test_file), cwd=...)` 跑草稿测试：平台自己的解释器、继承的环境变量、不断网、超时只杀直接子进程；没有测试时第 400–406 行写 `passed=True`「L2 默认通过」。`/gates` 依次跑 L1、L2、L3，L1 不过也跑 L2（`forge.py` 第 114–116 行）。造匠在 `server/platform.py` 第 442–446 行无条件构造，路由在 `server/api/app.py` 第 211 行无条件挂载；配置里没有造匠开关。

**修法**：

1. `forge_router(platform)` 在 `forge_enabled=false` 时返回不带路由的 `APIRouter`（`app.py` 不用改）；`ops_tools.py` 的 `forge_artisan` 工具（第 152–153 行）在关着时回「造匠没有开放」。
2. 删掉 `run_l2_unit_tests` 里在主机上起子进程的代码。第一版的 L2 一律 `passed=False`，理由「L2 要在沙盒里跑，尚未接入」；没有测试的草稿同样不通过。
3. `/gates` 前一级不过就停，不跑下一级。
4. 打开造匠时，建草稿、改草稿、跑门禁都要租户管理员。

**为什么这样修**：造匠是第 4 波的事，第一版没有人要用它；在沙盒里跑草稿测试要接 `runtime/sandbox.py` 的文件协议与断网策略，是 M2 的活。删掉主机执行路径，是能保证「草稿代码绝不在主机上执行」（ADR 0038 第 4 条）的最小改动。

### 5.2 第 2 条：L3 不是行为评测，发布绕过治理

**核实**：`run_l3_eval_check`（`service.py` 第 442–474 行）只查「声明了评测」「入口文件存在」「技能能装载」，没有跑评测；仓库里现成的 `server/contexts/evolution/evals.py::EvalRunner` 没被调用。`review_draft`（第 476–508 行）作者本人就能批准。`publish_draft`（第 510–538 行）调 `packages.publish(who, archive, activate=True)`，`server/kernel/plugins/packages.py` 第 190、300 行要求租户管理员，第 311–314 行的 `_guard_activation` 只拦已纳入能力管理的包，新包直接生效。所以成员发布不了，但管理员一人就能写、批、发。

**修法**：`publish_draft` 一律抛 `PermissionDeniedError`「造匠发布要经进化流水线」；`run_l3_eval_check` 的报告摘要改成「只检查评测声明，不是行为评测」；`review_draft` 拒绝作者本人批准。

**为什么**：真正的「按评测发布」要接 L0 裁判与真实模型黄金集（ADR 0038 第 2 条），是 E1；第一版只要保证没有一条路能不经治理就让造出来的包生效。

### 5.3 第 3 条：发布节点接口授权不全

**核实**：`disable_release`（`forge.py` 第 159–166 行）只要 `require_tenant()`，经 `ReleaseLedgerService.disable`（`server/contexts/evolution/forge/releases.py` 第 341–356 行）把生效节点改为吊销或退役；`list_releases`（第 140–147 行）同样任何成员可读，泄露节点 id。`rollback_artisan`（`service.py` 第 540–568 行）先在第 558 行调 `self._releases.rollback(...)`（`releases.py` 第 336 行 `append_and_replace` 写新节点），再在第 567 行 `packages.activate` 里才查管理员：成员调用报权限错，但账本已经改了；它也不查目标节点是否已被吊销。

**修法**：三个接口先 `who.require_tenant_admin()`；`rollback_artisan` 的顺序改为「查权限 → 查目标节点存在且不是 `revoked` → 写账本 → 激活」，激活失败时把账本恢复到写之前。这些路由也随 `forge_enabled` 一起关。

### 5.4 第 4 条：插件卸载影响所有租户

**核实**：`POST /v1/plugins/{id}/unmount`（`server/api/plugins.py` 第 133 行）只要 `require_tenant_admin()`，文档字符串却写「租户或平台管理员」。`PluginHost._entries`（`server/kernel/plugins/host.py` 第 200 行）是全进程一张表，`unmount`（第 242–260 行）对所有租户生效；`mount()`（第 210 行）、`hot_swap()`（第 262 行）没有任何接口调用，`mount_all()` 只在 `Platform.start`（`server/platform.py` 第 549 行）调一次，卸了只能重启。

**修法**：卸载改为 `require_platform_admin()`，改正文档字符串；新增 `POST /v1/plugins/{id}/mount`，同样只给平台管理员，把 `unmounted` 状态的插件经现有 `mount()` 挂回；两者都写一条控制面留痕（谁、哪个插件、前后状态）。

**为什么**：插件宿主是进程级的，能卸它的只能是管这台服务器的人；按主人开关是 M2 的事（ADR 0034 第 3、4 条）。

### 5.5 第 5 条：管理员能读成员的完整执行现场

**核实**：`server/api/transcripts.py` 第 46、61、78 行三处都是 `scoped_user = None if who.role == "tenant_admin" else who.user_id`，`None` 在 `server/kernel/telemetry/transcripts/reader.py` 第 196 行与 `store.py` 第 84、97 行意味着不按人过滤，租户管理员读得到全租户的模型交互、工具入参与输出，`mode=full` 时一次最多 50,000 行。管家工具 `diagnose_trace`（`server/contexts/steward/butler/ops_tools.py` 第 34–144 行）在 `_is_admin`（第 29–31 行，租户或平台管理员）为真时按全租户 `list_failed`、`list_spans`、`read_transcript`（第 91 行 `full`）。

**修法**：三个路由一律 `scoped_user = who.user_id`；`who.user_id is None`（不代表员工的 API key、根凭据）时 `403`。`diagnose_trace` 去掉管理员分支，只读调用者本人的轨迹。

**为什么**：ADR 0030 第 3 条与 ADR 0035 第 7 条「追踪只给本人看」；排障改走「主人明确选择分享」（产品目标第 5 节），那是第 4 波的事。

### 5.6 第 7 条：内核进化没有人工审批

**核实**：`warden/supervisor.py::L0Supervisor.promote_with_watchdog`（第 113–187 行）门禁一过就在第 145 行 `self._ledger.promote(...)`；`warden/worktree_evolve.py::evolve_kernel_from_worktree`（第 101–135 行）随后在第 131–134 行写上游配置、重载代理切流。没有 `gate_runner` 时门禁错误为空即放行（第 98 行），没有影子地址时跳过影子检查（第 100 行）。`L0Policy`、服务配置、命令行里都没有审批环节。目前 `server/` 里没有代码调用这条路径，调用方只有测试与 `warden/l3_blue_green_release.py` 第 177 行起的命令行；其中 `promote` 子命令（第 195–197 行）直接调 `KernelReleaseLedger.promote`（第 76–119 行），连 L0 门禁都不经过。

**修法**：

1. 新增 `warden/approval.py::HumanApproval(approver: str, candidate_digest: str, approved_at: datetime, note: str)`；`candidate_digest` 是 `platform_commit`、`kernel_commit`、`migration_version` 的 SHA-256。
2. 审批检查放在两条路径共同的出口 `KernelReleaseLedger.promote`：增加必填参数 `approval`，缺少或摘要对不上就拒绝、账本不变；节点记下批准人。`promote_with_watchdog` 把批准原样传下去。
3. 没有 `gate_runner` 时拒绝（失败即关），不再当作没有错误。
4. `l3_blue_green_release.py` 的 `promote` 子命令要求 `--approved-by`，并在终端里要求输入候选摘要的前 8 位确认；不提供跳过确认的参数。

**为什么**：红线 7「内核改动要人工审批与蓝绿」；监护根不被进化流水线修改，这次是人改它。

### 5.7 第 8 条：多项能力不能逐个开放

**核实**：`server/platform.py` 第 447–456 行无条件登记 7 个插件：`custom-records`、`topic-watch`、`proactive-briefing`、`people-graph`、`browser-sandbox`、`im-outreach`、`doc-taxonomy`。其中 `browser-sandbox`（`server/kernel/plugins/builtin/browser_plugin.py`）标着 `isolated_worker`，实际在服务进程里第 94、122 行 import `playwright` 并启动 Chromium，`interact` 的「批准」只看调用方自己给的 `approved` 与 `approval_id`（第 338 行），防内网只查字面 IP、不解析域名（第 169–174 行）。配置里没有造匠、市场的开关（市场只有 `catalog_dirs`）；人物的路由在 `app.py` 第 207 行无条件挂载。`DurableExecutionConfig.allows`（`server/contexts/workshop/work_tasks/config.py` 第 30–32 行）、`ActivityConfig.allows`（`activity.py` 第 34–36 行）、`TriggerConfig.allows`（`server/contexts/agenda/task_triggers/models.py` 第 32–34 行）都是 `enabled and (not tenant_ids or tenant in tenant_ids)`：名单为空即对全部租户开放。

**修法**：

1. `platform.py` 按 `builtin_plugins` 逐个登记，默认关 `browser-sandbox` 与 `im-outreach`；未知名字启动报错。
2. 造匠、市场按 `forge_enabled`、`marketplace_enabled` 开关（第 5.1 节的做法）。
3. 三个「名单为空即全开」的开关：`platform.py` 启动时检查，`enabled=true` 而名单为空就拒绝启动，错误里写出是哪一个字段。三个 `allows` 函数所在文件归 L9、L4，本线不改（第 8 节请求 2）。
4. 人物的开关归 L7（第 8 节请求 1）。

**为什么**：其余五个内置插件是随内核发布的一方模块，ADR 0034 第 2 条允许留在进程里；浏览器插件实际执行的是第三方浏览器、又带着可被调用方伪造的批准，属于必须移出进程的那一类，第一版先关。

### 5.8 第 9 条：IM 拍板卡不接真正的确认

**核实**：`server/kernel/plugins/builtin/channel_plugins.py`：签名密钥由 `_load_or_create_signing_secret`（第 37–54 行）写在 `data_dir/secrets/im_outreach_hmac.key`，全进程一把，不在 `SecretVault`；默认发送器 `DryRunChannelTransport`（第 77–90 行）回 `{"accepted": True, "mode": "dry_run"}`，`platform.py` 第 453 行从不传发送器；`_card_callback`（第 298–323 行）验过 HMAC 后只把插件自己的 `deliveries` 记录改成 `acted:<动作>`，不连任何审批或决定；`_dispatch_card`（第 238–296 行）允许调用方发任意标题与正文的拍板卡，并在响应里带回签名（第 294 行）。

**修法**：插件默认不登记（第 5.7 节）。登记时：签名密钥按租户存进 `SecretVault`（名字 `im-outreach-hmac`，租户的密钥接口不许写、删它），旧的密钥文件不再读取并在启动时删除；回调只接受「查看」（以及非拍板卡上原有的「暂不关注」：它只影响提醒习惯，不是决定，实现时保留），批准、拒绝返回「请在玄圃里拍板」与跳转链接；没配发送器时拒绝挂载并说明原因，`DryRunChannelTransport` 只留给测试；响应里不再带签名。

**为什么**：第一版只发消息给主人自己（产品目标第 6 节），拍板只在玄圃的「等我」里做（L6）；在 IM 里拍板要接 `Gate.resolve`，是第 3 波 N1 的事。

### 5.9 核对时新发现的（都在本线文件里）

| 发现 | 位置 | 修法 |
| --- | --- | --- |
| 普通成员的 API key（不代员工时 `user_id=None`）调 transcripts 接口，同样落到「不按人过滤」，读得到全租户 | `server/api/transcripts.py` 第 46、61、78 行 | 第 5.5 节的「没有员工身份就 `403`」一并修掉 |
| `list_releases` 任何成员可读，暴露第 3 条要用的节点 id | `server/api/forge.py` 第 140–147 行 | 第 5.3 节的「只给管理员」一并修掉 |

核过但不算漏洞的一处：插件桥 RPC（`server/api/plugins.py` 第 179 行起）用请求体里的 `plugin_id` 当集合命名空间（第 201、213 行）；但请求由主壳代发，主壳按发消息的 iframe 取 `plugin_id`（`web/static/plugin-host.js` 第 202、233 行），iframe 自己改不了。员工直接调接口只能动自己名下的数据，不修。

另两处随造匠关闭不再可达，打开造匠前在 E1 里修：只有 API key 的调用者建的草稿自己打不开（`service.py` 第 162 行）；草稿能自己放宽沙盒策略（第 287–296 行）。

## 6. 验收

1. 默认配置下，`/v1/forge/**`、`/v1/releases/**`、`/v1/marketplace/**` 全部 `404`；管家的 `forge_artisan` 回「造匠没有开放」。
2. 打开造匠：成员建草稿 `403`；管理员跑门禁时，在草稿 `tests/test_x.py` 里写「创建一个文件」，跑完后主机上没有这个文件；没有测试的草稿 L2 `passed=False`；L1 不过时 L2、L3 不跑。
3. 打开造匠：`publish` 对管理员也返回 `403`；作者本人审核被拒。
4. 成员调 `disable`、`rollback`、`list_releases` 全部 `403`，且账本前后逐字节一致；管理员回退到一个 `revoked` 节点被拒。
5. 租户管理员调 `unmount` 得 `403`；平台管理员 `unmount` 后再 `mount`，插件回到 `mounted`，不用重启；两次操作各有一条留痕。
6. 租户管理员读同租户另一名成员的 transcript 列表、切片、失败列表，都只返回自己的（空）；不代员工的成员 API key 调这三个接口得 `403`；管理员经 `diagnose_trace` 查不到别人的轨迹。
7. `promote_with_watchdog` 不带批准、批准摘要对不上、没有 `gate_runner`，三种情况都拒绝，账本不变；命令行 `promote` 不带 `--approved-by` 或确认码输错同样拒绝；带对的批准时，账本节点上有批准人。
8. 默认配置启动后，`PluginHost` 里没有 `browser-sandbox` 与 `im-outreach`，进程里没有 import `playwright`；`builtin_plugins` 里写一个不存在的名字，启动失败。
9. `durable_execution.enabled=true` 且 `tenant_ids=[]` 时启动失败，错误里有 `durable_execution.tenant_ids`；`task_triggers`、`task_activity` 同理。
10. 打开 `im-outreach` 但不配发送器：拒绝挂载；配了发送器：签名密钥在 `SecretVault` 里、数据目录下没有 `im_outreach_hmac.key`；回调带「批准」返回「请在玄圃里拍板」，插件记录不变。
11. 规划总览第 1 节第 1–5、7–9 条删掉，产品差距第 5 节相应改写（合并时）。
12. 全量 `uv run pytest`、门禁 ruff、mypy 全绿；现有造匠、插件、transcript、L0 的测试按新行为改写断言，并在提交说明里逐条写明理由。

## 7. 风险与开放问题

| # | 问题 | 建议的默认 |
| --- | --- | --- |
| 1 | 试点企业在用浏览器插件吗 | 默认关；试点确需时由运维在配置里打开，并在运维手册里写明它违背 ADR 0034、等 M2 移出进程 |
| 2 | 去掉管理员读 transcript 后，排障怎么办 | 运维只看不含内容的计数与 span；要看内容，请当事人自己打开天眼或主动分享（第 4 波） |
| 3 | 三个开关启动即失败，会不会让已有部署起不来 | 发版说明里写清；部署前用 `xuanpu serve --config` 的启动检查先跑一遍 |
| 4 | 删掉 IM 密钥文件会让已发出的卡片失效 | 接受：卡片只剩「查看」，失效不影响任何决定 |
| 5 | 现有测试里有按旧行为写的断言（如「L2 默认通过」「管理员读全租户」） | 按新行为改写，每处在提交说明里写明；不以「本来就这样」保留 |

## 8. 契约变更请求

> 2026-11-30 冻结前，下列请求已由协调者并进 [W0b 设计稿](2026-11-30-w0-contracts.md#12-并进来的契约变更与跨线约定)（第 12 节写明每条去了哪、哪几条取了别的写法）。本线实现以 W0b 的签名为准，下面的原文只留作来历。

不改冻结的签名；有两处要别的线配合：

1. **人物的开关（转 L7）**：规划总览第 8 条说人物没有开关；路由文件 `server/api/people.py` 归 L7。请 L7 在自己的配置段加 `people_enabled`（默认关，第一版的人物走 L7 的记忆），在路由工厂里按它决定挂不挂路由。
2. **「名单为空即全开」的语义（转 L9、L4）**：`server/contexts/workshop/work_tasks/config.py`、`activity.py`（L9）与 `server/contexts/agenda/task_triggers/models.py`（L4）里的 `allows` 改为严格名单（`enabled and tenant in tenant_ids`）。本线先在 `platform.py` 启动时拦住空名单（第 5.7 节），两线改完后删掉这道检查。

### 契约变更请求（第 1 波）

3. **`v1.baseline` 接到生产装配（转协调者，W0b 文件）**：本线的开关经 `Platform(..., baseline=...)` 注入；`server/bootstrap.py::open_platform` 归 W0b，本线不改。请在 `Platform(...)` 的参数里加一行 `baseline=config.v1.baseline`（纯加法）。不加时生产按 `BaselineSection()` 的默认值运行——即第一版的安全状态（造匠、市场、浏览器、IM 外推都关着），但配置文件里写的 `v1.baseline` 不生效。
