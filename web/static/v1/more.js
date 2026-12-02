// 「更多」的占位页（按需加载）：先登记 XV1.pages.more，按表单生成十栏的实现由后续任务替换本文件。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.pages = XV1.pages || {};

  /** 画标题与一句「正在准备」。 */
  function mount(el, deps) {
    const doc = el.ownerDocument;
    const title = doc.createElement("h1");
    title.textContent = deps.t("more_title");
    const note = doc.createElement("p");
    note.className = "xv1-muted";
    note.textContent = deps.t("page_coming");
    el.replaceChildren(title, note);
  }

  XV1.pages.more = { mount };
})(globalThis);
