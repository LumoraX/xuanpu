// 第三版界面行为测试共用假路由与启动帮手（U1）：基于 v1 harness 与 v2_mock，完整模拟 W4-0 第三版全部路径与双视角状态。
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const h = require("../v1/harness.cjs");
const m = require("../v2/v2_mock.cjs");

const FIXTURES = path.join(__dirname, "fixtures");

/** 读第三版卡片夹具。 */
function card(name) {
  const all = JSON.parse(fs.readFileSync(path.join(FIXTURES, "cards.json"), "utf8"));
  if (!all[name]) throw new Error("v3_mock: no card fixture " + name);
  return all[name];
}

/** 启动第三版假浏览器环境：opts 支持 mode ("v3"|"v2")、isAdmin (bool)、url、locale、seed、goalsCount、missing、routes。 */
async function bootV3(opts = {}) {
  const mode = opts.mode || "v3";
  const isAdmin = opts.isAdmin !== undefined ? opts.isAdmin : true;
  const locale = opts.locale || "zh";
  const state = {
    managedOrgs: isAdmin ? [{ org_owner_id: "own_org_xinghe", display_name: "星河工作室", binding_id: "bnd_adm_01" }] : [],
    compartments: [{ realm_id: "rlm_xinghe", display_name: "星河工作室", kind: "organization", state: "active" }],
    seats: [{ seat_id: "seat_1", name: "合同初审", responsibility: "审合同", sla_hours: 24, holder_kind: "member", member_binding_id: "bnd_1", artisan_id: null, is_approver: true }],
    goals: Array.from({ length: opts.goalsCount ?? 1 }, (_, i) => ({
      goal_id: "goal_" + (i + 1), title: "目标 " + (i + 1), why: "原因", deadline: "2026-12-31",
      responsible_seat_id: "seat_1", criteria: null, priority: i + 1, state: "active",
    })),
    assignments: [{ assignment_id: "asg_v3_01", seat_id: "seat_1", brief: "复核合同 SLA", state: "dispatched" }],
    market: [
      {
        plugin_id: "official.notion.sync", version: "1.2.0", kind: "connection", isolation: "process",
        display_name: { "zh-CN": "Notion 同步", en: "Notion Sync" }, summary: { "zh-CN": "同步文档", en: "Sync docs" },
        permissions: { network: ["api.notion.com"], memory_write: [], effects: [] }, eval_score: 0.94, signed_by_official: true,
      },
    ],
    plugins: [
      { plugin_id: "official.search.basic", version: "2.1.0", kind: "connection", enabled: true, source: "official_market", previous_version: "2.0.0" },
    ],
    uiPlugins: [
      {
        plugin_id: "com.demo.zen", title: "Zen Bamboo", slot: "stage-skin", mode: "sandbox_iframe",
        version: "1.0.0", entry_url: "/v2/plugins/ui/com.demo.zen/assets/index.html", bridge_permissions: ["stage.observe"],
      },
    ],
    proposals: [
      { proposal_id: "prp_v3_01", plugin_id: "owner.skill.weekly_digest", version: "0.2.0", kind: "skill", title: "周五纪要汇总", state: "pending_owner", previous_version: "0.1.0" },
      { proposal_id: "prp_v3_02", plugin_id: "owner.artisan.contract_check", version: "1.0.0", kind: "artisan", title: "合同核对匠人", state: "approved", previous_version: "0.9.0" },
    ],
    insights: { preferences: [{ assertion_id: "asr_l1", summary: "周报先写结论" }], counts: { repeated_instructions: 3, dismissed_reminders: 1 } },
    messages: [
      { id: "m-share-1", role: "owner", text: "请帮我给张三发邮件 lin@example.com", at: "2026-12-08T06:00:00Z", attachments: [], commission_ids: [], cards: [] },
      { id: "m-share-2", role: "butler", text: "好的，我先拟稿给你确认。", at: "2026-12-08T06:01:00Z", attachments: [], commission_ids: [], cards: [] },
    ],
    preferences: { skin: "courtyard", tianyan: false, skin_prefs: {} },
    ownerHeaders: [],
  };

  const missing = new Set(opts.missing || []);
  const v3Route = (key, fn) => (req => {
    state.ownerHeaders.push({ path: req.path, owner: req.headers["x-xuanpu-owner"] || null });
    if (mode !== "v3" || missing.has(key)) return h.apiError(404, "not_found");
    return fn(req);
  });

  const baseMe = {
    owner_id: "own_lin", email: "lin.zhou@example.com", display_name: opts.displayName || "林周",
    locale: locale === "en" ? "en" : "zh-CN", timezone: "Asia/Shanghai", model_configured: true,
    login_methods: [{ kind: "email", email: "lin.zhou@example.com", verified: true }],
  };

  const routes = {
    "GET /v2/me": req => {
      const hdr = req.headers["x-xuanpu-owner"] || null;
      state.ownerHeaders.push({ path: req.path, owner: hdr });
      if (mode !== "v3") return { ...baseMe, preferences: { skin: state.preferences.skin, tianyan: state.preferences.tianyan } };
      if (hdr) {
        const org = state.managedOrgs.find(o => o.org_owner_id === hdr);
        if (!org) return h.apiError(403, "not_org_admin", "not org admin");
        return {
          ...baseMe, owner_id: org.org_owner_id, display_name: org.display_name,
          kind: "organization", actor_owner_id: baseMe.owner_id,
          managed_organizations: state.managedOrgs, preferences: state.preferences,
        };
      }
      return {
        ...baseMe, kind: "person", actor_owner_id: baseMe.owner_id,
        managed_organizations: state.managedOrgs, preferences: state.preferences,
      };
    },
    "PUT /v2/me/preferences": req => {
      Object.assign(state.preferences, req.body || {});
      return { preferences: state.preferences };
    },
    "GET /v2/forms": () => ({ forms: [] }),
    "GET /v2/memory": () => ({ assertions: [] }),
    "POST /v2/decisions/:id": req => ({ ok: true, data: { decision_id: req.params.id, approved: Boolean(req.body && req.body.approved) }, undo: null, decision_id: null, reason: null }),
    "POST /v2/commands/:name": req => {
      state.ownerHeaders.push({ path: req.path, owner: req.headers["x-xuanpu-owner"] || null });
      if (req.params.name === "compartments.respond_assignment") {
        return { ok: true, data: { assignment_id: req.body.assignment_id, response: req.body.response }, undo: null, decision_id: null, reason: null };
      }
      return { ok: true, data: req.body || {}, undo: null, decision_id: null, reason: null };
    },
    "POST /v2/federation/invites": v3Route("invites", () => ({ invite_id: "inv_new_99", role: "member" })),
    "POST /v2/federation/invites/accept": v3Route("invites", () => {
      state.compartments.push({ realm_id: "rlm_new", display_name: "新组织", kind: "organization", state: "active" });
      return { binding_id: "bnd_new" };
    }),
    "POST /v2/organizations": v3Route("orgs", req => {
      const org = { org_owner_id: "own_org_new", display_name: req.body.display_name, binding_id: "bnd_new_adm" };
      state.managedOrgs.push(org);
      return org;
    }),
    "GET /v2/organizations/seats": v3Route("orgs", () => ({ seats: state.seats })),
    "POST /v2/organizations/seats": v3Route("orgs", req => {
      const seat = { seat_id: "seat_" + (state.seats.length + 1), ...req.body };
      state.seats.push(seat);
      return seat;
    }),
    "POST /v2/organizations/seats/:id/handover": v3Route("orgs", req => {
      const s = state.seats.find(x => x.seat_id === req.params.id);
      if (!s) return h.apiError(404, "not_found");
      Object.assign(s, req.body);
      return s;
    }),
    "GET /v2/organizations/goals": v3Route("orgs", () => ({ goals: state.goals })),
    "POST /v2/organizations/goals": v3Route("orgs", req => {
      if (state.goals.filter(g => g.state !== "retired").length >= 5) return h.apiError(429, "quota_exceeded", "max 5 goals");
      const g = { goal_id: "goal_" + (state.goals.length + 1), ...req.body, state: "active" };
      state.goals.push(g);
      return g;
    }),
    "DELETE /v2/organizations/goals/:id": v3Route("orgs", req => {
      const g = state.goals.find(x => x.goal_id === req.params.id);
      if (!g) return h.apiError(404, "not_found");
      g.state = "retired";
      return g;
    }),
    "GET /v2/organizations/assignments": v3Route("orgs", () => ({ assignments: state.assignments })),
    "POST /v2/organizations/assignments": v3Route("orgs", req => {
      const a = { assignment_id: "asg_" + (state.assignments.length + 1), ...req.body, state: "dispatched" };
      state.assignments.push(a);
      return a;
    }),
    "GET /v2/compartments": v3Route("compartments", () => ({ compartments: state.compartments })),
    "POST /v2/compartments/:id/exit": v3Route("compartments", req => {
      const c = state.compartments.find(x => x.realm_id === req.params.id);
      if (c) c.state = "exited";
      return c || h.apiError(404, "not_found");
    }),
    "GET /v2/compartments/:id/goals": v3Route("compartments", () => ({ goals: state.goals.filter(g => g.state !== "retired") })),
    "GET /v2/market/items": v3Route("market", () => ({ items: state.market })),
    "POST /v2/market/inspect": v3Route("market", () => ({
      install_token: "tok_inspected",
      risk_report: {
        plugin_id: "ext.demo.tool", display_name: "外部演示工具", version: "0.2.0",
        warnings: ["not_from_official_market", "requests_network:api.ext.test"],
        permissions: { network: ["api.ext.test"] }, requires_risk_acceptance: true,
      },
    })),
    "POST /v2/market/install": v3Route("market", req => {
      const pid = req.body.plugin_id;
      const official = state.market.find(x => x.plugin_id === pid);
      if (!official && !req.body.risk_accepted) return h.apiError(403, "plugin_risk_not_accepted");
      const entry = { plugin_id: pid, version: req.body.version || "1.0.0", enabled: true, source: official ? "official_market" : "external_confirmed", previous_version: null };
      state.plugins.push(entry);
      return entry;
    }),
    "GET /v2/plugins": v3Route("plugins", () => ({ plugins: state.plugins })),
    "POST /v2/plugins/:id/toggle": v3Route("plugins", req => {
      const p = state.plugins.find(x => x.plugin_id === req.params.id);
      if (!p) return h.apiError(404, "not_found");
      p.enabled = Boolean(req.body.enabled);
      return p;
    }),
    "POST /v2/plugins/:id/rollback": v3Route("plugins", req => {
      const p = state.plugins.find(x => x.plugin_id === req.params.id);
      if (p && p.previous_version) { p.version = p.previous_version; p.previous_version = null; return p; }
      return { plugin_id: req.params.id, version: "0.1.0", previous_version: null };
    }),
    "DELETE /v2/plugins/:id": v3Route("plugins", req => {
      const action = req.query.data_action;
      if (!["keep", "export", "delete"].includes(action)) return h.apiError(400, "invalid_request");
      state.plugins = state.plugins.filter(x => x.plugin_id !== req.params.id);
      return { plugin_id: req.params.id, data_action: action };
    }),
    "GET /v2/plugins/ui": v3Route("ui", () => ({ items: state.uiPlugins })),
    "GET /v2/evolution/proposals": v3Route("evolution", () => ({ proposals: state.proposals })),
    "POST /v2/evolution/proposals/:id/approve": v3Route("evolution", req => {
      const p = state.proposals.find(x => x.proposal_id === req.params.id);
      if (p) p.state = "approved";
      return p || { proposal_id: req.params.id, state: "approved", previous_version: "0.1.0" };
    }),
    "POST /v2/evolution/proposals/:id/reject": v3Route("evolution", req => {
      const p = state.proposals.find(x => x.proposal_id === req.params.id);
      if (p) p.state = "rejected";
      return p || { proposal_id: req.params.id, state: "rejected" };
    }),
    "POST /v2/evolution/shares/preview": v3Route("evolution", req => ({
      preview_id: "shr_prev_1",
      message_ids: req.body.message_ids,
      redacted_entities: 2,
      turns: [
        { role: "owner", redacted_text: "请帮我给[PERSON_1]发邮件 [EMAIL_1]", replacements_count: 2 },
        { role: "butler", redacted_text: "好的，我先拟稿给你确认。", replacements_count: 0 },
      ],
    })),
    "POST /v2/evolution/shares/confirm": v3Route("evolution", req => ({ trajectory_id: "trj_ok_1", preview_id: req.body.preview_id })),
    "GET /v2/learning/insights": v3Route("learning", () => state.insights),
    ...(opts.routes || {}),
  };

  const meHandler = routes["GET /v2/me"];
  const home = await m.bootV2({
    mode: "v2",
    url: opts.url || "/",
    locale,
    seed: opts.seed || state.messages,
    count: 2,
    routes,
    before: (_XV1, env) => { env.route("GET /v2/me", meHandler); },
  });
  await home.env.flush();
  return { ...home, state };
}

module.exports = { card, bootV3 };
