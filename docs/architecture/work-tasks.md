# 员工工作任务

> 本文是以租户为根的旧形态，留给 `/v1`。第一版（`product_v1`）的匠人派工与资料库见[匠人与资料库（L9）](artisans.md)。

工作任务是员工交办的业务结果单位；独立会话负责内核执行，事项负责归集。R1 的任务输入固定文件版本，
客户端不能指定租户、员工、执行空间、业务包或预算。身份、能力版本和输入摘要由服务端写入且不可改变。

任务状态为 accepted、running、waiting_user、succeeded、failed、cancelled、outcome_unknown、interrupted。
状态变更以 state_version 比较交换并持久化事件；迟到的完成事件不能覆盖取消或其他终态。
只有服务端校验并保存全部必要成果、且必要的本人决定已有回执，才允许 succeeded。
工具完成、模型结束、通知生成都不能单独证明任务完成。

已受理任务由单实例进程托管。浏览器刷新或关闭只断开视图。默认沿用R1恢复策略：遗留运行任务
结算为interrupted或outcome_unknown，不自动重放。显式启用R2-A后，新任务采用持久派发和安全阶段恢复，
既有R1任务保持原策略。waiting_user的再次决定仍须重新验证本人权限、输入和R0操作回执。
外部结果未知时不自动重发。

R1 接入本人玄圃材料，不将文件内容视为授权。输入包含外部材料标记只能增加，不能由模型降低效应审批。
管理员的管理权限不提供其他员工目标、文件、正文和成果的读取权。

本文件随实现更新；完整实施顺序见已确认计划。

## 持久受理与存储

`WorkTaskStore` 复用 `WorkspaceService.transaction`，内存与PostgreSQL都沿用已有员工锁、身份复核、
审计及异常回滚。没有另建与工作区并行的锁体系。PostgreSQL仍使用独立的 work_task、work_task_input、
work_task_event 表，迁移0010；输入固定引用带本人文件版本外键。只在任务事务中加载任务正文，
普通文件、提醒和对话操作不加载它。每名员工当前最多保留1000项任务。

受理先在事务外核对文件正本字节、大小和摘要，再在员工事务内复核文件活动状态、版本和事项。
accepted记录、输入固定引用与首条事件同事务提交。相同请求和内容回放原任务，改内容返回409；
不会为了重试重新选择能力版本。状态更新与对应事件同事务CAS提交，任务正文不进入管理审计。

当前HTTP接口为 `/v1/work-tasks` 的POST受理、GET本人列表，以及`/{task_id}`的GET查询、
`/events`补读、`/cancel`停止请求、`/decisions`本人决定。写接口复用原有认证与CSRF。
列表和事件每页最多100条，跨人、跨租户返回404；无员工身份的机器凭据返回403。
取消已受理但尚未执行的任务可直接结算，运行任务先记录 cancel_requested，不能据此推断外部未写入。

## 执行空间

运行时缓存键增加服务端ExecutionScope摘要。租户、员工、task前缀任务标识，或session前缀普通会话标识，
以完整JSON编码后取SHA256。脚本和stdio连接器各自在scope目录运行；旧的租户/包/版本工作目录不再挂入
新执行环境。没有员工的服务会话按不可变created_by与session_id分开。低层组装调用的缺省scope只供服务
装配使用，会话入口始终明确传入自己的scope。

任务关联保存在session.work_task_id服务器字段，不能由普通HTTP请求或自由metadata选择。
任务会话的send/resume仅接受持有对应任务标识的内部执行器，普通会话入口不能旁路任务生命周期。
持久消息主存沿用原租户与包的存储位置，以保留已有thread_id；它不挂进脚本或连接器的可读根，
正文入口仍按R0本人权限授权。数据库状态后端同样保留原有租户命名空间。

本机与Docker的文件视图均由该沙盒提供，Docker使用同一daemon的workspace和executor，不退回宿主文件系统。
全部进程经ProcessTrackingExecutor登记，关闭等待迟到的启动并终止进程；无法确认退场时抛出错误，
延续R0清理失败保留实例持有权的约束。托管执行可保留运行时引用，引用未释放时不会被空闲回收。

## 输入、文件工具与成果冻结

输入最多8份、总计20 MiB，并与个人空间单文件上限取较小值。来源固定为本人文件的指定revision、
摘要、大小和MIME；新版本不会替换任务的输入。服务器重新校验正本，再将生成名称的副本写入任务专属根。
Docker把该根单独只读挂载到`/workspace/inputs`，包只读，outputs/scratch可写；不挂载个人整个空间或宿主凭据。
本机local后端当前拒绝办公任务，不能以chmod代替真正只读挂载。普通本机开发会话仍可使用。

file_read、file_write和shell_exec均由泰逢稳定工具工厂提供，连接同一沙盒文件视图及受跟踪执行器。
写文件仅允许outputs/scratch。包含材料的任务及员工会话保存contains_external_input，连接器write/external
强制ask；宽松策略及材料中的文字不能降低审批。

成果验收先停止跟踪进程并销毁整个任务容器，再从该容器明确拥有的宿主绑定根导出。该实现比原计划
“保留daemon导出”更严格：销毁容器同时停止逃离原进程组的后代；冻结后文件工具不会退回宿主后端。
通用适配层export_files以目录描述符逐级O_NOFOLLOW打开，仅接受单链接普通文件，检查前后身份，
有界读取并拒绝空文件、FIFO、符号/硬链接、越界和交换。最多8份成果、合计20 MiB。

## R1成果证明与中断恢复

会议成果必须同时具备纪要Markdown和行动项JSON；表格必须具备CSV、XLSX、报告Markdown和来源行证据。
manifest仅为候选。表格摘要必须来自固定版本summarize脚本实际完整stdout，不能从模型文字或内核
500字节工具节选推断；冻结后的全部文件摘要必须匹配脚本回执。来源行证据还须匹配固定输入摘要。

全部成果先校验，再持久保存上传意图，逐份调用现有WorkspaceService.upload。服务器生成
`artifact:<task_id>:<index>`幂等键，新任务各有独立成果文件夹，默认不覆盖原文件。上传与任务索引分属
不同事务，因此保留artifact_recovery_pending和已校验intent。重启只查已有上传回执、核验实际对象，
恢复已存在的完整或部分文件索引；不新增上传，不重跑模型/脚本，不把中断任务改成成功，也不创建行动项。
原有对象、成果与来源均保留，未保存的部分如实缺失。

## 准入、取消与异常资源责任

当前总托管执行上限8、每员工同时执行1项，租户取现有max_concurrent_turns与8的较小值。普通会话仍走
已有会话配额；办公准入与会话准入均需满足。批准工具前先预留额度，满额返回409而不消费决定。决定
提交到移交执行者与关闭互斥，不能在关闭返回后另起执行。HTTP断开不取消已受理任务或已登记取消收尾。

执行前持久标记resources_pending，资源实际退出后才写resources_closed回执。即使资源装配未移交句柄，
清理结果未知也必须保留标记、输入根及装配器关闭责任；不能把“没有拿到句柄”解释为“未创建容器”。
重启包括终态outcome_unknown在内回收该任务已知名称的容器，不扫描其他环境。未核实的Docker启动超时
仍保持失败关闭和独占持有权，由运维核查，不自动重试启动。后台每页100名员工，只扫描非终态及待收尾记录。

关闭、取消和员工停用都等执行资源退出再结算；停用允许内部限定员工范围的失败收尾，不提供停用员工
内容查询权限。旧进程运行进入interrupted；可能发出且无确定回执的写入进入outcome_unknown，不能宣称撤销。
waiting_user保留，后续本人决定复核权限、固定来源、版本与R0回执。待确认内容直接取内核事件并持久化，
避免终结事件已到达而异步审计尚未提交时得到空卡；部分核销删除已处理项。R1不自动恢复执行。

## 原生行动项与入口

会议候选限本人todo/event，必须精确引用预先在隔离进程提取的原文字符区间。负责人、日期不确定保持未知，
不替他人分派。确认可编辑标题、描述、时间和提醒；时区及事项固定，省略时间表示继承，显式null表示清空。
同员工事务复用原生创建、提醒队列、配额及审计，整批成功或整批回滚。旧来源已有新版本时拒绝确认。

主对话携带本人附件版本，选中实际发布的办公包后受理工作任务，不创建无人托管的临时业务会话。
包不可用或材料未固定时保留输入。工作卡展示进展、成果、停止和必要确认；“功能/交办工作”可直接交办、
查看和下载；原生待办、日程、提醒与文件操作独立于模型可用性。SDK提供相同的六个任务接口。

资源退出后，最终执行同时关闭内部任务会话，释放max_active_sessions额度；等待工具批准才保留活动会话。
独占重启在旧容器停止后严格核对员工/任务/旧process_owner并以compare-owner释放旧租约，防止本人新决定被旧租约阻断。
挂起任务的快照只保留空父目录inode，全部输入副本删除；再次本人决定重新核验、写入新的只读快照。
该空目录用于避免Docker Desktop等共享文件系统缓存已删除的挂载父目录，终态仍完整删除输入根。

原文锚定不依赖模型手算字符位置：原偏移精确命中时保留；否则仅对固定正本中唯一完整引用重算start/end。
找不到原文或存在多个位置且原偏移不匹配时拒绝，不做近似匹配或改写原文。模型原始行动项文件保留，
确认卡及Task.action_candidates保存核对后的精确引用，原生创建仍须本人明确选择。


## R2-A持久执行（默认关闭）

`durable_execution.enabled`默认false；启用只影响新受理的`recovery_policy_version=2`任务。
生产持久恢复要求PostgreSQL与持久对象存储；memory用于开发及事务契约测试，不能跨进程保存数据。
迁移0011新增独立grant、dispatch、attempt和budget_reservation，0012新增外部effect；不改变原八种任务状态。
任务、grant、dispatch及首条事件原子提交。grant绑定原actor、角色上限、原代员工key、能力与输入摘要、期限和累计预算。
登录cookie自然到期不撤销已经交办的授权；key吊销、员工/租户停用、角色降低、来源或能力不可用会阻止继续。

TaskRegistry持有唯一DurableWorker，持久派发表保存ready、leased、retry_wait、blocked、waiting_user、
paused_shutdown、settled。候选查询每轮最多100项、按员工轮转；认领事务同时检查全局8项、每员工1项与租户较小值。
普通会话占用租户额度时，后台排队不消费attempt。冻结上传不占模型运行名额。
PG先取全局执行锁，再取租户、员工和原key相关锁；同一协程的控制面/身份SELECT复用当前PG连接，
避免并发认领排队占满池后，持锁者再次取连接形成死锁。后台子协程不得复用该连接。

租约默认60秒，每20秒续约；过期不能复活。阶段、工具意图、读回执、预算及工作区提交均核对
原attempt/owner/epoch和未过期租约，旧执行者迟到不能覆盖新执行。每次重算使用
`task:<task_id>:attempt:<number>`的新scope与独立session幂等键，旧资源按已知名称确认退出后才认领。
每项任务最多3次模型执行，失败退避30/120秒，恢复窗口1800秒，每次活动执行600秒；较小配置优先。
正常关闭清理完资源后保存paused_shutdown与非终态业务状态；SIGKILL后先清理旧容器，再分类恢复。
用户取消和实际失败仍终态。清理未知时保留资源责任并阻塞，不能凭缺少句柄宣布容器不存在。

### 累计模型预算

任务模型客户端在每次实际stream前原子保存保守预留，并同步租户/员工UTC用量日账本。
同一模型会话、子skill及内核再次采样均受此边界约束；任务不再叠加根事件的subtree_usage，普通会话不变。
服务端默认每任务150000 tokens、独立grant合计300000 tokens；同grant的多任务共享次数与总预算。
每次输出最多4096 tokens，R2-A显式请求`reasoning_effort=none`。只有部署者验收纯文本输入上界及网关输出限制后，
才能另行开启`verified_text_bounds`。多模态、不透明provider状态等无法核定上界的输入在网络调用前阻塞。
返回真实completed usage时按稳定reservation核销一次；断连、崩溃或核销失败保留整个上界，不退款换取恢复。
未知预留仍占用任务/授权累计预算及原用量日；没有自动外部账单查询适配器。实际用量超过上界时阻断后续执行。

### 外部写入与批准续接

连接器write/external必须先提交效应意图，再发网络请求。logical_action_id绑定task、工具与原call_id，
授权及批准沿任务grant与原R0操作回执追溯。意图存在或已有未知写入时，换call_id也不能再发送另一动作或重新采样。
成功只接受平台登记验证器的确定业务回执；默认无验证器，HTTP 2xx、用户批准与模型文字都不能证明业务成功。
服务层EffectReconciliation仅允许本人按task/effect及expected_version调用登记的权威查询适配器，
保存核实结论而不修改原outcome_unknown终态；默认无适配器，未提供通用HTTP核实入口或自动重发机制。

原挂起批准仅为明确登记的无状态HTTP工具续接，保留原session/thread/call/approval标识，
新attempt/epoch接管执行权。本人决定先持久保存再移交执行，即使移交前关闭也可补派发。
`stateless_http_tools`默认空。MCP/stdio、脚本、文件或scratch依赖pending本期阻塞续接，
保留原pending、摘要及已知文件证据，不能用空工作区继续。脚本执行环境断网，业务包不能将任意脚本声明为外部重试安全。

### 冻结成果恢复与只读能力

R2-A将已验证的全部文件先写私有暂存意图，再put并核对完整字节和摘要；私有key不向员工或执行器暴露。
完整冻结检查点绑定角色、来源、验证器版本、行动候选和所有对象。部分put不能冒充完整冻结。
已冻结任务重启后只读取这些对象，以原`artifact:<task_id>:<index>`幂等键补齐缺失上传，
不调用模型或脚本；已经上传的文件仍核对对象和回执。篡改/缺失即阻塞。终态且无资源/恢复责任24小时后，
回收只依据意图中明确key，禁止全桶扫描猜归属。R1旧上传意图仍只修复已存在索引。

`POST /v1/work-tasks/from-capability`接受租户已发布、员工可用的package/entry引用，可无附件。
服务端冻结版本、摘要及`capability_receipt`完成策略；第一期仅允许只读连接器。
成功必须有同attempt/session/submission实际保存的只读工具回执，不能借用上次attempt的回执或模型自述。
结果摘要最多16000字符、回执最多256项；office仍必须交付原文件成果。
公开任务投影只提供派发状态、阶段、attempt和block_reason，不泄露grant、owner、epoch、私有key或宿主证据路径。

本期只支持立即交办后的持久恢复。定时、事件触发和完整工作动态属于R2-B/R2-C，尚未实现。
验收范围见[R2-A验收记录](../guides/releases/2026-10-21-r2a-acceptance.md)。


## R2-B 本人确认的时间与事件安排

`task_triggers`在原工作区员工事务上增加TaskDefinition、不可变确认版本、Occurrence、可信领域事件及逐条Delivery。
迁移0013保存这些事实和精确输入外键；任务受理、dispatch、实例及时间游标同事务提交。定义的内部准备记录不落成伪造WorkTask。
每个版本有独立ExecutionGrant，实例共享该版本的总次数/预算，另受每实例最多3次attempt限制。次数或预算不会在每次触发时重置。

创建和修改必须`confirmed=true`，服务端解析已发布包及固定输入，并冻结有效期、总执行次数、tokens上限、IANA时区和策略。
`fixed_revision`保持原输入；`latest_at_occurrence`只允许明确枚举的文件ID，事件触发读取事件指定的精确revision。
本人最多100个启用定义、1000个全部定义；创建、恢复及修改在同一员工事务复核启用上限。
管理接口的`expected_version`比较`state_version`，配置修改才升`version`，暂停/恢复不创造新授权范围。
同request_id和相同内容回放已提交结果，功能关闭后仍可补读回执。

时间只支持once/daily/weekly，复用reminders.schedule，首次时间须含明确偏移并匹配IANA时区。
重复规则DST gap跳过，fold取较早一次，首次重复锚点拒绝晚侧偏移；UTC整秒构成稳定发生键。
默认迟到900秒内补1次，超过记missed；明确coalesce_latest时最多补最近1次。重叠记录skipped_overlap。
任务/对象/预算不足只提交blocked及默认60秒资格复查，不推进原next_fire_at；额度恢复沿用原稳定键。
数据库提交异常全部回滚。候选每次最多100项、稳定分页轮转；不在事务里下载对象或调用模型。

可信事件只来自文件revision提交、原生todo完成和WorkTask成功的原领域事务。源回滚无事件；源事务按当时已启用定义冻结订阅版本。
后来确认的定义不接收旧事件，编辑不把旧事件转成新版实例。每条Delivery有owner/epoch/lease，逐条结算；sequence_id仅诊断，不能作为提交水位。
较小序号晚提交仍可被下一轮扫描发现。生产PG投递租约使用事务时钟。
事件只含subject/version、精确输入refs及服务器origin_chain，大小不超过8KiB；没有公开发布可信事件接口。
已结算去重墓碑不删，未结算/未知投递不做TTL清理。内部`WorkspaceStore.trigger_backlog()`提供unsettled数量与oldest_at，不返回员工或材料。

origin_chain由真实任务、成果及原生行动项关联传播，客户端不能改写。自身链事件记same_origin_chain；超过3层或同定义一小时超过20次则持久暂停，
同版本/原因只产生一条站内通知。新模型采样仍由R2-A唯一TaskRegistry持有。
暂停默认保留在途租约但阻止下一attempt；`stop_running=true`明确要求停止。取消覆盖全部版本的排队/在途责任与grant，不能撤销已发出的外部操作。
员工停用、租户暂停、原key撤销或角色收缩会阻止后续受理/认领；员工停用回调覆盖暂停定义及全部历史授权。
Platform在guard和task registry就绪后启动唯一TriggerWorker，关闭先停触发再停执行。

`task_triggers.enabled`默认false，且必须同时开启durable_execution.enabled。关闭后读/暂停/取消及已提交回执可用，不能新受理；
开关在事件读取中途关闭会保留blocked/feature_disabled投递，恢复后按原授权复查，不假记为definition_changed。
本阶段提供服务/API和验收，员工确认入口、统一工作动态和生产发布~~属于后续R2-C~~不在本阶段内，上线现状见[规划总览](../roadmap.md#2-生产现状)。

## R2-C 员工视图和执行安排

本人任务响应由白名单序列化：保留原八种status，另给execution_stage、attempt_no、next_run_at、block_reason、recovering、recovery_mode、source_occurrence和持久activity_cursor。原始工具参数、宿主路径、owner/epoch、grant及暂存对象键不返回。真实批准仍使用request_id；HTTP操作说明取固定发布版本的OpenAPI，无法核定说明的操作不能在简略卡片批准。

调度阶段变化同步推进state_version并写原WorkTask事件，保留每任务每版本唯一约束。task_activity默认关闭，仅等待决定、预算/授权阻塞与终态使用稳定语义键在同一员工事务生成通知；沿用本人已启用渠道，发送前复核来源，过时投递在事务内取消。

对话仅返回只读task_definition_draft；服务端以本人真实材料和已发布能力重新预览。确认按钮才调用同一个TaskDefinitionService。直接“执行安排”入口支持分页、修改、暂停、恢复、取消和每次发生补读；网络结果不确定时冻结同一request_id与完整载荷，409要求读取最新范围重新确认。

三个开关分别支持tenant_ids，都是严格名单：只准入名单内租户，空名单谁都不放（L4、L9）；所以平台启动时不再拒绝「enabled=true而名单为空」。关闭认领后兼容reader、查询、暂停、取消仍工作；不删除新账本或将新JSON交旧R1 reader。

模型包装器在平台ExecutionBinding中保存预算阻塞原因，即使内核把异常转为turn_failed，也由任务runner交回唯一派发器持久保存block_budget；不将额度不足误结算为普通失败。管理员max_task_tokens默认150000且最高300000，独立grant与租户上限继续同时校验。

终态且资源与成果索引均已清理时，原生确认和取消在同一事务结清非leased派发；leased派发仍由原epoch释放，旧owner不可越过栅栏。启动枚举同步补读旧版本遗留的终态派发，只修复索引，不新建attempt、模型调用或通知。


## 容器执行身份与私有挂载

Docker脚本及连接器共用部署配置sandbox.user，空值保持镜像身份和既有rootless映射。rootful引擎删除全部capabilities后，容器UID 0也不能越过宿主私有目录的访问控制；部署方须显式选择与绑定目录所有者匹配的数字UID/GID，配置会通过bootstrap和DockerSandboxProvider传到现有DockerSandboxConfig。平台不chmod/chown，不恢复DAC绕过能力，也不扩大输入只读挂载或工作目录范围。本机后端拒绝配置容器身份。配置用法见[运维指南](../guides/operations.md)。
