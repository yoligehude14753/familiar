// 干什么：use_figma 共用辅助函数（字体、颜色、auto layout 帧、文字、进度条、清空帧、克隆顶部栏）
// 怎么跑：由 build.sh 拼到各画面脚本前面，整段作为 use_figma 的 code 执行
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag 的 `2 Android` 页（1:3）与 A1 聊天（45:2）
const page = await figma.getNodeByIdAsync("1:3");
await figma.setCurrentPageAsync(page);
const av = await figma.listAvailableFontsAsync();
const FAM = av.some(f => f.fontName.family === "Noto Sans SC") ? "Noto Sans SC" : "Inter";
async function font(style) {
  const f = av.find(x => x.fontName.family === FAM && x.fontName.style === style) || av.find(x => x.fontName.family === FAM);
  await figma.loadFontAsync(f.fontName);
  return f.fontName;
}
const R = await font("Regular"), MD = await font("Medium"), BD = await font("Bold");
const rgb = h => { const n = parseInt(h.slice(1), 16); return { r: ((n >> 16) & 255) / 255, g: ((n >> 8) & 255) / 255, b: (n & 255) / 255 }; };
const solid = (h, o = 1) => ({ type: "SOLID", color: rgb(h), opacity: o });
const grad = (a = "#0860F0", b = "#4C4EE8") => ({ type: "GRADIENT_LINEAR", gradientTransform: [[1, 0, 0], [0, 1, 0]], gradientStops: [{ position: 0, color: { ...rgb(a), a: 1 } }, { position: 1, color: { ...rgb(b), a: 1 } }] });
const GREY = "#6B6E73", INK = "#111112";

// auto layout 容器；放进 auto layout 父节点后可 fillW()
function AL(parent, name, dir, o = {}) {
  const f = figma.createFrame();
  f.name = name; f.layoutMode = dir; f.itemSpacing = o.gap ?? 0;
  const p = o.pad ?? [0, 0, 0, 0];
  f.paddingTop = p[0]; f.paddingRight = p[1]; f.paddingBottom = p[2]; f.paddingLeft = p[3];
  f.fills = o.fill ? [o.fill] : [];
  if (o.r) { f.cornerRadius = o.r; f.cornerSmoothing = 0.6; }
  if (o.stroke) { f.strokes = [solid(o.stroke)]; f.strokeWeight = 1; f.strokeAlign = "INSIDE"; }
  f.primaryAxisAlignItems = o.align ?? "MIN";
  f.counterAxisAlignItems = o.cross ?? "MIN";
  f.clipsContent = false;
  parent.appendChild(f);
  f.primaryAxisSizingMode = "AUTO"; f.counterAxisSizingMode = "AUTO";
  return f;
}
const fillW = n => { n.layoutSizingHorizontal = "FILL"; return n; };
// 固定尺寸、内容居中的盒子（按钮、圆钮）
function box(parent, name, w, h, fill, r) {
  const f = AL(parent, name, "HORIZONTAL", { fill, r, align: "CENTER", cross: "CENTER" });
  f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(w, h);
  return f;
}
function T(parent, s, size, color = INK, fnt = R, o = {}) {
  const t = figma.createText();
  t.fontName = fnt; t.fontSize = size; t.characters = s;
  t.fills = [solid(color, o.op ?? 1)];
  t.lineHeight = { unit: "PERCENT", value: o.lh ?? 140 };
  t.textAlignHorizontal = o.align ?? "LEFT";
  parent.appendChild(t);
  if (o.fill) { t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT"; }
  else if (o.w) { t.textAutoResize = "HEIGHT"; t.resize(o.w, t.height); }
  else t.textAutoResize = "WIDTH_AND_HEIGHT";
  if (o.maxLines) { t.textTruncation = "ENDING"; t.maxLines = o.maxLines; } // 先设截断再设 maxLines，否则 maxLines 回读为 1
  return t;
}
function chip(parent, s, bg, fg) {
  const c = AL(parent, "胶囊 " + s, "HORIZONTAL", { pad: [3, 9, 3, 9], fill: solid(bg), r: 12, cross: "CENTER" });
  T(c, s, 12.5, fg, MD);
  return c;
}
function dot(parent, color, d = 10) {
  const e = figma.createEllipse(); e.name = "状态点"; e.resize(d, d); e.fills = [solid(color)]; parent.appendChild(e); return e;
}
// 固定宽度进度条：灰轨 + 按比例的实色/渐变条
function bar(parent, w, pct, paint, h = 6) {
  const tr = figma.createFrame(); tr.name = "进度条"; tr.resize(w, h); tr.cornerRadius = h / 2; tr.fills = [solid("#ECEDEF")]; tr.clipsContent = true;
  parent.appendChild(tr);
  const r = figma.createRectangle(); r.name = "进度"; r.resize(Math.max(2, w * pct), h); r.cornerRadius = h / 2; r.fills = [paint];
  tr.appendChild(r); r.x = 0; r.y = 0;
  return tr;
}
function spacer(parent, dir = "H") {
  const s = figma.createFrame(); s.name = "间隔"; s.fills = []; s.resize(1, 1); parent.appendChild(s);
  if (dir === "H") s.layoutSizingHorizontal = "FILL"; else s.layoutSizingVertical = "FILL";
  return s;
}
function svg(parent, markup, name) { const n = figma.createNodeFromSvg(markup); n.name = name; parent.appendChild(n); return n; }

// 清空画面帧，只保留底栏实例；返回 { root, barInst }
async function resetScreen(id) {
  const root = await figma.getNodeByIdAsync(id);
  let barInst = null;
  for (const c of [...root.children]) {
    if (c.type === "INSTANCE" && !barInst) { barInst = c; continue; }
    c.remove();
  }
  const a1 = await figma.getNodeByIdAsync("45:2");
  root.fills = JSON.parse(JSON.stringify(a1.fills));
  root.clipsContent = true;
  return { root, barInst, a1 };
}
// 从 A1 克隆状态栏和顶部栏（不要左上菜单钮）
function cloneHeader(root, a1) {
  const rb = a1.absoluteBoundingBox;
  const clones = [];
  for (const c of a1.children) {
    if (c.type === "INSTANCE") continue;
    if (c.y + c.height > 106) continue;
    const k = c.clone(); root.appendChild(k); k.x = c.x; k.y = c.y; clones.push(k);
  }
  // 删菜单钮：位于左侧 56px 以内、y≥20 的节点
  const all = [...clones];
  for (const k of clones) if ("findAll" in k) all.push(...k.findAll(() => true));
  const kb = root.absoluteBoundingBox;
  for (const n of all) {
    if (n.removed) continue;
    const b = n.absoluteBoundingBox; if (!b) continue;
    if (b.x - kb.x + b.width <= 58 && b.y - kb.y >= 20 && b.width >= 20) n.remove();
  }
  return clones.filter(k => !k.removed).length;
}
function pageTitle(root, s) { const t = T(root, s, 34, INK, R, { lh: 120 }); t.x = 18; t.y = 112; return t; }
function content(root, y) {
  const c = AL(root, "内容", "VERTICAL", { gap: 10 });
  c.counterAxisSizingMode = "FIXED"; c.resize(388, 10); c.primaryAxisSizingMode = "AUTO";
  c.x = 12; c.y = y; return c;
}
function card(parent, name, o = {}) {
  const c = AL(parent, name, "VERTICAL", { gap: o.gap ?? 8, pad: o.pad ?? [16, 16, 16, 16], fill: solid("#FFFFFF"), r: o.r ?? 22, stroke: o.stroke === false ? null : "#E3E5E8" });
  fillW(c); return c;
}
function finish(root, barInst) { if (barInst) { root.appendChild(barInst); barInst.x = 0; barInst.y = 827; } }
// 干什么：设置页图标（Lucide 1.64.0，ISC；24 网格）内层 SVG；由 settings-icons-gen.py 生成，不要手改
// 怎么跑：被 settings-common.js 里的 ico() 引用；settings-run.sh 拼在 lib.js 之后
// 需要：无
const ICON_SVG = {
  "chev": '<path d="m9 18 6-6-6-6" />',
  "back": '<path d="m15 18-6-6 6-6" />',
  "plus": '<path d="M5 12h14" /> <path d="M12 5v14" />',
  "close": '<path d="M18 6 6 18" /> <path d="m6 6 12 12" />',
  "check": '<path d="M20 6 9 17l-5-5" />',
  "search": '<path d="m21 21-4.34-4.34" /> <circle cx="11" cy="11" r="8" />',
  "bell": '<path d="M10.268 21a2 2 0 0 0 3.464 0" /> <path d="M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326" />',
  "palette": '<path d="M12 22a1 1 0 0 1 0-20 10 9 0 0 1 10 9 5 5 0 0 1-5 5h-2.25a1.75 1.75 0 0 0-1.4 2.8l.3.4a1.75 1.75 0 0 1-1.4 2.8z" /> <circle cx="13.5" cy="6.5" r=".5" fill="currentColor" /> <circle cx="17.5" cy="10.5" r=".5" fill="currentColor" /> <circle cx="6.5" cy="12.5" r=".5" fill="currentColor" /> <circle cx="8.5" cy="7.5" r=".5" fill="currentColor" />',
  "lock": '<rect width="18" height="11" x="3" y="11" rx="2" ry="2" /> <path d="M7 11V7a5 5 0 0 1 10 0v4" />',
  "info": '<circle cx="12" cy="12" r="10" /> <path d="M12 16v-4" /> <path d="M12 8h.01" />',
  "grid": '<rect width="7" height="7" x="3" y="3" rx="1" /> <rect width="7" height="7" x="14" y="3" rx="1" /> <rect width="7" height="7" x="14" y="14" rx="1" /> <rect width="7" height="7" x="3" y="14" rx="1" />',
  "settings": '<path d="M9.671 4.136a2.34 2.34 0 0 1 4.659 0 2.34 2.34 0 0 0 3.319 1.915 2.34 2.34 0 0 1 2.33 4.033 2.34 2.34 0 0 0 0 3.831 2.34 2.34 0 0 1-2.33 4.033 2.34 2.34 0 0 0-3.319 1.915 2.34 2.34 0 0 1-4.659 0 2.34 2.34 0 0 0-3.32-1.915 2.34 2.34 0 0 1-2.33-4.033 2.34 2.34 0 0 0 0-3.831A2.34 2.34 0 0 1 6.35 6.051a2.34 2.34 0 0 0 3.319-1.915" /> <circle cx="12" cy="12" r="3" />',
  "edit": '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z" /> <path d="m15 5 4 4" />',
  "ext": '<path d="M15 3h6v6" /> <path d="M10 14 21 3" /> <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" />',
  "trash": '<path d="M10 11v6" /> <path d="M14 11v6" /> <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6" /> <path d="M3 6h18" /> <path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />',
  "refresh": '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8" /> <path d="M21 3v5h-5" /> <path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16" /> <path d="M8 16H3v5" />',
  "clock": '<circle cx="12" cy="12" r="10" /> <path d="M12 6v6l4 2" />',
  "eye": '<path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0" /> <circle cx="12" cy="12" r="3" />',
  "warn": '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3" /> <path d="M12 9v4" /> <path d="M12 17h.01" />',
  "chat": '<path d="M2.992 16.342a2 2 0 0 1 .094 1.167l-1.065 3.29a1 1 0 0 0 1.236 1.168l3.413-.998a2 2 0 0 1 1.099.092 10 10 0 1 0-4.777-4.719" />',
  "copy": '<rect width="14" height="14" x="8" y="8" rx="2" ry="2" /> <path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2" />',
  "image": '<rect width="18" height="18" x="3" y="3" rx="2" ry="2" /> <circle cx="9" cy="9" r="2" /> <path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21" />',
  "file": '<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z" /> <path d="M14 2v5a1 1 0 0 0 1 1h5" /> <path d="M10 9H8" /> <path d="M16 13H8" /> <path d="M16 17H8" />',
  "globe": '<circle cx="12" cy="12" r="10" /> <path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20" /> <path d="M2 12h20" />',
  "laptop": '<path d="M18 5a2 2 0 0 1 2 2v8.526a2 2 0 0 0 .212.897l1.068 2.127a1 1 0 0 1-.9 1.45H3.62a1 1 0 0 1-.9-1.45l1.068-2.127A2 2 0 0 0 4 15.526V7a2 2 0 0 1 2-2z" /> <path d="M20.054 15.987H3.946" />',
  "mic": '<path d="M12 19v3" /> <path d="M19 10v2a7 7 0 0 1-14 0v-2" /> <rect x="9" y="2" width="6" height="13" rx="3" />',
  "shield": '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z" />',
  "assistant": '<path d="M12 8V4H8" /> <rect width="16" height="12" x="4" y="8" rx="2" /> <path d="M2 14h2" /> <path d="M20 14h2" /> <path d="M15 13v2" /> <path d="M9 13v2" />',
  "letter": '<path d="m22 7-8.991 5.727a2 2 0 0 1-2.009 0L2 7" /> <rect x="2" y="4" width="20" height="16" rx="2" />',
  "calendar": '<path d="M8 2v3" /> <path d="M16 2v3" /> <rect x="3" y="3" width="18" height="18" rx="2" /> <path d="M3 9h18" />',
  "expand": '<path d="m6 9 6 6 6-6" />',
  "search-icon": '<path d="m21 21-4.34-4.34" /> <circle cx="11" cy="11" r="8" />',
  "hand": '<path d="M18 11V6a2 2 0 0 0-2-2a2 2 0 0 0-2 2" /> <path d="M14 10V4a2 2 0 0 0-2-2a2 2 0 0 0-2 2v2" /> <path d="M10 10.5V6a2 2 0 0 0-2-2a2 2 0 0 0-2 2v8" /> <path d="M18 8a2 2 0 1 1 4 0v6a8 8 0 0 1-8 8h-2c-2.8 0-4.5-.86-5.99-2.34l-3.6-3.6a2 2 0 0 1 2.83-2.82L7 15" />',
  "key": '<path d="M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z" /> <circle cx="16.5" cy="7.5" r=".5" fill="currentColor" />',
  "server": '<rect width="20" height="8" x="2" y="2" rx="2" ry="2" /> <rect width="20" height="8" x="2" y="14" rx="2" ry="2" /> <line x1="6" x2="6.01" y1="6" y2="6" /> <line x1="6" x2="6.01" y1="18" y2="18" />',
  "cpu": '<path d="M12 20v2" /> <path d="M12 2v2" /> <path d="M17 20v2" /> <path d="M17 2v2" /> <path d="M2 12h2" /> <path d="M2 17h2" /> <path d="M2 7h2" /> <path d="M20 12h2" /> <path d="M20 17h2" /> <path d="M20 7h2" /> <path d="M7 20v2" /> <path d="M7 2v2" /> <rect x="4" y="4" width="16" height="16" rx="2" /> <rect x="8" y="8" width="8" height="8" rx="1" />',
  "phone": '<rect width="14" height="20" x="5" y="2" rx="2" ry="2" /> <path d="M12 18h.01" />',
  "user": '<path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2" /> <circle cx="12" cy="7" r="4" />',
  "logout": '<path d="m16 17 5-5-5-5" /> <path d="M21 12H9" /> <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />',
  "download": '<path d="M12 15V3" /> <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /> <path d="m7 10 5 5 5-5" />',
  "upload": '<path d="M12 3v12" /> <path d="m17 8-5-5-5 5" /> <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />',
  "voice": '<path d="M2 10v3" /> <path d="M6 6v11" /> <path d="M10 3v18" /> <path d="M14 8v7" /> <path d="M18 5v13" /> <path d="M22 10v3" />',
  "applock": '<circle cx="12" cy="16" r="1" /> <rect x="3" y="10" width="18" height="12" rx="2" /> <path d="M7 10V7a5 5 0 0 1 10 0v3" />',
  "defassist": '<path d="M18 8V6a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h8" /> <path d="M10 19v-3.96 3.15" /> <path d="M7 19h5" /> <rect width="6" height="10" x="16" y="12" rx="2" />',
  "data": '<ellipse cx="12" cy="5" rx="9" ry="3" /> <path d="M3 5V19A9 3 0 0 0 21 19V5" /> <path d="M3 12A9 3 0 0 0 21 12" />',
  "report": '<path d="M22 17a2 2 0 0 1-2 2H6.828a2 2 0 0 0-1.414.586l-2.202 2.202A.71.71 0 0 1 2 21.286V5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2z" /> <path d="M12 15h.01" /> <path d="M12 7v4" />',
  "terminal": '<path d="M12 19h8" /> <path d="m4 17 6-6-6-6" />',
  "swap": '<path d="m16 3 4 4-4 4" /> <path d="M20 7H4" /> <path d="m8 21-4-4 4-4" /> <path d="M4 17h16" />',
  "circle-check": '<circle cx="12" cy="12" r="10" /> <path d="m16 9-5.5 5.5L8 12" />',
  "circle": '<circle cx="12" cy="12" r="10" />',
  "loader": '<path d="M21 12a9 9 0 1 1-6.219-8.56" />',
  "camera": '<path d="M13.997 4a2 2 0 0 1 1.76 1.05l.486.9A2 2 0 0 0 18.003 7H20a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2h1.997a2 2 0 0 0 1.759-1.048l.489-.904A2 2 0 0 1 10.004 4z" /> <circle cx="12" cy="13" r="3" />',
  "fingerprint": '<path d="M12 10a2 2 0 0 0-2 2c0 1.02-.1 2.51-.26 4" /> <path d="M14 13.12c0 2.38 0 6.38-1 8.88" /> <path d="M17.29 21.02c.12-.6.43-2.3.5-3.02" /> <path d="M2 12a10 10 0 0 1 18-6" /> <path d="M2 16h.01" /> <path d="M21.8 16c.2-2 .131-5.354 0-6" /> <path d="M5 19.5C5.5 18 6 15 6 12a6 6 0 0 1 .34-2" /> <path d="M8.65 22c.21-.66.45-1.32.57-2" /> <path d="M9 6.8a6 6 0 0 1 9 5.2v2" />',
  "help": '<circle cx="12" cy="12" r="10" /> <path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" /> <path d="M12 17h.01" />',
};
// 干什么：设置页原型共用：颜色/尺寸 token、type-* 文字、图标、页头、分组卡、行（图标+名称+值+箭头/开关/单选）、按钮、输入框、弹窗、底部弹层、区块与标注
// 怎么跑：不单独执行；settings-run.sh 按 lib.js → settings-icons.js → settings-common.js → settings-<画面>.js 拼接
// 需要：本地 text styles type-*；规格 ~/Documents/pam-muse-ref/specs/settings-re/figma-brief.md
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
const FS = { "type-page-title": 22, "type-section": 13, "type-card-title": 15, "type-body": 14, "type-caption": 12 };
// 颜色：Android 取 ui/Theme.kt Muse 浅色（与 settings-connectors 同一套），macOS 取 web/src/styles.css
const TK = {
  android: { page: "#FAFAFA", card: "#FFFFFF", text: "#111418", text2: "#5F646C", text3: "#80868F", line: "#E6E7EA", fill2: "#F1F2F4", fill3: "#E9EAED",
    accent: "#0860F0", danger: "#C4262E", green: "#14833B", amber: "#A25E00", btn: 44, row: 52, back: 46, W: 412, H: 915, PADX: 14 },
  mac: { page: "#FCFCFC", card: "#FFFFFF", text: "#111112", text2: "#5B5E62", text3: "#7A7C80", line: "#E6E6E6", fill2: "#F3F4F5", fill3: "#E9EAEB",
    accent: "#0064D4", danger: "#C01F37", green: "#07B123", amber: "#E2A20A", btn: 36, row: 48, back: 36, W: 1440, H: 900, PADX: 0 },
};
let P = TK.android; // 当前平台，画 mac 时改成 TK.mac
const NAMES = {}; // frame 名 → id，脚本返回
async function tx(parent, s, style, color, o = {}) {
  const t = figma.createText(); t.fontName = R; t.characters = s; t.fontSize = FS[style] || 14;
  if (ST[style]) await t.setTextStyleIdAsync(ST[style]);
  t.fills = [solid(color || P.text)]; t.textAlignHorizontal = o.align || "LEFT"; t.name = o.name || s.slice(0, 20);
  parent.appendChild(t);
  if (o.fill) { t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT"; }
  else if (o.w) { t.textAutoResize = "HEIGHT"; t.resize(o.w, t.height); }
  else t.textAutoResize = "WIDTH_AND_HEIGHT";
  if (o.lines) { t.textTruncation = "ENDING"; t.maxLines = o.lines; }
  return t;
}
// Lucide 图标，描边 1.5（brief：Lucide 1.5 描边）
function ico(parent, k, size = 22, color) {
  const n = figma.createNodeFromSvg(`<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color || P.text}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">${ICON_SVG[k]}</svg>`);
  n.name = "图标/" + k; parent.appendChild(n); return n;
}
function strokeIt(n, c) { n.strokes = [solid(c || P.line)]; n.strokeWeight = 1; n.strokeAlign = "INSIDE"; return n; }
function gap(parent, h) { const g = figma.createFrame(); g.name = "间距"; g.fills = []; g.resize(1, h); parent.appendChild(g); return g; }
function hr(parent, inset = 0) {
  const w = AL(parent, "分隔线", "HORIZONTAL", { pad: [0, 0, 0, inset] }); fillW(w);
  const d = figma.createRectangle(); d.name = "线"; d.resize(10, 1); d.fills = [solid(P.line)]; w.appendChild(d); d.layoutSizingHorizontal = "FILL"; return w;
}
// 圆形返回钮（Android 白底描边 46，mac 灰底 36）
function backBtn(parent) {
  const b = box(parent, "返回", P.back, P.back, solid(P === TK.android ? P.card : P.fill2), P.back / 2);
  if (P === TK.android) strokeIt(b);
  ico(b, "back", P.back > 40 ? 22 : 20); return b;
}
// 页头：返回钮一行 + 页面标题居左（type-page-title）+ 可选说明
async function head(col, title, o = {}) {
  if (o.back !== false) { const r = AL(col, "返回行", "HORIZONTAL", { cross: "CENTER" }); fillW(r); backBtn(r); if (o.right) { spacer(r); await o.right(r); } }
  const w = AL(col, "页面标题", "VERTICAL", { gap: 4, pad: [o.back === false ? 8 : 4, 16, 6, 16] }); fillW(w);
  await tx(w, title, "type-page-title", P.text, { fill: true, name: "标题" });
  if (o.cap) await tx(w, o.cap, "type-caption", P.text3, { fill: true, name: "说明" });
  return w;
}
async function sec(col, s) { const w = AL(col, "分区 / " + s, "HORIZONTAL", { pad: [10, 16, 0, 16] }); fillW(w); await tx(w, s, "type-section", P.text2, { fill: true }); return w; }
async function note(col, s) { const w = AL(col, "脚注", "HORIZONTAL", { pad: [0, 16, 0, 16] }); fillW(w); await tx(w, s, "type-caption", P.text3, { fill: true }); return w; }
function cardBox(parent, name, pad) {
  const c = AL(parent, "卡片 / " + name, "VERTICAL", { pad: pad || [0, 16, 0, 16], fill: solid(P.card), r: P === TK.android ? 24 : 16 }); fillW(c);
  if (P === TK.android) strokeIt(c); else c.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.05 }, offset: { x: 0, y: 2 }, radius: 10, spread: 0, visible: true, blendMode: "NORMAL" }];
  return c;
}
function toggle(parent, on) {
  const t = AL(parent, on ? "开关（开）" : "开关（关）", "HORIZONTAL", { pad: [3, 3, 3, 3], fill: solid(on ? P.accent : P.fill3), r: 13, align: on ? "MAX" : "MIN", cross: "CENTER" });
  t.primaryAxisSizingMode = "FIXED"; t.counterAxisSizingMode = "FIXED"; t.resize(44, 26);
  const k = box(t, "圆点", 20, 20, solid("#FFFFFF"), 10); k.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.15 }, offset: { x: 0, y: 1 }, radius: 2, spread: 0, visible: true, blendMode: "NORMAL" }];
  return t;
}
function radio(parent, on) {
  const r = box(parent, on ? "单选（选中）" : "单选", 22, 22, null, 11); strokeIt(r, on ? P.accent : P.text3); r.strokeWeight = on ? 2 : 1.5;
  if (on) box(r, "点", 10, 10, solid(P.accent), 5);
  return r;
}
function check(parent, on) {
  const c = box(parent, on ? "勾选（选中）" : "勾选", 20, 20, on ? solid(P.accent) : null, 5); if (!on) strokeIt(c, P.text3); else ico(c, "check", 14, "#FFFFFF");
  return c;
}
// 行：{ i 图标, t 名称, s 副标题, v 值, end: chev|toggle|on|off|radio|radio-on|ext|edit|none|<文字按钮>, tone: danger|accent, dot 状态点色 }
async function row(parent, o) {
  const r = AL(parent, "行 / " + o.t, "HORIZONTAL", { gap: 14, cross: "CENTER", pad: o.s ? [12, 0, 12, 0] : [0, 0, 0, 0] }); fillW(r);
  if (!o.s) { r.layoutSizingVertical = "FIXED"; r.resize(r.width, o.h || P.row); }
  const tc = o.tone === "danger" ? P.danger : o.tone === "accent" ? P.accent : P.text;
  if (o.i) ico(r, o.i, 22, o.tone === "danger" ? P.danger : P.text);
  if (o.lead) await o.lead(r);
  const v = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(v);
  await tx(v, o.t, "type-body", tc, { fill: true, lines: 1, name: "名称" });
  if (o.s) await tx(v, o.s, "type-caption", P.text3, { fill: true, name: "副标题" });
  if (o.dot || o.v) {
    const vr = AL(r, "值", "HORIZONTAL", { gap: 6, cross: "CENTER" });
    if (o.dot) dot(vr, o.dot, 8);
    if (o.v) await tx(vr, o.v, "type-body", o.vc || P.text3, { name: "值" });
  }
  if (o.trail) await o.trail(r);
  const e = o.end ?? "chev";
  if (e === "chev") ico(r, "chev", 18, P.text3);
  else if (e === "on" || e === "off") toggle(r, e === "on");
  else if (e === "radio" || e === "radio-on") radio(r, e === "radio-on");
  else if (e === "check" || e === "check-on") check(r, e === "check-on");
  else if (e === "ext") ico(r, "ext", 18, P.text3);
  else if (e === "edit") ico(r, "edit", 18, P.text3);
  else if (e !== "none") await tx(r, e, "type-body", P.accent, { name: "文字按钮" });
  return r;
}
// 分组卡：一张圆角卡里多行，行间分隔线
async function group(col, name, rows, o = {}) {
  const c = cardBox(col, name, o.pad);
  for (let i = 0; i < rows.length; i++) { if (i && o.lines !== false) hr(c, rows[i].i ? 36 : 0); await row(c, rows[i]); }
  return c;
}
// 按钮：kind = primary | secondary | danger | dangerSoft | text
async function btn(parent, s, kind = "primary", o = {}) {
  const fill = { primary: solid(P.text), secondary: solid(P.card), danger: solid(P.danger), dangerSoft: solid(P.danger, 0.08), text: null, disabled: solid(P.fill3) }[kind];
  const fg = { primary: "#FFFFFF", secondary: P.text, danger: "#FFFFFF", dangerSoft: P.danger, text: P.accent, disabled: P.text3 }[kind];
  const b = AL(parent, "按钮 / " + s, "HORIZONTAL", { pad: [0, 18, 0, 18], fill, r: P.btn / 2, align: "CENTER", cross: "CENTER", gap: 6 });
  if (kind === "secondary") strokeIt(b);
  b.counterAxisSizingMode = "FIXED"; b.resize(b.width, o.h || P.btn);
  if (o.i) ico(b, o.i, 18, fg);
  await tx(b, s, "type-body", fg, { name: "文字" });
  if (o.fill) fillW(b);
  return b;
}
// 输入框：标签在上，框内占位或值；o.right 右侧附加文字，o.multi 多行高度
async function input(col, label, val, o = {}) {
  const w = AL(col, "输入 / " + (label || val).slice(0, 12), "VERTICAL", { gap: 6 }); fillW(w);
  if (label) await tx(w, label, "type-caption", P.text2, { name: "标签" });
  const f = AL(w, "框", "HORIZONTAL", { gap: 8, pad: [o.multi ? 12 : 0, 14, 0, 14], fill: solid(o.bg || P.fill2), r: o.multi ? 14 : 12, cross: o.multi ? "MIN" : "CENTER" }); fillW(f);
  f.layoutSizingVertical = "FIXED"; f.resize(f.width, o.multi || (P === TK.android ? 48 : 38));
  if (o.focus) strokeIt(f, P.accent);
  await tx(f, val, "type-body", o.ph ? P.text3 : P.text, { fill: true, lines: o.multi ? 4 : 1, name: o.ph ? "占位" : "值" });
  if (o.right) await tx(f, o.right, "type-caption", o.rc || P.text3, { name: "右侧" });
  if (o.ri) ico(f, o.ri, 18, P.text3);
  return w;
}
function avatar(parent, d, letter) {
  const a = box(parent, "头像", d, d, solid("#EFE5D5"), d / 2);
  return tx(a, letter || "Y", d > 50 ? "type-page-title" : "type-card-title", "#6B4E2E", { align: "CENTER", name: "首字" }).then(() => a);
}
async function chipT(parent, s, on) {
  const c = AL(parent, "类别 / " + s, "HORIZONTAL", { pad: [6, 12, 6, 12], fill: solid(on ? P.text : P.card), r: 16, cross: "CENTER" }); if (!on) strokeIt(c);
  await tx(c, s, "type-body", on ? "#FFFFFF" : P.text); return c;
}
// 区块：同名 Section 原地清空重画（位置不动）；第一次建时放到页面现有内容下方
async function section(page, name) {
  let s = page.children.find(n => n.name === name && (n.type === "SECTION" || n.type === "FRAME"));
  const fresh = !s;
  if (s) for (const k of [...s.children]) k.remove();
  else {
    try { s = figma.createSection(); } catch (e) { s = figma.createFrame(); s.fills = []; s.clipsContent = false; }
    page.appendChild(s); s.name = name;
    s.x = 0; s.y = Math.round(Math.max(0, ...page.children.filter(n => n !== s).map(n => n.y + n.height)) + 400);
  }
  return { s, fresh };
}
function fitSection(s, page) {
  const w = Math.max(...s.children.map(n => n.x + n.width)) + 80, h = Math.max(...s.children.map(n => n.y + n.height)) + 80;
  if (s.type === "SECTION") s.resizeWithoutConstraints(w, h); else s.resize(w, h);
  for (let i = 0; i < 20; i++) {
    const hit = page.children.filter(n => n !== s && n.x < s.x + s.width && n.x + n.width > s.x && n.y < s.y + s.height && n.y + n.height > s.y);
    if (!hit.length) break; s.y = Math.round(Math.max(...hit.map(n => n.y + n.height)) + 400);
  }
  return { id: s.id, x: s.x, y: s.y, w: Math.round(s.width), h: Math.round(s.height) };
}
// 帧上方标注（不是界面文字）：标题 + 抄自哪里
function label(sec, title, note, x, y, w) {
  const g = AL(sec, "settings/标注 · " + title.slice(0, 30), "VERTICAL", { gap: 4 });
  g.counterAxisSizingMode = "FIXED"; g.resize(w, 10); g.primaryAxisSizingMode = "AUTO";
  T(g, title, 22, INK, MD, { fill: true }); if (note) T(g, note, 14, GREY, R, { fill: true, lh: 135 });
  g.x = x; g.y = y - g.height - 14; return g;
}
// Android 全屏设置页：系统状态栏 + 内容栏（自动高度）+ 手势条；build(col, f) 画内容，o.overlay(f) 画弹窗/弹层
async function aScreen(sec, name, x, y, build, o = {}) {
  P = TK.android;
  const f = figma.createFrame(); f.name = name; f.resize(P.W, P.H); f.fills = [solid(P.page)]; f.clipsContent = true; sec.appendChild(f); f.x = x; f.y = y;
  const sb = figma.createFrame(); sb.name = "系统状态栏"; sb.resize(P.W, 36); sb.fills = []; f.appendChild(sb);
  const tm = await tx(sb, "9:41", "type-caption", P.text, { name: "时间" }); tm.x = 24; tm.y = 10;
  const st = svg(sb, `<svg xmlns="http://www.w3.org/2000/svg" width="52" height="14" viewBox="0 0 52 14" fill="${P.text}"><rect x="0" y="9" width="3" height="5" rx="1"/><rect x="5" y="6" width="3" height="8" rx="1"/><rect x="10" y="3" width="3" height="11" rx="1"/><rect x="15" y="0" width="3" height="14" rx="1"/><rect x="26" y="2" width="22" height="10" rx="2.5" fill="none" stroke="${P.text}" stroke-width="1.4"/><rect x="28.5" y="4.5" width="15" height="5" rx="1"/><rect x="49" y="5" width="2" height="4" rx="1"/></svg>`, "信号与电量");
  st.x = P.W - 76; st.y = 11;
  const col = AL(f, "内容栏", "VERTICAL", { gap: 8 }); col.counterAxisSizingMode = "FIXED"; col.resize(P.W - 2 * P.PADX, 10); col.primaryAxisSizingMode = "AUTO"; col.x = P.PADX; col.y = 44;
  await build(col, f);
  if (!o.fixed) f.resize(P.W, Math.max(P.H, Math.ceil(col.y + col.height + 40)));
  if (o.overlay) { P = TK.android; await o.overlay(f); }
  const hb = figma.createRectangle(); hb.name = "手势条"; hb.resize(120, 4); hb.cornerRadius = 2; hb.fills = [solid(o.overlay ? "#FFFFFF" : P.text, o.overlay ? 0.9 : 0.85)]; f.appendChild(hb);
  hb.x = (P.W - 120) / 2; hb.y = f.height - 12;
  NAMES[name] = f.id; return f;
}
function scrim(f) { const s = figma.createRectangle(); s.name = "遮罩"; s.resize(f.width, f.height); s.fills = [solid("#000000", 0.4)]; f.appendChild(s); s.x = 0; s.y = 0; return s; }
// 居中确认框：标题、正文、右对齐文字按钮（[文字, tone]），destructive 用 danger 色
async function dialog(f, title, body, buttons, o = {}) {
  scrim(f);
  const w = o.w || (f.width > 1000 ? 420 : f.width - 48);
  const d = AL(f, "确认框", "VERTICAL", { gap: 12, pad: [24, 24, 16, 24], fill: solid(P.card), r: 28 }); d.counterAxisSizingMode = "FIXED"; d.resize(w, 10); d.primaryAxisSizingMode = "AUTO";
  await tx(d, title, "type-card-title", P.text, { fill: true, name: "标题" });
  for (const b of [].concat(body)) await tx(d, b, "type-body", P.text2, { fill: true, name: "正文" });
  if (o.extra) await o.extra(d);
  const br = AL(d, "按钮行", "HORIZONTAL", { gap: 8, align: "MAX", cross: "CENTER", pad: [8, 0, 0, 0] }); fillW(br);
  for (const [s, tone] of buttons) { const b = AL(br, "按钮 / " + s, "HORIZONTAL", { pad: [10, 12, 10, 12], r: 20 }); await tx(b, s, "type-body", tone === "danger" ? P.danger : P.accent, { name: "文字" }); }
  d.x = Math.round((f.width - w) / 2); d.y = Math.round((Math.min(f.height, o.h || P.H) - d.height) / 2);
  return d;
}
// 底部弹层：顶部抓手 + build(sheet)
async function sheet(f, build) {
  scrim(f);
  const s = AL(f, "底部弹层", "VERTICAL", { gap: 12, pad: [10, 20, 32, 20], fill: solid(P.card), cross: "MIN" }); s.counterAxisSizingMode = "FIXED"; s.resize(f.width, 10); s.primaryAxisSizingMode = "AUTO";
  s.topLeftRadius = s.topRightRadius = 28;
  const gw = AL(s, "抓手行", "HORIZONTAL", { align: "CENTER" }); fillW(gw); box(gw, "抓手", 36, 4, solid(P.fill3), 2);
  await build(s);
  s.x = 0; s.y = f.height - s.height; return s;
}
// 云主机面板（Android 与 macOS 共用）：o.updateArmed = 立即更新钮处于「再点一次确认」（照 Grok Bot：更新二次点击，重置走确认弹窗）
async function cloudPanel(col, o = {}) {
  const c = cardBox(col, "当前主机", [16, 16, 16, 16]); c.itemSpacing = 6;
  const t = AL(c, "名字与状态", "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(t);
  ico(t, "server", 24); await tx(t, "heyi", "type-card-title", P.text, { fill: true, name: "主机名" });
  const s = AL(t, "状态", "HORIZONTAL", { gap: 6, cross: "CENTER" }); dot(s, P.green, 8); await tx(s, "在线", "type-caption", P.text2);
  await tx(c, "Ubuntu 24.04 · 8 核 32 GB · 无 GPU", "type-caption", P.text3, { fill: true, name: "规格" });
  await tx(c, "47.243.12.8 · 当前主机", "type-caption", P.text3, { fill: true, name: "地址" });
  await sec(col, "更新");
  const u = cardBox(col, "更新", [16, 16, 16, 16]); u.itemSpacing = 10;
  await tx(u, "当前版本 0.9.3，0.9.4 可以更新。", "type-body", P.text, { fill: true });
  await tx(u, "更新时云主机会重启。聊天记录、文件、登录状态和已安装的应用都会保留。", "type-caption", P.text3, { fill: true });
  const br = AL(u, "按钮行", "HORIZONTAL", { gap: 10 }); fillW(br);
  await btn(br, o.updateArmed ? "再点一次确认" : "立即更新", o.updateArmed ? "danger" : "primary"); await btn(br, "定时更新", "secondary", { i: "clock" });
  if (o.updateArmed) await tx(u, "3 秒内再点一次才会更新", "type-caption", P.danger, { fill: true });
  await sec(col, "重置");
  const z = cardBox(col, "重置", [16, 16, 16, 16]); z.itemSpacing = 10;
  await tx(z, "云主机卡住时可以从头来过。会按最近一次保存的快照重建，还没同步到快照的工作会丢失，已安装的应用和软件包会被移除。", "type-caption", P.text3, { fill: true });
  await btn(z, "重置", "dangerSoft");
  await sec(col, "其他云主机");
  await group(col, "其他云主机", [{ i: "swap", t: "换主机并迁移数据" }, { i: "plus", t: "添加云主机", tone: "accent" }]);
}
// 模型面板（Android 与 macOS 共用）：来源三选一 + 已添加的 key；o.empty = 云主机上没有可用模型（PRD 补D6-07）
async function modelPanel(col, o = {}) {
  await sec(col, "模型来源");
  await group(col, "模型来源", [
    { t: "平台模型", s: "Qwen3.8-Flash · 今日剩余 63%", end: "radio-on" },
    o.empty ? { t: "云主机上部署的模型", s: "heyi 上的 Ollama · 还没有下载模型", end: "none", trail: r => tx(r, "不可选", "type-caption", P.text3) }
      : { t: "云主机上部署的模型", s: "heyi 上的 Ollama · 发现 2 个模型", end: "radio" },
    { t: "自己的 API key", s: "DeepSeek · sk-••••3fa2", end: "radio" },
  ]);
  if (o.empty) {
    const e = cardBox(col, "没有可用模型", [20, 16, 20, 16]); e.itemSpacing = 10; e.counterAxisAlignItems = "CENTER";
    ico(e, "cpu", 28, P.text3);
    await tx(e, "heyi 上还没有可用的模型", "type-card-title", P.text, { fill: true, align: "CENTER" });
    await tx(e, "在 heyi 上用 Ollama 下载一个模型，Puse 会自动发现。在这之前先用平台模型或自己的 API key。", "type-caption", P.text3, { fill: true, align: "CENTER" });
    await btn(e, "重新扫描", "secondary", { i: "refresh" });
  }
  await sec(col, "已添加的 API key");
  await group(col, "已添加的 key", [{ t: "DeepSeek", s: "sk-••••3fa2 · 保存在 heyi", v: "可用", dot: P.green }, { i: "plus", t: "添加 API key", tone: "accent", end: "none" }]);
}
// 自带 key 表单（PRD S4-K）；o.fail = 测试失败态（key 框红框 + 行内红字 + 重试）
async function keyForm(col, o = {}) {
  const c = cardBox(col, "添加 API key", [16, 16, 16, 16]); c.itemSpacing = 14;
  await input(c, "服务商", "DeepSeek", { ri: "expand" });
  const k = await input(c, "API key", "sk-••••••••••••", { right: "获取 key", rc: P.accent });
  if (o.fail) { strokeIt(k.children[1], P.danger); await tx(k, "测试失败：DeepSeek 返回 401，key 不对或已失效。检查后重试。", "type-caption", P.danger, { fill: true, name: "错误" }); }
  await input(c, "接口地址（可选）", "https://api.deepseek.com/v1");
  await tx(c, "实际请求：https://api.deepseek.com/v1/chat/completions", "type-caption", P.text3, { fill: true });
  await input(c, "模型", "deepseek-v4.1", { right: "刷新", rc: P.accent });
  await tx(c, "key 会保存在 heyi 上，不会上传到平台。", "type-caption", P.text3, { fill: true });
  await btn(c, o.fail ? "重试" : "测试并保存", "primary", { fill: true, i: o.fail ? "refresh" : undefined });
}
// 干什么：`2 Android` 页区块「settings · R 入口与账号」：设置根页（用量卡 + 账号行）、账号页、退出确认、注销确认、修改密码、邮箱验证码重置；A1 / A1b 隐藏顶栏齿轮，A1b 抽屉底部设置按钮挂 OTA 小圆点
// 怎么跑：sh settings-run.sh settings-android-r shots（幂等：区块原地清空重画；齿轮只设 visible=false）
// 需要：lib.js + settings-icons.js + settings-common.js；A1 聊天 45:2、A1b 侧边抽屉 121:1265；用量卡照 ~/Documents/pam-muse-ref/specs/settings-re/muse-android.md §2
const PG = await figma.getNodeByIdAsync("1:3"); await PG.loadAsync(); await figma.setCurrentPageAsync(PG);
const { s: SEC, fresh } = await section(PG, "settings · R 入口与账号");
const GX = 120, TOP = 160, STEP = 412 + GX;
const changed = [];
// 1 入口：A1、A1b 顶栏右上「设置按钮」隐藏；抽屉底部设置按钮查一下在不在
for (const id of ["45:2", "121:1265"]) {
  const f = await figma.getNodeByIdAsync(id); if (!f) continue;
  const gear = f.findOne(n => n.name === "设置按钮" && n.parent && n.parent.name === "顶部栏");
  if (gear) { gear.visible = false; changed.push(`${f.name} 顶栏齿轮 ${gear.id} 已隐藏`); }
}
const drawer = (await figma.getNodeByIdAsync("121:1265")).findOne(n => n.name === "导航 / 抽屉 · Android");
const dSet = drawer && drawer.findOne(n => /设置/.test(n.name));
changed.push(dSet ? `抽屉底部已有设置按钮 ${dSet.id}（${dSet.name}）` : "抽屉里没找到设置按钮");
// OTA 小标记：挂在 A1b 抽屉底部设置按钮右上角（按钮在实例里，圆点放 A1b 顶层按绝对坐标叠上去；同名先删）
{
  const A1b = await figma.getNodeByIdAsync("121:1265");
  for (const n of A1b.children.filter(n => n.name === "OTA 小圆点")) n.remove();
  if (dSet) {
    const bb = dSet.absoluteBoundingBox, fb = A1b.absoluteBoundingBox;
    const e = figma.createEllipse(); e.name = "OTA 小圆点"; e.resize(10, 10); e.fills = [solid("#0860F0")]; e.strokes = [solid("#FFFFFF")]; e.strokeWeight = 2; e.strokeAlign = "OUTSIDE";
    A1b.appendChild(e); e.x = Math.round(bb.x - fb.x + bb.width - 12); e.y = Math.round(bb.y - fb.y + 4);
    changed.push(`A1b OTA 小圆点 ${e.id}`);
  }
}

// 用量卡：照 Muse AuraSubscriptionUsageCard（若干用量条 + 已使用 N% + 重置时间 + 底部管理）；Puse 只显示平台模型额度，不做订阅
async function usageCard(col) {
  const c = cardBox(col, "用量", [16, 16, 16, 16]); c.itemSpacing = 14;
  const h = AL(c, "标题行", "HORIZONTAL", { gap: 8, cross: "CENTER" }); fillW(h);
  await tx(h, "平台模型", "type-card-title", P.text, { fill: true, name: "标题" }); await tx(h, "Qwen3.8-Flash", "type-caption", P.text3, { name: "模型" });
  for (const [t, pct, rs] of [["今日额度", 0.37, "明天 00:00 重置"], ["本周额度", 0.58, "周一 00:00 重置"]]) {
    const m = AL(c, "用量条 / " + t, "VERTICAL", { gap: 6 }); fillW(m);
    const r = AL(m, "名称行", "HORIZONTAL", { gap: 8 }); fillW(r);
    await tx(r, t, "type-body", P.text, { fill: true }); await tx(r, `已使用 ${Math.round(pct * 100)}%`, "type-caption", P.text2);
    bar(m, 352, pct, solid(P.accent), 6);
    await tx(m, rs, "type-caption", P.text3, { fill: true, name: "重置时间" });
  }
  await btn(c, "管理", "secondary", { fill: true });
}
async function rootPage(col) {
  await head(col, "设置");
  await usageCard(col);
  await group(col, "账号", [{ i: "user", t: "账号" }]);
  await group(col, "第一组", [{ i: "grid", t: "连接器" }, { i: "key", t: "安全凭证存储库" }, { i: "hand", t: "权限" }, { i: "chat", t: "消息频道" }, { i: "phone", t: "设备" }]);
  await group(col, "云主机与模型", [{ i: "server", t: "云主机" }, { i: "cpu", t: "模型" }]);
  await group(col, "第二组", [{ i: "bell", t: "通知" }, { i: "palette", t: "外观" }, { i: "voice", t: "声音和虚拟形象" }, { i: "applock", t: "应用锁" }, { i: "defassist", t: "设为默认助手" }]);
  await group(col, "第三组", [{ i: "data", t: "数据控制" }, { i: "report", t: "报告问题" }, { i: "info", t: "关于" }]);
  const lo = cardBox(col, "退出登录"); await row(lo, { t: "退出登录", end: "none", tone: "danger" });
}
async function accountPage(col) {
  await head(col, "账号");
  await group(col, "资料", [
    { t: "头像", trail: r => avatar(r, 36, "Y") },
    { t: "昵称", v: "Yoli", end: "edit" },
    { t: "邮箱", v: "yoli@example.com", end: "none" },
    { t: "修改密码" },
  ]);
  const c = cardBox(col, "退出与注销");
  await row(c, { t: "退出登录", end: "none" }); hr(c); await row(c, { t: "注销账号", end: "none", tone: "danger" });
}
async function linkRow(col, s) { const w = AL(col, "链接行", "HORIZONTAL", { pad: [0, 4, 0, 4] }); fillW(w); await tx(w, s, "type-body", P.accent, { fill: true, name: "链接" }); }
async function passwordPage(col) {
  await head(col, "修改密码");
  const c = cardBox(col, "表单", [16, 16, 16, 16]); c.itemSpacing = 14;
  await input(c, "旧密码", "••••••••", { ri: "eye" });
  await input(c, "新密码", "至少 8 位", { ph: true, ri: "eye" });
  await input(c, "确认新密码", "再输入一次新密码", { ph: true, ri: "eye" });
  await linkRow(c, "忘记旧密码？用邮箱验证码重置");
  const r = AL(c, "勾选行", "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(r); check(r, true); await tx(r, "同时退出其他所有设备", "type-body", P.text, { fill: true });
  await btn(c, "保存", "primary", { fill: true });
}
async function resetPage(col) {
  await head(col, "重置密码", { cap: "我们向 y***@example.com 发了 6 位验证码，10 分钟内有效。" });
  const c = cardBox(col, "表单", [16, 16, 16, 16]); c.itemSpacing = 14;
  await input(c, "验证码", "6 位数字", { ph: true, right: "重新发送（58 秒）" });
  await input(c, "新密码", "至少 8 位", { ph: true, ri: "eye" });
  await input(c, "确认新密码", "再输入一次新密码", { ph: true, ri: "eye" });
  const r = AL(c, "勾选行", "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(r); check(r, true); await tx(r, "同时退出其他所有设备", "type-body", P.text, { fill: true });
  await btn(c, "重置密码", "primary", { fill: true });
  await note(col, "没收到？看看垃圾邮件，或 1 分钟后重新发送。");
}
const X = i => 80 + i * STEP;
const L = [
  ["R1 设置根页", "行与顺序照 Muse Android HatchSettingsScreen（A/B/D 组）；顶部用量卡照 Muse AuraSubscriptionUsageCard（只显示平台模型额度 + 管理）；账号单独一行；行尾只留箭头；新版本小标记在 A1b 抽屉设置按钮", rootPage, null],
  ["R2 账号", "照 Today /settings/account（昵称弹窗编辑、注销红字）；头像、邮箱、修改密码是 Today 没有的，按 brief 加", accountPage, null],
  ["R3 退出登录确认", "文案照 Today 首页「退出登录？」；Muse Android 是「确定退出？」", accountPage,
    f => dialog(f, "退出登录？", "你将在此设备上退出 Puse 账号。", [["取消"], ["退出登录", "danger"]])],
  ["R4 注销账号确认", "文案照 Today /settings/account 注销确认", accountPage,
    f => dialog(f, "要注销你的账号吗？", "你的账号、聊天记录、记忆、任务，以及从已连接应用同步的所有数据都将被永久删除，且无法恢复。", [["取消"], ["注销账号", "danger"]])],
  ["R5 修改密码", "PRD S1 #2：当前密码 + 新密码两次 +「同时退出其他所有设备」（默认勾）；忘记旧密码走 R6", passwordPage, null],
  ["R6 邮箱验证码重置密码", "PRD D1 / A4：验证码只用于注册、找回密码、换绑邮箱；邮箱掩码显示", resetPage, null],
];
for (let i = 0; i < L.length; i++) {
  const [t, n, b, ov] = L[i];
  const f = await aScreen(SEC, "settings/android/" + t, X(i), TOP, b, { overlay: ov, fixed: !!ov });
  label(SEC, t, n, X(i), TOP, 412);
}
const pos = fitSection(SEC, PG);
return { section: pos, fresh, frames: NAMES, changed };
