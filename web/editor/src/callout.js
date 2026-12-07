/** AFFiNE / GFM 风格提示框（Callout）节点：支持 NOTE / TIP / IMPORTANT / WARNING / CAUTION 与 Markdown 双向无损往返。 */

import { Node, mergeAttributes } from "@tiptap/core";

export const CALLOUT_KINDS = ["note", "tip", "important", "warning", "caution"];

export function createCalloutExtension(getLabel) {
  return Node.create({
    name: "callout",
    group: "block",
    content: "block+",
    defining: true,

    addAttributes() {
      return {
        kind: {
          default: "tip",
          parseHTML: el => {
            const raw = String(el.getAttribute("data-callout") || "tip").toLowerCase();
            return CALLOUT_KINDS.includes(raw) ? raw : "tip";
          },
          renderHTML: attrs => ({ "data-callout": attrs.kind || "tip" }),
        },
        title: {
          default: "",
          parseHTML: el => el.getAttribute("data-callout-title") || "",
          renderHTML: attrs => (attrs.title ? { "data-callout-title": attrs.title } : {}),
        },
      };
    },

    parseHTML() {
      return [{ tag: "div[data-callout]" }];
    },

    renderHTML({ HTMLAttributes }) {
      const kind = HTMLAttributes["data-callout"] || "tip";
      return [
        "div",
        mergeAttributes(HTMLAttributes, { class: `xp-callout xp-callout--${kind}` }),
        0,
      ];
    },

    addNodeView() {
      return ({ node, editor, getPos }) => {
        let currentNode = node;
        const dom = document.createElement("div");
        const header = document.createElement("div");
        header.className = "xp-callout-head";
        header.contentEditable = "false";

        const badge = document.createElement("button");
        badge.type = "button";
        badge.className = "xp-callout-badge";

        const titleSpan = document.createElement("span");
        titleSpan.className = "xp-callout-title-text";

        header.append(badge, titleSpan);

        const contentDOM = document.createElement("div");
        contentDOM.className = "xp-callout-body";
        dom.append(header, contentDOM);

        const sync = n => {
          currentNode = n;
          const kind = CALLOUT_KINDS.includes(n.attrs.kind) ? n.attrs.kind : "tip";
          dom.className = `xp-callout xp-callout--${kind}`;
          dom.setAttribute("data-callout", kind);
          badge.textContent = getLabel(`callout_${kind}`, kind.toUpperCase());
          titleSpan.textContent = n.attrs.title || "";
          titleSpan.hidden = !n.attrs.title;
        };

        badge.addEventListener("click", ev => {
          ev.preventDefault();
          if (!editor.isEditable) return;
          const idx = CALLOUT_KINDS.indexOf(currentNode.attrs.kind);
          const nextKind = CALLOUT_KINDS[(idx + 1) % CALLOUT_KINDS.length];
          const pos = typeof getPos === "function" ? getPos() : null;
          if (typeof pos === "number") {
            editor.chain().focus().command(({ tr }) => {
              tr.setNodeMarkup(pos, undefined, { ...currentNode.attrs, kind: nextKind });
              return true;
            }).run();
          }
        });

        sync(node);
        return {
          dom,
          contentDOM,
          update(updated) {
            if (updated.type.name !== "callout") return false;
            sync(updated);
            return true;
          },
        };
      };
    },

    addCommands() {
      return {
        insertCallout:
          (kind = "tip", title = "") =>
          ({ commands }) =>
            commands.insertContent({
              type: this.name,
              attrs: { kind, title },
              content: [{ type: "paragraph" }],
            }),
      };
    },

    addStorage() {
      return {
        markdown: {
          serialize(state, node) {
            const kind = String(node.attrs.kind || "tip").toUpperCase();
            const title = node.attrs.title ? ` ${node.attrs.title}` : "";
            state.wrapBlock("> ", null, node, () => {
              state.write(`[!${kind}]${title}\n`);
              state.renderContent(node);
            });
          },
          parse: {},
        },
      };
    },
  });
}
