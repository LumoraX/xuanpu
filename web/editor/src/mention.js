/** @人物 / @项目 行内芯片节点与实时联想菜单（严格不吞中文标点）。 */

import { Node, mergeAttributes } from "@tiptap/core";
import { Plugin, PluginKey } from "@tiptap/pm/state";

// 排除空白、ASCII 标点及全角/中日韩标点，避免吞掉 @赵明。 里的句号
export const MENTION_CHAR_EXCLUDED = /[\s,.;:!?()[\]{}<>"'*`~\u3000-\u303f\uff00-\uffef]/;
export const MENTION_TOKEN_RE = /@([^\s,.;:!?()[\]{}<>"'*`~\u3000-\u303f\uff00-\uffef]+)/g;
const MENTION_KEY = new PluginKey("xuanpu-mention-popup");

export function createMentionExtension({ getEntities, getMatters, onJump, getLabel }) {
  const resolveTarget = name => {
    const ent = (getEntities() || []).find(e => e.name === name);
    if (ent) return { kind: "people", id: ent.id, name: ent.name };
    const mat = (getMatters() || []).find(m => m.title === name);
    if (mat) return { kind: "matters", id: mat.id, name: mat.title };
    return null;
  };

  return Node.create({
    name: "xuanpuMention",
    group: "inline",
    inline: true,
    atom: true,
    selectable: true,

    addAttributes() {
      return {
        name: {
          default: "",
          parseHTML: el => el.getAttribute("data-xuanpu-mention") || el.textContent.replace(/^@/, ""),
          renderHTML: attrs => ({ "data-xuanpu-mention": attrs.name }),
        },
      };
    },

    parseHTML() {
      return [{ tag: "span[data-xuanpu-mention]" }];
    },

    renderHTML({ node, HTMLAttributes }) {
      const name = node.attrs.name || "";
      const target = resolveTarget(name);
      const cls = target ? "xv1-sp-mention xp-mention-chip" : "xv1-sp-mention-static xp-mention-chip";
      return [
        "span",
        mergeAttributes(HTMLAttributes, {
          class: cls,
          "data-xuanpu-mention": name,
          ...(target ? { "data-mention-kind": target.kind, "data-mention-id": target.id } : {}),
        }),
        `@${name}`,
      ];
    },

    addNodeView() {
      return ({ node }) => {
        const name = node.attrs.name || "";
        const target = resolveTarget(name);
        const span = document.createElement("span");
        span.className = target ? "xv1-sp-mention xp-mention-chip" : "xv1-sp-mention-static xp-mention-chip";
        span.setAttribute("data-xuanpu-mention", name);
        span.textContent = `@${name}`;
        if (target && typeof onJump === "function") {
          span.setAttribute("data-mention-kind", target.kind);
          span.setAttribute("data-mention-id", target.id);
          span.addEventListener("click", ev => {
            ev.preventDefault();
            ev.stopPropagation();
            onJump(target.kind, target.id);
          });
        }
        return { dom: span };
      };
    },

    addStorage() {
      return {
        markdown: {
          serialize(state, node) {
            state.write(`@${node.attrs.name || ""}`);
          },
          parse: {},
        },
      };
    },

    addProseMirrorPlugins() {
      const editor = this.editor;
      let popup = null;
      let items = [];
      let selectedIdx = 0;
      let triggerRange = null;

      const close = () => {
        if (popup) popup.hidden = true;
        items = [];
        triggerRange = null;
        selectedIdx = 0;
      };

      const ensurePopup = () => {
        if (popup) return popup;
        popup = document.createElement("div");
        popup.className = "xp-floating-menu xp-mention-menu";
        popup.setAttribute("data-role", "editor-mention-menu");
        popup.hidden = true;
        document.body.appendChild(popup);
        return popup;
      };

      const pick = item => {
        if (!item || !triggerRange) return;
        const { from, to } = triggerRange;
        close();
        editor.chain().focus().deleteRange({ from, to }).insertContent([
          { type: "xuanpuMention", attrs: { name: item.name } },
          { type: "text", text: " " },
        ]).run();
      };

      const renderList = () => {
        const el = ensurePopup();
        el.replaceChildren();
        if (!items.length) {
          close();
          return;
        }
        items.forEach((item, idx) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "xp-menu-item" + (idx === selectedIdx ? " is-active" : "");
          const nameSpan = document.createElement("span");
          nameSpan.className = "xp-menu-label";
          nameSpan.textContent = `@${item.name}`;
          const kindSpan = document.createElement("span");
          kindSpan.className = "xp-menu-meta";
          kindSpan.textContent = item.kindLabel;
          btn.append(nameSpan, kindSpan);
          btn.addEventListener("mousedown", ev => {
            ev.preventDefault();
            pick(item);
          });
          btn.addEventListener("mouseenter", () => {
            selectedIdx = idx;
            for (const [i, child] of [...el.children].entries()) {
              child.classList.toggle("is-active", i === selectedIdx);
            }
          });
          el.appendChild(btn);
        });
        el.hidden = false;
      };

      const updatePopup = view => {
        if (!editor.isEditable || !view.hasFocus()) { close(); return; }
        const { selection } = view.state;
        if (!selection.empty) { close(); return; }
        const { $from } = selection;
        if ($from.parent.type.spec.code) { close(); return; }
        const textBefore = $from.parent.textBetween(0, $from.parentOffset, "\n", "\0");
        const match = /(?:^|[\s\u3000-\u303f\uff00-\uffef])@([^\s@]{0,24})$/.exec(textBefore);
        if (!match) { close(); return; }
        const query = match[1].toLowerCase();
        const atOffset = textBefore.lastIndexOf("@");
        const from = $from.start() + atOffset;
        const to = selection.from;

        const candidates = [];
        for (const e of getEntities() || []) {
          if (e.kind === "self") continue;
          candidates.push({
            name: e.name,
            kind: "people",
            id: e.id,
            kindLabel: getLabel(e.kind === "organization" ? "type_org" : "type_person", e.kind),
          });
        }
        for (const m of getMatters() || []) {
          candidates.push({
            name: m.title,
            kind: "matters",
            id: m.id,
            kindLabel: getLabel("type_matter", "Project"),
          });
        }
        items = candidates.filter(c => !query || c.name.toLowerCase().includes(query)).slice(0, 8);
        if (!items.length) { close(); return; }

        triggerRange = { from, to };
        selectedIdx = Math.min(selectedIdx, items.length - 1);
        renderList();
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
          key: MENTION_KEY,
          view() {
            return {
              update: updatePopup,
              destroy() {
                if (popup) { popup.remove(); popup = null; }
              },
            };
          },
          props: {
            handleKeyDown(_view, event) {
              if (!popup || popup.hidden || !items.length) return false;
              if (event.key === "ArrowDown") {
                event.preventDefault();
                selectedIdx = (selectedIdx + 1) % items.length;
                renderList();
                return true;
              }
              if (event.key === "ArrowUp") {
                event.preventDefault();
                selectedIdx = (selectedIdx - 1 + items.length) % items.length;
                renderList();
                return true;
              }
              if (event.key === "Enter" || event.key === "Tab") {
                event.preventDefault();
                pick(items[selectedIdx]);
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
