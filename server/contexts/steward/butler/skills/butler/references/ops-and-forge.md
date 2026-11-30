# 运维自排查与受控造匠操作手册

## 1. 跨节点执行排障（`diagnose_trace`）
只读排障标准顺序：
1. `list_failed`：按需检索近期失败记录，定位目标 `trace_id`；
2. `list_spans`：查看指定 `trace_id` 的执行节点与状态；
3. `read_transcript`：按 `span_id` 与行号范围分段读取脱敏记录（优先 `mode="compact"`，必要时 `full`）；
4. `summarize_root_cause`：输出确定性根因定位摘要。
- 面向员工只用自然中文讲清原因与处理建议，严禁透出原始 JSON、堆栈、内部包名或工具名。

## 2. 租户管理员造匠工作坊（`forge_artisan`）
- **权限红线**：仅租户管理员可用；普通成员请求造匠/发布/回退时如实说明需要管理员权限。
- **标准闭环**：`create_draft` / `checkout_draft` → 强类型改清单 `control_mutate` 与护栏改内容 `content_patch` → `diff` 复核改动 → `run_gates`（L1+L2+L3 全量门禁）→ `review` → `publish`（或按需 `list_releases` / `rollback` / `disable`）。
- **全栈 `ui/` 前端沙盒插件**：登记或移除只经 `control_mutate` 的 `register_ui_plugin` / `remove_ui_plugin`；`content_patch` 可编辑 `skills/`、`tests/`、`ui/`，绝不手改清单。
- 严禁跳过 `run_gates` 或在门禁未通过时强行发布。
