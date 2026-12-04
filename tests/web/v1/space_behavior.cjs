// 「空间」工作台（/space）真脚本行为测试：顶栏入口、五页签、文件阅读/编辑/版本链/新建、项目聚合、
// 待办勾选与新建、人物档案与补记备注、节点-边关系图谱按需加载与跨页签联动。
"use strict";
const assert = require("node:assert/strict");
const h = require("./harness.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

const ME = {
  owner_id: "owner-1", email: "owner@example.com", display_name: "Owner", locale: "zh-CN", timezone: "Asia/Shanghai",
  model_configured: true, login_methods: ["email"], preferences: { skin: "courtyard", tianyan: false },
};
const HOME_ROUTES = {
  "GET /v2/conversation/messages": { items: [], next_before: null },
  "GET /v2/stream": () => h.text("", { headers: { "content-type": "text/event-stream" } }),
  "GET /v2/overview": { today: [], waiting: [], in_progress: [], notifications: [] },
  "GET /v2/decisions": { decisions: [] },
  "GET /v2/stage": { events: [], last_seq: 0 },
};

function makeState() {
  return {
    files: [
      { id: "file-1", name: "壁仞｜理想 项目沟通会.md", version: 2, content_type: "text/markdown", size: 120, matter_id: "mat-1" },
    ],
    fileContents: {
      "file-1:2": "# 沟通纪要 v2\n\n参会：@赵明 确认接口排期。\n\n- 联调时间下周二",
      "file-1:1": "# 沟通纪要 v1\n\n初始纪要。",
    },
    fileVersions: {
      "file-1": [
        { version: 1, name: "壁仞｜理想 项目沟通会.md", content_type: "text/markdown", size: 60 },
        { version: 2, name: "壁仞｜理想 项目沟通会.md", content_type: "text/markdown", size: 120 },
      ],
    },
    matters: [
      { id: "mat-1", title: "壁仞理想合作项目", description: "与 @赵明 推进芯片方案对齐" },
    ],
    todos: [
      { id: "todo-1", title: "发会议纪要给赵明", description: "附上 v2 版本", status: "open", matter_id: "mat-1", due_at: "2026-11-20T09:00:00Z" },
      { id: "todo-2", title: "归档历史方案", description: "", status: "done", matter_id: "mat-1", due_at: null },
    ],
    reminders: [
      { id: "rem-1", title: "下周二联调前确认", fire_at: "2026-12-08T02:00:00Z" },
    ],
    entities: [
      { id: "ent-self", kind: "self", name: "Owner", aliases: [] },
      { id: "ent-p1", kind: "person", name: "赵明", aliases: ["Ming"] },
      { id: "ent-o1", kind: "organization", name: "壁仞科技", aliases: ["Biren"] },
    ],
    assertions: [
      { id: "a-1", subject: "ent-p1", predicate: "role", predicate_text: "职位", value: "技术负责人", provenance: "owner_said", recorded_at: "2026-12-01T01:00:00Z" },
      { id: "a-2", subject: "ent-p1", predicate: "works_at", predicate_text: "任职于", value: "ent-o1", provenance: "verified", recorded_at: "2026-12-01T01:00:00Z" },
      { id: "a-3", subject: "ent-p1", predicate: "note.interaction", predicate_text: "备注", value: "壁仞理想合作项目核心对接人", provenance: "owner_said", recorded_at: "2026-12-02T01:00:00Z" },
    ],
  };
}

async function boot(opts = {}) {
  const st = opts.state || makeState();
  const commands = [];
  const routes = {
    ...HOME_ROUTES,
    "GET /v2/me": () => ({ ...ME, ...(opts.me || {}) }),
    "GET /v2/queries/:name": req => {
      const q = req.params.name;
      if (q === "vault.files") return { data: { files: st.files } };
      if (q === "vault.versions") return { data: { versions: st.fileVersions[req.query.file_id] || [] } };
      if (q === "agenda.list_matters") return { data: { items: st.matters } };
      if (q === "agenda.list_todos") return { data: { items: st.todos } };
      if (q === "agenda.list_reminders") return { data: { items: st.reminders } };
      if (q === "memory.entities") return { data: { entities: st.entities } };
      if (q === "memory.find") return { data: { assertions: st.assertions } };
      return h.apiError(404, "command_not_found", "no query " + q);
    },
    "GET /v2/files/:id": req => {
      const key = req.params.id + ":" + (req.query.version || "1");
      const content = st.fileContents[key];
      if (content === undefined) return h.apiError(404, "not_found", "missing file");
      return h.text(content, { headers: { "content-type": "text/markdown; charset=utf-8" } });
    },
    "POST /v2/commands/:name": req => {
      commands.push({ name: req.params.name, body: req.body, headers: req.headers });
      const name = req.params.name;
      if (name === "vault.replace_file") {
        const f = st.files[0];
        f.version += 1;
        st.fileVersions[f.id].push({ version: f.version, name: f.name, content_type: f.content_type, size: 140 });
        st.fileContents[f.id + ":" + f.version] = "# 沟通纪要 v3\n\n已补充测试结论。";
        return { ok: true, data: { file_id: f.id, version: f.version } };
      }
      if (name === "vault.upload_file") {
        const nf = { id: "file-2", name: "新方案.md", version: 1, content_type: "text/markdown", size: 50, matter_id: "mat-1" };
        st.files.unshift(nf);
        st.fileVersions["file-2"] = [{ version: 1, name: nf.name, content_type: nf.content_type, size: 50 }];
        st.fileContents["file-2:1"] = "# 新方案";
        return { ok: true, data: { file_id: "file-2", version: 1 } };
      }
      if (name === "agenda.create_matter") {
        const m = { id: "mat-2", title: req.body.title, description: req.body.description || "" };
        st.matters.push(m);
        return { ok: true, data: { matter_id: m.id } };
      }
      if (name === "agenda.create_todo") {
        const t = { id: "todo-3", title: req.body.title, description: "", status: "open", matter_id: req.body.matter_id || null, due_at: null };
        st.todos.unshift(t);
        return { ok: true, data: { todo_id: t.id } };
      }
      if (name === "agenda.complete_todo") {
        const t = st.todos.find(x => x.id === req.body.todo_id);
        if (t) t.status = "done";
        return { ok: true, data: {} };
      }
      if (name === "agenda.reopen_todo") {
        const t = st.todos.find(x => x.id === req.body.todo_id);
        if (t) t.status = "open";
        return { ok: true, data: {} };
      }
      if (name === "memory.record") {
        st.assertions.push({
          id: "a-" + (st.assertions.length + 1),
          subject: req.body.subject,
          predicate: req.body.predicate,
          predicate_text: "备注",
          value: req.body.value,
          provenance: req.body.provenance,
          recorded_at: "2026-12-03T01:00:00Z",
        });
        return { ok: true, data: {} };
      }
      return { ok: true, data: {} };
    },
  };
  const env = h.createEnv({ url: opts.url || "/space", routes });
  envs.push(env);
  env.loadPage("v1/index.html");
  env.run(h.coreScripts());
  await h.startShell(env);
  await env.flush();
  const page = () => env.document.getElementById("xv1-page");
  return {
    env, st, commands, page,
    $: sel => page().querySelector(sel),
    $$: sel => page().querySelectorAll(sel),
  };
}

test("topbar exposes /space and renders all five workbench tabs", async () => {
  const ctx = await boot();
  const navLink = ctx.env.document.querySelector('#xv1-topbar a[href="/space"]');
  assert.ok(navLink, "topbar should contain /space link");
  assert.equal(navLink.getAttribute("aria-current"), "page");
  assert.ok(ctx.env.scripts.some(s => s.includes("/space.js?v=")), "space.js should be lazy loaded");
  const tabs = [...ctx.$$('[data-space-tab]')].map(a => a.getAttribute("data-space-tab"));
  assert.deepStrictEqual(tabs, ["files", "matters", "todos", "people", "graph"]);
  const text = h.allText(ctx.page());
  assert.ok(text.includes("沟通纪要 v2"), "default file markdown should be loaded and rendered");
  assert.ok(text.includes("赵明"), "mention should appear in prose");
  ctx.env.assertNoUnmatched();
});

test("files tab: version switch, edit & save new version, and @mention jump to people", async () => {
  const ctx = await boot();
  // 切换版本到 v1
  const verSel = ctx.$('[data-role="file-version-select"]');
  assert.ok(verSel);
  verSel.value = "1";
  verSel.dispatchEvent(new ctx.env.window.Event("change", { bubbles: true }));
  await ctx.env.flush();
  assert.ok(h.allText(ctx.page()).includes("沟通纪要 v1"));

  // 切回 v2 并进入编辑，保存新版本
  verSel.value = "2";
  verSel.dispatchEvent(new ctx.env.window.Event("change", { bubbles: true }));
  await ctx.env.flush();
  ctx.$('[data-role="toggle-edit"]').click();
  await ctx.env.flush();
  const area = ctx.$('[data-role="file-editor"]');
  assert.ok(area, "editor textarea should appear");
  area.value = "# 沟通纪要 v3\n\n已补充测试结论。";
  const form = area.closest("form");
  form.dispatchEvent(new ctx.env.window.Event("submit", { bubbles: true, cancelable: true }));
  await ctx.env.flush();
  const rep = ctx.commands.find(c => c.name === "vault.replace_file");
  assert.ok(rep, "replace_file command should be called");
  assert.ok(rep.headers["idempotency-key"], "replace_file should carry Idempotency-Key");
  assert.ok(h.allText(ctx.page()).includes("沟通纪要 v3"));

  // 切回 v2 点 @赵明 跳转到人物页签
  ctx.$('[data-role="file-version-select"]').value = "2";
  ctx.$('[data-role="file-version-select"]').dispatchEvent(new ctx.env.window.Event("change", { bubbles: true }));
  await ctx.env.flush();
  const mention = ctx.$(".xv1-sp-mention");
  assert.ok(mention, "@mention chip should be clickable for known person");
  mention.click();
  await ctx.env.flush();
  assert.equal(ctx.$('[data-space-tab="people"]').getAttribute("aria-current"), "page");
  assert.ok(h.allText(ctx.page()).includes("技术负责人"));
  ctx.env.assertNoUnmatched();
});

test("matters, todos, and people tabs support creation, completion, and note recording", async () => {
  const ctx = await boot();
  // 项目页签：展示关联文件与待办，新建项目
  ctx.$('[data-space-tab="matters"]').click();
  await ctx.env.flush();
  assert.ok(h.allText(ctx.page()).includes("壁仞理想合作项目"));
  assert.ok(h.allText(ctx.page()).includes("发会议纪要给赵明"));
  const mIn = ctx.$(".xv1-sp-inline-form input");
  assert.ok(mIn);
  mIn.value = "新季度规划";
  mIn.closest("form").dispatchEvent(new ctx.env.window.Event("submit", { bubbles: true, cancelable: true }));
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "agenda.create_matter"));

  // 待办页签：快捷新建 + 勾选完成 + 展示提醒
  ctx.$('[data-space-tab="todos"]').click();
  await ctx.env.flush();
  assert.ok(h.allText(ctx.page()).includes("下周二联调前确认"));
  const tIn = ctx.$('[data-role="quick-todo-title"]');
  assert.ok(tIn);
  tIn.value = "准备评审材料";
  tIn.closest("form").dispatchEvent(new ctx.env.window.Event("submit", { bubbles: true, cancelable: true }));
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "agenda.create_todo"));
  const chk = ctx.$('li[data-todo-id="todo-1"] input[type="checkbox"]');
  assert.ok(chk);
  chk.checked = true;
  chk.dispatchEvent(new ctx.env.window.Event("change", { bubbles: true }));
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "agenda.complete_todo" && c.body.todo_id === "todo-1"));

  // 人物页签：记一条新备注
  ctx.$('[data-space-tab="people"]').click();
  await ctx.env.flush();
  const noteIn = ctx.$('[data-role="person-note-input"]');
  assert.ok(noteIn);
  noteIn.value = "偏好周二上午沟通";
  noteIn.closest("form").dispatchEvent(new ctx.env.window.Event("submit", { bubbles: true, cancelable: true }));
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "memory.record" && c.body.value === "偏好周二上午沟通"));
  assert.ok(h.allText(ctx.page()).includes("偏好周二上午沟通"));
  ctx.env.assertNoUnmatched();
});

test("graph tab lazy-loads space-graph.js, renders SVG nodes/edges, filters types, and opens detail", async () => {
  const ctx = await boot();
  // 从人物页签点「在图谱中定位」直达图谱并聚焦 ent-p1
  ctx.$('[data-space-tab="people"]').click();
  await ctx.env.flush();
  ctx.$('[data-role="locate-in-graph"]').click();
  await ctx.env.flush();
  assert.ok(ctx.env.scripts.some(s => s.includes("/space-graph.js?v=")), "space-graph.js should lazy load on graph tab");
  const svg = ctx.$('[data-role="space-graph-svg"]');
  assert.ok(svg, "SVG graph canvas should be mounted");
  const nodes = [...ctx.$$("[data-node-id]")];
  assert.equal(nodes.length, 4, "person + org + matter + file = 4 nodes");
  const edges = [...ctx.$$("line.xv1-sg-edge")];
  assert.ok(edges.length >= 3, "should build explicit & inferred edges between nodes");
  const insp = ctx.$('[data-role="graph-inspector"]');
  assert.ok(h.allText(insp).includes("赵明"), "inspector should focus selected person");

  // 关掉 file 类型筛选，节点数减 1
  const fileChk = ctx.$('input[data-graph-type="file"]');
  assert.ok(fileChk);
  fileChk.checked = false;
  fileChk.dispatchEvent(new ctx.env.window.Event("change", { bubbles: true }));
  await ctx.env.flush();
  assert.equal(ctx.$$("[data-node-id]").length, 3);

  // 点击检查器里的「打开详情」跳回人物页签
  ctx.$('[data-role="graph-open-detail"]').click();
  await ctx.env.flush();
  assert.equal(ctx.$('[data-space-tab="people"]').getAttribute("aria-current"), "page");
  ctx.env.assertNoUnmatched();
});

(async () => {
  let passed = 0;
  for (const [name, fn] of cases) {
    try {
      await fn();
      passed += 1;
    } catch (err) {
      console.error("FAIL:", name);
      console.error(err);
      process.exitCode = 1;
    }
  }
  if (unhandled.length) {
    console.error("UNHANDLED REJECTIONS:", unhandled);
    process.exitCode = 1;
  }
  if (!process.exitCode) console.log(`space behavior passed (${passed} cases)`);
})();
