/** AFFiNE 风格左侧块操作柄：+ 插入块呼出斜杠菜单、⋮ 单击展开块菜单 / 按住拖拽重排并显示落点指示线。 */

export function attachBlockHandle(editor, container, getLabel) {
  const gutter = document.createElement("div");
  gutter.className = "xp-block-handle";
  gutter.setAttribute("data-role", "editor-block-handle");
  gutter.hidden = true;

  const plusBtn = document.createElement("button");
  plusBtn.type = "button";
  plusBtn.className = "xp-handle-btn";
  plusBtn.textContent = "+";
  plusBtn.title = getLabel("block_add", "Insert block below");

  const menuBtn = document.createElement("button");
  menuBtn.type = "button";
  menuBtn.className = "xp-handle-btn xp-handle-drag";
  menuBtn.title = getLabel("block_drag_hint", "Drag to reorder, or click for block actions");
  const gripSvg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  gripSvg.setAttribute("viewBox", "0 0 12 16");
  gripSvg.setAttribute("width", "11");
  gripSvg.setAttribute("height", "14");
  gripSvg.setAttribute("aria-hidden", "true");
  for (const [cx, cy] of [[4, 4], [8, 4], [4, 8], [8, 8], [4, 12], [8, 12]]) {
    const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    dot.setAttribute("cx", String(cx));
    dot.setAttribute("cy", String(cy));
    dot.setAttribute("r", "1.15");
    dot.setAttribute("fill", "currentColor");
    gripSvg.appendChild(dot);
  }
  menuBtn.appendChild(gripSvg);

  gutter.append(plusBtn, menuBtn);

  const dropLine = document.createElement("div");
  dropLine.className = "xp-drop-indicator";
  dropLine.setAttribute("data-role", "editor-drop-indicator");
  dropLine.hidden = true;

  const actionMenu = document.createElement("div");
  actionMenu.className = "xp-floating-menu xp-block-menu";
  actionMenu.hidden = true;
  document.body.appendChild(actionMenu);
  container.append(gutter, dropLine);

  let activeBlock = null;
  let activePos = null;
  let hideTimer = null;
  let dragState = null;

  const closeMenu = () => {
    actionMenu.hidden = true;
  };

  const getTopBlocks = () => {
    const pm = container.querySelector(".ProseMirror");
    return pm ? [...pm.children] : [];
  };

  const resolveTopBlock = target => {
    const pm = container.querySelector(".ProseMirror");
    if (!pm || !target || !pm.contains(target)) return null;
    let node = target.nodeType === 1 ? target : target.parentElement;
    while (node && node.parentElement !== pm) {
      node = node.parentElement;
    }
    return node && node.parentElement === pm ? node : null;
  };

  const getBlockInfo = blockEl => {
    if (!blockEl) return null;
    try {
      const pos = editor.view.posAtDOM(blockEl, 0);
      const $pos = editor.state.doc.resolve(pos);
      const depth = $pos.depth >= 1 ? 1 : 0;
      const start = depth === 1 ? $pos.before(1) : pos;
      const node = editor.state.doc.nodeAt(start);
      if (!node) return null;
      return { pos: start, node, end: start + node.nodeSize };
    } catch (_) {
      return null;
    }
  };

  const showAt = blockEl => {
    if (!editor.isEditable || !blockEl || dragState) return;
    if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; }
    const info = getBlockInfo(blockEl);
    if (!info) return;
    activeBlock = blockEl;
    activePos = info.pos;
    const cRect = container.getBoundingClientRect();
    const bRect = blockEl.getBoundingClientRect();
    gutter.style.top = `${bRect.top - cRect.top + 3}px`;
    gutter.hidden = false;
  };

  const scheduleHide = () => {
    if (dragState) return;
    if (hideTimer) clearTimeout(hideTimer);
    hideTimer = setTimeout(() => {
      if (actionMenu.hidden && !dragState) gutter.hidden = true;
    }, 180);
  };

  const onMouseMove = ev => {
    if (!editor.isEditable) { gutter.hidden = true; return; }
    if (dragState) return;
    if (gutter.contains(ev.target)) {
      if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; }
      return;
    }
    const blk = resolveTopBlock(ev.target);
    if (blk) showAt(blk);
    else scheduleHide();
  };

  plusBtn.addEventListener("mousedown", ev => {
    ev.preventDefault();
    closeMenu();
    const info = getBlockInfo(activeBlock);
    if (!info) return;
    editor.chain().focus().insertContentAt(info.end, { type: "paragraph", content: [{ type: "text", text: "/" }] }).run();
  });

  const moveBlock = dir => {
    const { doc } = editor.state;
    const blocks = [];
    doc.forEach((child, offset) => blocks.push({ node: child, pos: offset, size: child.nodeSize }));
    const idx = blocks.findIndex(b => b.pos === activePos);
    if (idx === -1) return;
    const targetIdx = idx + dir;
    if (targetIdx < 0 || targetIdx >= blocks.length) return;
    const cur = blocks[idx];
    const other = blocks[targetIdx];
    const tr = editor.state.tr;
    if (dir < 0) {
      tr.delete(cur.pos, cur.pos + cur.size);
      tr.insert(other.pos, cur.node);
    } else {
      tr.insert(other.pos + other.size, cur.node);
      tr.delete(cur.pos, cur.pos + cur.size);
    }
    editor.view.dispatch(tr);
    editor.commands.focus();
  };

  const openBlockMenu = () => {
    const info = getBlockInfo(activeBlock);
    if (!info) return;
    activePos = info.pos;
    actionMenu.replaceChildren();
    const actions = [
      { label: getLabel("block_move_up", "Move up"), run: () => moveBlock(-1) },
      { label: getLabel("block_move_down", "Move down"), run: () => moveBlock(1) },
      {
        label: getLabel("block_duplicate", "Duplicate"),
        run: () => {
          const cur = getBlockInfo(activeBlock);
          if (!cur) return;
          const tr = editor.state.tr.insert(cur.end, cur.node.copy(cur.node.content));
          editor.view.dispatch(tr);
        },
      },
      {
        label: getLabel("block_delete", "Delete"),
        danger: true,
        run: () => {
          const cur = getBlockInfo(activeBlock);
          if (!cur) return;
          const tr = editor.state.tr.delete(cur.pos, cur.end);
          editor.view.dispatch(tr);
        },
      },
    ];
    for (const act of actions) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "xp-menu-item" + (act.danger ? " is-danger" : "");
      btn.textContent = act.label;
      btn.addEventListener("mousedown", e => {
        e.preventDefault();
        closeMenu();
        act.run();
      });
      actionMenu.appendChild(btn);
    }
    const r = menuBtn.getBoundingClientRect();
    actionMenu.style.left = `${Math.max(12, r.left)}px`;
    actionMenu.style.top = `${r.bottom + 4}px`;
    actionMenu.hidden = false;
  };

  // 计算拖拽时的目标落点（按指针 Y 坐标匹配最近的块上沿或下沿）
  const computeDropTarget = clientY => {
    const blocks = getTopBlocks();
    if (!blocks.length) return null;
    let best = null;
    for (let i = 0; i < blocks.length; i++) {
      const rect = blocks[i].getBoundingClientRect();
      const mid = rect.top + rect.height / 2;
      if (clientY < mid) {
        best = { blockEl: blocks[i], placement: "before", lineY: rect.top };
        break;
      }
      best = { blockEl: blocks[i], placement: "after", lineY: rect.bottom };
    }
    return best;
  };

  const applyDragDrop = (srcInfo, target) => {
    if (!srcInfo || !target) return;
    const dstInfo = getBlockInfo(target.blockEl);
    if (!dstInfo || dstInfo.pos === srcInfo.pos) return;
    const rawInsertPos = target.placement === "before" ? dstInfo.pos : dstInfo.end;
    if (rawInsertPos === srcInfo.pos || rawInsertPos === srcInfo.end) return;

    const tr = editor.state.tr;
    if (rawInsertPos < srcInfo.pos) {
      tr.delete(srcInfo.pos, srcInfo.end);
      tr.insert(rawInsertPos, srcInfo.node);
    } else {
      tr.insert(rawInsertPos, srcInfo.node);
      tr.delete(srcInfo.pos, srcInfo.end);
    }
    editor.view.dispatch(tr);
    editor.commands.focus();
  };

  const onPointerMove = ev => {
    if (!dragState) return;
    const dy = Math.abs(ev.clientY - dragState.startY);
    const dx = Math.abs(ev.clientX - dragState.startX);
    if (!dragState.dragging && Math.hypot(dx, dy) >= 5) {
      dragState.dragging = true;
      closeMenu();
      dragState.sourceEl.classList.add("is-dragging-block");
      document.body.classList.add("xp-is-dragging");
    }
    if (!dragState.dragging) return;
    const target = computeDropTarget(ev.clientY);
    dragState.target = target;
    if (target) {
      const cRect = container.getBoundingClientRect();
      dropLine.style.top = `${target.lineY - cRect.top}px`;
      dropLine.hidden = false;
    } else {
      dropLine.hidden = true;
    }
  };

  const finishDrag = () => {
    if (!dragState) return;
    const state = dragState;
    dragState = null;
    window.removeEventListener("pointermove", onPointerMove);
    window.removeEventListener("pointerup", finishDrag);
    window.removeEventListener("pointercancel", finishDrag);
    state.sourceEl.classList.remove("is-dragging-block");
    document.body.classList.remove("xp-is-dragging");
    dropLine.hidden = true;

    if (state.dragging) {
      applyDragDrop(state.sourceInfo, state.target);
    } else {
      openBlockMenu();
    }
  };

  menuBtn.addEventListener("pointerdown", ev => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    const info = getBlockInfo(activeBlock);
    if (!info) return;
    dragState = {
      startX: ev.clientX,
      startY: ev.clientY,
      dragging: false,
      sourceEl: activeBlock,
      sourceInfo: info,
      target: null,
    };
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", finishDrag);
    window.addEventListener("pointercancel", finishDrag);
  });

  const onDocMouseDown = ev => {
    if (!actionMenu.hidden && !actionMenu.contains(ev.target) && !menuBtn.contains(ev.target)) {
      closeMenu();
    }
  };

  container.addEventListener("mousemove", onMouseMove);
  container.addEventListener("mouseleave", scheduleHide);
  document.addEventListener("mousedown", onDocMouseDown);

  return {
    destroy() {
      if (hideTimer) clearTimeout(hideTimer);
      if (dragState) {
        dragState.sourceEl.classList.remove("is-dragging-block");
        document.body.classList.remove("xp-is-dragging");
        window.removeEventListener("pointermove", onPointerMove);
        window.removeEventListener("pointerup", finishDrag);
        window.removeEventListener("pointercancel", finishDrag);
        dragState = null;
      }
      container.removeEventListener("mousemove", onMouseMove);
      container.removeEventListener("mouseleave", scheduleHide);
      document.removeEventListener("mousedown", onDocMouseDown);
      gutter.remove();
      dropLine.remove();
      actionMenu.remove();
    },
  };
}
