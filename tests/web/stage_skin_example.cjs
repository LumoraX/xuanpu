// 样例舞台皮肤（examples/stage-skin-demo/ui/duty-board/index.html）按协议工作：
// 一加载就说 ready；收到角色、姿态、事实后画出谁在干什么；点角色发 select，点「去处理」发 open。
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const html = fs.readFileSync(process.argv[2], "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];

function node(tag) {
  const n = {
    tag, children: [], textContent: "", className: "", listeners: {}, onclick: null,
    classList: { set: new Set(), toggle(c, on) { if (on) this.set.add(c); else this.set.delete(c); }, contains(c) { return this.set.has(c); } },
    append(...cs) { for (const c of cs) this.children.push(typeof c === "string" ? { textContent: c } : c); },
    replaceChildren() { this.children = []; },
    addEventListener(k, fn) { this.listeners[k] = fn; },
    click() { if (this.listeners.click) this.listeners.click(); else if (this.onclick) this.onclick(); },
  };
  return n;
}
const ids = Object.fromEntries(["sum", "need", "needText", "needGo", "board", "log"].map(id => [id, node("div")]));
const sent = [];
let onMessage = null;
const ctx = vm.createContext({
  console, JSON, Object, Array, String, Boolean,
  document: { getElementById: id => ids[id], createElement: node },
  parent: { postMessage: m => sent.push(JSON.parse(JSON.stringify(m))) },
  window: { addEventListener: (k, fn) => { if (k === "message") onMessage = fn; } },
});
vm.runInContext(script, ctx);

assert.deepEqual(sent, [{ type: "xuanpu:stage_intent", intent: "ready" }]);
const post = (op, data) => onMessage({ data: { type: "xuanpu:stage", op, data } });
post("init", { mode: "normal" });
post("world", { todos: [{ id: "t", title: "回电话", done: false }], artisans: [{ package: "fin", name: "财务匠人" }] });
post("cast", ["butler", "fin"]);
post("settle", { butler: { at: "table", red: true, bubble: "等你裁决" }, fin: { at: "station", station: "cabinet", pose: "working", bubble: "在翻应收台账。" } });
const cards = ids.board.children;
assert.equal(cards.length, 2);
assert.equal(cards[1].children[0].textContent, "财务匠人");
assert.equal(cards[1].children[2].textContent, "在翻应收台账。");
assert.match(cards[1].className, /busy/);
assert.match(cards[0].className, /ask/);
post("feed", { version: 1, spans: [{ kind: "tool", name: "query_reimbursements", state: "running", say: "在翻应收台账。" }], open_items: [{ pending_id: "p1", kind: "ruling", question: "T-1001 该不该升级？" }], summary: { state: "停在这儿，等你" } });
assert.equal(ids.need.classList.contains("on"), true);
assert.equal(ids.needText.textContent, "T-1001 该不该升级？");
assert.equal(ids.sum.textContent, "这件事停在这儿，等你");
ids.needGo.click();
assert.deepEqual(sent.at(-1), { type: "xuanpu:stage_intent", intent: "open", target: "pending:p1" });
ids.board.children[1].click();
assert.deepEqual(sent.at(-1), { type: "xuanpu:stage_intent", intent: "select", key: "fin" });
// 不播动画的皮肤收到节拍立刻说播完了
post("play", [{ type: "work", actor: "fin" }]);
assert.deepEqual(sent.at(-1), { type: "xuanpu:stage_intent", intent: "idle" });
// 天眼：日志写工具名
post("mode", "dev");
assert.equal(ids.log.children[0].children[0].textContent, "query_reimbursements");
console.log("stage skin example passed");
