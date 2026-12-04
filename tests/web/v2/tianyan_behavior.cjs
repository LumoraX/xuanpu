// 天眼里的会诊（N8 T8，稿第 3 节第 6 条；验收 20）：workshop.ConsultStarted 与 ConsultConcluded 画成一个「会诊」组——
// 开委托 → 会诊 → 每个参与派工一个分支 → 汇合；汇合前写「还没汇合」，失败写会诊没成；普通视图（天眼关着）里没有它。
"use strict";
const assert = require("node:assert/strict");
const h = require("../v1/harness.cjs");
const { bootStage, frame } = require("../v1/stage_boot.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);
const JOBS = ["job-r1", "job-r2", "job-r3"];

/** 一次会诊的事件：开委托、会诊开始（3 个派工）、三位匠人开工、两位交付；concluded 给了再加会诊结论。 */
function consultFrames(concluded) {
  const list = [
    [1, "steward.CommissionOpened", { commission_id: "c-201", brief: "brief" }],
    [2, "workshop.ConsultStarted", { consult_id: "cs-1", artisan_ids: ["a-1", "a-2", "a-3"], job_ids: JOBS }],
    ...JOBS.map((job, i) => [3 + i, "workshop.JobStarted", { job_id: job, artisan_id: "a-" + (i + 1), relay_from: [], attempt: 1 }]),
    [6, "workshop.JobAccepted", { job_id: "job-r1", artifact_ids: ["art-1"], checks_passed: [] }],
    [7, "workshop.JobAccepted", { job_id: "job-r2", artifact_ids: ["art-2"], checks_passed: [] }],
  ];
  if (concluded) list.push([8, "workshop.ConsultConcluded", { consult_id: "cs-1", state: concluded, agreements: 2, disagreements: 1, artifact_ids: ["art-9"] }]);
  return list;
}

/** 起首页。 */
async function boot() {
  const home = await bootStage();
  envs.push(home.env);
  return home;
}

/** 往某条流推一批帧并等画完。 */
async function feed(home, sse, frames) {
  for (const [seq, type, payload] of frames) frame(sse, seq, type, { commission_id: "c-201", payload });
  await home.env.flush();
}

/** 点「天眼」开关。 */
async function toggle(home) {
  home.$('#xv1-stage [data-role="tianyan-toggle"]').click();
  await home.env.flush();
}

test("a consult with three jobs is one group with three branches that merge again", async () => {
  const home = await boot();
  await toggle(home);
  await feed(home, home.streams[1], consultFrames("concluded"));
  const groups = home.$$('#xv1-stage [data-commission="c-201"] [data-consult]');
  assert.equal(groups.length, 1);
  const group = groups[0];
  assert.equal(group.getAttribute("data-consult"), "cs-1");
  assert.equal(group.getAttribute("role"), "group");
  assert.equal(group.querySelector("h5").textContent, "会诊");
  assert.ok(group.getAttribute("aria-label").includes("3"));
  assert.deepEqual(h.plain(group.querySelectorAll("[data-branch]").map(n => n.getAttribute("data-branch"))), JOBS);
  assert.deepEqual(h.plain(group.querySelectorAll("[data-branch]").map(n => n.textContent)), JOBS.map(job => home.t("tianyan_node_job", { job })));
  assert.equal(group.querySelector('[data-role="consult-merge"]').textContent, "汇合：一致 2 处，分歧 1 处");
  const graph = home.$('#xv1-stage [data-commission="c-201"] [data-graph]');
  const edges = h.plain(graph.querySelectorAll("[data-from]").map(n => n.getAttribute("data-from") + ">" + n.getAttribute("data-to")));
  assert.ok(edges.includes("open:c-201>consult:cs-1"), edges.join(" "));
  for (const job of JOBS) {
    assert.ok(edges.includes("consult:cs-1>job:" + job), job);
    assert.ok(edges.includes("job:" + job + ">merged:cs-1"), job);
  }
  assert.ok(!edges.includes("open:c-201>job:job-r1"), "the consult, not its first job, follows the commission");
  const nodes = h.plain(graph.querySelectorAll("[data-node]").map(n => n.getAttribute("data-node")));
  assert.ok(nodes.includes("consult:cs-1") && nodes.includes("merged:cs-1"));
  assert.equal(home.env.logsAt("error").length, 0);
});

test("relay_from as the server sends it (a list of job ids) draws one edge per id", async () => {
  const home = await boot();
  await toggle(home);
  await feed(home, home.streams[1], [
    [1, "steward.CommissionOpened", { commission_id: "c-201", brief: "brief" }],
    [2, "workshop.JobStarted", { job_id: "job-a", artisan_id: "a-1", relay_from: [], attempt: 1 }],
    [3, "workshop.JobStarted", { job_id: "job-b", artisan_id: "a-2", relay_from: [], attempt: 1 }],
    [4, "workshop.JobStarted", { job_id: "job-c", artisan_id: "a-3", relay_from: ["job-a", "job-b"], attempt: 1 }],
  ]);
  const graph = home.$('#xv1-stage [data-commission="c-201"] [data-graph]');
  const edges = h.plain(graph.querySelectorAll("[data-from]").map(n => n.getAttribute("data-from") + ">" + n.getAttribute("data-to")));
  assert.ok(edges.includes("job:job-a>job:job-c") && edges.includes("job:job-b>job:job-c"), edges.join(" "));
  assert.ok(!edges.some(e => e.includes("job-a,job-b")), edges.join(" "));
});

test("before the conclusion the merge says not yet; a failed consult says so", async () => {
  const home = await boot();
  await toggle(home);
  await feed(home, home.streams[1], consultFrames(null));
  assert.equal(home.$('#xv1-stage [data-consult="cs-1"] [data-role="consult-merge"]').textContent, "还没汇合");
  assert.equal(home.$$('#xv1-stage [data-consult="cs-1"] [data-branch]').length, 3, "branches drawn from job_ids before every job starts");
  frame(home.streams[1], 8, "workshop.ConsultConcluded", { commission_id: "c-201", payload: { consult_id: "cs-1", state: "failed", agreements: 0, disagreements: 0, artifact_ids: [] } });
  await home.env.flush();
  assert.equal(home.$('#xv1-stage [data-consult="cs-1"] [data-role="consult-merge"]').textContent, "汇合：会诊没成");
});

test("the ordinary view has no consult group: not with tianyan off, not after it is closed again", async () => {
  const home = await boot();
  await feed(home, home.streams[0], consultFrames("concluded"));
  assert.equal(home.env.document.querySelectorAll("[data-consult]").length, 0);
  assert.ok(!home.env.scripts.some(src => src.includes("tianyan.js")));
  await toggle(home);
  await feed(home, home.streams[1], consultFrames("concluded"));
  assert.equal(home.env.document.querySelectorAll("[data-consult]").length, 1);
  await toggle(home);
  assert.equal(home.env.document.querySelectorAll("[data-consult]").length, 0);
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
  await new Promise(r => setImmediate(r));
  if (unhandled.length) { console.error("unhandled rejections", unhandled); process.exit(1); }
  console.log("tianyan behavior passed");
})();
