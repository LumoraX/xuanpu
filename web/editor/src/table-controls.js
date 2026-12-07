/** AFFiNE 风格表格行列操作浮层工具条：光标位于表格内时在表头上方出现增删行列与删表控制。 */

import { Extension } from "@tiptap/core";
import { Plugin, PluginKey } from "@tiptap/pm/state";

const TABLE_BAR_KEY = new PluginKey("xuanpu-table-bar");

export function createTableControlsExtension(getLabel) {
  return Extension.create({
    name: "xuanpuTableControls",

    addProseMirrorPlugins() {
      const editor = this.editor;
      let bar = null;

      const hide = () => {
        if (bar) bar.hidden = true;
      };

      const ensureBar = () => {
        if (bar) return bar;
        bar = document.createElement("div");
        bar.className = "xp-table-bar";
        bar.setAttribute("data-role", "editor-table-bar");
        bar.hidden = true;

        const actions = [
          { id: "row-before", glyph: "+↑", tip: getLabel("table_row_before", "Add row above"), run: () => editor.chain().focus().addRowBefore().run() },
          { id: "row-after", glyph: "+↓", tip: getLabel("table_row_after", "Add row below"), run: () => editor.chain().focus().addRowAfter().run() },
          { id: "del-row", glyph: "-R", tip: getLabel("table_del_row", "Delete row"), run: () => editor.chain().focus().deleteRow().run() },
          { sep: true },
          { id: "col-before", glyph: "+←", tip: getLabel("table_col_before", "Add column left"), run: () => editor.chain().focus().addColumnBefore().run() },
          { id: "col-after", glyph: "+→", tip: getLabel("table_col_after", "Add column right"), run: () => editor.chain().focus().addColumnAfter().run() },
          { id: "del-col", glyph: "-C", tip: getLabel("table_del_col", "Delete column"), run: () => editor.chain().focus().deleteColumn().run() },
          { sep: true },
          { id: "header", glyph: "H", tip: getLabel("table_toggle_header", "Toggle header row"), run: () => editor.chain().focus().toggleHeaderRow().run() },
          { id: "del-table", glyph: "×", tip: getLabel("table_delete", "Delete table"), danger: true, run: () => editor.chain().focus().deleteTable().run() },
        ];

        for (const item of actions) {
          if (item.sep) {
            const sep = document.createElement("span");
            sep.className = "xp-table-bar-sep";
            bar.appendChild(sep);
            continue;
          }
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "xp-table-bar-btn" + (item.danger ? " is-danger" : "");
          btn.textContent = item.glyph;
          btn.title = item.tip;
          btn.setAttribute("aria-label", item.tip);
          btn.setAttribute("data-table-cmd", item.id);
          btn.addEventListener("mousedown", ev => {
            ev.preventDefault();
            item.run();
          });
          bar.appendChild(btn);
        }

        document.body.appendChild(bar);
        return bar;
      };

      const findActiveTableDom = view => {
        try {
          const { from } = view.state.selection;
          const domInfo = view.domAtPos(from);
          let node = domInfo.node.nodeType === 1 ? domInfo.node : domInfo.node.parentElement;
          while (node && node !== view.dom) {
            if (node.tagName === "TABLE") return node;
            node = node.parentElement;
          }
        } catch (_) {}
        return null;
      };

      const update = view => {
        if (!editor.isEditable || !editor.isActive("table")) {
          hide();
          return;
        }
        const tableEl = findActiveTableDom(view);
        if (!tableEl) {
          hide();
          return;
        }
        const rect = tableEl.getBoundingClientRect();
        if (rect.bottom < 0 || rect.top > window.innerHeight) {
          hide();
          return;
        }
        const el = ensureBar();
        el.hidden = false;
        const barW = el.offsetWidth || 300;
        const left = Math.max(12, Math.min(rect.left, window.innerWidth - barW - 12));
        const top = Math.max(10, rect.top - 38);
        el.style.left = `${left}px`;
        el.style.top = `${top}px`;
      };

      return [
        new Plugin({
          key: TABLE_BAR_KEY,
          view() {
            const onScroll = () => update(editor.view);
            window.addEventListener("scroll", onScroll, true);
            return {
              update,
              destroy() {
                window.removeEventListener("scroll", onScroll, true);
                if (bar) { bar.remove(); bar = null; }
              },
            };
          },
        }),
      ];
    },
  });
}
