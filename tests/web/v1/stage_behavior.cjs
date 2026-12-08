// 舞台的真脚本行为（验收第 6 节第 7 条）：整页首页里，舞台只画接口给的事件——缺 event_ref 的不画、每条记一次 console.warn
// （反例取自 tests/fakes/experience_samples.py，由 test_stage.py 经命令行传进来）；等主人定的角色亮「等你定」；
// 没有 WebGL 2 降到 low 并说明；开场帧慢降档；选中的皮肤挂载抛错、没注册、画不了时退回小院并说明；
// 偏好走 PUT /v2/me/preferences（皮肤自己的偏好只在本机）；普通视图里没有 DAG / 执行树 / 天眼元素。
"use strict";
const assert = require("node:assert/strict");
const h = require("./harness.cjs");
const { bootStage, frame, lastPoses } = require("./stage_boot.cjs");

const MISSING_REF = JSON.parse(process.argv[2] || "null");
const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);
const STAGE = h.loadFixture("stage");
const VALID_REFS = STAGE.events.map(e => e.event_ref);

/** 起首页并记下环境，收尾时检查没有没人接的请求。 */
async function boot(opts) {
  const home = await bootStage(opts);
  envs.push(home.env);
  return home;
}

/** 舞台丢弃无 event_ref 事件时记的警告。 */
function dropWarnings(env) {
  return env.logsAt("warn").filter(l => /without event_ref/.test(String(l.args[0])));
}

test("the counter-example really lacks event_ref", async () => {
  assert.ok(MISSING_REF && typeof MISSING_REF === "object", "test_stage.py passes STAGE_EVENT_INVALID[0]");
  assert.equal("event_ref" in MISSING_REF, false);
});

test("initial batch from GET /v2/stage is cast and settled on the default courtyard; waiting_for_owner shows the zh bubble", async () => {
  const home = await boot();
  assert.equal(home.env.callsTo("GET /v2/stage").length, 1);
  assert.equal(home.env.callsTo("GET /v2/stage")[0].query.after_seq, undefined);
  assert.equal(home.stage.getAttribute("data-skin"), "builtin:courtyard");
  assert.equal(home.stage.getAttribute("data-tier"), "high");
  const scene = home.courtyard();
  const cast = h.plain(scene.calls.filter(c => c[0] === "cast").pop()[1][0]);
  assert.deepEqual(cast, ["butler", "artisan:artisan-planner", "artisan:artisan-writer"]);
  const poses = lastPoses(scene);
  assert.equal(poses.butler.pose, "asking");
  assert.equal(poses.butler.red, true);
  assert.equal(poses.butler.bubble, "等你定");
  assert.equal(poses["artisan:artisan-writer"].bubble, "交了成果");
  assert.equal(poses["artisan:artisan-writer"].red, false);
  // 开场直接对齐，不补播旧动作
  assert.equal(scene.calls.filter(c => c[0] === "play").length, 0);
});

test("the shared stream starts after the stage head: first connection asks after_seq = last_seq, not 0", async () => {
  const home = await boot();
  const connects = home.env.callsTo("GET /v2/stream");
  assert.ok(connects.length >= 1, "the shared stream is started");
  const head = JSON.parse(require("node:fs").readFileSync(require("node:path").join(__dirname, "fixtures", "stage.json"), "utf8")).last_seq;
  assert.ok(head > 0);
  assert.equal(String(connects[0].query.after_seq), String(head), "no replay of the owner's whole history");
});

test("events without event_ref are never drawn and each logs exactly one console.warn", async () => {
  // 时间排在最后，若被收进来就会成为管家此刻的样子
  const bad = { ...MISSING_REF, action: "MISSING-REF-ACTION", actor: { kind: "butler", id: "butler" }, at: "2026-12-01T09:00:00+08:00" };
  const home = await boot({ stage: { events: [...STAGE.events, bad], last_seq: 12 } });
  assert.equal(dropWarnings(home.env).length, 1);
  frame(home.streams[0], 13, "steward.CommissionStepRecorded", { stage: { ...bad, actor: { kind: "artisan", id: "ghost" } } });
  await home.env.flush();
  assert.equal(dropWarnings(home.env).length, 2);
  // 再来一条合法的，逼舞台重画并播动作：缺 event_ref 的仍不出现
  const ok = { actor: { kind: "artisan", id: "artisan-planner" }, action: "VALID", commission_id: "c-102", at: "2026-12-01T08:45:00+08:00", event_ref: "evt-014", waiting_for_owner: false };
  frame(home.streams[0], 14, "workshop.JobStarted", { stage: ok });
  await home.env.flush();
  assert.equal(dropWarnings(home.env).length, 2);
  const scene = home.courtyard();
  for (const call of scene.calls) assert.ok(!JSON.stringify(call).includes("MISSING-REF-ACTION"), "never handed to the skin: " + call[0]);
  for (const call of scene.calls.filter(c => c[0] === "cast")) assert.ok(!call[1][0].includes("artisan:ghost"));
  const refs = Object.values(lastPoses(scene)).map(p => p.event_ref);
  for (const ref of refs) assert.ok([...VALID_REFS, "evt-014"].includes(ref), ref);
  assert.equal(lastPoses(scene).butler.bubble, "等你定");
  assert.equal(scene.calls.filter(c => c[0] === "play").length, 1);
  assert.ok(!h.allStrings(home.stage).includes("MISSING-REF-ACTION"));
});

test("stream frames: only stage events after last_seq are taken; a new one is played on the high tier", async () => {
  const home = await boot();
  const scene = home.courtyard();
  const before = scene.calls.length;
  const old = { actor: { kind: "artisan", id: "old" }, action: "old", commission_id: null, at: "2026-12-01T09:00:00+08:00", event_ref: "evt-old", waiting_for_owner: false };
  frame(home.streams[0], 12, "steward.ReplySent", { stage: old });
  await home.env.flush();
  assert.equal(scene.calls.length, before, "seq <= last_seq is not drawn again");
  const fresh = { actor: { kind: "artisan", id: "artisan-writer" }, action: "重写了一版", commission_id: "c-102", at: "2026-12-01T08:41:00+08:00", event_ref: "evt-013", waiting_for_owner: false };
  frame(home.streams[0], 13, "workshop.JobStarted", { stage: fresh });
  frame(home.streams[0], 14, "notify.NotificationPosted", { stage: null });
  await home.env.flush();
  const plays = scene.calls.filter(c => c[0] === "play");
  assert.equal(plays.length, 1);
  assert.deepEqual(h.plain(plays[0][1][0].map(b => b.event_ref)), ["evt-013"]);
  assert.equal(lastPoses(scene)["artisan:artisan-writer"].bubble, "重写了一版");
});

test("no WebGL 2: low tier (courtyard, no animation) with a corner note", async () => {
  const home = await boot({ webgl2: false, me: { preferences: { skin: "control-center", tianyan: false } } });
  assert.equal(home.stage.getAttribute("data-tier"), "low");
  assert.equal(home.stage.getAttribute("data-skin"), "builtin:courtyard");
  const note = home.$('#xv1-stage [data-role="stage-note"]');
  assert.equal(note.hidden, false);
  assert.ok(note.textContent.includes(home.t("stage_note_no_webgl2")));
  frame(home.streams[0], 13, "x.Y", { stage: { ...STAGE.events[0], event_ref: "evt-013" } });
  await home.env.flush();
  assert.equal(home.courtyard().calls.filter(c => c[0] === "play").length, 0, "low tier only settles");
});

test("slow first five seconds step down one tier at a time with a note", async () => {
  const home = await boot({ raf: env => fn => env.window.setTimeout(fn, 80) });
  assert.equal(home.stage.getAttribute("data-tier"), "high");
  await home.env.tick(5200);
  assert.equal(home.stage.getAttribute("data-tier"), "low");
  assert.ok(home.$('#xv1-stage [data-role="stage-note"]').textContent.includes(home.t("stage_note_slow")));
  await home.env.tick(5200);
  assert.equal(home.stage.getAttribute("data-tier"), "flat");
  const flat = home.$('#xv1-stage [data-role="stage-flat"]');
  assert.equal(flat.hidden, false);
  assert.equal(home.$('#xv1-stage [data-role="courtyard-stub"]'), null, "skin unmounted on flat");
  const items = flat.querySelectorAll("li");
  assert.deepEqual(h.plain(items.map(li => li.getAttribute("data-event-ref"))), VALID_REFS);
  assert.equal(items[0].textContent, STAGE.events[0].action);
  assert.ok(items[items.length - 1].textContent.includes("等你定"));
  await home.env.tick(6000);
  assert.equal(home.stage.getAttribute("data-tier"), "flat");
});

test("fast frames keep the high tier", async () => {
  const home = await boot();
  await home.env.tick(6000);
  assert.equal(home.stage.getAttribute("data-tier"), "high");
  assert.equal(home.$('#xv1-stage [data-role="stage-note"]').hidden, true);
});

test("hidden home or long background pause does not falsely step down the tier", async () => {
  const home = await boot({ raf: env => fn => env.window.setTimeout(fn, 80) });
  const main = home.$("#xv1-home");
  main.hidden = true;
  await home.env.tick(6000);
  assert.equal(home.stage.getAttribute("data-tier"), "high", "throttled frames while hidden do not downgrade");
  main.hidden = false;
  await home.env.tick(600);
  assert.equal(home.stage.getAttribute("data-tier"), "high");
});

test("choosing a skin explicitly recovers from a slow-frame low tier when WebGL 2 is available", async () => {
  let interval = 80;
  const home = await boot({
    raf: env => fn => env.window.setTimeout(fn, interval),
    beforeStart: registerSkin("builtin:wall", { create: () => ({ cast() {}, settle() {}, play() {}, destroy() {} }) }),
  });
  await home.env.tick(5200);
  assert.equal(home.stage.getAttribute("data-tier"), "low");
  assert.equal(home.stage.getAttribute("data-skin"), "builtin:courtyard");
  interval = 16;
  const picker = home.$('#xv1-stage [data-role="skin-picker"]');
  picker.value = "builtin:wall";
  picker.dispatchEvent(new h.FakeEvent("change", { bubbles: true }));
  await home.env.flush();
  assert.equal(home.stage.getAttribute("data-tier"), "high");
  assert.equal(home.stage.getAttribute("data-skin"), "builtin:wall");
});

/** 在首屏脚本跑完、主壳启动前登记一个皮肤。 */
function registerSkin(id, skin) {
  return env => env.window.XuanpuPluginHost.register({ plugin_id: id, title: "Skin " + id, slot: "stage-skin", skin });
}

test("a chosen skin that throws on mount falls back to the courtyard with a visible reason", async () => {
  const home = await boot({
    me: { preferences: { skin: "boom", tianyan: false } },
    beforeStart: registerSkin("builtin:boom", { create: () => { throw new Error("boom"); } }),
  });
  assert.equal(home.stage.getAttribute("data-skin"), "builtin:courtyard");
  assert.ok(home.courtyard(), "courtyard mounted");
  const note = home.$('#xv1-stage [data-role="stage-note"]').textContent;
  assert.ok(note.includes(home.t("stage_skin_failed", { name: "Skin builtin:boom" })), note);
});

test("a skin that throws while drawing is set aside for the courtyard", async () => {
  const home = await boot({
    me: { preferences: { skin: "brittle", tianyan: false } },
    beforeStart: registerSkin("builtin:brittle", { create: () => ({ cast() {}, settle() { throw new Error("cannot draw"); }, play() {}, destroy() {} }) }),
  });
  await home.env.flush();
  assert.equal(home.stage.getAttribute("data-skin"), "builtin:courtyard");
  assert.ok(lastPoses(home.courtyard()), "courtyard settled");
});

test("unknown and unsupported skins fall back to the courtyard with their reasons", async () => {
  const missing = await boot({ me: { preferences: { skin: "nope", tianyan: false } } });
  assert.equal(missing.stage.getAttribute("data-skin"), "builtin:courtyard");
  assert.ok(missing.$('#xv1-stage [data-role="stage-note"]').textContent.includes(missing.t("stage_skin_missing", { name: "builtin:nope" })));
  const unsupported = await boot({
    me: { preferences: { skin: "picky", tianyan: false } },
    beforeStart: registerSkin("builtin:picky", { supported: () => false, create: () => { throw new Error("should not be created"); } }),
  });
  assert.equal(unsupported.stage.getAttribute("data-skin"), "builtin:courtyard");
  assert.ok(unsupported.$('#xv1-stage [data-role="stage-note"]').textContent.includes(unsupported.t("stage_skin_unsupported", { name: "Skin builtin:picky" })));
});

test("preferences follow the account: picker and tianyan toggle PUT /v2/me/preferences; skin prefs stay local; no /v1 settings", async () => {
  let ctx = null;
  const home = await boot({
    beforeStart: registerSkin("builtin:wall", { create: (_host, c) => { ctx = c; return { cast() {}, settle() {}, play() {}, destroy() {} }; } }),
  });
  const picker = home.$('#xv1-stage [data-role="skin-picker"]');
  assert.deepEqual(h.plain(picker.querySelectorAll("option").map(o => o.value).slice(0, 1)), ["builtin:courtyard"]);
  assert.equal(picker.querySelectorAll("option")[0].textContent, "小院");
  picker.value = "builtin:wall";
  picker.dispatchEvent(new h.FakeEvent("change", { bubbles: true }));
  await home.env.flush();
  assert.deepEqual(home.put(), [{ skin: "wall" }]);
  assert.equal(home.stage.getAttribute("data-skin"), "builtin:wall");
  const call = home.env.callsTo("PUT /v2/me/preferences")[0];
  assert.equal(call.headers["x-requested-by"], "xuanpu");
  ctx.prefs.set({ layout: "big" });
  await home.env.flush();
  assert.deepEqual(JSON.parse(home.env.storage.get("xv1.stage.skin_prefs")), { "builtin:wall": { layout: "big" } });
  assert.equal(home.put().length, 1, "skin prefs are not sent to the server");
  picker.value = "builtin:courtyard";
  picker.dispatchEvent(new h.FakeEvent("change", { bubbles: true }));
  await home.env.flush();
  assert.deepEqual(home.put()[1], { skin: "courtyard" });
  const toggle = home.$('#xv1-stage [data-role="tianyan-toggle"]');
  assert.equal(toggle.getAttribute("aria-pressed"), "false");
  toggle.click();
  await home.env.flush();
  assert.deepEqual(home.put()[2], { tianyan: true });
  toggle.click();
  await home.env.flush();
  assert.deepEqual(home.put()[3], { tianyan: false });
  assert.equal(home.env.calls.filter(c => c.path.startsWith("/v1/")).length, 0);
});

test("the plain home view has no DAG, execution tree, graph or tianyan elements", async () => {
  const home = await boot();
  const doc = home.env.document;
  assert.equal(doc.querySelectorAll("[data-graph]").length, 0);
  assert.equal(doc.querySelectorAll('[data-role="tianyan"]').length, 0);
  assert.equal(doc.querySelectorAll('[data-role="timeline"]').length, 0);
  h.walk(doc.documentElement, node => {
    const cls = String(node.getAttribute("class") || "");
    assert.ok(!/dag|exec-tree|trace-tree|xv1-ty-/i.test(cls), "class " + cls);
    if (node.localName === "svg") assert.ok(node.closest('[data-role="stage-canvas"]'), "svg only inside the skin canvas");
  }, true);
  assert.equal(home.$('#xv1-stage').getAttribute("data-tianyan"), "off");
});

test("unmount on session loss destroys the skin and stops drawing", async () => {
  const home = await boot();
  const scene = home.courtyard();
  home.XV1.shell.current.lostSession();
  await home.env.flush();
  assert.equal(scene.destroyed, true);
  assert.equal(home.stage.children.length, 0);
});

test("stage world from GET /v2/stage is pushed via setWorld and refreshed on agenda SSE events", async () => {
  let world = {
    todos: [{ id: "td_1", title: "逾期任务", due: "2026-12-03T10:00:00+00:00", overdue: true, done: false }],
    events: [], reminders: [], matters: [], booksCount: 2,
  };
  const home = await boot({ stage: () => ({ ...STAGE, world }) });
  const scene = home.courtyard();
  const initial = scene.calls.filter(c => c[0] === "setWorld");
  assert.ok(initial.length >= 1, "initial world passed to setWorld");
  assert.equal(initial[initial.length - 1][1][0].todos[0].id, "td_1");
  // 待办完成后 SSE 推 agenda.TodoCompleted，舞台重拉并把空世界同步给看板
  world = null;
  frame(home.streams[0], 13, "agenda.TodoCompleted", { stage: null });
  await home.env.flush();
  const after = scene.calls.filter(c => c[0] === "setWorld");
  assert.ok(after.length > initial.length, "agenda event refreshed world");
  assert.deepEqual(h.plain(after[after.length - 1][1][0].todos), []);
});

(async () => {
  for (const [name, fn] of cases) {
    try {
      await fn();
    } catch (err) {
      console.error("FAIL: " + name);
      console.error(err);
      process.exit(1);
    }
  }
  for (const env of envs) env.assertNoUnmatched();
  await new Promise(r => setImmediate(r));
  if (unhandled.length) { console.error("unhandled rejections", unhandled); process.exit(1); }
  console.log("stage behavior passed");
})();
