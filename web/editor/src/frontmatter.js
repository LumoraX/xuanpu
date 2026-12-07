/** YAML Frontmatter 拆分、序列化与还原：支持在属性面板原位增删改并无损写回 Markdown。 */

const FM_KEY_RE = /^([A-Za-z0-9_\u00C0-\u024F\u4e00-\u9fff.-]+)\s*:\s*(.*)$/;

/** 将 Markdown 拆分为原始 Frontmatter 头、解析后的属性数组、以及正文。 */
export function splitFrontmatter(text) {
  const src = String(text || "");
  const lines = src.split(/\r?\n/);
  if (lines.length < 3 || lines[0].trim() !== "---") {
    return { rawHeader: "", properties: [], body: src };
  }
  let closeIdx = -1;
  for (let i = 1; i < lines.length; i++) {
    const trimmed = lines[i].trim();
    if (trimmed === "---" || trimmed === "...") {
      closeIdx = i;
      break;
    }
  }
  if (closeIdx <= 1) return { rawHeader: "", properties: [], body: src };

  const props = [];
  for (let i = 1; i < closeIdx; i++) {
    const raw = lines[i];
    const trimmed = raw.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    if (/^\s*-\s+(.+)$/.test(raw) && props.length > 0) {
      const item = raw.replace(/^\s*-\s+/, "").trim().replace(/^["']|["']$/g, "");
      const prev = props[props.length - 1];
      prev.value = prev.value ? `${prev.value}, ${item}` : item;
      continue;
    }
    const m = FM_KEY_RE.exec(trimmed);
    if (!m) return { rawHeader: "", properties: [], body: src };
    let val = m[2].trim();
    if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
      val = val.slice(1, -1);
    } else if (val.startsWith("[") && val.endsWith("]")) {
      val = val.slice(1, -1).split(",").map(s => s.trim().replace(/^["']|["']$/g, "")).filter(Boolean).join(", ");
    }
    props.push({ key: m[1], value: val });
  }
  if (!props.length) return { rawHeader: "", properties: [], body: src };

  const rawHeader = lines.slice(0, closeIdx + 1).join("\n");
  const body = lines.slice(closeIdx + 1).join("\n").replace(/^\r?\n/, "");
  return { rawHeader, properties: props, body };
}

/** 将单个 YAML 标量安全格式化。 */
function formatYamlValue(key, rawValue) {
  const val = String(rawValue ?? "").trim();
  if (!val) return '""';
  if (/^tags$/i.test(key) && val.includes(",")) {
    const items = val.split(",").map(s => s.trim()).filter(Boolean).map(item =>
      /[:#[\]{},"'\n]/.test(item) ? JSON.stringify(item) : item
    );
    return `[${items.join(", ")}]`;
  }
  if (/[:#[\]{},"'\n]|^\s|\s$/.test(val) || /^(true|false|null|yes|no)$/i.test(val)) {
    return JSON.stringify(val);
  }
  return val;
}

/** 将属性数组序列化为规范 YAML Frontmatter 块（空数组返回空串）。 */
export function serializeFrontmatter(properties) {
  const clean = (properties || [])
    .map(p => ({ key: String(p.key || "").trim().replace(/[:\s]/g, "_"), value: String(p.value ?? "") }))
    .filter(p => p.key.length > 0);
  if (!clean.length) return "";
  const lines = ["---"];
  for (const prop of clean) {
    lines.push(`${prop.key}: ${formatYamlValue(prop.key, prop.value)}`);
  }
  lines.push("---");
  return lines.join("\n");
}

/** 将保存后的正文与原有 Frontmatter 头重新拼接。 */
export function joinFrontmatter(rawHeader, body) {
  const cleanBody = String(body || "");
  if (!rawHeader) return cleanBody;
  return `${rawHeader}\n\n${cleanBody}`;
}
