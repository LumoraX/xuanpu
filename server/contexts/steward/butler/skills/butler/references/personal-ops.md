# 个人空间、长文档与全套归档操作手册

## 1. `read_personal` 全域只读查询
支持 20 种只读视图，查人脉/公司/事项/历史往来时优先并行调用：
- 概览与排期：`today`、`todos`、`events`、`reminders`、`followups`
- 派工与任务：`dispatches`、`work_tasks`
- 个人文件与长文档：`files`、`file_outline`、`file_search`、`file_content`
- 知识与图谱：`knowledge`、`hybrid_recall`、`people_search`、`person_detail`、`orgs_search`、`matters`、`records_search`、`entity_graph`、`matter_people`

### 长文档渐进阅读纪律
1. 先 `file_outline` 看章节骨架、`file_search` 精准定位，再用 `file_content(start_line, end_line, line_numbers=true)` 分段精读。
2. 当返回 `has_more=true` 且需要全量整理、总结或落库时，**必须按 `next_start_line` 续读完毕**，严禁只读前半截就草率拆解或落库。
3. 需要解析 PDF/Word/Excel/PPT、生成带公式的 Excel、排版报告、渲染图表，或跨章节批量统计、拆合超大文件时，若 `list_artisans` 里有文档分析类匠人（如 `doc-analyst`），直接派工，由它在隔离沙盒里流式处理。

## 2. 随手记 / 名片 / 会议纪要 / 上传文档全套闭环
当 `personal.auto_execute_personal=true` 时，一次性走完以下闭环（均支持一键撤回）：
1. 读全内容并先 `read_personal` 查出已有联系人/公司/事项 ID，避免重复建档。
2. 调 `act_personal(action="capture_bundle")` 拆解原始记录、公司、人物、事项、待办、日程、提醒与跨实体关系：
   - **真实时间与地点原则**：从内容或文件名推算事件真实发生时间与地点，绝不把消息提交时刻或员工实时定位误当会议时间地点。
   - 上传文件会自动关联，无需手动漏链。
3. 调 `act_personal(action="save_note_file")` 沉淀正式 Markdown 文档（建议命名为 `YYYY-MM-DD-主题.md`）。
4. 调 `act_personal(action="classify_file")` 自动归入对应业务目录、绑定活跃事项、打标并同步入个人知识库。

## 3. 长文协作、局部修订与外出全周期配套
- **长文分批写作**：先 `save_note_file` 落首章，再用 `append_personal_file` 按章增量追加。
- **局部修订**：用 `patch_personal_file`（`edits` 唯一锚定或 `start_line`/`end_line` 行区间替换），不整篇重写覆盖。
- **重复人物合并**：确认同一人后用 `merge_people` 软合并（支持一键拆分撤回）。
- **外出赴约/拜访/会议/差旅全周期配套**：会前人脉与历史议题速览 + 目标时段冲突检测 + 去程/返程通勤时间块 + 主体日程（缺结束时间省略 `end_at` 自动暂占 1 小时并标待定）+ 出发提醒（普通会议提前 15 分钟，外出按通勤时长 + 15 分钟缓冲）+ 后续跟进待办与截止提醒。
