# 记忆账本（L7）

> 活文档：写的是 `server/contexts/memory/` 新账本现在怎么工作。设计见 [L7 设计稿](../superpowers/specs/2026-11-30-v1-l07-memory.md)、[实施计划](../superpowers/plans/2026-11-30-v1-l07-memory.md)，依据 [ADR 0037](../decisions/0037-memory-ledger.md)。旧的人物库与工作记忆（`people/`、`knowledge/`）原样服务 `/v1`，见[人物与关系](personal-people.md)、[本人知识与工作记忆](knowledge-governance.md)。

账本只在第一版开着（`v1.enabled`）时由组合模块 `server/composition/memory.py` 接上：交出 `MemoryApi` 的真实现 `MemoryService`，登记 19 条命令、6 条查询、`Exportable`（`memory`）与一个事件处理器，声明迁移集合 `memory`（第一版只用通用文档存储，集合留空）。

## 代码放哪

| 位置 | 做什么 |
| --- | --- |
| `domain/model.py` | `EntityRecord`、`Revision`、`AssertionRecord`、文档 body 互转、`to_api`、时间戳（不带时区抛 `ValueError`） |
| `domain/predicates.py` | 中英双语谓词表、`rel.` / `pref.` / `note.` 三种前缀、敏感谓词 |
| `domain/provenance.py` | 出处规则、偏好规则、敏感标签、排序键（纯函数） |
| `domain/names.py` | 名字规范化（NFKC、casefold、压空白）、中文二元组兜底打分 |
| `domain/contacts_*.py`、`contact_facts.py` | vCard / CSV 解析与名片字段到谓词的映射（从旧 `people/importer.py` 抽出的纯函数） |
| `adapters/documents.py`、`index.py`、`export.py` | 六个集合的读写、三个检索命名空间、导出与删除 |
| `application/entities.py` | 实体：建、改、取、按名字找、解析主语、主人自己 |
| `application/ledger.py`、`_finder.py`、`_assertions.py` | 断言账本：记、找、改、证实、撤回、恢复修订、忘、偏好 |
| `application/lifecycle.py` | 合并、拆开、忘掉实体 |
| `application/imports.py` | 通讯录与笔记导入、整批忘掉 |
| `application/commands.py`、`forms.py` | 命令处理函数（先登记撤回再改）、入参模型、表单与查询 |
| `application/handlers.py` | `DiscardForgotten`：忘掉之后丢弃撤回句柄 |
| `application/legacy.py` | 旧人物库与工作记忆 → 实体与断言草稿（只映射不执行） |
| `events.py`、`context.yaml` | 事件类型；登记清单（测试核对与代码一致） |

## 账本由什么组成

**实体**：`kind` 是 `self`（主人自己，固定 id `ent_self`，第一次用到时建，名「我」）、`person`、`organization`、`matter`（`matter_ref` 指向 L4 的事项）、`document`（项目下的文档/交付物，可同时带 `matter_ref` 与指向 L9 资料库文件的 `file_ref`）。带生命周期状态 `state`（`active` / `inactive`，旧数据缺省读为 `active`）、名字、别名、`external_refs`（对方通讯录里的那一条，如 `google.contact:people/c123`）、`merged_into`、标签。id 是 `ent_` 加 ULID。

- **严格分类（禁止 `person` 兜底）**：`memory.record` 当 `subject` 不是已有实体且未传 `subject_kind` 时直接报错，不再悄悄按 `person` 新建。
- **改类与软停用/恢复**：`memory.reclassify_entity`（可改种类、名称并同步 `matter_ref`/`file_ref`）、`memory.deactivate_entity`、`memory.reactivate_entity` 均走 `OWNER_DOMAIN` 且支持撤回（反向调用 `memory.restore_entity`）；停用后的实体及其断言从默认列表与默认检索隐藏，传 `include_inactive=true` 可查看与恢复。

**断言**：每条有当前状态文档与全部修订。修订（`rev_` 加 ULID）只新建不改，带主语、谓词、值（文字，最长 2,000 字；`rel.*` 的值是实体 id）、出处、来源种类与引用、置信度、何时为真（`valid_from`、`valid_to`）、何时记下、适用范围（只有偏好填）、标签。断言（`asr_` 加 ULID）记当前修订、状态（`active` 或 `retracted`）、是否偏好、所属导入批、挂着的撤回句柄。**改正不换断言 id**，只换修订。

**六个集合**（都在通用文档存储里，按主人与隔间隔离）：

| 集合 | 内容 |
| --- | --- |
| `memory.entity` | 实体；另记撤回句柄、合并的搬动清单（`merge_moves`）与合并时加上的别名（`merged_aliases`） |
| `memory.assertion` | 断言当前状态；顶层冗余 `subject_id`、`predicate`、`provenance`、`rank`（出处序号 0–3）、`is_preference`、`state` 供查询，`current` 是完整的当前修订 |
| `memory.assertion_revision` | 全部修订，只新建 |
| `memory.import_batch` | 一次导入建了哪些实体、断言、笔记，来源（文件 id 或来源 id），撤回句柄 |
| `memory.note` | 导入的笔记块正文（`note_` 加 ULID） |
| `memory.quota` | 每位主人一条 `totals`：实体数、断言数；上限检查在同一事务里读改它 |

**三个检索命名空间**（`TextIndex`，SQLite 用 FTS5 trigram、Postgres 用 `pg_trgm`）：

| 命名空间 | 正文 | `fields` |
| --- | --- | --- |
| `memory.entity` | 名字加别名 | 无 |
| `memory.assertion` | 「主语名 谓词中文名 值」；出处是 `pending` 或标签是外部的只放值（外部内容不带主语与谓词进索引） | `subject_id` |
| `memory.note` | 笔记块正文 | `file_id` |

**事件**（`events.py`，载荷全部 `extra="forbid"`，**只放 id 与出处**，不放值、名字、谓词原文——事件日志比记忆活得久）：

| 事件 | 载荷 |
| --- | --- |
| `memory.EntityCreated` | `entity_id`、`kind` |
| `memory.EntityMerged`、`memory.EntityUnmerged` | `entity_id`（保留的）、`merged_id` |
| `memory.EntityForgotten` | `entity_id` |
| `memory.AssertionRecorded` | `assertion_id`、`subject_id`、`provenance`、`is_preference` |
| `memory.AssertionCorrected`、`AssertionVerified`、`AssertionRetracted`、`AssertionRestored` | `assertion_id`、`revision_id` |
| `memory.AssertionForgotten` | `kind`（`assertion` / `entity`）、`target_id`、`undo_ids` |
| `memory.ImportCompleted` | `batch_id`、`kind`（`contacts` / `notes`）、`entities`、`assertions`、`notes` |

订阅：本线的 `DiscardForgotten`（处理器名 `memory.discard_undo`）与治理线的 `ForgottenTrail`（`governance.forgotten`）都订 `memory.AssertionForgotten`。

每次写一个事务：文档、修订、索引、配额与事件同提交；版本冲突原样抛 `VersionConflict`。

## 出处规则

由 `domain/provenance.py::check_draft` 保证，`record` 与命令层都过一遍；不合规则就抛，不悄悄降级出处、不截断值。

1. 出处四种，`find` 按这个顺序返回：`owner_said`（主人说的）、`verified`（已证实）、`pending`（待核实）、`inferred`（推演的）。
2. 标签 `trust="external"` 的只能是 `pending`，否则抛 `ProvenanceViolation`（`InvalidRequestError` 与 `ValueError` 的子类，HTTP 400；`AssertionDraft` 构造时就抛，账本里不会有任何新文档）；外部的值最长 500 字。
3. `owner_said` 要主人标签；`verified` 要证据引用且标签是 `owner` 或 `verified`；`inferred` 要标签 `inferred`；`pending` 不限。
4. `owner_said` 必须带 `source_ref` **只在命令层强制**：命令没给时记成这次表单提交 `form:<判定号>`。`MemoryApi.record` 不强制，因为冻结的记忆契约用 `source_ref=None` 记偏好（见设计稿第 8 节的契约变更请求）。
5. `source_kind` 收 `owner_message`、`conversation`（契约用，与前者同义，原样存）、`form`、`observation`、`inference`、`import`。
6. 谓词必须在谓词表里，或是 `rel.` / `pref.` 加非空的 `[a-z0-9_.]+`、`note.` 加 1–40 个字（不含控制字符、首尾不是空白）；否则抛 `UnknownPredicate`。命令 `memory.record` 先经 `normalize_predicate` 把随手写的谓词归到表里（表里谓词的中英文名与「公司」「role」「手机」这类常见写法，偏好除外），归不上的记成 `note.<原文>`；`MemoryApi.record`（别的上下文用的入口）也先这样归（第 2 波 I1：冻结契约里谓词是任意字串，管家归位事实时不必认得谓词表）。字符串主语只认实体 id（`self` 是主人自己），「主人」这类字面不是 id，抛 `NotFoundError`——管家归位前先把称呼换成 `self`、已有实体的 id 或按名字的 `SubjectRef`。
7. 同主语、同谓词、同值的一条已在用时，`record` 交回已有的那条（幂等）；但新的是 `owner_said` 或 `verified` 且出处比已有的高时（主人亲口说了一条外面来的线索或推演），给那条加一次带新出处与新标签的修订（升上来，id 不变，撤回回到原来的线索）。同主语同谓词、值不同：新的是 `owner_said` 时，同主语同谓词最新的一条非主人出处的在用断言被它取代（转进修订历史，id 不变）；其余情况并存。
8. 关于别人的敏感谓词（住址、健康、家庭、财务）标签至少 `private`，只升不降；`find` 原样带出标签，由 L8 决定拼搜索词时剔除。
9. 上限：每位主人 `max_entities` 个实体、`max_assertions` 条断言；超了抛 `MemoryLimitReached`（409），不丢弃；忘掉后腾出名额。

## 改、撤回、恢复、忘

- **改正**（`correct`）：加一个新修订，值换新、出处 `owner_said`、标签主人（敏感度沿用），断言 id 不变；只能改在用的，已撤回的抛 `ConflictError`。
- **证实**（`confirm`）：`pending` / `inferred` → `verified`，必须给证据引用（命令缺省是表单提交）；别的出处抛 `ConflictError`。
- **撤回一条**（`retract`，「这条不对」）：状态改 `retracted`，留在账本里，`find` 不再返回。
- **恢复修订**（`restore`，撤回用）：把当前修订指回它自己的某次修订，状态回到 `active` 或 `retracted`。
- **忘掉**（`forget`）：一个事务里删掉断言文档、全部修订、检索条目，配额减一，追加 `memory.AssertionForgotten`（带这条挂过的全部撤回句柄）。提交之后 `DiscardForgotten` 用系统作用域对每个句柄调 `UndoRegistry.discard`，把还带着旧修订号的撤回快照清掉（至少一次、幂等，已没有的返回 False 也算处理过）；治理线据同一事件在留痕里写一行「删过一条记忆」（实体是「删过一个记忆里的人或事」）。**忘掉不能撤回。**
- `find(include_inactive=True)` 连同已撤回的，与每条的每个旧修订（`state="corrected"`、`id` 是断言 id、`revision_id` 是那次修订）一起返回；`memory.history` 列一条断言的全部修订。

端到端验收（`tests/server/memory/test_acceptance.py`）用真闸门、真撤回登记处与真记忆核对：记、改、忘之后，存储里全部文档体（含治理的判定、撤回句柄、留痕）与全部事件载荷里找不到值与谓词，三个命名空间检索不到，`governance.undoables` 里没有它的句柄，留痕里「删过一条记忆」恰好一条。

## 偏好与「别问我」

- 偏好是主语为主人自己、谓词是 `prefers` 或以 `pref.` 开头的断言；主语不是主人自己抛 `InvalidRequestError`。
- `applies_to` 缺省就是 `OWNER_DOMAIN`；给了别的（如 `OUTWARD`）抛 `PreferenceIsGrant`，不记——「这种事别问我」要是等于不问就对外办事，那是长期授权，第一版没有，由 L8 告诉主人。非偏好带 `applies_to` 抛 `InvalidRequestError`。
- `preferences(scope)` 每次直读存储，不缓存：记下、改、忘之后紧接着的调用就反映。`set_preference` 已有同谓词的在用偏好就改正它，否则新记一条 `owner_said`。
- 偏好从不进闸门的判定，放行不了任何对外动作。

## 合并与拆开

- **合并**（`merge`）：一个事务里把被合并实体的断言（在用的与已撤回的）逐条加一个只换主语的新修订挂到保留者上，搬了哪些记进被合并者的 `merge_moves`；别名取并集（被合并者的名字也算），新加的记进 `merged_aliases`；被合并者写 `merged_into`、移出实体索引；只发一条 `EntityMerged`。自己并自己、并主人自己、并已合并的、种类不同抛 `InvalidRequestError`。按 id 取被合并者会顺着 `merged_into` 走到保留者（最多 10 跳），`find(subject=被合并者)` 交回保留者的断言，不出第二份。
- **拆开**（`unmerge`，合并的撤回）：按 `merge_moves` 把还在、主语仍是保留者的断言加新修订改回；合并之后又改过的也一样搬回（改正不换 id）；去掉 `merged_aliases`，清 `merged_into`，发 `EntityUnmerged`。保留者之后又被并进别人时拒绝。
- **忘掉实体**（`forget_entity`）：一个事务里忘掉它的全部断言、合并时从它搬给保留者的断言（`merge_moves`）、值等于它 id 的断言（`rel.*`、`works_at`）、被并进它的实体（递归，连同它们的断言），再删实体与索引；它若被并进了别人，并过去的别名从保留者身上去掉；每个实体一条 `EntityForgotten`，外加一条汇总全部撤回句柄的 `AssertionForgotten(kind="entity")`。主人自己不能忘。

## 导入

一次导入是一批（`memory.import_batch`，`imp_` 加 ULID），整批一个事务；读外部（资料库、通讯录来源）在开事务之前；撤回就是整批忘掉。用到外部内容（`ctx.labels` 有 `trust="external"`）的导入一律拒绝。

| 导入 | 怎么做 |
| --- | --- |
| 通讯录，连了的（`source="connected"`） | 从 `SourceDirectory.primary(scope, "contact")` 那一家读（最多 1,000 人，没连抛 `SourceNotConnected`），每人只建一个人物实体：名字与 `external_refs=("<来源 id>:<对方 id>",)`，标签用对方给的；**电话、邮箱、公司一概不存**，数据留在对方。已有同一 external_ref 的跳过、不改 |
| 通讯录，vCard / CSV（`source="file"`） | 读主人上传到资料库的文件（≤ 5 MiB、≤ 1,000 人），每位联系人新建一个人物实体（同名的也另建，合并由主人做）；公司按名字精确找组织实体，找不到就建，`works_at` 的值是它的 id；电话、邮箱、职务、城市、生日等各记一条断言，`source_kind="import"`、`source_ref` 是文件 id；主人本人导入取主人标签与文件标签里最严的一个、仍是主人可信度才记 `owner_said`，管家导入按文件标签记（见下文主人闸）。过不了出处规则的项跳过，只计入 `skipped`（只记数，不记值） |
| 笔记（`memory.import_notes`） | 只收资料库里的 `text/plain`、`text/markdown`，单文件 ≤ 20 MiB、每位主人最多 200 份；按旧知识库的解码与切块规则（每块约 1,000 字）切块，每块一条 `memory.note` 文档并进 `memory.note` 检索。**笔记不是断言**：用查询 `memory.notes`（`q`、`limit`）搜，返回 `{id, file_id, name, excerpt}`，`find` 不返回笔记；第一版不从笔记里抽断言 |

**整批忘掉**（`memory.forget_import`）：一个事务里忘掉这一批建的断言、实体（经 `EntityLifecycle.forget_entities_in`，与忘掉实体同一套：连同它们的断言、搬走的断言、指向它们的断言；主人自己的实体并进了导入的实体时先拆出来、不删；导入的实体并进了主人的实体时名字从保留者身上去掉）、笔记与批文档；已被单独忘掉的成员跳过。发一条 `AssertionForgotten`（`target_id` 是批 id，带去重后的全部撤回句柄）与每个实体一条 `EntityForgotten`。

## 命令与查询

全部命令在「更多」的 `people`（人与关系）一栏，`effect` 都是 `OWNER_DOMAIN`，表单由入参模型导出，入参模型都 `extra="forbid"`。命令标题就是交给闸门的摘要，撤回摘要也一样，**只写动作，不含值与名字**。`change="create"` 的命令入参里没有新记录的 id，一律由处理函数生成（闸门 R1 只拦外部内容的修改与删除，不让「新建」按调用方给的 id 覆盖已有记录）。

主人闸（`application/_owner_gate.py`，违反抛 `ProvenanceViolation`）：

- **要主人可信度的数据**（这次用到的标签都是 `owner`；管家转述主人亲口说的可以，推演、外部、已证实的不行）：`memory.correct`、`memory.set_preference`；`memory.retract`、`memory.forget` 的目标是 `owner_said` 或 `verified` 时；`memory.forget_entity`、`memory.merge_entities`、`memory.update_entity` 动到的实体是主人建的（标签 `owner` / `verified`）或身上有主人说过、证实过的断言时。外部内容的改动除了闸门 R1，处理函数里还有这一道。
- **要主人定**（执行者是主人本人或来源 `owner_said`，**且**标签都是 `owner`——来源是调用方自报的，只看来源会被伪造）：`memory.confirm`、以 `verified` 记一条、撤回专用的 `memory.restore_revision`、`memory.restore_entity`（撤回登记处派发反向命令时带的就是来源 `owner_said` 加主人标签）。
- **从资料库的文件导入**（`memory.import_contacts` 的 `source="file"`、`memory.import_notes`，`imports._file_origin`）：主人本人导入时标签取主人标签与文件标签（交回了的话）里最严的一个，不抬文件的可信度；合起来仍是主人可信度记 `owner_said`，推演的记 `inferred`，外来、已核实的记 `pending`（主人亲手导入一封邮件附件，记下的仍是待核实的外来内容）。别的执行者（管家）只在 `VaultApi.get` 交回了文件标签（`FileContent.label`）时照办：实体、断言、笔记都标文件的标签，不抬可信度；断言出处在文件标签是 `inferred` 时记 `inferred`，其余（外来、主人、已核实的文件）记 `pending`。没交回标签（`label is None`）分不清文件是主人上传的还是从邮件附件存来的，抛 `ProvenanceViolation`，只许主人本人。
- 资料库没接上时，这两种文件导入抛 `VaultUnavailable`（503，`vault_unavailable`，「资料库还没接上，暂时不能从文件导入」）。

`memory.record` 的主语没给 `subject_kind` 时：`ent_` 开头是实体 id，「我」「主人」「self」是主人自己，其余按名字在全部种类里精确找唯一的一个，同名多个抛 `AmbiguousSubject`，没有就新建一个人；以 `inferred` 记时标签可信度降成 `inferred`。`memory.correct` 的新值也收 `value` 这个字段名。

处理函数先只读算好反向命令，再 `UndoRegistry.register` 拿句柄，把句柄号交给服务方法在同一个事务里挂到被改的记录上；改的时候抛错（含被取消）就屏蔽取消 `discard` 句柄，异常原样抛出。

| 命令 | change | 撤回（反向命令） | 外部内容（`ctx.labels` 有 external） |
| --- | --- | --- | --- |
| `memory.create_entity`（`kind`、`name`、`aliases` 逗号分隔、`matter_ref?`） | create | `memory.forget_entity` | 放行，新实体标 external |
| `memory.update_entity`（`entity_id`、`name?`、`aliases?`） | modify | `memory.restore_entity`（旧名字与别名） | 闸门 R1 拒 |
| `memory.merge_entities`（`keep_id`、`merge_id`） | modify | `memory.unmerge_entities` | 闸门 R1 拒 |
| `memory.unmerge_entities`（`entity_id`） | modify | 不带 | 闸门 R1 拒 |
| `memory.record`（`subject`、`subject_kind?`、`predicate`、`value`、`provenance` 缺省 `owner_said`、`source_kind?` 缺省 `form`、`source_ref?` 缺省 `form:<判定号>`、`confidence`、`valid_from?`、`valid_to?`） | create | 新的 → `memory.forget`；取代 → `memory.restore_revision`；已有同值 → `memory.restore_revision`（`nothing_changed=true`，什么都不改） | 新记录标 external，只能 `pending`，否则 `ProvenanceViolation`；计划要取代已有的也抛；已有同值的原样交回，不挂句柄、不改那条 |
| `memory.correct`（`assertion_id`、`new_value`） | modify | `memory.restore_revision`（上一个修订） | 闸门 R1 拒，数据不变 |
| `memory.confirm`（`assertion_id`、`evidence_ref?`） | modify | `memory.restore_revision` | 闸门 R1 拒 |
| `memory.retract`（`assertion_id`） | modify | `memory.restore_revision`（状态回 active） | 闸门 R1 拒 |
| `memory.forget`（`assertion_id`）、`memory.forget_entity`（`entity_id`） | delete | 不带；标题写明「忘掉就是删干净，不能撤回」 | 闸门 R1 拒 |
| `memory.set_preference`（`predicate`、`value`、`applies_to` 缺省 owner_domain、`source_ref?`） | modify | 新的 → `memory.forget`；改的 → `memory.restore_revision` | 闸门 R1 拒 |
| `memory.import_contacts`（`source`：connected / file、`file_id?`） | create | `memory.forget_import` | 拒（`ProvenanceViolation`） |
| `memory.import_notes`（`file_id`） | create | `memory.forget_import` | 拒（`ProvenanceViolation`） |
| `memory.restore_revision`、`memory.restore_entity` | modify | 不带（撤回用的反向命令） | 闸门 R1 拒 |
| `memory.forget_import`（`batch_id`） | delete | 不带（撤回用的反向命令） | 闸门 R1 拒 |

`memory.correct`、`memory.forget` 的入参名与 `MemoryApi` 方法参数一致。被拒（`PreferenceIsGrant`、`ProvenanceViolation`、`NotFoundError` 等）照常抛出，由总线记 `failed`，HTTP 转 400 / 404。别的主人的实体、断言、修订、导入批 id 一律 `NotFoundError`。

| 查询 | 参数 | 结果 |
| --- | --- | --- |
| `memory.find` | `subject?`、`text?`、`limit`（1–200）、`include_inactive` | `{"assertions": [...]}` |
| `memory.entities` | `kind?`、`q?`、`limit` | `{"entities": [...]}` |
| `memory.entity` | `entity_id` | 实体与它最多 500 条在用断言 |
| `memory.preferences` | 无 | `{"preferences": [...]}` |
| `memory.notes` | `q`、`limit`（1–50） | `{"notes": [{id, file_id, name, excerpt}]}` |
| `memory.history` | `assertion_id` | 全部修订，旧的在前 |

每条断言带 `id`、`subject`、`predicate`、`predicate_text`、`value`、`provenance`、`source_kind`、`source_ref`、`confidence`、`recorded_at`、`state`、`revision_id`、`label{trust, sensitivity}`、`valid_from`、`valid_to`、`applies_to`。

`find` 的找法：`subject` 是实体 id、`"self"` 或 `SubjectRef`，只读解析、不建实体，解析不到返回空；`text` 先按规范化名字与别名**精确**找实体、取它们的断言，再并上 `memory.assertion` 的检索命中（两个字的中文名在全文检索里可能被挤出前几名，所以先走精确匹配）；排序按出处，同出处内按中文二元组相似度。`entities(q=)` 同理：精确匹配的在前，再是 `memory.entity` 的检索命中。

HTTP 只是这些命令与查询的翻译：`GET /v2/memory`、`PATCH /v2/memory/{id}`、`DELETE /v2/memory/{id}`，见[第一版接口](http-api.md#第一版接口-v2)。

## 导出格式

`MemoryExportable`（名字 `memory`）在主人的导出包里写四个 JSONL，这是账本对外的稳定形状（ADR 0037 第 7 条）。撤回句柄、合并搬动清单、配额计数这些内部账不导出。

`memory/entities.jsonl`，每行一个实体：

| 字段 | 说明 |
| --- | --- |
| `id`、`kind`、`name`、`aliases` | 实体本身 |
| `external_refs` | 对方通讯录里的引用 |
| `matter_ref` | 事项引用 |
| `merged_into` | 并进了谁（没有为 null） |
| `created_at` | UTC ISO 时间 |
| `label` | `{compartment{kind, realm_id}, trust, sensitivity}` |

`memory/assertions.jsonl`，每行一条断言连同全部修订：

| 字段 | 说明 |
| --- | --- |
| `id`、`state`、`is_preference`、`batch_id`、`created_at` | 断言当前状态 |
| `current_revision_id` | 当前修订 |
| `label` | 当前修订的标签 |
| `revisions` | 全部修订，旧的在前；每个带 `id`、`assertion_id`、`subject_id`、`predicate`、`value`、`provenance`、`source_kind`、`source_ref`、`confidence`、`valid_from`、`valid_to`、`recorded_at`、`applies_to`、`label` |

`memory/notes.jsonl`，每行一块导入的笔记：`id`、`file_id`、`name`（文件名）、`index`（第几块）、`text`、`batch_id`、`created_at`。

`memory/imports.jsonl`，每行一批导入：`id`、`kind`（`contacts` 或 `notes`）、`file_id`、`source_id`、`entity_ids`、`assertion_ids`、`note_ids`、`created_at`。

`erase`（注销）按「实体、断言、笔记、修订、导入批、配额」的顺序一页一个事务删干净六个集合，有索引的先删这页的检索条目；中途失败可以重跑。

## 配置

`v1.memory`（`server/kernel/config_sections/memory.py`，见[运维手册](../guides/operations.md#v1memory)）：

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `people_enabled` | `false` | 旧接口 `/v1/people/**` 开不开 |
| `max_entities` | `10000` | 每位主人最多多少个实体，至少 1 |
| `max_assertions` | `100000` | 每位主人最多多少条断言，至少 1 |

**`/v1/people` 开关**：`people_router` 挂了路由级依赖 `_people_switch`，读 `request.app.state.v2_composer.v1.memory.people_enabled`，关着时整组接口（含 Google 回调与 `/v1/workspace/items/{id}/people`）先于登录校验一律 404；应用上没有 `v2_composer` 抛 `RuntimeError`，不悄悄放行。见[人物与关系](personal-people.md)。

## 旧数据映射（只映射不执行）

`application/legacy.py` 把旧人物库（`PeopleState`）与旧工作记忆（`WorkMemory`）翻成实体草稿与 `AssertionDraft`，**不写账本、不登记 `LegacyImportable`**：旧数据按「租户 + 员工」存，还没有主人，何时对谁执行由第 2 波 I1 决定。

- 没删、没合并的旧人物与组织各成一个实体，临时 id `legacy:person:<旧 id>`、`legacy:org:<旧 id>`；名片里写了组织名而旧库没有组织档案的另建 `legacy:org-name:<序号>`。
- 断言一律 `owner_said`、`source_kind="import"`、`source_ref="legacy:people:<旧记录 id>"`、主人标签（敏感谓词升到 private）。组织 → `works_at`；职务、部门、城市、生日、性别、电话、邮箱、即时通讯、组织住址各有谓词，其余走 `note.<字段名>`；关系边 → `rel.<关系类型>`（对称关系两个方向各一条）；互动笔记 → `note.interaction`。
- 工作记忆只收 `status="active"`：本人陈述 → `owner_said`，确认过的事实 → `verified`（证据是它的 citation），主语主人自己，谓词 `note.memory`。
- 映射不了的（值超长、关系类型做不成谓词、关系指向事项、头像等）整条跳过，在 `skipped` 里记旧 id 与字段名，不记值。

测试用旧服务造的数据验证每份草稿都过出处规则（`tests/server/memory/test_legacy.py`）。

## 关系版图（N5）

第二版 `relation_map` 段生效时（`v1.enabled`、`v2.enabled`、`v2.relation_map.enabled` 都开），账本在每个写事务里多维护三样投影，都从账本算、可以重建；段关着时 `MemoryService` 不造投影（`projection is None`），不写任何本线集合，`related`、`contradictions` 从在用的断言现算（与假实现同一口径），`semantic` 等于 `find(text=…)`——只挂一个最小删除钩子（`MapProjection(erase_only=True)`）：撤回、忘掉断言与忘掉实体时，把开段那些日子留下的边、矛盾里的 id、向量与标记删干净（没留下什么就只读不写）。删除路径不分隔间（忘掉实体会连带别的隔间里它的断言）。

**代码**：纯规则 `domain/{mentions,contradictions,relations}.py`；投影钩子 `application/projection.py::MapProjection`（账本记、改、证实、撤回、恢复、忘，实体新建、改名、合并、拆开、忘掉时在同一个 `UnitOfWork` 里调）、矛盾同步 `_contradiction_sync.py`、名册缓存 `_name_book.py`；读 `relation_map.py`；语义检索 `semantic.py`、向量标记 `vector_marks.py`、建索引 `vector_sweep.py` 与处理器 `vector_handlers.py`；命令 `map_commands.py`、表单与查询 `forms_map.py`；四个集合的读写 `adapters/map_docs.py`；向量的导出项 `adapters/vector_export.py`。向量索引在内核：`server/kernel/storage/vector_{sqlite,postgres,cache}.py`，迁移集合 `memory_vector`；向量化 `server/kernel/models/embedding.py`。

**边**（`memory.relation`，id `rln_` + sha256(主语|谓词|客体)）：`rel.*` 断言（值是实体 id）；`works_at`（值是实体 id 连实体，值是名字时对得上组织实体就连它，否则连同名的名字节点 `nm_` + sha256(隔间|规范化名字)）；提及（`mentions`，推演）——随手记、最近在忙、职业的「主语名 + 值」里出现了别的实体名、别名或名字节点名（中文至少 2 字、拉丁至少 3 字母，30 个常用称谓不算，每条至多 10 个）。一条断言撑起的边主语都是它的主语。断言撤回、改掉、忘掉时从边上拿掉，空了删边、发 `RelationUnlinked`；新边发 `RelationLinked`（只带 id 与谓词）。主人断开的推演边标 `suppressed`，不再推出来。每个节点另有一份 `memory.relation_node`（以它为一头的边 id），走邻边按 id 取、不扫全表。隔间不同的不相连。名字的名册在进程里缓存（钩子作废，60 秒有效期兜多进程）。

**重建**（`application/map_rebuild.py`）：段生效时每次启动给每位主人排一次（定时主题 `memory.map_rebuild`，第 n 位延后 n×7 秒），每日对账也跑一遍：翻在用的断言按「想要的边」与现有的边做差（幂等），再重算单值谓词各组的矛盾——段关着那些日子记下的、开段前已有的记忆由此进投影。改名、加别名、合并、拆开时按本事务的数据现建一本名册重算指向它的边。

**`related`**：种子是实体 id（顺着合并走）或文字里认出的实体与名字节点；按边双向逐跳，每跳前沿至多 200 个节点；每走到一个新节点产一条 `Relation`（主语是种子、谓词是最后一条边的、断言是整条路上的、出处取最弱、标签取最严），一跳时带 `relation_id`；交回前逐条复核断言在用、同隔间、实体还在。

**矛盾**（`memory.contradiction`，id `ctr_` + ULID）：单值谓词（谓词表的 `single_valued`：任职、职务、部门、城市、生日、性别；职业不算）同主语的在用断言，规范化后相同、一个包含另一个（短的至少 2 字）、或对得上同一实体的算同一个值，有效期明确不交的不算冲突；剩两种以上就是一处矛盾，发 `ContradictionFound`。减到一种时了结（留剩下那条）、发 `ContradictionResolved`；主人裁决「都对」记下那组值的指纹，同样几种值不重开、出现新值再开。

**语义索引**（命名空间 `memory.assertion`）：合格的断言（在用、不是外部、不是 secret、不是住址健康家庭财务、不是联系方式、不是偏好）在事务里标脏（`memory.vector_mark`，只放修订号、正文哈希、主语 id）；撤回、忘掉、变得不合格的同事务删向量与标记。定时工作 `memory.vector_sweep` 每轮至多 10 批、每批 64 条，用途 `INDEXING`；状态在 `memory.vector_state`（`building`、`ready`、`unavailable`、`budget`、`full`）。换模型时删旧模型的向量、全部重建；满了不淘汰、退回文字检索，降到上限的 95% 以下自动恢复。`semantic` 是混合检索：整句与至多 8 个关键词的文字检索，加（`semantic_mode == "vector"` 时）查询向量化后余弦不低于 0.30 的命中，倒数排名融合（k=60）后复核在用与隔间。某一次向量化超时或出错只用文字部分，记 WARNING、计进进程内计数 `semantic.FALLBACKS`。

**命令与查询**（「更多 · 人与关系」）：`memory.link`（主人、管家；外来内容引出的拒；落成一条 `rel.*` 断言，可选备注落成 `note.关系`；撤回走 `memory.unlink` 带断言 id，忘掉那条）、`memory.unlink`（只许主人；推演边标断开，主人或管家连的边撤回撑起它的断言）、`memory.resolve_contradiction`（只许主人；留一条则撤回其余，不留则「都对」；一个撤回句柄，反向命令 `memory.reopen_contradiction` 恢复撤掉的断言或取消「都对」）；查询 `memory.related`、`memory.contradictions`、`memory.semantic_status`。HTTP 见 [HTTP 接口](http-api.md)「关系版图（N5）」。

**导出与注销**：段开着时导出包多 `memory/relations.jsonl`（主人与管家连的边、主人断开过的推演边）与 `memory/contradictions.jsonl`；推演边、节点文档、向量、标记、状态不导出（都能由账本重建，向量离了模型也没用）。注销时 `memory` 的 `erase` 一并删五个投影集合（段关着也删），导出项 `memory_vector`（段关着也登记）调向量索引的 `erase`，库里还没有向量表时没什么可删。

## 已知限制

1. **按名字精确匹配扫全表**：`Entities.exact` 读本主人全部未合并实体、在内存里比名字与别名（`find(text=)`、`entities(q=)`、按名字解析主语都走它）；实体多时要改成按规范化名字建索引字段。
2. **整批忘掉扫全部断言**：`forget_batch` 为了找出值指向这一批实体的断言，读本主人全部断言；忘掉实体时找指向它的关系也一样。
3. **别名含分隔符时撤回不还原**：命令里的别名是逗号分隔的文本（半角、全角逗号，顿号，换行都算分隔），`update_entity` 的撤回把旧别名用半角逗号拼回再拆开；旧别名本身含这些字符的（例如经 vCard 导入或合并带进来的）撤回后会被拆成几个。
4. **合并不去重同值断言**：两位「张三」各有一条同谓词同值的断言，合并后保留者身上两条都在；去重留给主人忘掉其中一条，或 N5 的矛盾检测。
5. 从对方通讯录导入的实体只挂引用，对方删了那个人，实体就成了只剩名字的空壳；第一版不检测。
