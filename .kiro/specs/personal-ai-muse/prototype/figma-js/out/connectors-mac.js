// 统一图标集（design/icons/svg，Lucide 1.64.0 ISC + custom）；由 figma-direct.py 按用到的概念注入，不要手改
const PI_SVG = {"search":["m21 21-4.34-4.34","M3 11a8 8 0 1 0 16 0a8 8 0 1 0 -16 0Z"],"close":["M18 6 6 18","m6 6 12 12"],"back":["m15 18-6-6 6-6"],"chev":["m9 18 6-6-6-6"],"letter":["m22 7-8.991 5.727a2 2 0 0 1-2.009 0L2 7","M4 4h16a2 2 0 0 1 2 2v12a2 2 0 0 1 -2 2h-16a2 2 0 0 1 -2 -2v-12a2 2 0 0 1 2 -2Z"],"list":["M3 5h.01","M3 12h.01","M3 19h.01","M8 5h13","M8 12h13","M8 19h13"],"plug":["M12 22v-5","M15 8V2","M17 8a1 1 0 0 1 1 1v4a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V9a1 1 0 0 1 1-1z","M9 8V2"],"calendar":["M8 2v3","M16 2v3","M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2Z","M3 9h18"],"grid4":["M4 3h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z","M15 3h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z","M15 14h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z","M4 14h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z"]};
const PI_STROKE = 1.5;
// 只允许 16 / 20 / 24 三档（docs/design/icons.md 规则 3）；颜色可传 hex 或 [hex, alpha]；概念名带 -filled 是实心选中态
function PI(parent, k, size, col) {
  if (![16, 20, 24].includes(size)) throw new Error(`图标 ${k} 尺寸 ${size} 不在 16/20/24`);
  const d = PI_SVG[k]; if (!d) throw new Error(`图标 ${k} 不在统一图标集`);
  const [hex, a] = Array.isArray(col) ? col : [col, 1], solidFill = k.endsWith("-filled");
  const body = d.map(p => `<path d="${p}"/>`).join("");
  const n = figma.createNodeFromSvg(`<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="${solidFill ? hex : "none"}" fill-rule="evenodd" stroke="${hex}" stroke-width="${PI_STROKE}" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`);
  n.name = "图标/" + k; parent.appendChild(n); n.opacity = a; return n;
}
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
// 干什么：settings-connectors（连接器页）两端共用：中英文案、颜色 token、图标、行/卡/页头/搜索/状态块等画法、区块（Section）定位与原型连线
// 怎么跑：不单独执行；由 figma-direct.py connectors-mac|connectors-android 拼在 lib.js 之后、connectors-mac.js / connectors-android.js 之前
// 需要：本地 text styles type-*（type-styles.js 建的）；规格 ~/Documents/pam-muse-ref/specs/settings-connectors.md §5、§8
const SECTION_GAP = 400;           // 新建区块时离页面现有内容底部的距离
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
const FALLBACK = { "type-page-title": 22, "type-section": 13, "type-card-title": 15, "type-body": 14, "type-caption": 12 };

// 文案：规格 §8。界面上不出现 id、协议名、配置文件、路径、命令、原始错误
const COPY = {
  zh: {
    title: "连接器", search: "搜索连接器", connected: "已连接", available: "可用", connect: "连接", disconnect: "断开连接",
    notSet: "未设置", checking: "正在检查…", ok: "已连接", rejected: "账号或密码被拒绝", unreachable: "暂时连不上服务器",
    checkFail: "没能检查连接", off: "未连接", notSetNote: "还没有设置这个账号，暂时不能在应用里添加。",
    loadFail: "连接器加载失败", retry: "重试", empty: "还没有连接器", noMatch: "没有找到连接器", clearSearch: "清除搜索",
    connectFail: "没能连接，请稍后再试", disconnectFail: "没能断开连接，请稍后再试",
    items: [
      { key: "mail", name: "邮箱", icon: "letter", st: "connected", account: "m***@example.com",
        summary: "让 Puse 读取你的邮箱，帮你找邮件、看正文和附件列表。只读，不会发信、标记已读或删除邮件。" },
      { key: "cal", name: "日历", icon: "calendar", st: "disconnected",
        summary: "让 Puse 查看你的日历和日程，支持 iCloud、Fastmail、Nextcloud 等日历服务。只读，不会新建、修改或删除日程。" },
      { key: "drive", name: "网盘", icon: "plug", st: "not_configured",
        summary: "查看网盘里的文件和文件夹。只读，不会上传、修改或删除文件。" },
    ],
  },
  en: {
    title: "Connectors", search: "Search connectors", connected: "Connected", available: "Available", connect: "Connect", disconnect: "Disconnect",
    notSet: "Not set up", checking: "Checking…", ok: "Connected", rejected: "Account or password was rejected", unreachable: "Can't reach the server right now",
    checkFail: "Couldn't check the connection", off: "Not connected", notSetNote: "This account isn't set up yet. You can't add it in the app yet.",
    loadFail: "Couldn't load connectors", retry: "Retry", empty: "No connectors yet", noMatch: "No connectors found", clearSearch: "Clear search",
    connectFail: "Couldn't connect. Try again later.", disconnectFail: "Couldn't disconnect. Try again later.",
    items: [
      { key: "mail", name: "Email", icon: "letter", st: "connected", account: "m***@example.com",
        summary: "Lets Puse read your mailbox to find messages and read their content and attachment lists. Read-only: it never sends, marks as read, or deletes mail." },
      { key: "cal", name: "Calendar", icon: "calendar", st: "disconnected",
        summary: "Lets Puse see your calendars and events from iCloud, Fastmail, Nextcloud, and similar services. Read-only: it never creates, changes, or deletes events." },
      { key: "drive", name: "Cloud drive", icon: "plug", st: "not_configured",
        summary: "Views files and folders in your cloud drive. Read-only: it never uploads, changes, or deletes files." },
    ],
  },
};

// 颜色：桌面取 web/src/styles.css 浅色 token，Android 取 ui/Theme.kt 的 Muse 浅色
const TOK = {
  mac: { page: "#FCFCFC", card: "#FFFFFF", text: ["#111112", 1], text2: ["#000409", 0.59], text3: ["#000711", 0.55], divider: ["#000000", 0.1],
    fill2: "#F3F4F5", fill3: "#E9EAEB", accent: "#0064D4", danger: "#C01F37", green: "#07B123", amber: "#E2A20A", grey: "#71757B",
    toastBg: "#111112", toastFg: "#FCFCFC", btnFill: ["#000000", 0.05] },
  android: { page: "#FAFAFA", card: "#FFFFFF", text: ["#111418", 1], text2: ["#5F646C", 1], text3: ["#80868F", 1], divider: ["#E6E7EA", 1],
    fill2: "#F1F2F4", fill3: "#E9EAED", accent: "#0860F0", danger: "#C4262E", green: "#14833B", amber: "#A25E00", grey: "#80868F",
    toastBg: "#111418", toastFg: "#FAFAFA", btnFill: ["#FFFFFF", 1] },
};
// 尺寸：规格 §5.5、§5.6、§5.11（行高 52、图标方块 32/圆角 8、详情图标 40）
const DIM = {
  mac: { back: 36, backStroke: false, search: 40, row: 52, ico: 32, icoIn: 20, big: 40, bigIn: 24, pill: 30, toastR: 999 },
  android: { back: 46, backStroke: true, search: 42, row: 52, ico: 32, icoIn: 20, big: 40, bigIn: 24, pill: 36, toastR: 16 },
};

// 图标：统一图标集（design/icons/svg，描边 1.5），PI() 由 figma-direct.py 注入；尺寸只用 16 / 20 / 24；概念名与 web Connectors.tsx ICONS 同表（mail → letter）
const ic = (parent, k, size, col) => PI(parent, k, size, col);
// 文字：只用 type-* 样式；颜色按 [hex, alpha]
async function tx(parent, s, style, col, o = {}) {
  const t = figma.createText(); t.fontName = R; t.characters = s; t.fontSize = FALLBACK[style] || 14;
  if (ST[style]) await t.setTextStyleIdAsync(ST[style]);
  t.fills = [solid(col[0], col[1])]; t.textAlignHorizontal = o.align || "LEFT"; t.name = o.name || s.slice(0, 24);
  parent.appendChild(t);
  if (o.fill) { t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT"; }
  else if (o.w) { t.textAutoResize = "HEIGHT"; t.resize(o.w, t.height); }
  else t.textAutoResize = "WIDTH_AND_HEIGHT";
  if (o.lines) { t.textTruncation = "ENDING"; t.maxLines = o.lines; }
  return t;
}
const fixH = (n, h) => { n.layoutSizingVertical = "FIXED"; n.resize(n.width, h); n.layoutSizingHorizontal = "FILL"; return n; };
// 图标方块：白底 + 1 像素浅边（ios-04 多色 logo 的底），线性图标
function icoBox(parent, k, size, inner, tk) { const b = box(parent, "图标方块", size, size, solid(tk.card), size > 32 ? 10 : 8); b.strokes = [solid(tk.divider[0], tk.divider[1])]; b.strokeWeight = 1; b.strokeAlign = "INSIDE"; ic(b, k, inner, tk.text2); return b; }
// 分隔线左右跟卡片内边距 16 走，左端和图标方块对齐（ios-04，web 与 Android 一致）
function hline(parent, tk) {
  const w = AL(parent, "分隔线", "HORIZONTAL", { pad: [0, 0, 0, 0] }); fillW(w);
  const d = figma.createRectangle(); d.name = "线"; d.resize(10, 1); d.fills = [solid(tk.divider[0], tk.divider[1])]; w.appendChild(d); d.layoutSizingHorizontal = "FILL"; return w;
}
function ccard(parent, name, tk, plat, pad) {
  const c = AL(parent, name, "VERTICAL", { pad: pad || [0, 16, 0, 16], fill: solid(tk.card), r: 24 }); fillW(c);
  if (plat === "android") { c.strokes = [solid(tk.divider[0], tk.divider[1])]; c.strokeWeight = 1; c.strokeAlign = "INSIDE"; }
  else c.effects = [
    { type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.04 }, offset: { x: 0, y: 1 }, radius: 2, spread: 0, visible: true, blendMode: "NORMAL" },
    { type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.05 }, offset: { x: 0, y: 4 }, radius: 16, spread: 0, visible: true, blendMode: "NORMAL" }];
  return c;
}
function pillBtn(parent, s, tk, d, col) {
  const b = AL(parent, "按钮 / " + s, "HORIZONTAL", { pad: [0, 14, 0, 14], fill: solid(tk.btnFill[0], tk.btnFill[1]), r: d.pill / 2, cross: "CENTER", align: "CENTER" });
  if (tk === TOK.android) { b.strokes = [solid(tk.divider[0], tk.divider[1])]; b.strokeWeight = 1; b.strokeAlign = "INSIDE"; }
  b.counterAxisSizingMode = "FIXED"; b.resize(b.width, d.pill); b.primaryAxisSizingMode = "AUTO";
  return tx(b, s, "type-body", col || tk.text).then(() => b);
}
// 页头：圆形返回钮在左；标题居中（Muse 自己居中的例外，规格 §5.2）；右侧空
async function header(col, title, tk, d, W) {
  const h = figma.createFrame(); h.name = "页头"; h.fills = []; h.resize(W, d.back + 8); col.appendChild(h); h.layoutSizingHorizontal = "FILL";
  const t = await tx(h, title, "type-card-title", tk.text, { align: "CENTER", name: "标题" });
  t.textAutoResize = "HEIGHT"; t.resize(W - 2 * (d.back + 8), t.height); t.x = d.back + 8; t.y = Math.round((d.back - t.height) / 2);
  const b = box(h, "返回", d.back, d.back, solid(d.backStroke ? tk.card : tk.fill2), d.back / 2); b.x = 0; b.y = 0;
  if (d.backStroke) { b.strokes = [solid(tk.divider[0], tk.divider[1])]; b.strokeWeight = 1; b.strokeAlign = "INSIDE"; }
  ic(b, "back", d.back > 40 ? 24 : 20, tk.text);
  return h;
}
async function searchPill(col, L, tk, d, q) {
  // 白色胶囊，无描边无阴影（ios-04），两端一致
  const p = AL(col, "搜索框", "HORIZONTAL", { gap: 8, pad: [0, 8, 0, 14], fill: solid(tk.card), r: d.search / 2, cross: "CENTER" });
  fixH(p, d.search);
  ic(p, "search", 16, tk.text3);
  await tx(p, q || L.search, "type-body", q ? tk.text : tk.text3, { fill: true, lines: 1, name: q ? "输入" : "占位" });
  if (q) { const c = box(p, "清空搜索", 28, 28, null, 14); ic(c, "close", 16, tk.text2); }
  return p;
}
async function sectionLabel(col, s, tk) {
  const w = AL(col, "分区 / " + s, "HORIZONTAL", { pad: [10, 16, 0, 16] }); fillW(w);
  await tx(w, s, "type-section", tk.text2);
  return w;
}
// 连接器行三种：已连接 → 灰 >；已断开 → 蓝字「连接」；凭据没填 → 灰字「未设置」+ 灰 >（能进详情，规格 §5.5）
async function row(parent, it, L, tk, d) {
  const r = AL(parent, "行 / " + it.name, "HORIZONTAL", { gap: 12, cross: "CENTER" }); fixH(r, d.row);
  icoBox(r, it.icon, d.ico, d.icoIn, tk);
  await tx(r, it.name, "type-body", tk.text, { fill: true, lines: 1, name: "名称" });
  if (it.st === "connected") ic(r, "chev", 20, tk.text3).name = "进入";
  else if (it.st === "disconnected") await tx(r, L.connect, "type-body", [tk.accent, 1], { name: "连接 按钮" });
  else { await tx(r, L.notSet, "type-caption", tk.text3, { name: "未设置" }); ic(r, "chev", 20, tk.text3).name = "进入"; }
  return r;
}
async function listCard(col, name, items, L, tk, d, plat) {
  const c = ccard(col, "卡片 / " + name, tk, plat);
  for (let i = 0; i < items.length; i++) { if (i) hline(c, tk); await row(c, items[i], L, tk, d); }
  return c;
}
function stText(it, L) { return it.st === "connected" ? L.ok + (it.account ? " · " + it.account : "") : it.st === "disconnected" ? L.off : L.notSet; }
function stColor(it, tk) { return it.st === "connected" ? tk.green : tk.grey; }
async function detailCard(col, it, L, tk, d, plat) {
  const c = ccard(col, "卡片 / 概要", tk, plat, [16, 16, 16, 16]); c.itemSpacing = 12;
  const top = AL(c, "名称与状态", "HORIZONTAL", { gap: 12, cross: "CENTER" }); fillW(top);
  icoBox(top, it.icon, d.big, d.bigIn, tk);
  const v = AL(top, "文字", "VERTICAL", { gap: 2 }); fillW(v);
  await tx(v, it.name, "type-card-title", tk.text, { fill: true, lines: 1, name: "名称" });
  const s = AL(v, "状态行", "HORIZONTAL", { gap: 6, cross: "CENTER" }); dot(s, stColor(it, tk), 8);
  await tx(s, stText(it, L), "type-caption", tk.text3, { name: "状态" });
  await tx(c, it.summary, "type-body", tk.text2, { fill: true, name: "说明" });
  if (it.st === "not_configured") await tx(c, L.notSetNote, "type-caption", tk.text3, { fill: true, name: "未设置说明" });
  return c;
}
async function actionCard(col, it, L, tk, d, plat) {
  const c = ccard(col, "卡片 / 操作", tk, plat);
  const r = AL(c, "操作行", "HORIZONTAL", { cross: "CENTER" }); fixH(r, d.row);
  const off = it.st === "connected";
  await tx(r, off ? L.disconnect : L.connect, "type-body", [off ? tk.danger : tk.accent, 1], { name: off ? "断开连接 按钮" : "连接 按钮" });
  return c;
}
async function emptyBlock(col, title, action, tk, d, caption) {
  const b = AL(col, "状态块", "VERTICAL", { gap: 12, pad: [8, 16, 0, 16] }); fillW(b);
  await tx(b, title, caption ? "type-caption" : "type-card-title", caption ? tk.text3 : tk.text, { fill: true, name: "状态文字" });
  if (action) await pillBtn(b, action, tk, d);
  return b;
}
function skeleton(col, tk, plat) {
  const c = ccard(col, "骨架", tk, plat);
  for (let i = 0; i < 2; i++) {
    if (i) hline(c, tk);
    const r = AL(c, "骨架行", "HORIZONTAL", { gap: 12, cross: "CENTER" }); fixH(r, 52);
    const a = figma.createRectangle(); a.name = "骨架块"; a.resize(32, 32); a.cornerRadius = 8; a.fills = [solid(tk.fill3)]; r.appendChild(a);
    const b = figma.createRectangle(); b.name = "骨架条"; b.resize(i ? 96 : 140, 12); b.cornerRadius = 6; b.fills = [solid(tk.fill3)]; r.appendChild(b);
  }
  return c;
}
// 一屏的内容：kind = list | search | nomatch | loading | failed | empty | detail
async function buildScreen(col, kind, L, plat, o = {}) {
  const tk = TOK[plat], d = DIM[plat], W = col.width;
  if (kind === "detail") {
    const it = L.items.find(x => x.key === o.item);
    await header(col, it.name, tk, d, W);
    await detailCard(col, it, L, tk, d, plat);
    if (it.st !== "not_configured") { const g = figma.createFrame(); g.name = "间距"; g.fills = []; g.resize(1, 1); col.appendChild(g); await actionCard(col, it, L, tk, d, plat); }
    return;
  }
  await header(col, L.title, tk, d, W);
  if (kind === "loading") { skeleton(col, tk, plat); return; }
  if (kind === "failed") { await emptyBlock(col, L.loadFail, L.retry, tk, d); return; }
  if (kind === "empty") { await emptyBlock(col, L.empty, null, tk, d, true); return; }
  const q = kind === "search" ? o.q : kind === "nomatch" ? o.q : "";
  await searchPill(col, L, tk, d, q);
  if (kind === "nomatch") { await emptyBlock(col, L.noMatch, L.clearSearch, tk, d); return; }
  const shown = kind === "search" ? L.items.filter(x => x.name.includes(q)) : L.items;
  const con = shown.filter(x => x.st === "connected"), av = shown.filter(x => x.st !== "connected");
  if (con.length) { await sectionLabel(col, L.connected, tk); await listCard(col, L.connected, con, L, tk, d, plat); }
  if (av.length) { await sectionLabel(col, L.available, tk); await listCard(col, L.available, av, L, tk, d, plat); }
}
// 区块：同名 Section 原地清空重建（位置不动）；第一次建时放在页面现有内容下方，最后检查不和别的顶层节点重叠
async function section(page, name) {
  let s = page.children.find(n => n.name === name && (n.type === "SECTION" || n.type === "FRAME"));
  let fresh = false;
  if (s) for (const k of [...s.children]) k.remove();
  else {
    fresh = true;
    try { s = figma.createSection(); } catch (e) { s = figma.createFrame(); s.fills = []; s.clipsContent = false; }
    page.appendChild(s); s.name = name;
    const others = page.children.filter(n => n !== s);
    s.x = 0; s.y = Math.round(Math.max(0, ...others.map(n => n.y + n.height)) + SECTION_GAP);
  }
  return { s, fresh };
}
function fit(s, page, pad = 80) {
  const w = Math.max(...s.children.map(n => n.x + n.width)) + pad, h = Math.max(...s.children.map(n => n.y + n.height)) + pad;
  if (s.type === "SECTION") s.resizeWithoutConstraints(w, h); else s.resize(w, h);
  let moved = 0;
  for (let i = 0; i < 20; i++) {
    const hit = page.children.filter(n => n !== s && n.x < s.x + s.width && n.x + n.width > s.x && n.y < s.y + s.height && n.y + n.height > s.y);
    if (!hit.length) break;
    s.y = Math.round(Math.max(...hit.map(n => n.y + n.height)) + SECTION_GAP); moved++;
  }
  return { x: s.x, y: s.y, w: Math.round(s.width), h: Math.round(s.height), moved };
}
const LINKS = [];
async function link(src, dst, label) {
  if (!src || !dst) { LINKS.push("跳过 " + label); return; }
  try {
    await src.setReactionsAsync([{ trigger: { type: "ON_CLICK" }, actions: [{ type: "NODE", destinationId: dst.id, navigation: "NAVIGATE", transition: { type: "DISSOLVE", easing: { type: "EASE_OUT" }, duration: 0.2 }, preserveScrollPosition: false }] }]);
    LINKS.push(label);
  } catch (e) { LINKS.push("失败 " + label + "：" + String(e).slice(0, 80)); }
}
// 帧上方的标注：标题 24 号 Medium + 备注 16 号灰字，宽度跟帧一样（标注，不是界面文字）
function label(sec, title, note, x, y, w) {
  const g = AL(sec, "settings-connectors/标签 · " + title.slice(0, 40), "VERTICAL", { gap: 4 });
  g.counterAxisSizingMode = "FIXED"; g.resize(w, 10); g.primaryAxisSizingMode = "AUTO";
  T(g, title, 24, INK, MD, { fill: true }); if (note) T(g, note, 16, GREY, R, { fill: true });
  g.x = x; g.y = y - g.height - 16; return g;
}
// 画面清单（两端同一套）：[行, 列, 语言, 类型, 参数, 标题, 备注]
const SCREENS = [
  [0, 0, "zh", "list", {}, "列表（三种行：已连接 >、可用 + 连接、可用 + 未设置）", "网盘＝后台学会的连接器示例，没有图标时用插头"],
  [0, 1, "zh", "search", { q: "邮" }, "列表 · 搜索中", "只在本地过滤；没有行的分区连分区名一起隐藏；有输入时右侧出清空钮"],
  [0, 2, "zh", "nomatch", { q: "相册" }, "列表 · 搜索无结果", "「清除搜索」清空输入，回到完整列表"],
  [0, 3, "zh", "loading", {}, "列表 · 加载中", "两行骨架，不写字"],
  [0, 4, "zh", "failed", {}, "列表 · 加载失败", "不显示原始错误；「重试」重新拉列表"],
  [0, 5, "zh", "empty", {}, "列表 · 空", "Core 返回 0 个连接器"],
  [1, 0, "zh", "detail", { item: "mail" }, "详情 · 已连接", "进页先显示「正在检查…」，检查结果的其他取值见说明板（1 macOS 页）"],
  [1, 1, "zh", "detail", { item: "cal" }, "详情 · 未连接", "点「连接」后原地变成已连接，不弹提示"],
  [1, 2, "zh", "detail", { item: "drive" }, "详情 · 未设置", "没有操作按钮"],
  [2, 0, "en", "list", {}, "Puse Global · Connectors", ""],
  [2, 1, "en", "detail", { item: "mail" }, "Puse Global · Detail · Connected", ""],
  [2, 2, "en", "detail", { item: "drive" }, "Puse Global · Detail · Not set up", ""],
];
const pick = (f, n) => f && f.findOne(x => x.name === n);
// 原型连线：列表行 → 详情；详情返回 → 列表；「清除搜索」「重试」→ 列表
async function wire(F) {
  await link(pick(F["zh:list"], "行 / 邮箱"), F["zh:detail:mail"], "邮箱行 → 详情已连接");
  await link(pick(F["zh:list"], "行 / 日历"), F["zh:detail:cal"], "日历行 → 详情未连接");
  await link(pick(F["zh:list"], "行 / 网盘"), F["zh:detail:drive"], "网盘行 → 详情未设置");
  for (const k of ["zh:detail:mail", "zh:detail:cal", "zh:detail:drive"]) await link(pick(F[k], "返回"), F["zh:list"], k + " 返回");
  await link(pick(F["zh:nomatch"], "按钮 / 清除搜索"), F["zh:list"], "清除搜索 → 列表");
  await link(pick(F["zh:failed"], "按钮 / 重试"), F["zh:list"], "重试 → 列表");
  await link(pick(F["en:list"], "行 / Email"), F["en:detail:mail"], "Email → Detail");
  await link(pick(F["en:list"], "行 / Cloud drive"), F["en:detail:drive"], "Cloud drive → Detail");
  for (const k of ["en:detail:mail", "en:detail:drive"]) await link(pick(F[k], "返回"), F["en:list"], k + " back");
}
// 按清单画全部画面；mk(name, lang) 返回 { f, col }
async function screens(sec, mk, plat, W, gapx, rowy, top, prefix) {
  const F = {};
  for (const [r, c, lang, kind, o, title, note] of SCREENS) {
    const x = 80 + c * (W + gapx), y = top + r * rowy;
    const { f, col } = await mk("settings-connectors/" + plat + "/" + (lang === "en" ? "en/" : "") + title, lang);
    await buildScreen(col, kind, COPY[lang], plat, o);
    f.x = x; f.y = y;
    label(sec, prefix + " · " + title, note, x, y, W);
    F[lang + ":" + kind + (o.item ? ":" + o.item : "")] = f;
  }
  await wire(F);
  return F;
}
// 干什么：`1 macOS` 页的区块「settings-connectors」：连接器列表 6 态 + 详情 3 态（中文）、列表 + 详情 2 态（英文 Puse Global）、说明板；行和返回钮接原型跳转
// 怎么跑：python3 figma-direct.py connectors-mac shots（幂等：同名区块原地清空重建，位置不动）
// 需要：lib.js + connectors-common.js；第 0 页组件「导航 / 侧边栏 · 桌面」（nav.js 建的；找不到就画占位侧栏）
const P1 = await figma.getNodeByIdAsync("1:2"); await P1.loadAsync(); await figma.setCurrentPageAsync(P1);
const MW = 1440, MH = 900, SIDEW = 256, COLW = 760, GAPX = 200, ROWY = 1180, TOP = 200;
const P0 = figma.root.children.find(p => p.name.startsWith("0 ")); await P0.loadAsync();
const SIDE = P0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面");
const SIDE_EN = { "选项卡": "Tabs", "你可以长按来重新排序": "Long-press to reorder", "主要聊天": "Main chat", "动态": "Feed", "点子": "Ideas", "目标": "Goals", "产物": "Artifacts",
  "旁聊": "Side chats", "搜索": "Search", "周末露营装备清单": "Weekend camping checklist", "整理 10 月账单": "Sort out October bills", "比较两款降噪耳机": "Compare two noise-canceling headphones", "给妈妈挑生日礼物": "Pick a birthday gift for Mom" };
const { s: SEC, fresh } = await section(P1, "settings-connectors");
async function macFrame(name, lang) {
  const f = figma.createFrame(); f.name = name; f.resize(MW, MH); f.fills = [solid(TOK.mac.page)]; f.clipsContent = true; SEC.appendChild(f);
  if (SIDE) {
    const s = SIDE.createInstance(); f.appendChild(s); s.x = 0; s.y = 0; s.resize(SIDEW, MH);
    for (const n of s.findAll(n => n.name.startsWith("选项卡 / ") || n.name === "设置按钮")) n.fills = n.name === "设置按钮" ? [solid("#000000", 0.06)] : [];
    if (lang === "en") for (const t of s.findAll(n => n.type === "TEXT")) {
      const v = SIDE_EN[t.characters]; if (!v) continue;
      for (const fn of t.getRangeAllFontNames(0, t.characters.length)) await figma.loadFontAsync(fn);
      t.characters = v;
    }
  } else { const r = figma.createRectangle(); r.name = "侧边栏（占位）"; r.resize(SIDEW, MH); r.fills = [solid("#F2F2F2")]; f.appendChild(r); }
  const col = AL(f, "内容栏", "VERTICAL", { gap: 8 });
  col.counterAxisSizingMode = "FIXED"; col.resize(COLW, 10); col.primaryAxisSizingMode = "AUTO";
  col.x = SIDEW + Math.round((MW - SIDEW - COLW) / 2); col.y = 40;
  return { f, col };
}
const F = await screens(SEC, macFrame, "mac", MW, GAPX, ROWY, TOP, "macOS");
// 说明板：状态行全部取值、轻提示、图标、设置入口行、无障碍名称、交互
async function boardSec(b, title) { const v = AL(b, "说明 / " + title, "VERTICAL", { gap: 10 }); fillW(v); await tx(v, title, "type-section", TOK.mac.text2); return v; }
async function board(x, y) {
  const tk = TOK.mac, b = AL(SEC, "settings-connectors/说明板（状态行、轻提示、图标、入口行、无障碍名称、交互）", "VERTICAL", { gap: 28, pad: [40, 48, 48, 48], fill: solid("#FFFFFF"), r: 24 });
  b.counterAxisSizingMode = "FIXED"; b.resize(1200, 10); b.primaryAxisSizingMode = "AUTO"; b.x = x; b.y = y;
  await tx(b, "连接器 · 说明板", "type-page-title", tk.text);
  await tx(b, "规格：pam-muse-ref/specs/settings-connectors.md。只用 type-* 字号；除页头标题外文字居左；中英两套文案都在下面。", "type-caption", tk.text3, { fill: true });
  const s1 = await boardSec(b, "详情页状态行（状态点 + 状态文字）");
  for (const [c, zh, en, when] of [
    [tk.grey, "正在检查…", "Checking…", "进详情页时（只有当前是已连接才检查）"],
    [tk.green, "已连接 · m***@example.com", "Connected · m***@example.com", "检查通过；账号已打码"],
    [tk.amber, "账号或密码被拒绝", "Account or password was rejected", "检查时服务器拒绝了账号或密码"],
    [tk.amber, "暂时连不上服务器", "Can't reach the server right now", "检查时连不上服务器"],
    [tk.amber, "没能检查连接", "Couldn't check the connection", "检查出错、超时或断线"],
    [tk.grey, "未连接", "Not connected", "已在设置里断开"],
    [tk.grey, "未设置", "Not set up", "还没有填账号"]]) {
    const r = AL(s1, "状态 / " + zh, "HORIZONTAL", { gap: 12, cross: "CENTER" }); dot(r, c, 8);
    await tx(r, zh, "type-caption", tk.text3, { w: 230 }); await tx(r, en, "type-caption", tk.text3, { w: 280 }); await tx(r, when, "type-caption", tk.text2, { w: 520 });
  }
  const s2 = await boardSec(b, "轻提示（只在失败时出；成功不提示，行直接换到对应分区）");
  const tr = AL(s2, "轻提示样例", "HORIZONTAL", { gap: 16, cross: "CENTER" });
  for (const [s, plat] of [["没能连接，请稍后再试", "mac"], ["Couldn't connect. Try again later.", "mac"], ["没能断开连接，请稍后再试", "android"], ["Couldn't disconnect. Try again later.", "android"]]) {
    const t = TOK[plat], p = AL(tr, "轻提示 / " + s, "HORIZONTAL", { pad: [8, 16, 8, 16], fill: solid(t.toastBg), r: DIM[plat].toastR, cross: "CENTER" });
    await tx(p, s, "type-body", [t.toastFg, 1]);
  }
  await tx(s2, "左两个：桌面底部轻提示（胶囊）；右两个：Android 底部提示条（圆角 16）。", "type-caption", tk.text3);
  const s3 = await boardSec(b, "连接器图标（线性图标放在 32×32、圆角 8、白底加 1 像素浅边的方块里，不用品牌 logo）");
  const ir = AL(s3, "图标样例", "HORIZONTAL", { gap: 24, cross: "CENTER" });
  for (const [k, n] of [["letter", "邮箱"], ["calendar", "日历"], ["plug", "其他连接器（兜底）"]]) {
    const g = AL(ir, "图标 / " + n, "HORIZONTAL", { gap: 8, cross: "CENTER" }); icoBox(g, k, 32, 20, tk); await tx(g, n, "type-caption", tk.text2);
  }
  const s4 = await boardSec(b, "设置里的入口行（第一组第一行；分组和行样式归 settings-structure，这里只定图标和文字）");
  const er = AL(s4, "入口行 / 连接器", "HORIZONTAL", { gap: 12, pad: [0, 16, 0, 16], fill: solid(tk.card), r: 16, cross: "CENTER" });
  er.strokes = [solid(tk.divider[0], tk.divider[1])]; er.strokeWeight = 1; er.strokeAlign = "INSIDE";
  er.primaryAxisSizingMode = "FIXED"; er.counterAxisSizingMode = "FIXED"; er.resize(360, 52);
  ic(er, "grid4", 24, tk.text2); await tx(er, "连接器 / Connectors", "type-body", tk.text, { fill: true }); ic(er, "chev", 20, tk.text3);
  const s5 = await boardSec(b, "无障碍名称");
  for (const s of ["行：「邮箱，已连接」/ \"Email, Connected\"；「日历，未连接」/ \"Calendar, Not connected\"",
    "可用行的按钮：「连接 日历」/ \"Connect Calendar\"；返回钮：「返回」/ \"Back\"",
    "搜索框标签：「搜索连接器」/ \"Search connectors\"；清空钮：「清空搜索」/ \"Clear search\""]) await tx(s5, s, "type-body", tk.text, { fill: true });
  const s6 = await boardSec(b, "交互");
  for (const s of ["已连接行整行可点，进详情；可用行点「连接」直接连接，点行的其他地方进详情；未设置行整行进详情。",
    "「断开连接」直接生效，不弹确认；断开后这一行回到「可用」，右侧是「连接」。",
    "搜索按名称、说明、别名（如 imap、收件箱）做不区分大小写的包含匹配；某个分区没有行就连分区名一起隐藏。"]) await tx(s6, s, "type-body", tk.text, { fill: true });
  return b;
}
const B = await board(80 + 3 * (MW + GAPX), TOP + 2 * ROWY);
label(SEC, "说明板（两端共用）", "", B.x, B.y, 1200);
const pos = fit(SEC, P1);
return { page: "1 macOS", section: SEC.id, type: SEC.type, fresh, pos, sidebar: !!SIDE, frames: Object.fromEntries(Object.entries(F).map(([k, f]) => [k, f.id])), board: B.id, links: LINKS };
