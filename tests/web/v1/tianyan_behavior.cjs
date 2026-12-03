// 天眼的真脚本行为（验收第 6 节第 8 条）：默认关着、页面里没有任何天眼元素也不加载 tianyan.js；打开时 PUT /v2/me/preferences
// {tianyan: true}、按需加载、用自己的一条流从 after_seq=0 读（请求里没有主人参数），按委托分组（无委托归「其他」），
// 步骤图的边含 relay_from，未知类型只进事件流；载荷只当文字；拖时间轴用 stageModel 重放并交给皮肤 settle；
// 关掉后天眼元素全部离开 DOM、它的流关上。
"use strict";
const assert = require("node:assert/strict");
const h = require("./harness.cjs");
const { bootStage, lastPoses } = require("./stage_boot.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);
const STREAM = h.loadFixture("stream");

/** 起首页并记下环境。 */
async function boot(opts) {
  const home = await bootStage(opts);
  envs.push(home.env);
  return home;
}

/** 把夹具里的全部事件推进天眼自己的那条流。 */
async function feed(home, frames = STREAM) {
  const sse = home.streams[1];
  for (const data of frames) sse.send({ id: data.seq, event: data.type, data });
  await home.env.flush();
}

/** 点「天眼」开关并等按需脚本与流都就绪。 */
async function toggle(home) {
  home.$('#xv1-stage [data-role="tianyan-toggle"]').click();
  await home.env.flush();
}

/** 页面里还有没有天眼的任何痕迹。 */
function tianyanTraces(doc) {
  const hits = [];
  h.walk(doc.documentElement, node => {
    const cls = String(node.getAttribute("class") || "");
    if (/xv1-ty-|xv1-tianyan|dag/i.test(cls)) hits.push("class " + cls);
    if (node.hasAttribute("data-graph")) hits.push("[data-graph]");
    if (node.getAttribute("data-role") === "tianyan" || node.getAttribute("data-role") === "timeline") hits.push(node.getAttribute("data-role"));
    if (node.localName === "svg" && !node.closest('[data-role="stage-canvas"]')) hits.push("svg");
  }, true);
  return hits;
}

test("off by default: no tianyan elements, no tianyan.js, only the shared stream", async () => {
  const home = await boot();
  assert.deepEqual(tianyanTraces(home.env.document), []);
  assert.ok(!home.env.scripts.some(src => src.includes("tianyan.js")));
  assert.equal(home.env.callsTo("GET /v2/stream").length, 1);
  assert.equal(home.$('#xv1-stage [data-role="tianyan-toggle"]').getAttribute("aria-pressed"), "false");
});

test("on: PUT tianyan=true, lazy load, own stream from seq 0 with no owner parameter, grouped by commission", async () => {
  const home = await boot();
  await toggle(home);
  assert.deepEqual(home.put(), [{ tianyan: true }]);
  assert.ok(home.env.scripts.some(src => /^\/assets\/v1\/tianyan\.js\?v=[0-9a-f]{16}$/.test(src)), home.env.scripts.join(","));
  const streams = home.env.callsTo("GET /v2/stream");
  assert.equal(streams.length, 2);
  assert.deepEqual(h.plain(streams[1].query), { after_seq: "0" });
  for (const call of home.env.calls) assert.ok(!/owner/i.test(call.url), "no owner parameter: " + call.url);
  await feed(home);
  const groups = home.$$('#xv1-stage [data-role="tianyan-groups"] > [data-commission]');
  assert.deepEqual(h.plain(groups.map(g => g.getAttribute("data-commission"))), ["c-101", "c-102", "other"]);
  assert.equal(groups[2].querySelector("h3").textContent, home.t("tianyan_other"));
  const seqs = group => h.plain(group.querySelectorAll("[data-seq]").map(n => Number(n.getAttribute("data-seq"))));
  assert.deepEqual(seqs(groups[0]), [1, 2, 3, 4, 5, 6, 7, 8]);
  assert.deepEqual(seqs(groups[1]), [9, 10]);
  assert.deepEqual(seqs(groups[2]), [11, 12]);
  assert.equal(groups[2].querySelector("[data-graph]"), null, "no step graph without a commission");
  assert.equal(home.$('#xv1-stage [data-role="tianyan-toggle"]').getAttribute("aria-pressed"), "true");
});

test("step graph: nodes and edges per commission, including relay_from; unknown types only in the event list", async () => {
  const home = await boot();
  await toggle(home);
  const unknown = { ...STREAM[6], seq: 13, event_id: "evt-013", type: "workshop.SomethingNew", payload: { job_id: "job-z" }, stage: null };
  await feed(home, [...STREAM, unknown]);
  const graph = home.$('#xv1-stage [data-commission="c-101"] [data-graph]');
  const nodes = h.plain(graph.querySelectorAll("[data-node]").map(n => n.getAttribute("data-node")));
  assert.deepEqual(nodes, ["open:c-101", "job:job-a-101", "job:job-b-101", "accepted:job-b-101", "closed:c-101"]);
  const edges = h.plain(graph.querySelectorAll("[data-from]").map(n => n.getAttribute("data-from") + ">" + n.getAttribute("data-to")));
  assert.deepEqual(edges, ["open:c-101>job:job-a-101", "job:job-a-101>job:job-b-101", "job:job-b-101>accepted:job-b-101"]);
  assert.ok(!nodes.includes("job:job-z"));
  assert.ok(home.$('#xv1-stage [data-commission="c-101"] [data-type="workshop.SomethingNew"]'), "unknown type still listed");
  const c102 = h.plain(home.$('#xv1-stage [data-commission="c-102"] [data-graph]').querySelectorAll("[data-node]").map(n => n.getAttribute("data-node")));
  assert.deepEqual(c102, ["open:c-102"]);
});

test("payload values are text only", async () => {
  const home = await boot();
  await toggle(home);
  const evil = { ...STREAM[0], seq: 1, payload: { brief: "<img src=x onerror=alert(1)>", nested: { a: "<b>" } } };
  await feed(home, [evil]);
  const item = home.$('#xv1-stage [data-seq="1"]');
  assert.equal(item.querySelectorAll("img").length + item.querySelectorAll("b").length, 0);
  assert.ok(item.textContent.includes("<img src=x onerror=alert(1)>"));
  assert.ok(item.textContent.includes('{"a":"<b>"}'));
});

test("scrubbing the timeline replays the stage up to that seq through the skin's settle; the right end is live again", async () => {
  const home = await boot();
  await toggle(home);
  await feed(home);
  const range = home.$('#xv1-stage [data-role="timeline"]');
  assert.equal(range.max, "12");
  assert.equal(range.value, "12");
  range.value = "5";
  range.dispatchEvent(new h.FakeEvent("input", { bubbles: true }));
  await home.env.flush();
  let poses = lastPoses(home.courtyard());
  assert.equal(poses.butler.bubble, "派出去了");
  assert.equal(poses.butler.red, false);
  assert.equal(poses["artisan:artisan-writer"].bubble, "交了成果");
  assert.equal(poses["artisan:artisan-planner"].event_ref, "evt-003");
  range.value = "1";
  range.dispatchEvent(new h.FakeEvent("input", { bubbles: true }));
  await home.env.flush();
  poses = lastPoses(home.courtyard());
  assert.deepEqual(Object.keys(poses), ["butler"]);
  range.value = "12";
  range.dispatchEvent(new h.FakeEvent("input", { bubbles: true }));
  await home.env.flush();
  poses = lastPoses(home.courtyard());
  assert.equal(poses.butler.bubble, "等你定");
  assert.equal(poses.butler.red, true);
});

test("off again: every tianyan element leaves the DOM, its stream closes, the stage is live", async () => {
  const home = await boot();
  await toggle(home);
  await feed(home);
  const range = home.$('#xv1-stage [data-role="timeline"]');
  range.value = "3";
  range.dispatchEvent(new h.FakeEvent("input", { bubbles: true }));
  await home.env.flush();
  await toggle(home);
  assert.deepEqual(home.put(), [{ tianyan: true }, { tianyan: false }]);
  assert.deepEqual(tianyanTraces(home.env.document), []);
  assert.equal(home.streams[1].open, false, "tianyan's own stream is closed");
  assert.equal(home.streams[0].open, true, "the shared stream keeps running");
  assert.equal(lastPoses(home.courtyard()).butler.bubble, "等你定", "back to live");
  assert.equal(home.$('#xv1-stage').getAttribute("data-tianyan"), "off");
});

test("preference tianyan=true opens it on load without writing", async () => {
  const home = await boot({ me: { preferences: { skin: "courtyard", tianyan: true } } });
  assert.ok(home.$('#xv1-stage [data-role="tianyan"] .xv1-tianyan'));
  assert.deepEqual(home.put(), []);
  home.XV1.shell.current.lostSession();
  await home.env.flush();
  assert.deepEqual(tianyanTraces(home.env.document), []);
  assert.equal(home.streams[1].open, false);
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
  console.log("tianyan behavior passed");
})();
