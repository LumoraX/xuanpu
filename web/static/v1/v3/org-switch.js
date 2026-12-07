// 第三版顶栏显式「我 / 组织」身份切换器、常驻组织身份横幅与当前标签页 sessionStorage 组织态（U1）。
// 铁律：
//   1. 新标签页未操作切换器时默认落在「我」（sessionStorage 按标签页隔离，不自动跟随别的标签页）；
//   2. 第三版关着（me 无 kind）或普通成员（managed_organizations 为空）时绝不改动顶栏 DOM；
//   3. 切到组织后自动通过 X-Xuanpu-Owner 头走组织作用域，顶栏下方常驻不可关闭的组织身份横幅，输入框占位符同步切换。
(function (root) {
  "use strict";
  const XV1 = root.XV1 = root.XV1 || {};
  XV1.v3 = XV1.v3 || {};
  const STORAGE_KEY = "xv1.active_org";
  const OWNER_HEADER = "X-Xuanpu-Owner";
  const memoryOrg = new WeakMap();
  const selfNames = new WeakMap();

  /** 服务端是否启用了第三版（GET /v2/me 返回了 kind 字段）。 */
  function isV3(me) {
    return Boolean(me && typeof me.kind === "string");
  }

  /** 读取当前标签页选中的组织 owner_id；未切在组织下返回 null。 */
  function getActive(win) {
    const w = win || root;
    try {
      const value = w.sessionStorage && w.sessionStorage.getItem(STORAGE_KEY);
      if (typeof value === "string" && value.trim()) return value.trim();
    } catch (err) {
      root.console.warn("xv1: sessionStorage unavailable for active org", err);
    }
    return memoryOrg.get(w) || null;
  }

  /** 设置或清除当前标签页选中的组织 owner_id。 */
  function setActive(win, orgOwnerId) {
    const w = win || root;
    const clean = typeof orgOwnerId === "string" && orgOwnerId.trim() ? orgOwnerId.trim() : null;
    if (clean) memoryOrg.set(w, clean);
    else memoryOrg.delete(w);
    try {
      if (w.sessionStorage) {
        if (clean) w.sessionStorage.setItem(STORAGE_KEY, clean);
        else w.sessionStorage.removeItem(STORAGE_KEY);
      }
    } catch (err) {
      root.console.warn("xv1: could not persist active org in sessionStorage", err);
    }
    return clean;
  }

  /** 请求附加头：切在组织下时附 X-Xuanpu-Owner，否则返回 null。 */
  function headers(win) {
    const active = getActive(win);
    if (!active) return null;
    const out = {};
    out[OWNER_HEADER] = active;
    return out;
  }

  /** 建元素帮手。 */
  function el(doc, tag, className, text) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  /** 同步输入框占位符：组织视角提示跟组织管家说话，个人视角还原。 */
  function syncComposer(doc, me) {
    if (!doc) return;
    const input = doc.querySelector('#xv1-composer [data-role="composer-input"]');
    if (!input) return;
    const t = XV1.i18n.t;
    if (isV3(me) && me.kind === "organization") {
      input.setAttribute("placeholder", t("v3_composer_org_placeholder", { name: String(me.display_name || "") }));
    } else if (isV3(me)) {
      input.setAttribute("placeholder", t("composer_placeholder"));
    }
  }

  /** 清除组织横幅与根节点标记。 */
  function clearBanner(doc) {
    const app = doc.getElementById("xv1-app");
    if (app) app.removeAttribute("data-owner-kind");
    const old = doc.querySelector('[data-role="org-banner"]');
    if (old) old.remove();
  }

  /** 渲染或移除常驻组织身份横幅。 */
  function syncBanner(env, me, onSwitch) {
    const doc = env.document;
    clearBanner(doc);
    if (!isV3(me) || me.kind !== "organization") return;
    const app = doc.getElementById("xv1-app");
    const topbar = doc.getElementById("xv1-topbar");
    if (!app || !topbar) return;
    app.setAttribute("data-owner-kind", "organization");
    const t = XV1.i18n.t;
    const banner = el(doc, "div", "xv1-org-banner");
    banner.setAttribute("role", "status");
    banner.setAttribute("data-role", "org-banner");
    banner.setAttribute("data-org-id", String(me.owner_id || ""));
    const msg = el(doc, "p", "xv1-org-banner-text", t("v3_org_banner", { name: String(me.display_name || "") }));
    const back = el(doc, "button", "xv1-button xv1-button--quiet", t("v3_org_switch_back"));
    back.type = "button";
    back.setAttribute("data-action", "switch-self");
    back.addEventListener("click", () => {
      setActive(env.win, null);
      if (typeof onSwitch === "function") onSwitch();
    });
    banner.append(msg, back);
    if (topbar.nextSibling) app.insertBefore(banner, topbar.nextSibling);
    else app.appendChild(banner);
  }

  /** 在顶栏绘制显式「我 / 组织」切换器；仅管理员或当前在组织视角下才出现。 */
  function sync(env, me, onSwitch) {
    const doc = env.document;
    const w = env.win || root;
    const oldSwitcher = doc.querySelector('#xv1-topbar [data-role="org-switcher"]');
    if (oldSwitcher) oldSwitcher.remove();
    if (!isV3(me)) {
      clearBanner(doc);
      return;
    }
    if (me.kind === "person" && me.display_name) selfNames.set(w, String(me.display_name));
    const orgs = Array.isArray(me.managed_organizations) ? me.managed_organizations : [];
    const inOrg = me.kind === "organization";
    if (!inOrg && orgs.length === 0) {
      clearBanner(doc);
      syncComposer(doc, me);
      return;
    }
    const topbar = doc.getElementById("xv1-topbar");
    if (topbar) {
      const t = XV1.i18n.t;
      const wrap = el(doc, "label", "xv1-org-switch");
      wrap.setAttribute("data-role", "org-switcher");
      const select = el(doc, "select", "xv1-org-select");
      select.setAttribute("data-role", "org-select");
      select.setAttribute("aria-label", t("v3_org_switch_label"));
      const knownName = selfNames.get(w);
      const selfLabel = knownName ? t("v3_org_self_option", { name: knownName }) : t("v3_org_self_plain");
      const selfOpt = el(doc, "option", null, selfLabel);
      selfOpt.value = "";
      select.appendChild(selfOpt);
      const seen = new Set();
      for (const org of orgs) {
        if (!org || !org.org_owner_id || seen.has(org.org_owner_id)) continue;
        seen.add(org.org_owner_id);
        const opt = el(doc, "option", null, t("v3_org_admin_option", { name: String(org.display_name || org.org_owner_id) }));
        opt.value = String(org.org_owner_id);
        select.appendChild(opt);
      }
      if (inOrg && me.owner_id && !seen.has(me.owner_id)) {
        const currentOpt = el(doc, "option", null, t("v3_org_admin_option", { name: String(me.display_name || me.owner_id) }));
        currentOpt.value = String(me.owner_id);
        select.appendChild(currentOpt);
      }
      select.value = inOrg ? String(me.owner_id || "") : "";
      select.addEventListener("change", () => {
        setActive(w, select.value || null);
        if (typeof onSwitch === "function") onSwitch();
      });
      wrap.appendChild(select);
      const nav = topbar.querySelector("nav");
      if (nav) topbar.insertBefore(wrap, nav);
      else topbar.appendChild(wrap);
    }
    syncBanner(env, me, onSwitch);
    syncComposer(doc, me);
  }

  XV1.v3.isV3 = isV3;
  XV1.v3.orgSwitch = { STORAGE_KEY, OWNER_HEADER, isV3, getActive, setActive, headers, sync, syncComposer, clearBanner };
})(globalThis);
