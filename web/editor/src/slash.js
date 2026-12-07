/** AFFiNE 风格「/」斜杠块级命令菜单：实时过滤、方向键切换、回车插入块。 */

import { Extension } from "@tiptap/core";
import { Plugin, PluginKey } from "@tiptap/pm/state";

const SLASH_KEY = new PluginKey("xuanpu-slash-menu");

function buildCommands(getLabel) {
  return [
    {
      id: "h1",
      icon: "H1",
      title: getLabel("fmt_h1", "Heading 1"),
      keywords: "h1 heading title 标题 一级",
      run: ed => ed.chain().focus().toggleHeading({ level: 1 }).run(),
    },
    {
      id: "h2",
      icon: "H2",
      title: getLabel("fmt_h2", "Heading 2"),
      keywords: "h2 heading section 标题 二级",
      run: ed => ed.chain().focus().toggleHeading({ level: 2 }).run(),
    },
    {
      id: "h3",
      icon: "H3",
      title: getLabel("fmt_h3", "Heading 3"),
      keywords: "h3 heading subsection 标题 三级",
      run: ed => ed.chain().focus().toggleHeading({ level: 3 }).run(),
    },
    {
      id: "ul",
      icon: "•",
      title: getLabel("fmt_ul", "Bullet list"),
      keywords: "ul bullet list 无序 列表",
      run: ed => ed.chain().focus().toggleBulletList().run(),
    },
    {
      id: "ol",
      icon: "1.",
      title: getLabel("fmt_ol", "Numbered list"),
      keywords: "ol ordered number list 有序 编号 列表",
      run: ed => ed.chain().focus().toggleOrderedList().run(),
    },
    {
      id: "task",
      icon: "☑",
      title: getLabel("fmt_task", "Checklist"),
      keywords: "todo task check checklist 待办 清单 复选",
      run: ed => ed.chain().focus().toggleTaskList().run(),
    },
    {
      id: "quote",
      icon: "❝",
      title: getLabel("fmt_quote", "Quote"),
      keywords: "quote blockquote 引用",
      run: ed => ed.chain().focus().toggleBlockquote().run(),
    },
    {
      id: "callout",
      icon: "✦",
      title: getLabel("slash_callout", "Callout"),
      keywords: "callout tip note warning 提示 警示 标注",
      run: ed => ed.chain().focus().insertCallout("tip", "").run(),
    },
    {
      id: "codeblock",
      icon: "{}",
      title: getLabel("fmt_codeblock", "Code block"),
      keywords: "code codeblock pre 代码 块",
      run: ed => ed.chain().focus().toggleCodeBlock().run(),
    },
    {
      id: "table",
      icon: "⊞",
      title: getLabel("fmt_table", "Table"),
      keywords: "table grid 表格",
      run: ed => ed.chain().focus().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run(),
    },
    {
      id: "hr",
      icon: "—",
      title: getLabel("fmt_hr", "Divider"),
      keywords: "hr divider line rule 分割线 横线",
      run: ed => ed.chain().focus().setHorizontalRule().run(),
    },
  ];
}

export function createSlashExtension(getLabel) {
  return Extension.create({
    name: "xuanpuSlash",

    addProseMirrorPlugins() {
      const editor = this.editor;
      const allCommands = buildCommands(getLabel);
      let popup = null;
      let filtered = [];
      let selectedIdx = 0;
      let range = null;

      const close = () => {
        if (popup) popup.hidden = true;
        filtered = [];
        range = null;
        selectedIdx = 0;
      };

      const ensurePopup = () => {
        if (popup) return popup;
        popup = document.createElement("div");
        popup.className = "xp-floating-menu xp-slash-menu";
        popup.setAttribute("data-role", "editor-slash-menu");
        popup.hidden = true;
        document.body.appendChild(popup);
        return popup;
      };

      const execute = item => {
        if (!item || !range) return;
        const { from, to } = range;
        close();
        editor.chain().focus().deleteRange({ from, to }).run();
        item.run(editor);
      };

      const render = () => {
        const el = ensurePopup();
        el.replaceChildren();
        if (!filtered.length) {
          close();
          return;
        }
        const head = document.createElement("div");
        head.className = "xp-menu-head";
        head.textContent = getLabel("slash_title", "Insert block");
        el.appendChild(head);

        filtered.forEach((item, idx) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "xp-menu-item" + (idx === selectedIdx ? " is-active" : "");
          btn.setAttribute("data-slash-cmd", item.id);
          const ic = document.createElement("span");
          ic.className = "xp-menu-icon";
          ic.textContent = item.icon;
          const lbl = document.createElement("span");
          lbl.className = "xp-menu-label";
          lbl.textContent = item.title;
          btn.append(ic, lbl);
          btn.addEventListener("mousedown", ev => {
            ev.preventDefault();
            execute(item);
          });
          btn.addEventListener("mouseenter", () => {
            selectedIdx = idx;
            const btns = el.querySelectorAll("button.xp-menu-item");
            btns.forEach((b, i) => b.classList.toggle("is-active", i === selectedIdx));
          });
          el.appendChild(btn);
        });
        el.hidden = false;
      };

      const update = view => {
        if (!editor.isEditable || !view.hasFocus()) { close(); return; }
        const { selection } = view.state;
        if (!selection.empty) { close(); return; }
        const { $from } = selection;
        if ($from.parent.type.spec.code) { close(); return; }
        const before = $from.parent.textBetween(0, $from.parentOffset, "\n", "\0");
        const match = /(?:^|\s)\/([^\s/]{0,20})$/.exec(before);
        if (!match) { close(); return; }
        const q = match[1].toLowerCase();
        const slashIdx = before.lastIndexOf("/");
        range = { from: $from.start() + slashIdx, to: selection.from };

        filtered = allCommands.filter(c => !q || c.title.toLowerCase().includes(q) || c.keywords.includes(q));
        if (!filtered.length) { close(); return; }
        selectedIdx = Math.min(selectedIdx, filtered.length - 1);
        render();

        try {
          const coords = view.coordsAtPos(selection.from);
          const el = ensurePopup();
          const left = Math.min(coords.left, Math.max(12, window.innerWidth - 260));
          const top = coords.bottom + 6;
          el.style.left = `${left}px`;
          el.style.top = `${top}px`;
        } catch (_) {
          close();
        }
      };

      return [
        new Plugin({
          key: SLASH_KEY,
          view() {
            return {
              update,
              destroy() {
                if (popup) { popup.remove(); popup = null; }
              },
            };
          },
          props: {
            handleKeyDown(_view, event) {
              if (!popup || popup.hidden || !filtered.length) return false;
              if (event.key === "ArrowDown") {
                event.preventDefault();
                selectedIdx = (selectedIdx + 1) % filtered.length;
                render();
                return true;
              }
              if (event.key === "ArrowUp") {
                event.preventDefault();
                selectedIdx = (selectedIdx - 1 + filtered.length) % filtered.length;
                render();
                return true;
              }
              if (event.key === "Enter") {
                event.preventDefault();
                execute(filtered[selectedIdx]);
                return true;
              }
              if (event.key === "Escape") {
                event.preventDefault();
                close();
                return true;
              }
              return false;
            },
          },
        }),
      ];
    },
  });
}
