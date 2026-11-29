// 控制中心皮肤的纯逻辑（web/static/skins/control-center/model.js）：舱位、去哪干什么、回放剪裁、时间线、大屏内容、布置。
import assert from "node:assert/strict";
import path from "node:path";
import { pathToFileURL } from "node:url";

const M = await import(pathToFileURL(path.join(process.argv[2], "skins/control-center/model.js")).href);
const T = s => new Date(Date.UTC(2026, 10, 28, 8, 0, s)).toISOString();
const ms = s => Date.parse(T(s));
const span = (span_id, kind, name, parent, state, s, e = null, extra = {}) => ({ span_id, kind, name, parent_span_id: parent, state, started_at: T(s), ended_at: e === null ? null : T(e), ref: null, say: null, ...extra });

// 舱位：后墙六个由中间往两边，再多的站到两侧
{
  const keys = ["butler", ...Array.from({ length: 8 }, (_, i) => "p" + i)];
  const d = M.dockLayout(keys);
  assert.equal(d.butler, undefined);
  assert.deepEqual(d.p0, [-1.35, M.DOCK_Z, 0]);
  assert.deepEqual(d.p1, [1.35, M.DOCK_Z, 1]);
  assert.deepEqual(d.p6, [-9.3, -5.6, 6]);
  assert.equal(Object.keys(M.dockLayout(["butler", ...Array.from({ length: 20 }, (_, i) => "q" + i)])).length, M.MAX_DOCKS);
}

// 姿态 → 去哪、干什么
{
  const { plans } = M.plansFor(["butler", "fin", "notes", "qa"], {
    butler: { at: "table", red: true, bubble: "等你裁决" },
    fin: { at: "station", station: "cabinet", pose: "working" },
    notes: { at: "station", station: "cabinet", pose: "working" },
    qa: { at: "home", pose: "asking", red: true, bubble: "等你盖章" },
  });
  assert.equal(plans.butler.mode, "wait");
  assert.equal(plans.butler.need, true);
  assert.equal(plans.fin.mode, "tool");
  assert.equal(plans.fin.desk, "cab");
  assert.notDeepEqual([plans.fin.tx, plans.fin.tz], [plans.notes.tx, plans.notes.tz], "同一工位的两人站不同的位置");
  assert.equal(plans.qa.mode, "wait");
  assert.equal(plans.qa.bubble, "等你盖章");
  const idle = M.plansFor(["butler", "fin"], {}).plans;
  assert.equal(idle.fin.mode, "sleep");
  assert.equal(idle.butler.mode, "calm");
  const bed = M.plansFor(["butler", "fin"], { fin: { at: "station", station: "bed", pose: "sleeping" } }).plans;
  assert.equal(bed.fin.mode, "sleep");
  const failed = M.plansFor(["butler", "fin"], { fin: { at: "home", face: "dizzy" } }).plans;
  assert.equal(failed.fin.err, true);
}

// 回放：剪到某一刻，之后开始的没有，之后结束的还在进行
const spans = [
  span("b", "butler", "butler", null, "completed", 0, 20),
  span("d", "dispatch", "fin/check", "b", "completed", 1, 15, { ref: "dsp_1" }),
  span("a", "artisan", "对账", "d", "completed", 2, 14),
  span("t1", "tool", "mcp__bank__list_payments", "a", "completed", 3, 6, { say: "我去翻流水。", input_tokens: 100, output_tokens: 20 }),
  span("t2", "tool", "query_reimbursements", "a", "failed", 7, 9),
  span("t3", "tool", "list_artisans", "b", "completed", 0.5, 0.8),
];
{
  const at5 = M.clipSpans(spans, ms(5));
  assert.deepEqual(at5.map(s => s.span_id).sort(), ["a", "b", "d", "t1", "t3"]);
  assert.equal(at5.find(s => s.span_id === "t1").state, "running");
  assert.equal(at5.find(s => s.span_id === "t1").ended_at, null);
  assert.equal(at5.find(s => s.span_id === "t3").state, "completed");
  const owner = M.ownerIndex(spans);
  assert.equal(owner.get("t1"), "fin");
  assert.equal(owner.get("t3"), "butler");
  assert.equal(M.currentStep(spans, "fin", ms(4)).span_id, "t1");
  assert.equal(M.currentStep(spans, "fin", ms(8)).span_id, "t2");
}

// 时间线：管家一条、匠人一条；事件时刻排好序
{
  const tl = M.timeline(spans, ms(30));
  assert.deepEqual(tl.lanes.map(l => l.key), ["butler", "fin"]);
  assert.equal(tl.t0, ms(0));
  assert.equal(tl.t1, ms(20));
  assert.ok(tl.lanes[1].segments.some(s => s.err && s.name === "query_reimbursements"));
  assert.deepEqual(tl.marks, [...tl.marks].sort((a, b) => a - b));
  assert.deepEqual(M.timeline([], 5).lanes, []);
}

// 标签：普通视图写人话、只给在干活的；天眼写包名、工具与耗时
{
  const plan = { mode: "tool", desk: "cab", bubble: "", need: false };
  const step = spans.find(s => s.span_id === "t1");
  const normal = M.tagFor("fin", plan, { mode: "normal", names: { fin: "财务匠人" }, t: ms(4), step: { ...step, ended_at: null } });
  assert.deepEqual([normal.on, normal.name, normal.text], [true, "财务匠人", "我去翻流水。"]);
  assert.equal(M.tagFor("fin", { mode: "sleep" }, { mode: "normal", names: {}, t: 0, step: null }).on, false);
  const dev = M.tagFor("fin", plan, { mode: "dev", names: {}, t: ms(4), step: { ...step, ended_at: null } });
  assert.deepEqual([dev.name, dev.text, dev.timer], ["fin", "list_payments", "1s"]);
}

// 大屏「事项」：等你的放最大；正在办；办完了；没事
{
  const world = { todos: [{ id: "t", title: "回电话", done: false }, { id: "u", title: "已办", done: true }], reminders: [{ id: "r", title: "交周报" }], events: [] };
  const need = M.tasksView(world, { open_items: [{ pending_id: "p1", kind: "ruling", question: "T-1001 该不该升级？" }], summary: { state: "停在这儿，等你", artisans: 3 }, trace: { trace_id: "x", active: true } }, {});
  assert.deepEqual([need.hero.need, need.hero.k, need.hero.t, need.hero.act], [true, "等你裁决", "T-1001 该不该升级？", "pending:p1"]);
  assert.deepEqual(need.foot.map(f => f[0]), ["1", "1", "0"]);
  const run = M.tasksView(world, { trace: { trace_id: "x", active: true }, summary: { state: "正在办", artisans: 1, tools: 2, seconds: 30 }, step: "正在派发任务给匠人…", running: [{ key: "fin", c: "#fff", text: "我去翻流水。", elapsed: "0:12" }] }, { fin: "财务匠人" });
  assert.equal(run.hero.k, "正在办");
  assert.equal(run.cards[0].t, "财务匠人");
  assert.equal(run.cards[0].key, "fin");
  assert.equal(run.cards[1].k, "你的待办");
  const done = M.tasksView(world, { trace: { trace_id: "x", active: false }, summary: { state: "办完了", artisans: 1, seconds: 40 }, reply: "两笔没付，已经提醒财务。" }, {});
  assert.deepEqual([done.hero.k, done.hero.done, done.hero.t], ["办完了", true, "两笔没付，已经提醒财务。"]);
  assert.equal(M.tasksView({}, null, {}).hero.k, "待命");
  const split = M.tasksView({}, { open_items: [{ pending_id: "p", kind: "ruling", question: "T-1001 该不该升级？两位建议升级，一位建议再观察一天" }] }, {});
  assert.deepEqual([split.hero.t, split.hero.s], ["T-1001 该不该升级？", "两位建议升级，一位建议再观察一天"]);
}

// 天眼的运行、事件、用量
{
  const feed = { trace: { trace_id: "tr_abcdefgh", title: "butler", active: false }, spans, open_items: [] };
  const runs = M.runsView(feed, ms(30), {});
  assert.equal(runs.hero.k, "FINISHED");
  assert.equal(runs.hero.t, "管家自己在办");
  assert.equal(M.runsView({ ...feed, dispatches: { d: { instruction: "看工单 T-1001 该不该升级" } } }, ms(30), {}).hero.t, "看工单 T-1001 该不该升级");
  assert.match(runs.hero.s, /^trace tr_abcde… · 6 spans · 120 tokens/);
  assert.deepEqual(runs.foot.map(f => f[0]), ["3", "1", "120"]);
  const ev = M.eventsView(feed, ms(30), "dev", {});
  assert.equal(ev.rows[0].text, "fin query_reimbursements");
  assert.equal(ev.rows[0].bad, true);
  const evn = M.eventsView(feed, ms(30), "normal", { fin: "财务匠人" });
  assert.ok(evn.rows.some(r => r.text === "财务匠人 我去翻流水。"));
  const use = M.usageView(feed, ms(30));
  assert.equal(use.tokens, "120");
  assert.deepEqual(use.rows[2], ["失败 / 重试", "1 / 0", true]);
  assert.equal(M.runsView(null, 0, {}).hero.k, "IDLE");
}

// 大屏布置：旧存档里不认识的块去掉、缺的补上；开着的最多五块
{
  const wall = M.normalizeWall({ normal: [["proj", 1], ["nope", 1], ["proj", 0]], dev: "坏数据" });
  assert.deepEqual(wall.normal.map(e => e[0]), ["proj", "tasks", "sched", "feed", "team", "usage"]);
  assert.deepEqual(wall.normal[0], ["proj", 1]);
  assert.deepEqual(wall.dev, M.DEFAULT_WALL.dev);
  const slots = M.wallSlots(Object.keys(M.WIDGETS).map(id => [id, 1]));
  assert.equal(slots.length, 5);
  assert.deepEqual(slots.map(s => s.role), ["main", "half", "half", "half", "half"]);
  assert.deepEqual(M.wallSlots([["tasks", 1], ["sched", 1]]).map(s => s.role), ["main", "side"]);
}

console.log("control center model passed");
