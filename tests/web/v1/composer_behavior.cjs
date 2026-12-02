// 输入的真脚本行为：发出后立即「发送中」、回执一到就画（不超过 100 毫秒）、回执前能接着发、回复从流里来只补一次；
// 8 秒没回只有「发送中」；失败重试用同一个 request_id；文件超限当场说明不发送；拖放与粘贴收文件。
"use strict";
const assert = require("node:assert/strict");
const h = require("./harness.cjs");
const { bootHome, typeAndSend } = require("./talk_mock.cjs");

const envs = [];
const unhandled = [];
process.on("unhandledRejection", reason => { unhandled.push(reason); });
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

/** 起首页并登记，收尾时检查没有没人接的请求。 */
async function boot(opts) {
  const home = await bootHome(opts);
  envs.push(home.env);
  return home;
}
const convoText = home => h.allText(home.$("#xv1-conversation"));
const posts = home => home.env.callsTo("POST /v2/conversation/messages");
/** 一条消息在对话列表里出现了几次。 */
const occurrences = (home, id) => home.$$('#xv1-conversation [data-id="' + id + '"]').length;

test("(a) receipt drawn as soon as the response lands; can send again before it; ReplySent fills the reply once", async () => {
  const home = await boot({ ackDelay: 200 });
  const { env, talk, t } = home;
  typeAndSend(env, "book a table for two");
  await env.flush();
  const input = home.$('[data-role="composer-input"]');
  assert.equal(input.value, "", "input is cleared right away");
  assert.equal(input.disabled, false);
  assert.ok(convoText(home).includes("book a table for two"), "owner's words shown at once");
  assert.ok(convoText(home).includes(t("sending")));
  await env.tick(100);
  // 回执还没到，接着说下一件
  typeAndSend(env, "and remind me at six");
  await env.flush();
  assert.equal(posts(home).length, 2, "second message sent before the first receipt arrived");
  const ids = posts(home).map(c => c.body.get("request_id"));
  assert.notEqual(ids[0], ids[1], "each message has its own request_id");
  assert.ok(!convoText(home).includes("SERVER RECEIPT for book a table for two"));
  await env.tick(99);
  assert.ok(!convoText(home).includes("SERVER RECEIPT for book a table for two"), "nothing is invented before the response");
  await env.tick(1);
  // 响应在这一刻兑现：不再推进时钟（0 毫秒，小于 100 毫秒）就已经画出服务端的回执
  assert.ok(convoText(home).includes("SERVER RECEIPT for book a table for two"));
  const first = talk.receipts.get(ids[0]);
  assert.equal(occurrences(home, first.owner_message.id), 1);
  assert.equal(occurrences(home, first.reply.id), 1);
  await env.tick(100);
  assert.ok(convoText(home).includes("SERVER RECEIPT for and remind me at six"));
  assert.ok(!convoText(home).includes(t("sending")), "no pending line left");
  // 回复从流里来；同一条再来一次（不同 seq）也只补一次
  const done = talk.pushReply("table booked at 7pm");
  await env.flush();
  talk.emit("steward.ReplySent", { message_id: done.id });
  await env.flush();
  assert.equal(occurrences(home, done.id), 1, "the reply appears exactly once");
  for (const m of talk.messages.slice(-5)) assert.equal(occurrences(home, m.id), 1, m.id);
  assert.equal(home.env.callsTo("GET /v2/conversation/messages").length, 2, "the second ReplySent for a known message fetches nothing");
});

test("(b) an 8 second delay shows only 'sending': no receipt text, no working copy", async () => {
  const home = await boot({ ackDelay: 8000 });
  const { env, XV1, t } = home;
  typeAndSend(env, "file my taxes");
  await env.tick(7999);
  const text = h.allText(env.document);
  assert.ok(text.includes(t("sending")));
  assert.ok(!text.includes("SERVER RECEIPT"), "no receipt before the response");
  // 文案里本来就没有「在办」一类的句子：页面无从自己编
  const working = /在办|办着|处理中|正在办|\bworking on\b|\bon it\b|in progress/i;
  for (const lang of ["zh", "en"]) {
    for (const [key, value] of Object.entries(XV1.locales[lang])) {
      // 概览「在办」一块的块名是栏目标签，不是回执句子
      if (key === "overview_in_progress") continue;
      assert.ok(!working.test(value), lang + "." + key + " looks like a 'working' line: " + value);
    }
  }
  await env.tick(1);
  assert.ok(convoText(home).includes("SERVER RECEIPT for file my taxes"));
});

test("a failed send offers retry, which reuses the same request_id; a rejected one does not", async () => {
  let attempts = 0;
  const home = await boot({ post: () => (++attempts === 1 ? h.apiError(503, "unavailable", "down") : undefined), ackDelay: 0 });
  const { env, t } = home;
  typeAndSend(env, "pay the water bill");
  await env.flush();
  assert.ok(convoText(home).includes(t("send_failed")));
  const retry = [...home.$$("#xv1-conversation .is-pending button")].find(b => b.textContent === t("retry"));
  assert.ok(retry, "retry button shown");
  retry.click();
  await env.flush();
  const ids = posts(home).map(c => c.body.get("request_id"));
  assert.equal(ids.length, 2);
  assert.equal(ids[0], ids[1], "retry reuses the request_id");
  assert.ok(convoText(home).includes("SERVER RECEIPT for pay the water bill"));
  assert.equal(home.$$("#xv1-conversation .is-pending").length, 0);

  const rejected = await boot({ post: () => h.apiError(422, "invalid_request", "bad"), ackDelay: 0 });
  typeAndSend(rejected.env, "something odd");
  await rejected.env.flush();
  assert.ok(convoText(rejected).includes(rejected.t("send_rejected")));
  assert.equal(rejected.$$("#xv1-conversation .is-pending button").length, 0, "no retry when the server refused it");
});

test("Enter sends, Shift+Enter does not; empty input sends nothing", async () => {
  const home = await boot({ ackDelay: 0 });
  const { env } = home;
  const input = home.$('[data-role="composer-input"]');
  input.value = "   ";
  input.dispatchEvent(new h.FakeEvent("keydown", { key: "Enter", cancelable: true }));
  input.value = "line one";
  const shifted = new h.FakeEvent("keydown", { key: "Enter", shiftKey: true, cancelable: true });
  input.dispatchEvent(shifted);
  assert.equal(shifted.defaultPrevented, false);
  await env.flush();
  assert.equal(posts(home).length, 0);
  input.dispatchEvent(new h.FakeEvent("keydown", { key: "Enter", cancelable: true }));
  await env.flush();
  assert.equal(posts(home).length, 1);
  assert.equal(posts(home)[0].body.get("text"), "line one");
});

test("(f) more than 8 files or a file over 25 MB: told on the spot, nothing sent", async () => {
  const home = await boot({ ackDelay: 0 });
  const { env, t } = home;
  const File = env.window.File;
  const picker = home.$('[data-role="file-input"]');
  const note = home.$('[data-role="composer-note"]');
  picker.files = h.fileList(Array.from({ length: 9 }, (_, i) => new File(["x"], "f" + i + ".txt", { type: "text/plain" })));
  picker.dispatchEvent(new h.FakeEvent("change"));
  assert.equal(note.hidden, false);
  assert.equal(note.textContent, t("files_too_many", { max: 8 }));
  assert.equal(home.$$(".xv1-composer-file").length, 0, "the batch is refused as a whole");
  home.$('[data-role="send"]').click();
  await env.flush();
  assert.equal(posts(home).length, 0, "nothing sent");
  const big = { name: "huge.mov", size: 25 * 1024 * 1024 + 1, type: "video/quicktime" };
  picker.files = h.fileList([big]);
  picker.dispatchEvent(new h.FakeEvent("change"));
  assert.equal(note.textContent, t("file_too_large", { name: "huge.mov", max: "25 MB" }));
  assert.equal(home.$$(".xv1-composer-file").length, 0);
  home.$('[data-role="send"]').click();
  await env.flush();
  assert.equal(posts(home).length, 0, "nothing sent");
});

test("files from the picker, drag and drop and pasted images go out with the message", async () => {
  const home = await boot({ ackDelay: 0 });
  const { env } = home;
  const File = env.window.File;
  const picker = home.$('[data-role="file-input"]');
  picker.files = h.fileList([new File(["a"], "a.txt", { type: "text/plain" })]);
  picker.dispatchEvent(new h.FakeEvent("change"));
  const drop = new h.FakeEvent("drop", { bubbles: true, cancelable: true, dataTransfer: h.dataTransfer([new File(["b"], "b.pdf", { type: "application/pdf" })]) });
  home.$("#xv1-composer").dispatchEvent(drop);
  assert.equal(drop.defaultPrevented, true, "the browser does not open the dropped file");
  const paste = new h.FakeEvent("paste", { bubbles: true, cancelable: true, clipboardData: h.dataTransfer([new File(["c"], "shot.png", { type: "image/png" })]) });
  home.$('[data-role="composer-input"]').dispatchEvent(paste);
  assert.equal(paste.defaultPrevented, true);
  assert.equal(home.$$(".xv1-composer-file").length, 3);
  // 去掉一个
  home.$$(".xv1-composer-file button")[1].click();
  assert.equal(home.$$(".xv1-composer-file").length, 2);
  home.$('[data-role="send"]').click();
  await env.flush();
  const body = posts(home)[0].body;
  assert.deepEqual(body.getAll("files[]").map(f => f.name), ["a.txt", "shot.png"]);
  assert.equal(body.get("text"), null, "no text field when only files are sent");
  assert.equal(home.$$(".xv1-composer-file").length, 0, "staged files are cleared after sending");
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
  console.log("composer behavior passed");
})();
