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
      {
        id: "file-1",
        name: "壁仞｜理想 项目沟通会.md",
        version: 2,
        content_type: "text/markdown",
        size: 120,
        matter_id: "mat-1",
        created_at: "2026-12-01T06:45:00Z",
        updated_at: "2026-12-05T08:30:00Z",
        created_by: "owner",
        updated_by: "butler",
        label: { trust: "owner", sensitivity: "normal" },
      },
    ],
    fileContents: {
      "file-1:2": "# 沟通纪要 v2\n\n参会：@赵明 确认接口排期。\n\n- 联调时间下周二",
      "file-1:1": "# 沟通纪要 v1\n\n初始纪要。",
    },
    fileVersions: {
      "file-1": [
        { version: 1, name: "壁仞｜理想 项目沟通会.md", content_type: "text/markdown", size: 60, created_at: "2026-12-01T06:45:00Z", by: "owner" },
        { version: 2, name: "壁仞｜理想 项目沟通会.md", content_type: "text/markdown", size: 120, created_at: "2026-12-05T08:30:00Z", by: "butler" },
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
      if (name === "vault.move_file") {
        const f = st.files.find(x => x.id === req.body.file_id);
        if (f) {
          if (req.body.matter_id !== undefined) f.matter_id = req.body.matter_id;
          if (req.body.folder !== undefined) f.folder = req.body.folder;
        }
        return { ok: true, data: { file_id: req.body.file_id, folder: req.body.folder || "" } };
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
      if (name === "agenda.archive_matter") {
        const m = st.matters.find(x => x.id === req.body.matter_id);
        if (m) m.status = "archived";
        return { ok: true, data: {} };
      }
      if (name === "agenda.update_matter") {
        const m = st.matters.find(x => x.id === req.body.matter_id);
        if (m) {
          if (req.body.status !== undefined) m.status = req.body.status;
          if (req.body.title !== undefined) m.title = req.body.title;
          if (req.body.description !== undefined) m.description = req.body.description;
        }
        return { ok: true, data: {} };
      }
      if (name === "agenda.delete_matter") {
        st.matters = st.matters.filter(x => x.id !== req.body.matter_id);
        return { ok: true, data: { id: req.body.matter_id, deleted: true } };
      }
      if (name === "memory.reclassify_entity") {
        const e = st.entities.find(x => x.id === req.body.entity_id);
        if (e) e.kind = req.body.kind;
        return { ok: true, data: {} };
      }
      if (name === "memory.deactivate_entity") {
        const e = st.entities.find(x => x.id === req.body.entity_id);
        if (e) e.state = "inactive";
        return { ok: true, data: {} };
      }
      if (name === "memory.reactivate_entity") {
        const e = st.entities.find(x => x.id === req.body.entity_id);
        if (e) e.state = "active";
        return { ok: true, data: {} };
      }
      if (name === "memory.forget_entity") {
        st.entities = st.entities.filter(x => x.id !== req.body.entity_id);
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
    "POST /v2/memory/reorganize/plan": req => {
      commands.push({ name: "reorganize.plan", body: req.body });
      return {
        summary: "发现 1 份误标为人名的项目文档",
        actions: [{
          kind: "promote_to_document",
          entity_id: "ent-p1",
          current_name: "壁仞项目第一阶段《03-需求规格》",
          current_kind: "person",
          document_name: "03-需求规格",
          matter_title: "壁仞项目",
          attributes: { 阶段: "第一阶段" },
          reason: "项目交付文档",
        }],
      };
    },
    "POST /v2/memory/reorganize/apply": req => {
      commands.push({ name: "reorganize.apply", body: req.body });
      const e = st.entities.find(x => x.id === "ent-p1");
      if (e) { e.kind = "document"; e.name = "03-需求规格"; }
      return { applied: [{ index: 0, kind: "promote_to_document" }], failed: [], undo_ids: ["u1"] };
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

test("topbar exposes /space and renders all six workbench tabs", async () => {
  const ctx = await boot();
  const navLink = ctx.env.document.querySelector('#xv1-topbar a[href="/space"]');
  assert.ok(navLink, "topbar should contain /space link");
  assert.equal(navLink.getAttribute("aria-current"), "page");
  assert.ok(ctx.env.scripts.some(s => s.includes("/space.js?v=")), "space.js should be lazy loaded");
  const tabs = [...ctx.$$('[data-space-tab]')].map(a => a.getAttribute("data-space-tab"));
  assert.deepStrictEqual(tabs, ["files", "matters", "todos", "people", "organizations", "graph"]);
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

test("matters tab supports status filter, archive/reactivate, and two-click delete", async () => {
  const ctx = await boot({ url: "/space/matters" });
  // 归档项目 -> 从进行中移出 -> 切到已归档能看到 -> 恢复 -> 两步删除
  ctx.$('[data-role="toggle-matter-archive"]').click();
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "agenda.archive_matter" && c.body.matter_id === "mat-1"));
  assert.equal(ctx.$$('[data-matter-id]').length, 0, "archived matter hidden in active filter");

  ctx.$('[data-matter-filter="archived"]').click();
  await ctx.env.flush();
  assert.equal(ctx.$$('[data-matter-id]').length, 1);

  ctx.$('[data-role="toggle-matter-archive"]').click();
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "agenda.update_matter" && c.body.status === "active"));

  ctx.$('[data-matter-filter="active"]').click();
  await ctx.env.flush();
  ctx.$('[data-role="delete-matter"]').click();
  await ctx.env.flush();
  ctx.$('[data-role="confirm-delete-matter"]').click();
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "agenda.delete_matter" && c.body.matter_id === "mat-1"));
  assert.equal(ctx.$$('[data-matter-id]').length, 0);
  ctx.env.assertNoUnmatched();
});

test("people and organizations tabs strictly separate kinds, support lifecycle, scroll preservation, and reorganize", async () => {
  const st = makeState();
  st.entities.push({ id: "ent-p2", kind: "person", name: "李华", aliases: [], state: "active" });
  st.entities.push({ id: "ent-doc1", kind: "document", name: "03-需求规格", aliases: [], state: "active", matter_ref: "mat-1", file_ref: "file-1" });
  const ctx = await boot({ url: "/space/people", state: st });

  // 人物页签仅展示 person，绝不混入 organization 或 document
  assert.ok(ctx.$('[data-entity-id="ent-p1"]'), "person ent-p1 should appear in People tab");
  assert.ok(ctx.$('[data-entity-id="ent-p2"]'), "person ent-p2 should appear in People tab");
  assert.equal(ctx.$('[data-entity-id="ent-o1"]'), null, "organization must NOT appear in People tab");
  assert.equal(ctx.$('[data-entity-id="ent-doc1"]'), null, "document must NOT appear in People tab");

  // 切换到组织页签：仅展示 organization，且展示入边关系（赵明任职于壁仞科技），点击可跳回人物页签
  ctx.$('[data-space-tab="organizations"]').click();
  await ctx.env.flush();
  assert.equal(ctx.$('[data-space-tab="organizations"]').getAttribute("aria-current"), "page");
  assert.ok(ctx.$('[data-entity-id="ent-o1"]'), "organization ent-o1 should appear in Organizations tab");
  assert.equal(ctx.$('[data-entity-id="ent-p1"]'), null, "person/document must NOT appear in Organizations tab");
  assert.equal(ctx.$('[data-entity-id="ent-doc1"]'), null, "document must NOT appear in Organizations tab");
  assert.ok(h.allText(ctx.$(".xv1-sp-main")).includes("赵明"), "incoming relation from person should appear on organization detail");

  // 切回人物页签继续测试滚动保持、生命周期与重新整理
  ctx.$('[data-space-tab="people"]').click();
  await ctx.env.flush();

  // 左侧列表滚动后选择其他人物，不应跳回顶部
  const asideBefore = ctx.$(".xv1-sp-aside");
  asideBefore.scrollTop = 240;
  ctx.$('[data-entity-id="ent-p2"]').click();
  await ctx.env.flush();
  assert.equal(ctx.$(".xv1-sp-aside").scrollTop, 240, "selecting an item should preserve aside scrollTop");
  ctx.$('[data-entity-id="ent-p1"]').click();
  await ctx.env.flush();
  assert.equal(ctx.$(".xv1-sp-aside").scrollTop, 240, "switching back should still preserve aside scrollTop");

  // 停用 -> 隐藏 -> 勾选显示已停用 -> 恢复
  ctx.$('[data-role="toggle-entity-state"]').click();
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "memory.deactivate_entity" && c.body.entity_id === "ent-p1"));
  assert.equal(ctx.$('[data-entity-id="ent-p1"]'), null, "deactivated entity hidden by default");

  const showInact = ctx.$('[data-role="toggle-inactive"]');
  showInact.checked = true;
  showInact.dispatchEvent(new ctx.env.window.Event("change", { bubbles: true }));
  await ctx.env.flush();
  const inactRow = ctx.$('[data-entity-id="ent-p1"]');
  assert.ok(inactRow && h.allText(inactRow).includes("已停用"));
  inactRow.click();
  await ctx.env.flush();

  ctx.$('[data-role="toggle-entity-state"]').click();
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "memory.reactivate_entity" && c.body.entity_id === "ent-p1"));

  // 重新整理按钮位于当前条目详情内（不在左侧顶部），默认针对当前条目传 entity_id
  assert.equal(ctx.$('.xv1-sp-aside [data-role="open-reorganize"]'), null, "reorganize button should not be at sidebar top");
  const entryReorgBtn = ctx.$('.xv1-sp-main [data-role="open-reorganize"]');
  assert.ok(entryReorgBtn, "reorganize button should live inside entity detail");
  entryReorgBtn.click();
  await ctx.env.flush();
  const textarea = ctx.$('[data-role="reorg-instruction"]');
  textarea.value = "把壁仞项目文档整理到项目下";
  textarea.dispatchEvent(new ctx.env.window.Event("input", { bubbles: true }));
  ctx.$('[data-role="reorg-plan-btn"]').click();
  await ctx.env.flush();
  assert.ok(ctx.commands.some(
    c => c.name === "reorganize.plan"
      && c.body.instruction === "把壁仞项目文档整理到项目下"
      && c.body.entity_id === "ent-p1",
  ));
  assert.ok(h.allText(ctx.$('[data-role="reorganize-panel"]')).includes("03-需求规格"));

  ctx.$('[data-role="reorg-apply-btn"]').click();
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "reorganize.apply" && c.body.actions.length === 1));

  // 在人物页签把 ent-p2 改分类为 organization -> 自动切入组织页签
  ctx.$('[data-entity-id="ent-p2"]').click();
  await ctx.env.flush();
  const sel = ctx.$('[data-role="reclassify-entity"]');
  assert.ok(sel);
  sel.value = "organization";
  sel.dispatchEvent(new ctx.env.window.Event("change", { bubbles: true }));
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "memory.reclassify_entity" && c.body.kind === "organization"));
  assert.equal(ctx.$('[data-space-tab="organizations"]').getAttribute("aria-current"), "page");

  // 自动切入组织页签后，可见新转入的 ent-p2 与原有 ent-o1；对 ent-o1 执行两步永久删除
  assert.ok(ctx.$('[data-entity-id="ent-p2"]'), "reclassified ent-p2 should now appear in Organizations tab");
  assert.ok(ctx.$('[data-entity-id="ent-o1"]'), "organization ent-o1 should appear in Organizations tab");
  assert.equal(ctx.$('[data-entity-id="ent-p1"]'), null, "person/document must NOT appear in Organizations tab");
  ctx.$('[data-entity-id="ent-o1"]').click();
  await ctx.env.flush();

  ctx.$('[data-role="delete-entity"]').click();
  await ctx.env.flush();
  ctx.$('[data-role="confirm-delete-entity"]').click();
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "memory.forget_entity" && c.body.entity_id === "ent-o1"));
  assert.equal(ctx.$('[data-entity-id="ent-o1"]'), null);
  ctx.env.assertNoUnmatched();
});

test("project folder tree groups files by folder and file viewer can move folder", async () => {
  const st = makeState();
  st.files.push({
    id: "file-phase1", name: "03-需求规格.md", version: 1,
    content_type: "text/markdown", size: 80, matter_id: "mat-1", folder: "第一阶段",
  });
  st.fileVersions["file-phase1"] = [{ version: 1, name: "03-需求规格.md", content_type: "text/markdown", size: 80 }];
  st.fileContents["file-phase1:1"] = "# 03-需求规格";
  const ctx = await boot({ url: "/space/matters", state: st });

  const tree = ctx.$('[data-role="matter-folder-tree"]');
  assert.ok(tree, "matter tab should render folder tree when files have folder");
  assert.ok(tree.querySelector('[data-folder="第一阶段"]'), "folder group 第一阶段 should appear");

  // 切到文件页签移动 file-1 到「第一阶段」文件夹
  ctx.$('[data-space-tab="files"]').click();
  await ctx.env.flush();
  const folderIn = ctx.$('[data-role="file-folder-input"]');
  assert.ok(folderIn);
  folderIn.value = "第一阶段";
  folderIn.closest("form").dispatchEvent(new ctx.env.window.Event("submit", { bubbles: true, cancelable: true }));
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "vault.move_file" && c.body.folder === "第一阶段"));
  ctx.env.assertNoUnmatched();
});

test("files tab renders rich markdown, keeps versions inside properties, and displays file metadata", async () => {
  const st = makeState();
  st.fileContents["file-1:2"] = [
    "---",
    "meeting_room: 3F-A",
    "tags: [芯片, 纪要]",
    "---",
    "周五 14点45分.md",
    "",
    "---",
    "",
    "## 录音原文",
    "",
    "**说话人3 | 00:00:00**",
    "",
    "含 *斜体*、~~删除线~~、==高亮==、`inline_code`、[文档](https://example.com/doc) 与 [危险](javascript:alert(1))。",
    "",
    "> [!TIP] 重点",
    "> 与 @赵明。同步进度",
    "",
    "- [x] 已完成事项",
    "- [ ] 待确认事项",
    "",
    "| 项目 | 状态 |",
    "| --- | ---: |",
    "| 联调 | **推进中** |",
    "",
    "```python",
    "print('hello')",
    "```",
  ].join("\n");

  const ctx = await boot({ state: st });
  assert.ok(ctx.env.scripts.some(s => s.includes("/space-markdown.js?v=")), "space-markdown.js should be loaded");

  // 1. 富 Markdown 正确渲染，不再原文显示 ** 与 ---
  const prose = ctx.$(".xv1-sp-prose");
  assert.ok(prose, "prose container should exist");
  const proseText = h.allText(prose);
  assert.ok(!proseText.includes("**说话人3"), "raw bold markers must not leak into rendered prose");
  assert.ok(!proseText.includes("meeting_room"), "frontmatter must be stripped from prose");
  const strongs = [...prose.querySelectorAll("strong")].map(n => n.textContent);
  assert.ok(strongs.includes("说话人3 | 00:00:00"), "speaker heading with pipe must render as <strong>");
  assert.ok(strongs.includes("推进中"), "bold inside table cell must render as <strong>");
  assert.ok(prose.querySelector("hr.xv1-sp-md-hr"), "--- must render as <hr>");
  assert.ok(prose.querySelector("em"), "*italic* must render as <em>");
  assert.ok(prose.querySelector("del"), "~~strike~~ must render as <del>");
  assert.ok(prose.querySelector("mark.xv1-sp-md-mark"), "==highlight== must render as <mark>");
  assert.ok(prose.querySelector("code.xv1-sp-md-inline-code"), "inline code must render as <code>");
  const links = [...prose.querySelectorAll("a.xv1-sp-md-link")];
  assert.equal(links.length, 1, "only safe https link should render as <a>, javascript: must be blocked");
  assert.equal(links[0].getAttribute("href"), "https://example.com/doc");
  assert.ok(prose.querySelector(".xv1-sp-md-callout--tip"), "callout must render");
  const mentionBtn = prose.querySelector("button.xv1-sp-mention");
  assert.ok(mentionBtn && mentionBtn.textContent === "@赵明", "@mention must not swallow trailing CJK punctuation");
  assert.equal(prose.querySelectorAll("li.xv1-sp-md-task").length, 2, "task list items must render");
  assert.equal(prose.querySelectorAll("table.xv1-sp-md-table tbody tr").length, 1, "GFM table must render");
  assert.ok(prose.querySelector("pre.xv1-sp-md-pre code"), "fenced code block must render");

  // 1b. 标题下方单行紧凑元信息条与右侧目录大纲切换
  const metaStrip = ctx.$('[data-role="file-meta-strip"]');
  assert.ok(metaStrip && metaStrip.textContent.includes("2026"), "compact meta strip should show date info");
  ctx.$('[data-role="inspector-tab-outline"]').click();
  await ctx.env.flush();
  const outline = ctx.$('[data-role="file-outline"]');
  assert.ok(outline && outline.textContent.includes("录音原文"), "inspector outline tab should list document headings");
  ctx.$('[data-role="inspector-tab-props"]').click();
  await ctx.env.flush();

  // 2. 版本号不出现在左侧列表和顶部主工具栏，而是收纳在属性面板中
  const listMeta = ctx.$(".xv1-sp-list-meta");
  assert.ok(listMeta && !listMeta.textContent.includes("v2"), "sidebar file meta should not show raw version tag");
  const toolbar = ctx.$(".xv1-sp-toolbar");
  assert.ok(toolbar && !toolbar.querySelector('[data-role="file-version-select"]'), "top toolbar must not contain version selector");

  const props = ctx.$('[data-role="file-properties"]');
  assert.ok(props, "properties panel should be rendered");
  assert.ok(props.querySelector('[data-role="file-version-select"]'), "version selector must live inside properties");
  assert.ok(props.querySelector('[data-prop="created_at"]').textContent.includes("2026"), "created_at must be displayed");
  assert.ok(props.querySelector('[data-prop="updated_at"]').textContent.includes("2026"), "updated_at must be displayed");
  assert.ok(props.querySelector('[data-prop="source"]').textContent.includes("主人"), "source/actor must be displayed");
  const fmInput = props.querySelector('[data-prop="fm-meeting_room"]');
  assert.ok(fmInput && fmInput.value === "3F-A", "frontmatter properties must appear as editable inputs in properties panel");

  // 2b. 原位增改自定义属性 + 未保存离开确认守卫
  props.querySelector('[data-role="add-custom-prop"]').click();
  await ctx.env.flush();
  const keyIn = props.querySelector('[data-role="custom-prop-key"]');
  const valIn = props.querySelector('[data-role="custom-prop-val"]');
  assert.ok(keyIn && valIn, "add custom property inline form should open");
  keyIn.value = "status";
  valIn.value = "已闭环";
  keyIn.closest("form").dispatchEvent(new ctx.env.window.Event("submit", { bubbles: true, cancelable: true }));
  await ctx.env.flush();
  assert.equal(props.querySelector('[data-prop="fm-status"]').value, "已闭环", "new custom property should appear immediately");
  assert.ok(!ctx.$('[data-role="save-doc"]').hidden, "save button should appear when dirty");

  // 有未保存更改时点切换页签，触发非阻塞未保存守卫，点「留在当前」保持停留在文件页
  ctx.$('[data-space-tab="matters"]').click();
  await ctx.env.flush();
  const guard = ctx.$('[data-role="unsaved-guard"]');
  assert.ok(guard, "unsaved guard banner should block navigation while dirty");
  ctx.$('[data-role="unsaved-stay"]').click();
  await ctx.env.flush();
  assert.ok(!ctx.$('[data-role="unsaved-guard"]'), "staying should dismiss guard");
  assert.equal(ctx.$('[data-space-tab="files"]').getAttribute("aria-current"), "page");

  // 再次尝试切换并选择「放弃更改」，正常放行后再切回文件页继续检查
  ctx.$('[data-space-tab="matters"]').click();
  await ctx.env.flush();
  ctx.$('[data-role="unsaved-discard"]').click();
  await ctx.env.flush();
  assert.equal(ctx.$('[data-space-tab="matters"]').getAttribute("aria-current"), "page");
  ctx.$('[data-space-tab="files"]').click();
  await ctx.env.flush();

  // 展开版本记录并切换到历史版本，出现历史版本横幅
  const props2 = ctx.$('[data-role="file-properties"]');
  props2.querySelector('[data-role="toggle-version-history"]').click();
  await ctx.env.flush();
  const verList = ctx.$('[data-role="file-version-list"]');
  assert.ok(verList && verList.querySelectorAll("li").length === 2, "version history list should show all versions");
  const verSel = ctx.$('[data-role="file-version-select"]');
  verSel.value = "1";
  verSel.dispatchEvent(new ctx.env.window.Event("change", { bubbles: true }));
  await ctx.env.flush();
  assert.ok(ctx.$('[data-role="file-history-banner"]'), "historical version banner should appear when viewing v1");
  ctx.$('[data-role="back-to-latest"]').click();
  await ctx.env.flush();
  assert.ok(!ctx.$('[data-role="file-history-banner"]'), "banner should disappear when returning to latest");

  // 收起/展开属性面板
  ctx.$('[data-role="toggle-file-properties"]').click();
  await ctx.env.flush();
  assert.ok(!ctx.$('[data-role="file-properties"]'), "properties panel should collapse");
  ctx.$('[data-role="toggle-file-properties"]').click();
  await ctx.env.flush();
  assert.ok(ctx.$('[data-role="file-properties"]'), "properties panel should reopen");

  // 3. 升级版分栏编辑器：实时预览与格式工具栏
  ctx.$('[data-role="toggle-edit"]').click();
  await ctx.env.flush();
  const editor = ctx.$('[data-role="file-editor"]');
  const preview = ctx.$('[data-role="file-editor-preview"]');
  assert.ok(editor && preview, "split editor should show textarea and live preview pane");
  editor.value = "**实时预览**";
  editor.dispatchEvent(new ctx.env.window.Event("input", { bubbles: true }));
  await ctx.env.flush();
  assert.equal(preview.querySelector("strong").textContent, "实时预览");
  ctx.$('[data-role="editor-mode-preview"]').click();
  await ctx.env.flush();
  assert.equal(ctx.$('[data-role="file-editor-preview"] strong').textContent, "实时预览", "draft should survive switching editor modes");
  ctx.env.assertNoUnmatched();
});

test("matters tab supports double-click inline editing for project title and description", async () => {
  const ctx = await boot({ url: "/space/matters" });

  // 双击标题进入编辑 -> Esc 取消不发请求
  const titleEl = ctx.$('[data-role="matter-title"]');
  assert.ok(titleEl, "matter title should be rendered");
  titleEl.dispatchEvent(new ctx.env.window.Event("dblclick", { bubbles: true }));
  await ctx.env.flush();
  let titleInput = ctx.$('[data-role="matter-title-input"]');
  assert.ok(titleInput, "double-clicking matter title should open inline input");
  assert.equal(titleInput.value, "壁仞理想合作项目");

  titleInput.value = "临时草稿";
  const escEv = new ctx.env.window.Event("keydown", { bubbles: true, cancelable: true });
  escEv.key = "Escape";
  titleInput.dispatchEvent(escEv);
  await ctx.env.flush();
  assert.equal(ctx.$('[data-role="matter-title-input"]'), null, "Escape should exit inline editing");
  assert.equal(ctx.$('[data-role="matter-title"]').textContent, "壁仞理想合作项目");
  assert.equal(ctx.commands.filter(c => c.name === "agenda.update_matter").length, 0);

  // 双击标题 -> IME 组合态回车不提交 -> 正常回车提交并同步左侧列表与详情标题
  ctx.$('[data-role="matter-title"]').dispatchEvent(new ctx.env.window.Event("dblclick", { bubbles: true }));
  await ctx.env.flush();
  titleInput = ctx.$('[data-role="matter-title-input"]');
  titleInput.value = "壁仞科技｜金融科技智能体";
  const imeEv = new ctx.env.window.Event("keydown", { bubbles: true, cancelable: true });
  imeEv.key = "Enter";
  imeEv.isComposing = true;
  titleInput.dispatchEvent(imeEv);
  await ctx.env.flush();
  assert.ok(ctx.$('[data-role="matter-title-input"]'), "IME Enter must not commit prematurely");

  const enterEv = new ctx.env.window.Event("keydown", { bubbles: true, cancelable: true });
  enterEv.key = "Enter";
  titleInput.dispatchEvent(enterEv);
  await ctx.env.flush();
  const renameCmd = ctx.commands.find(c => c.name === "agenda.update_matter" && c.body.title === "壁仞科技｜金融科技智能体");
  assert.ok(renameCmd, "Enter should submit agenda.update_matter with trimmed title");
  assert.equal(ctx.$('[data-role="matter-title"]').textContent, "壁仞科技｜金融科技智能体");
  assert.ok(h.allText(ctx.$('[data-matter-id="mat-1"]')).includes("壁仞科技｜金融科技智能体"));

  // 清空标题失焦时自动还原，不发无效请求
  const beforeCount = ctx.commands.length;
  ctx.$('[data-matter-id="mat-1"]').dispatchEvent(new ctx.env.window.Event("dblclick", { bubbles: true }));
  await ctx.env.flush();
  titleInput = ctx.$('[data-role="matter-title-input"]');
  assert.ok(titleInput, "double-clicking sidebar matter item should also enter title edit mode");
  titleInput.value = "   ";
  titleInput.dispatchEvent(new ctx.env.window.Event("blur"));
  await ctx.env.flush();
  assert.equal(ctx.commands.length, beforeCount, "empty title must not trigger update_matter");
  assert.equal(ctx.$('[data-role="matter-title"]').textContent, "壁仞科技｜金融科技智能体");

  // 双击说明 -> 修改并失焦保存
  ctx.$('[data-role="matter-description"]').dispatchEvent(new ctx.env.window.Event("dblclick", { bubbles: true }));
  await ctx.env.flush();
  const descInput = ctx.$('[data-role="matter-description-input"]');
  assert.ok(descInput, "double-clicking description should open textarea");
  descInput.value = "金融科技智能体第一阶段交付";
  descInput.dispatchEvent(new ctx.env.window.Event("blur"));
  await ctx.env.flush();
  assert.ok(ctx.commands.some(c => c.name === "agenda.update_matter" && c.body.description === "金融科技智能体第一阶段交付"));
  assert.equal(ctx.$('[data-role="matter-description"]').textContent, "金融科技智能体第一阶段交付");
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
