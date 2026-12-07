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
