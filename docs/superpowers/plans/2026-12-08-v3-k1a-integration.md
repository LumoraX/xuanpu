# K1a 第三版契约收口、端到端集成套件与 L0 发版演练实施计划

> 属于[第三个版本执行计划](2026-12-06-v3-execution.md)的 K1 前置集成收口阶段（在保持 `V2Config.enabled=False` 与 `V3Config.enabled=False` 默认值等待第一版验收与 J1 的前提下，先收口 8 条并行线合入后暴露的纯加法契约缺口、补齐全真实现的 `tests/e2e/v3/` 端到端套件与 K2 确定性 L0 裁判演练）。日期 2026-12-08。

## 1. 目标与边界

- **做**：
  1. 收口 8 条并行线合入时登记的 3 处纯加法契约缺口：
     - **U1 跨设备皮肤偏好**：`Preferences`、`UpdatePreferencesInput`、`PUT /v2/me/preferences` 与 `GET /v2/me` 增加可选 `skin_prefs`（为空时不改变既有 v1/v2 响应形状，支持手动表单 JSON 文本提交与 30 天撤回）；
     - **E1 独立回退路由**：开放 `POST /v2/evolution/capabilities/{plugin_id}/rollback`（复用 `evolution.rollback_capability` 命令）并登记至 `docs/architecture/http-api.md`；
     - **O2 交办推进与验收协议**：将 `record_member_update`、`record_member_delivery`、`submit_artisan_draft`、`submit_artisan_outcome`、`resolve_escalated_assignment` 及 `MemberUpdateState`/`ArtisanDecision`/`AcceptanceResult` 以纯加法提升至 `server/contexts/organization/api.py` 与 `tests/fakes/organization.py`。
  2. 落地全真实现的第三版端到端套件 `tests/e2e/v3/`（零第三版假端口，走真实 `compose_all(lane_modules())`、真实 `/v2/*` HTTP、真实 `GovernedGate(table="v3")`、真实 `InMemoryCommandBus(v3=True)` 与真实 `tmp_path` 工作区）：
     - `test_b1_b3_organization_federation.py`（B1 + B3）：个人注册/建组织、唯一管理员、目标与席位、Ed25519 邀请与互联、双组织隔间零串台、换人交接保留历史与在途；
     - `test_b2_cross_compartment_gate.py`（B2）：对目标隔间持有有效长期授权仍被 R14 拦停（`wait_until=None`）、单次批准放行一次、再次跨隔间仍须重新确认；
     - `test_b4_exit_and_export.py`（B4）：退出组织物理清零工作缓存、保留个人笔记、记忆与资料库再也读不到该组织内容、整份个人导出零残留；
     - `test_b5_b6_market_and_plugin_host.py`（B5 + B6）：M1 官方签名皮肤与插件安装至 M2 按主人宿主、第三方皮肤 `sandbox_iframe` 无 `allow-same-origin`、篡改 1 字节硬拒不降级、未签名外部包经 15 分钟 `risk_token` 二次确认、主人 A 卸载三选一不影响主人 B、进程外浏览器与主进程零 `playwright`；
     - `test_b7_learning_and_evolution.py`（B7）：E2 口头纠偏零脏数据并沉淀偏好、非外来重复 3 次委托经真实 E1 + 真实 M2 断网沙盒单测过 L1–L3 出 `SkillProposalCard`、管家代批 403、主人亲批生效、经 `POST /v2/evolution/capabilities/{plugin_id}/rollback` 一键回退、以及对话脱敏预览与确认分享零敏感原词；
     - `test_k2_l0_release_drill.py`（K2 演练）：真实 `warden/` 串联保护路径、迁移只扩不删、七条素养五度量与过度主动率反面指标、脱敏轨迹影子回放、不可变随版评测报告哈希绑定人工审批、蓝绿切流与观察窗故障自动回滚。
- **不做**（留待第一版验收与 J1 合入后的正式 K1/K3）：
  - 不修改 `V2Config.enabled` 或 `V3Config.enabled` 默认值（仍为 `False`）；
  - 不下线旧 `/v1/assistant/*` 入口或移出冻结的 `finance/`。

## 2. 验收

1. `uv run pytest tests/e2e/v3 tests/e2e/v1 tests/cli/test_examples_and_docs.py -q` 全绿（默认开关与 `XUANPU_TEST_V3=on` 双模式）；
2. 门禁 `ruff`、`mypy`（含 `warden/`）与 `scripts/ci/boundaries.sh` 全绿且不退化；
3. 更新 `docs/superpowers/plans/2026-12-06-v3-execution.md` 进度表。
