const VARIANT = "android";
// 统一图标集（design/icons/svg，Lucide 1.64.0 ISC + custom）；由 figma-direct.py 按用到的概念注入，不要手改
const PI_SVG = {"menu":["M5 9h14","M5 15h14"],"more":["M11 12a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z","M18 12a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z","M4 12a1 1 0 1 0 2 0a1 1 0 1 0 -2 0Z"],"search":["m21 21-4.34-4.34","M3 11a8 8 0 1 0 16 0a8 8 0 1 0 -16 0Z"],"close":["M18 6 6 18","m6 6 12 12"],"pin":["M12 17v5","M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"],"image":["M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2Z","M7 9a2 2 0 1 0 4 0a2 2 0 1 0 -4 0Z","m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"],"file":["M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z","M14 2v5a1 1 0 0 0 1 1h5","M10 9H8","M16 13H8","M16 17H8"],"list":["M3 5h.01","M3 12h.01","M3 19h.01","M8 5h13","M8 12h13","M8 19h13"],"globe":["M2 12a10 10 0 1 0 20 0a10 10 0 1 0 -20 0Z","M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20","M2 12h20"],"grid":["M4 3h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z","M15 3h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z","M15 14h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z","M4 14h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z"],"rows":["M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2Z","M21 9H3","M21 15H3"],"slides":["M5 4h14a2 2 0 0 1 2 2v8a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-8a2 2 0 0 1 2 -2Z","M12 16v4","M8 20h8","M7 9h6","M7 12h4"],"table":["M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-12a2 2 0 0 1 2 -2Z","M3 10h18","M3 15h18","M9 4v16"],"code":["m8 7-5 5 5 5","m16 7 5 5-5 5","m13.5 5-3 14"],"pdf":["M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8l6 6v12a2 2 0 0 1-2 2z","M14 2v6h6","M8 13h8","M8 17h5"]};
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
// 干什么：产物列表各状态 frame（规格 specs/artifacts-list.md §2 A–F、§3 文案，AL-40）：`2 Android` 412 宽、`1 macOS` 1440 宽各一排，名字前缀 "artifacts-list/"；
//        旧 M9（桌面）/ A6（Android）帧名后加「（已由 artifacts-list/ 取代）」，里面若有“排序”控件就隐藏（§C3：排序由 Core 定，界面不给排序）
// 怎么跑：python3 figma-direct.py artifacts-list@mac shots（或 @android）（幂等：先删本页所有 "artifacts-list/" 开头的顶层节点再建）
// 需要：lib.js；figma-direct.py 注入的 PI()；本地 text styles type-*（type-styles.js）；第 0 页组件「导航 / 侧边栏 · 桌面」（nav.js）；A1 45:2、M1 20:2 取底色
const PFX = "artifacts-list/";
const ACC = "#0860F0", SEC = "#5B5E62", TER = "#7A7C80", LINE = "#E3E5E8", RED = "#D93025", FILL = "#F1F2F4";
const AND = VARIANT === "android";
const styles = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); styles[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (styles[st]) await t.setTextStyleIdAsync(styles[st]);
  t.textAlignHorizontal = o.align ?? "LEFT";
  return t;
}
// 图标：统一图标集（design/icons/svg），PI() 由 figma-direct.py 注入；尺寸只用 16 / 20 / 24
const ic = (parent, k, size = 20, color = INK) => PI(parent, k, size, color);
// 8 类：图标 + 色块颜色（与 web pages/Artifacts.tsx、Android ui/Artifacts.kt 同表）
const TY = { doc: ["file", "#2B579A"], slides: ["slides", "#D24726"], sheet: ["table", "#217346"], web: ["globe", "#7A5AF8"], code: ["code", "#5F6368"], image: ["image", "#0F9D9A"], pdf: ["pdf", "#D93025"] };
// 中英文案（§3；自定，Muse 未取证）
const L = {
  zh: { title: "产物", search: "搜索产物", all: "全部", types: { doc: "文档", slides: "幻灯片", sheet: "表格", web: "网页", code: "代码", image: "图片", pdf: "PDF" },
    count: n => `${n} 个结果`, pin: "置顶", unpin: "取消置顶", copy: "复制链接", dl: AND ? "保存到“下载”" : "下载", del: "删除", cancel: "取消",
    delT: t => `删除“${t}”？`, delB: "删除后，产物页和聊天里的文件卡都打不开了，我生成的文件也会一起删掉。删除后不能撤销。",
    emptyT: "还没有产物", emptyB: "我替你做的文档、幻灯片、表格和网页会放在这里。", none: "没有找到相关的产物", clearS: "清除搜索", fail: "没加载出来", retry: "重试",
    yest: "昨天", deleted: "已删除", q: "露营" },
  en: { title: "Artifacts", search: "Search artifacts", all: "All", types: { doc: "Document", slides: "Slides", sheet: "Spreadsheet", web: "Web page", code: "Code", image: "Image", pdf: "PDF" },
    count: n => n === 1 ? "1 result" : `${n} results`, pin: "Pin", unpin: "Unpin", copy: "Copy link", dl: AND ? "Save to Downloads" : "Download", del: "Delete", cancel: "Cancel",
    delT: t => `Delete “${t}”?`, delB: "It won’t open from Artifacts or from the file card in chat, and the files I made for it will be deleted too. This can’t be undone.",
    emptyT: "No artifacts yet", emptyB: "Documents, slides, spreadsheets and web pages I make for you will show up here.", none: "No matching artifacts", clearS: "Clear search", fail: "Couldn’t load", retry: "Try again",
    yest: "Yesterday", deleted: "Deleted", q: "camp" },
};
// 示例产物（自定内容，不用 Meta 素材）；sub 用大写后缀的是 Office 文件（与聊天文件卡同一说法）
const ITEMS = {
  zh: [["doc", "周末露营装备清单", "文档", "10:24", true], ["slides", "露营路线介绍", "PPTX", "昨天 21:10"], ["sheet", "10 月账单", "XLSX", "昨天 18:02"],
    ["web", "家庭记账小工具", "网页", "10月28日"], ["pdf", "营地预订确认", "PDF", "10月27日"], ["code", "sort_photos.py", "代码", "10月25日"], ["image", "营地日落", "图片", "10月24日"]],
  en: [["doc", "Weekend camping checklist", "Document", "10:24", true], ["slides", "Camping route", "PPTX", "Yesterday 21:10"], ["sheet", "October bills", "XLSX", "Yesterday 18:02"],
    ["web", "Family budget tool", "Web page", "Oct 28"], ["pdf", "Campsite booking", "PDF", "Oct 27"], ["code", "sort_photos.py", "Code", "Oct 25"], ["image", "Campsite sunset", "Image", "Oct 24"]],
};
const W = AND ? 412 : 1440, H = AND ? 915 : 900, SIDE = 20, COL = AND ? 372 : 760;
const shadow = (a = 0.08, y = 2, r = 8) => [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a }, offset: { x: 0, y }, radius: r, spread: 0, visible: true, blendMode: "NORMAL" }];
function tyIcon(parent, k, size = 36) {
  const b = box(parent, "类型图标 · " + k, size, size, solid(TY[k][1]), Math.round(size * 0.28)); ic(b, TY[k][0], size >= 36 ? 20 : 16, "#FFFFFF"); return b;
}
// 标题行：页面标题（type-page-title）+ 右侧 40 填充圆钮（切换列表 / 网格）
async function head(col, lang, grid, any) {
  const r = AL(col, "标题行", "HORIZONTAL", { cross: "CENTER", pad: [16, 0, 8, 0] }); fillW(r);
  const t = await TS(r, L[lang].title, "type-page-title"); t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT";
  if (any) { const b = box(r, grid ? "切换为列表" : "切换为网格", 40, 40, solid(FILL), 20); ic(b, grid ? "rows" : "grid", 20); }
}
async function searchBox(col, lang, q) {
  const s = AL(col, "搜索框（整行）", "HORIZONTAL", { gap: 8, pad: [10, 14, 10, 14], fill: solid(FILL), r: 22, cross: "CENTER" }); fillW(s);
  ic(s, "search", 16, TER);
  const t = await TS(s, q || L[lang].search, "type-body", q ? INK : TER); t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT";
  if (q) { const c = box(s, "清除搜索", 28, 28, null, 14); ic(c, "close", 16, SEC); }
}
async function chips(col, lang, on = "all") {
  const r = AL(col, "类型筛选（单选，只列有的类型，横向滚动）", "HORIZONTAL", { gap: 8, pad: [6, 0, 6, 0] }); fillW(r); r.clipsContent = true;
  for (const k of ["all", "doc", "slides", "sheet", "web", "pdf", "code", "image"]) {
    const sel = k === on;
    const c = AL(r, "筛选 · " + k, "HORIZONTAL", { pad: [6, 14, 6, 14], fill: solid(sel ? INK : FILL), r: 16, cross: "CENTER" });
    await TS(c, k === "all" ? L[lang].all : L[lang].types[k], "type-caption", sel ? "#FFFFFF" : SEC);
  }
}
const pinMark = p => ic(p, "pin", 16, TER);
async function row(list, it, last) {
  const [k, title, sub, time, pinned] = it;
  const r = AL(list, "行 · " + title, "HORIZONTAL", { gap: 14, pad: [12, 0, 12, 0], cross: "CENTER" }); fillW(r); r.minHeight = 64;
  tyIcon(r, k);
  const c = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(c);
  const l1 = AL(c, "标题行", "HORIZONTAL", { gap: 6, cross: "CENTER" }); fillW(l1);
  await TS(l1, title, "type-card-title", INK, { maxLines: 1 }); if (pinned) pinMark(l1);
  await TS(c, `${sub} · ${time}`, "type-caption", TER, { maxLines: 1 });
  const m = box(r, "⋯ 更多（40）", 40, 40, null, 20); ic(m, "more", 20, SEC);
  if (!last) { const d = AL(list, "分隔线（从文字起点）", "HORIZONTAL", { pad: [0, 0, 0, 50] }); fillW(d); const ln = figma.createRectangle(); ln.name = "线"; ln.resize(10, 1); ln.fills = [solid("#000000", 0.08)]; d.appendChild(ln); fillW(ln); }
  return r;
}
async function tile(parent, it, w) {
  const [k, title, sub, time, pinned] = it;
  const c = AL(parent, "卡 · " + title, "VERTICAL", { fill: solid("#FFFFFF"), r: 16 }); c.counterAxisSizingMode = "FIXED"; c.resize(w, 10); c.primaryAxisSizingMode = "AUTO"; c.effects = shadow(0.06, 1, 6); c.clipsContent = true;
  const cv = box(c, k === "slides" || k === "doc" || k === "image" ? "画布 · 缩略图（pptx/docx 首页、图片原图）" : "画布 · 类型色块（图标居中）", w, 96, solid(TY[k][1], 0.14), 0);
  if (k === "slides") { cv.fills = [grad("#F2F6EE", "#DCE9DA")]; await TS(cv, title, "type-card-title", "#1F3A2B"); }
  else if (k === "image") cv.fills = [grad("#F6A35C", "#6B4BA8")];
  else if (k === "doc") { cv.fills = [solid("#FFFFFF")]; cv.strokes = [solid(LINE)]; cv.strokeWeight = 1; await TS(cv, title, "type-caption", INK); }
  else tyIcon(cv, k, 48);
  const tx = AL(c, "文字", "VERTICAL", { gap: 2, pad: [10, 12, 12, 12] }); fillW(tx);
  await TS(tx, title, "type-card-title", INK, { fill: true, maxLines: 2 });
  await TS(tx, `${sub} · ${time}`, "type-caption", TER, { fill: true, maxLines: 1 });
  if (pinned) { const p = box(c, "置顶图钉（左上）", 20, 20, solid("#FFFFFF"), 10); p.layoutPositioning = "ABSOLUTE"; p.x = 8; p.y = 8; pinMark(p); }
  const m = box(c, "⋯ 更多", 32, 32, solid("#FFFFFF", 0.9), 16); m.layoutPositioning = "ABSOLUTE"; m.x = w - 36; m.y = 4; ic(m, "more", 16, SEC);
}
async function stateLine(col, text, action) {
  const s = AL(col, "状态（居左）", "VERTICAL", { gap: 4, pad: [8, 0, 0, 0] }); fillW(s);
  await TS(s, text, "type-body", SEC, { fill: true });
  if (action) await TS(s, action, "type-body", ACC);
}
async function menu(f, lang, anchor) {
  const l = L[lang];
  const m = AL(f, "⋯ 菜单（展开；右键时从鼠标位置弹出）", "VERTICAL", { pad: [6, 6, 6, 6], fill: solid("#FFFFFF"), r: 16, stroke: LINE });
  m.layoutPositioning = "ABSOLUTE"; m.counterAxisSizingMode = "FIXED"; m.resize(AND ? 240 : 220, 10); m.primaryAxisSizingMode = "AUTO"; m.effects = shadow(0.12, 6, 20);
  for (const s of [l.unpin, l.copy, l.dl]) { const it = AL(m, "菜单项 · " + s, "HORIZONTAL", { pad: [10, 12, 10, 12], r: 10 }); fillW(it); await TS(it, s, "type-body"); }
  const dv = AL(m, "分隔线", "VERTICAL", { pad: [4, 6, 4, 6] }); fillW(dv);
  const ln = figma.createRectangle(); ln.name = "线"; ln.resize(10, 1); ln.fills = [solid("#000000", 0.08)]; dv.appendChild(ln); fillW(ln);
  const it = AL(m, "菜单项 · " + l.del + "（红）", "HORIZONTAL", { pad: [10, 12, 10, 12], r: 10 }); fillW(it); await TS(it, l.del, "type-body", RED);
  const fb = f.absoluteBoundingBox, ab = anchor.absoluteBoundingBox;
  m.x = ab.x - fb.x + ab.width - m.width; m.y = ab.y - fb.y + ab.height + 4;
}
async function confirmDlg(f, lang, title) {
  const l = L[lang];
  const sc = figma.createRectangle(); sc.name = "遮罩"; f.appendChild(sc); sc.layoutPositioning = "ABSOLUTE"; sc.resize(W, H); sc.x = 0; sc.y = 0; sc.fills = [solid("#000000", 0.32)];
  const d = AL(f, "删除确认框", "VERTICAL", { gap: 12, pad: [22, 22, 18, 22], fill: solid("#FFFFFF"), r: 22 });
  d.layoutPositioning = "ABSOLUTE"; d.counterAxisSizingMode = "FIXED"; d.resize(AND ? 340 : 420, 10); d.primaryAxisSizingMode = "AUTO"; d.effects = shadow(0.18, 10, 30);
  await TS(d, l.delT(title), "type-card-title", INK, { fill: true });
  await TS(d, l.delB, "type-body", SEC, { fill: true });
  const r = AL(d, "按钮", "HORIZONTAL", { gap: 16, pad: [8, 0, 0, 0], align: "MAX" }); fillW(r);
  await TS(r, l.cancel, "type-body", INK); await TS(r, l.del, "type-body", RED);
  d.x = Math.round((W - d.width) / 2); d.y = Math.round((H - d.height) / 2);
}
const NAME = { list: "列表（默认）", grid: "网格（缩略图 / 类型色块）", filter: "搜索 + 筛选 + 计数", menu: "⋯ 菜单展开", confirm: "删除确认", empty: "空态", none: "无结果", fail: "加载失败" };
const ZH = ["list", "grid", "filter", "menu", "confirm", "empty", "none", "fail"];
const EN = ["list", "grid", "filter", "menu", "confirm", "empty", "none", "fail"];
const pg = await figma.getNodeByIdAsync(AND ? "1:3" : "1:2");
await figma.setCurrentPageAsync(pg);
const bgSrc = await figma.getNodeByIdAsync(AND ? "45:2" : "20:2");
const BG = JSON.parse(JSON.stringify(bgSrc.fills));
let navComp = null;
if (!AND) { navComp = await figma.getNodeByIdAsync("121:274"); if (!navComp || navComp.type !== "COMPONENT") { const p0 = figma.root.children.find(p => p.name.startsWith("0 ")); await p0.loadAsync(); navComp = p0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面"); } }
for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
// 旧 M9（桌面）/ A6（Android）产物帧：以本组 artifacts-list/ 帧为准，名字后加取代标记；
// 里面只要有文字正好是「排序 / Sort …」的控件就隐藏那个控件（文字本身或只包着这段文字的父节点），不碰标题等其他文字
const OLD = "（已由 artifacts-list/ 取代）", sortRemoved = [], old = [];
for (const fr of pg.children.filter(n => n.type === "FRAME" && (AND ? /^A6\b/ : /^M9\b/).test(n.name))) {
  if (!fr.name.endsWith(OLD)) fr.name += OLD;
  old.push(`${fr.name} ${fr.id}`);
  for (const t of fr.findAll(n => n.type === "TEXT" && /^\s*(排序|Sort)\b/.test(n.characters))) {
    const p = t.parent, solo = p && p !== fr && p.findAll(n => n.type === "TEXT").length === 1;
    const host = solo ? p : t;
    sortRemoved.push(`${fr.name} / ${host.name} ${host.id}`); try { host.remove(); } catch (e) { host.visible = false; } // 实例内节点不能删，改为隐藏
  }
}

async function screen(lang, key) {
  const l = L[lang], items = ITEMS[lang];
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${AND ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${NAME[key]}`;
  f.fills = BG; f.clipsContent = true;
  f.layoutMode = AND ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let main = f;
  if (!AND) {
    const nav = navComp ? navComp.createInstance() : figma.createFrame(); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name === "选项卡 / 产物" ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL";
    main = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [24, 0, 0, 0] }); main.layoutSizingHorizontal = "FILL"; main.layoutSizingVertical = "FILL";
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "18:35", "type-caption", INK);
    const tb = AL(f, "顶部栏（壳层，归 shell）", "HORIZONTAL", { pad: [0, 0, 0, 0] }); fillW(tb); tb.minHeight = 56;
  }
  const col = AL(main, "内容栏（标题、搜索、条目同一左缘）", "VERTICAL", { gap: 4, pad: [0, AND ? SIDE : 0, 24, AND ? SIDE : 0] });
  if (AND) fillW(col); else { col.counterAxisSizingMode = "FIXED"; col.resize(COL, 10); col.primaryAxisSizingMode = "AUTO"; }
  const any = key !== "empty", grid = key === "grid";
  await head(col, lang, grid, any);
  if (key === "fail") { await stateLine(col, l.fail, l.retry); return f; }
  if (key === "empty") { const s = AL(col, "空态（两行居左，无按钮）", "VERTICAL", { gap: 4, pad: [8, 0, 0, 0] }); fillW(s); await TS(s, l.emptyT, "type-body", SEC, { fill: true }); await TS(s, l.emptyB, "type-caption", TER, { fill: true }); return f; }
  const q = key === "filter" ? l.q : key === "none" ? "kayak" : "";
  await searchBox(col, lang, q);
  await chips(col, lang, key === "filter" ? "doc" : "all");
  if (key === "filter" || key === "none") await TS(col, l.count(key === "none" ? 0 : 1), "type-caption", TER);
  if (key === "none") { await stateLine(col, l.none, l.clearS); return f; }
  const shown = key === "filter" ? items.filter(x => x[0] === "doc") : items;
  if (grid) {
    const gw = AND ? Math.floor((COL - 10) / 2) : Math.floor((COL - 20) / 3);
    const g = AL(col, "网格", "HORIZONTAL", { gap: 10, pad: [6, 0, 0, 0] }); fillW(g); g.layoutWrap = "WRAP"; g.counterAxisSpacing = 10;
    for (const it of shown) await tile(g, it, gw);
  } else {
    const list = AL(col, "列表", "VERTICAL"); fillW(list);
    for (const [i, it] of shown.entries()) await row(list, it, i === shown.length - 1);
  }
  if (key === "menu") await menu(f, lang, f.findOne(n => n.name === "⋯ 更多（40）"));
  if (key === "confirm") await confirmDlg(f, lang, items[1][1]);
  return f;
}
const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height));
const left = Math.min(...pg.children.map(n => n.x));
const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
label.characters = "产物列表 · 各状态（规格 specs/artifacts-list.md §2–§3，AL-40）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
const out = [];
let y = label.y + 120;
for (const [lang, keys] of [["zh", ZH], ["en", EN]]) {
  let x = left;
  for (const k of keys) {
    const f = await screen(lang, k); f.x = x; f.y = y; x += W + (AND ? 80 : 120);
    out.push({ id: f.id, name: f.name });
  }
  y += H + 200;
}
return { page: pg.name, nav: !!navComp, old, sortRemoved, frames: out };
