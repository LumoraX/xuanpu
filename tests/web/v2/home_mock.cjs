// 首页整页（验收 3，N8 T9）的启动帮手与快照生成器：第二版关着时，首页（舞台、概览、对话、输入、顶栏）的 DOM 要与
// 合并前逐字相同，请求只比合并前多 1 次 GET /v2/decisions。
//
// 用法：
//   const hm = require("./home_mock.cjs");
//   const home = await hm.bootHome({ locale: "zh" });        // 第一版模式（v2_mock mode "v1"）、第一版夹具的首页
//   hm.snapshot(home) -> 整个 #xv1-app 的稳定字符串；hm.requests(home) -> { "方法 路径": 次数 }（路径带 :参数 之前的原样）
//   hm.oldScripts(root) -> 合并前首屏脚本表：v1/ 下的取 root（解出来的旧 web/static）里的文件，旧入口资源取当前 web/static。
//
// 生成快照（只在要换基线时跑；基线是 N8 开工前的 216b821b）：
//   rm -rf "$TMPDIR/n8-old" && mkdir -p "$TMPDIR/n8-old" && git archive 216b821b web/static/v1 | tar -x -C "$TMPDIR/n8-old"
//   node tests/web/v2/home_mock.cjs write "$TMPDIR/n8-old/web/static"
// 写 tests/web/v2/fixtures/v1-home-dom.json：{ note, dom: {zh, en}, requests: {zh, en} }。
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const h = require("../v1/harness.cjs");
const m = require("./v2_mock.cjs");

// 旧入口的小院场景换成记账替身（同 harness.coreScripts）
const SUBSTITUTES = { "courtyard-scene.js": path.join(__dirname, "../v1/stub_courtyard_scene.js") };

/** 合并前的首屏脚本表（见文件头）。 */
function oldScripts(root) {
  const html = fs.readFileSync(path.join(root, "v1/index.html"), "utf8").replace(/<!--[\s\S]*?-->/g, "");
  return [...html.matchAll(/<script[^>]*\ssrc="\/assets\/([^"?]+)(?:\?[^"]*)?"/g)].map(match => {
    const name = match[1];
    if (name in SUBSTITUTES) return SUBSTITUTES[name];
    return name.startsWith("v1/") ? path.join(root, name) : name;
  });
}

/** 页面骨架里 <body> 的部分（去掉注释与脚本标签），用来确认新旧骨架一样、可以共用当前的 index.html。 */
function bodySkeleton(file) {
  const html = fs.readFileSync(file, "utf8").replace(/<!--[\s\S]*?-->/g, "");
  return html.slice(html.indexOf("<body"), html.indexOf("<script")).replace(/\s+/g, " ").trim();
}

/** 第一版模式、第一版夹具的首页：概览、舞台、判定列表都照第一版夹具；对话里是第一版的六种卡。 */
async function bootHome(opts = {}) {
  const queries = h.loadFixture("queries");
  const seed = h.loadFixture("messages-seed").recent;
  const home = await m.bootV2({
    mode: "v1", locale: opts.locale || "zh", count: 6, seed, scripts: opts.scripts,
    decisions: queries["governance.pending_decisions"].decisions,
    routes: { "GET /v2/overview": () => h.loadFixture("overview"), "GET /v2/stage": () => h.loadFixture("stage") },
  });
  await home.env.flush();
  return home;
}

/** 整个 #xv1-app 的稳定字符串。 */
function snapshot(home) {
  return m.serialize(home.$("#xv1-app"));
}

/** 每种请求的次数（按「方法 路径」）。 */
function requests(home) {
  const counts = {};
  for (const call of home.env.calls) {
    const key = call.method + " " + call.path;
    counts[key] = (counts[key] || 0) + 1;
  }
  return Object.fromEntries(Object.entries(counts).sort());
}

/** 生成快照（见文件头）。 */
async function write(root) {
  if (bodySkeleton(path.join(root, "v1/index.html")) !== bodySkeleton(path.join(h.STATIC_DIR, "v1/index.html"))) {
    throw new Error("home_mock: the page skeleton changed; the snapshot cannot reuse the current index.html");
  }
  const out = { note: "生成自 216b821b（N8 开工前）的 web/static/v1 首屏脚本：第一版模式、第一版夹具的首页整页与请求次数", dom: {}, requests: {} };
  for (const locale of ["zh", "en"]) {
    const home = await bootHome({ locale, scripts: oldScripts(root) });
    const lazy = home.env.scripts.filter(src => src.includes("/assets/v1/"));
    if (lazy.length) throw new Error("home_mock: the old home loaded scripts lazily from the current tree: " + lazy.join(", "));
    if (home.env.logsAt("error").length) throw new Error("home_mock: the old home logged errors");
    out.dom[locale] = snapshot(home);
    out.requests[locale] = requests(home);
  }
  const file = path.join(m.FIXTURES, "v1-home-dom.json");
  fs.writeFileSync(file, JSON.stringify(out, null, 1) + "\n");
  console.log("wrote " + file);
}

if (require.main === module) {
  const [cmd, root] = process.argv.slice(2);
  if (cmd !== "write" || !root) { console.error("usage: node home_mock.cjs write <old web/static>"); process.exit(2); }
  write(path.resolve(root)).then(() => process.exit(0), err => { console.error(err); process.exit(1); });
}

module.exports = { oldScripts, bodySkeleton, bootHome, snapshot, requests };
