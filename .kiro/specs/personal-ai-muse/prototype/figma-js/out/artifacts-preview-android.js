const VARIANT = "android";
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
// 干什么：产物预览页各类型与状态 frame（规格 specs/artifacts-preview.md §2 A–E、§3 文案）：`2 Android` 412 宽、`1 macOS` 1440 宽各一排，名字前缀 "artifacts-preview/"
// 怎么跑：sh build.sh artifacts-preview@android artifacts-preview@mac，再用 artifacts-preview-run.sh 执行（幂等：先删本页所有 "artifacts-preview/" 开头的顶层节点再建）
// 需要：lib.js；本地 text styles type-*（type-styles.js），代码等宽另建 type-code；第 0 页组件「导航 / 侧边栏 · 桌面」（nav.js）；A1 45:2、M1 20:2 取底色
const PFX = "artifacts-preview/";
const ACC = "#0860F0", SEC = "#5B5E62", TER = "#7A7C80", LINE = "#E3E5E8", RED = "#D93025";
const AND = VARIANT === "android";
const styles = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); styles[s.name] = s.id; }
// 代码等宽字号：13/20，没有就建（只此一个新增 style）
if (!styles["type-code"]) {
  const mono = ["SF Mono", "Menlo", "JetBrains Mono", "Roboto Mono", "Courier New"].map(f => av.find(x => x.fontName.family === f && x.fontName.style === "Regular")).find(Boolean)
    || av.find(x => x.fontName.family === FAM);
  await figma.loadFontAsync(mono.fontName);
  const st = figma.createTextStyle(); st.name = "type-code"; st.fontName = mono.fontName; st.fontSize = 13;
  st.lineHeight = { unit: "PIXELS", value: 20 }; st.description = "代码、JSON、等宽内容 · 产物预览（artifacts-preview）";
  styles["type-code"] = st.id;
} else { const st = await figma.getStyleByIdAsync(styles["type-code"]); await figma.loadFontAsync(st.fontName); }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (styles[st]) await t.setTextStyleIdAsync(styles[st]);
  t.textAlignHorizontal = o.align ?? "LEFT";
  return t;
}
const P = {
  back: "M15 18l-6-6 6-6", more: "M5 12h.01M12 12h.01M19 12h.01", prev: "M15 18l-6-6 6-6", next: "M9 6l6 6-6 6",
  share: "M12 3v12M8 7l4-4 4 4M5 13v6h14v-6", save: "M12 4v11M8 11l4 4 4-4M5 20h14", open: "M14 4h6v6M20 4l-9 9M18 14v6H4V6h6",
  copy: "M9 9h11v11H9zM5 15V4h11", trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13", dl: "M12 4v11M8 11l4 4 4-4M5 20h14",
  file: "M7 3h7l5 5v13H7zM14 3v5h5", wifi: "M2 9a15 15 0 0 1 20 0M5 12.5a10 10 0 0 1 14 0M8.5 16a5 5 0 0 1 7 0M12 19.5h.01",
  alert: "M12 3l10 18H2zM12 10v5M12 18h.01",
};
function ic(parent, k, size = 20, color = INK) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${P[k]}"/></svg>`, "图标/" + k);
}
// 中英文案（§3；全部自定，Muse 未取证）
const L = {
  zh: { back: "返回", more: "更多", download: "下载", share: "分享", openWith: "用其他应用打开", saveDl: "保存到“下载”", copy: "复制全文", del: "删除", cancel: "取消",
    delT: t => `删除“${t}”？`, delB: "删除后，产物页和聊天里的文件卡都打不开了。", deleted: "这个产物已删除", offline: "连接断开，恢复后会自动加载",
    fail: "没加载出来", retry: "重试", empty: "内容为空", trunc: "文件较大，只显示了开头。完整内容请下载。", csvTrunc: "只显示前 1000 行",
    noPreview: "这种文件不能直接预览", open: "打开", downloading: p => `正在下载 ${p}%`, slidePrev: "上一页", slideNext: "下一页" },
  en: { back: "Back", more: "More", download: "Download", share: "Share", openWith: "Open in another app", saveDl: "Save to Downloads", copy: "Copy all text", del: "Delete", cancel: "Cancel",
    delT: t => `Delete “${t}”?`, delB: "It won’t open from Artifacts or from the file card in chat.", deleted: "This artifact was deleted", offline: "Disconnected. It will load when the connection is back.",
    fail: "Couldn’t load", retry: "Try again", empty: "This file is empty", trunc: "Large file: showing the beginning only. Download it for the full file.", csvTrunc: "Showing the first 1,000 rows",
    noPreview: "This file can’t be previewed here", open: "Open", downloading: p => `Downloading ${p}%`, slidePrev: "Previous slide", slideNext: "Next slide" },
};
// 示例产物（自定内容，不用 Meta 素材）
const C = {
  zh: { doc: "周末露营装备清单", html: "露营路线介绍（演示）", img: "营地日落.jpg", code: "sort_photos.py", csv: "10 月账单.csv", pdf: "营地预订确认.pdf",
    docx: "露营分工安排.docx", zip: "照片原图.zip", log: "同步记录.txt", blank: "备忘.md",
    docBody: [["h", "周末露营装备清单"], ["p", "按两个人、两晚准备。出发前一天晚上再对一遍。"], ["h2", "过夜"],
      ["task", "帐篷（含地钉、防风绳）", true], ["task", "睡袋两条，舒适温度 5℃ 以下", true], ["task", "防潮垫", false],
      ["h2", "做饭"], ["li", "卡式炉 + 气罐两罐"], ["li", "套锅、折叠刀、打火机"], ["quote", "营地晚上 8 点后禁止明火，烧烤要早点开始。"],
      ["table", [["物品", "谁带", "备注"], ["帐篷", "我", "三人帐"], ["炉具", "小林", "带备用气罐"], ["灯", "我", "头灯两个"]]]],
    docx_meta: "DOCX · 48 KB · 3 页", docx_desc: "四个人的出发时间、开车路线和每人负责带的东西。", zip_meta: "ZIP · 212 MB", pdf_pages: "1 / 2",
    csv: [["日期", "商户", "类别", "金额"], ["10-02", "盒马", "买菜", "186.40"], ["10-05", "滴滴出行", "交通", "32.00"], ["10-08", "中国移动", "话费", "58.00"],
      ["10-12", "迪卡侬", "户外", "699.00"], ["10-15", "星巴克", "餐饮", "36.00"], ["10-19", "京东", "日用", "129.90"], ["10-23", "盒马", "买菜", "142.10"]],
    slide: ["第 2 段：第一天", "上午 9 点出发，走京承高速，11 点左右到营地", "下午搭帐篷、钓鱼，傍晚看日落"], slideNo: "2 / 6",
    logLines: ["10-30 07:10 开始同步相册", "10-30 07:11 新增照片 128 张", "10-30 07:12 跳过重复 6 张", "10-30 07:14 同步完成"] },
  en: { doc: "Weekend camping checklist", html: "Camping route (slides)", img: "campsite-sunset.jpg", code: "sort_photos.py", csv: "october-bills.csv", pdf: "campsite-booking.pdf",
    docx: "camping-roles.docx", zip: "photo-originals.zip", log: "sync-log.txt", blank: "notes.md",
    docBody: [["h", "Weekend camping checklist"], ["p", "For two people, two nights. Check it again the night before we leave."], ["h2", "Sleeping"],
      ["task", "Tent (stakes and guy lines)", true], ["task", "Two sleeping bags rated below 5°C", true], ["task", "Sleeping pads", false],
      ["h2", "Cooking"], ["li", "Camp stove + two gas canisters"], ["li", "Pot set, folding knife, lighter"], ["quote", "No open flames after 8 pm at the campsite, so start the barbecue early."],
      ["table", [["Item", "Who", "Notes"], ["Tent", "Me", "3-person"], ["Stove", "Lin", "Spare canister"], ["Lights", "Me", "Two headlamps"]]]],
    docx_meta: "DOCX · 48 KB · 3 pages", docx_desc: "Departure times, driving route and what each of the four of us brings.", zip_meta: "ZIP · 212 MB", pdf_pages: "1 / 2",
    csv: [], slide: [], slideNo: "2 / 6", logLines: [] },
};
const CODE = [
  "# 按拍摄月份把照片移到子文件夹",
  "import shutil",
  "from datetime import datetime",
  "from pathlib import Path",
  "",
  "SRC = Path(\"~/Pictures/导入\").expanduser()",
  "",
  "def month_of(p: Path) -> str:",
  "    t = datetime.fromtimestamp(p.stat().st_mtime)",
  "    return f\"{t.year}-{t.month:02d}\"",
  "",
  "for p in SRC.glob(\"*.jpg\"):",
  "    dest = SRC / month_of(p)",
  "    dest.mkdir(exist_ok=True)",
  "    shutil.move(str(p), dest / p.name)  # 同名会覆盖",
];
// Catppuccin Latte（MIT）：关键字、字符串、注释、数字、函数名、默认
const HL = { kw: "#8839EF", str: "#40A02B", com: "#8C8FA1", num: "#FE640B", fn: "#1E66F5", def: "#4C4F69", bg: "#EFF1F5" };
const KW = new Set(["import", "from", "def", "return", "for", "in", "if", "else", "True", "False", "None"]);
function tokens(line) {
  const out = []; let i = 0;
  const re = /(#.*$)|("(?:[^"\\]|\\.)*"|f"(?:[^"\\]|\\.)*")|(\b\d+\b)|([A-Za-z_][A-Za-z0-9_]*)|(\s+)|(.)/g;
  let m, prevDef = false;
  while ((m = re.exec(line))) {
    if (m[1]) out.push([m[1], HL.com]);
    else if (m[2]) out.push([m[2], HL.str]);
    else if (m[3]) out.push([m[3], HL.num]);
    else if (m[4]) { const w = m[4]; out.push([w, KW.has(w) ? HL.kw : prevDef ? HL.fn : HL.def]); prevDef = w === "def"; continue; }
    else out.push([m[0], HL.def]);
    if (!m[5]) prevDef = false;
  }
  return out;
}
const W = AND ? 412 : 1440, H = AND ? 915 : 900, SIDE = AND ? 20 : 24, COL = AND ? 372 : 760;
const shadow = (a = 0.08, y = 2, r = 8) => [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a }, offset: { x: 0, y }, radius: r, spread: 0, visible: true, blendMode: "NORMAL" }];
// 白色圆钮（Muse Android 顶栏）
function circle(parent, name, k) {
  const b = box(parent, name, 40, 40, solid("#FFFFFF"), 20); b.effects = shadow(); ic(b, k, 20); return b;
}
async function topBar(parent, lang, title) {
  const t = AL(parent, "顶栏", "HORIZONTAL", { gap: 10, pad: [8, AND ? 12 : 24, 8, AND ? 12 : 24], cross: "CENTER" }); fillW(t);
  circle(t, `返回（${L.zh.back} / ${L.en.back}）`, "back");
  const tt = await TS(t, title, "type-card-title", INK, { maxLines: 1 }); tt.layoutSizingHorizontal = "FILL"; tt.textAutoResize = "HEIGHT";
  circle(t, `更多（${L.zh.more} / ${L.en.more}）`, "more");
  return t;
}
// 内容区：doc = 文字栏（桌面 760 居中、文字居左）；canvas = 铺满的画布
function area(parent, mode, bg) {
  const a = AL(parent, mode === "doc" ? "内容区 · 文档栏" : "内容区 · 画布", "VERTICAL", { pad: mode === "doc" ? [8, SIDE, 28, SIDE] : [0, 0, 0, 0], fill: bg ? solid(bg) : null });
  fillW(a); a.layoutSizingVertical = "FILL"; a.clipsContent = true;
  if (mode === "doc") { a.counterAxisAlignItems = "CENTER"; const c = AL(a, "文字栏", "VERTICAL", { gap: 12 }); c.counterAxisSizingMode = "FIXED"; c.resize(COL, 10); c.primaryAxisSizingMode = "AUTO"; return c; }
  a.primaryAxisAlignItems = "CENTER"; a.counterAxisAlignItems = "CENTER"; return a;
}
async function pill(parent, label, kind = "primary", fill = AND) {
  const bg = kind === "primary" ? solid(ACC) : kind === "danger" ? solid(RED) : solid("#000000", 0.06);
  const p = AL(parent, "按钮 · " + label, "HORIZONTAL", { pad: [0, 20, 0, 20], fill: bg, r: 22, align: "CENTER", cross: "CENTER" });
  p.layoutSizingVertical = "FIXED"; p.resize(p.width, 44); if (fill) fillW(p);
  await TS(p, label, "type-card-title", kind === "secondary" ? INK : "#FFFFFF");
  return p;
}
async function docBody(c, lang) {
  for (const [k, a, b] of C[lang].docBody) {
    if (k === "h") await TS(c, a, "type-page-title", INK, { fill: true });
    else if (k === "h2") { const s = AL(c, "小标题", "VERTICAL", { pad: [8, 0, 0, 0] }); fillW(s); await TS(s, a, "type-card-title", INK, { fill: true }); }
    else if (k === "p") await TS(c, a, "type-body", INK, { fill: true });
    else if (k === "task" || k === "li") {
      const r = AL(c, (k === "task" ? "任务项 · " : "列表项 · ") + a, "HORIZONTAL", { gap: 10, pad: [0, 0, 0, 2] }); fillW(r);
      if (k === "task") { const cb = box(r, b ? "已勾选" : "未勾选", 18, 18, b ? solid(ACC) : null, 5); if (!b) { cb.strokes = [solid("#B8BBC0")]; cb.strokeWeight = 1.5; } else svg(cb, `<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12l5 5 9-10"/></svg>`, "勾"); }
      else await TS(r, "•", "type-body", SEC);
      await TS(r, a, "type-body", INK, { fill: true });
    } else if (k === "quote") {
      const q = AL(c, "引用", "VERTICAL", { pad: [2, 0, 2, 12] }); fillW(q);
      q.strokes = [solid("#D0D3D8")]; q.strokeLeftWeight = 3; q.strokeTopWeight = 0; q.strokeRightWeight = 0; q.strokeBottomWeight = 0;
      await TS(q, a, "type-body", SEC, { fill: true });
    } else if (k === "table") await table(c, a, false);
  }
}
async function table(c, rows, head) {
  const tb = AL(c, "表格（可横滑）", "VERTICAL", { r: 12, stroke: LINE }); fillW(tb); tb.clipsContent = true;
  for (const [i, row] of rows.entries()) {
    const r = AL(tb, i === 0 ? "表头（吸顶）" : "行 " + i, "HORIZONTAL", { fill: i === 0 ? solid("#F4F5F7") : null }); fillW(r);
    if (i > 0) { r.strokes = [solid(LINE)]; r.strokeTopWeight = 1; r.strokeBottomWeight = 0; r.strokeLeftWeight = 0; r.strokeRightWeight = 0; }
    for (const [j, cell] of row.entries()) {
      const cl = AL(r, "格", "HORIZONTAL", { pad: [9, 12, 9, 12] }); fillW(cl);
      await TS(cl, cell, i === 0 ? "type-caption" : "type-body", i === 0 ? SEC : INK, { fill: true, align: head && j === row.length - 1 && i > 0 ? "RIGHT" : "LEFT" });
    }
  }
  return tb;
}
async function codeBlock(c) {
  const b = AL(c, "代码块（不折行，可横滑）", "VERTICAL", { pad: [14, 16, 14, 16], fill: solid(HL.bg), r: 12 }); fillW(b); b.clipsContent = true;
  for (const line of CODE) {
    const t = await TS(b, line || " ", "type-code", HL.def);
    let i = 0; for (const [s, col] of tokens(line)) { if (s.length) t.setRangeFills(i, i + s.length, [solid(col)]); i += s.length; }
  }
}
async function fileBlock(c, lang, kind) {
  const l = L[lang], d = C[lang];
  const card = AL(c, "文件块", "VERTICAL", { gap: 12, pad: [16, 16, 16, 16], fill: solid("#FFFFFF"), r: 18, stroke: LINE }); fillW(card);
  const top = AL(card, "头", "HORIZONTAL", { gap: 12, cross: "CENTER" }); fillW(top);
  const badge = box(top, "类型色块", 44, 52, solid(kind === "docx" ? "#2B6BE6" : "#7A7C80"), 8);
  await TS(badge, kind === "docx" ? "DOCX" : "ZIP", "type-caption", "#FFFFFF", { align: "CENTER" });
  const col = AL(top, "文字", "VERTICAL", { gap: 2 }); fillW(col);
  await TS(col, kind === "docx" ? d.docx : d.zip, "type-card-title", INK, { fill: true, maxLines: 1 });
  await TS(col, kind === "docx" ? d.docx_meta : d.zip_meta, "type-caption", TER, { fill: true });
  await TS(card, kind === "docx" ? d.docx_desc : l.noPreview, "type-body", kind === "docx" ? INK : SEC, { fill: true });
  return card;
}
async function slidePage(a, lang) {
  const s = C.zh.slide;
  const pg = AL(a, "HTML 页面（页面自己的背景，沙箱内运行）", "VERTICAL", { gap: 14, pad: AND ? [48, 28, 28, 28] : [96, 120, 48, 120], fill: solid("#F2F6EE") });
  fillW(pg); pg.layoutSizingVertical = "FILL";
  await TS(pg, s[0], "type-page-title", "#1F3A2B", { fill: true });
  for (const x of s.slice(1)) { const r = AL(pg, "要点", "HORIZONTAL", { gap: 10 }); fillW(r); await TS(r, "•", "type-body", "#3C6E50"); await TS(r, x, "type-body", "#1F3A2B", { fill: true }); }
  const ph = figma.createRectangle(); ph.name = "路线图（页面内图片）"; ph.resize(10, AND ? 180 : 300); ph.cornerRadius = 14; ph.fills = [grad("#9CC5A1", "#5E9C76")]; pg.appendChild(ph); fillW(ph);
  const ctl = AL(a, "翻页（‹ 页码 ›，手机可左右滑）", "HORIZONTAL", { gap: 12, pad: [12, 0, AND ? 20 : 16, 0], cross: "CENTER", align: "CENTER" }); fillW(ctl);
  circle(ctl, `上一页（${L.zh.slidePrev} / ${L.en.slidePrev}）`, "prev");
  await TS(ctl, C[lang].slideNo, "type-caption", SEC);
  circle(ctl, `下一页（${L.zh.slideNext} / ${L.en.slideNext}）`, "next");
}
async function pdfPages(a) {
  a.primaryAxisAlignItems = "MIN"; a.itemSpacing = 16; a.paddingTop = 16; a.paddingBottom = 16;
  const pw = AND ? 372 : 640, ph = Math.round(pw * 1.414);
  for (const n of [1, 2]) {
    const p = AL(a, "PDF 第 " + n + " 页", "VERTICAL", { gap: 10, pad: AND ? [32, 28, 28, 28] : [56, 56, 56, 56], fill: solid("#FFFFFF") });
    p.primaryAxisSizingMode = "FIXED"; p.counterAxisSizingMode = "FIXED"; p.resize(pw, ph); p.effects = shadow(0.1, 1, 4);
    if (n === 1) { await TS(p, "营地预订确认", "type-page-title", INK, { fill: true }); await TS(p, "订单 2026-1031-0827 · 两晚 · 草地营位 B12", "type-caption", TER, { fill: true }); }
    for (let i = 0; i < 12; i++) { const r = figma.createRectangle(); r.name = "文字行"; r.resize(10, 8); r.cornerRadius = 4; r.fills = [solid("#E6E8EB")]; p.appendChild(r); r.layoutSizingHorizontal = i % 4 === 3 ? "FIXED" : "FILL"; if (i % 4 === 3) r.resize(pw * 0.45, 8); }
  }
}
async function message(c, lang, kind) {
  const l = L[lang];
  const m = AL(c, { fail: "加载失败", deleted: "已删除", offline: "离线", empty: "内容为空" }[kind], "VERTICAL", { gap: 12, pad: [24, 0, 0, 0] }); fillW(m);
  if (kind !== "empty") ic(m, { fail: "alert", deleted: "file", offline: "wifi" }[kind], 28, TER);
  await TS(m, { fail: l.fail, deleted: l.deleted, offline: l.offline, empty: l.empty }[kind], kind === "empty" ? "type-body" : "type-card-title", kind === "empty" ? TER : INK, { fill: true });
  if (kind === "fail") await pill(m, l.retry, "secondary", false);
  if (kind === "deleted") await pill(m, l.back, "secondary", false);
}
async function skeleton(c) {
  for (const [w, h] of [[0.6, 22], [1, 12], [1, 12], [0.85, 12], [0.4, 16], [1, 12], [0.92, 12], [0.7, 12]]) {
    const r = figma.createRectangle(); r.name = "骨架条"; r.resize(Math.round(COL * w), h); r.cornerRadius = h / 2; r.fills = [solid("#000000", 0.06)]; c.appendChild(r);
  }
}
// ⋯ 菜单：桌面 下载 / 复制全文 / — / 删除；Android 分享 / 保存到“下载” / 用其他应用打开 / 复制全文 / — / 删除（§2 B4）
async function menu(f, lang) {
  const l = L[lang];
  const m = AL(f, "⋯ 菜单（展开）", "VERTICAL", { pad: [6, 6, 6, 6], fill: solid("#FFFFFF"), r: 14, stroke: LINE });
  m.layoutPositioning = "ABSOLUTE"; m.counterAxisSizingMode = "FIXED"; m.resize(AND ? 240 : 220, 10); m.primaryAxisSizingMode = "AUTO"; m.effects = shadow(0.12, 6, 20);
  const items = AND ? [["share", l.share], ["save", l.saveDl], ["open", l.openWith], ["copy", l.copy]] : [["dl", l.download], ["copy", l.copy]];
  for (const [k, s] of items) { const it = AL(m, "菜单项 · " + s, "HORIZONTAL", { gap: 10, pad: [10, 32, 10, 12], r: 10, cross: "CENTER" }); fillW(it); ic(it, k, 18, SEC); await TS(it, s, "type-body"); }
  const dv = AL(m, "分隔线", "VERTICAL", { pad: [4, 8, 4, 8] }); fillW(dv);
  const ln = figma.createRectangle(); ln.name = "线"; ln.resize(10, 1); ln.fills = [solid("#000000", 0.08)]; dv.appendChild(ln); fillW(ln);
  const it = AL(m, "菜单项 · " + l.del + "（红）", "HORIZONTAL", { gap: 10, pad: [10, 32, 10, 12], r: 10, cross: "CENTER" }); fillW(it); ic(it, "trash", 18, RED); await TS(it, l.del, "type-body", RED);
  const more = f.findOne(n => n.name.startsWith("更多（"));
  const fb = f.absoluteBoundingBox, mb = more.absoluteBoundingBox;
  m.x = mb.x - fb.x + mb.width - m.width; m.y = mb.y - fb.y + mb.height + 6;
}
async function confirmDlg(f, lang, title) {
  const l = L[lang];
  const sc = figma.createRectangle(); sc.name = "遮罩"; f.appendChild(sc); sc.layoutPositioning = "ABSOLUTE"; sc.resize(W, H); sc.x = 0; sc.y = 0; sc.fills = [solid("#000000", 0.32)];
  const d = AL(f, "删除确认框", "VERTICAL", { gap: 12, pad: [22, 22, 18, 22], fill: solid("#FFFFFF"), r: 22 });
  d.layoutPositioning = "ABSOLUTE"; d.counterAxisSizingMode = "FIXED"; d.resize(AND ? 340 : 420, 10); d.primaryAxisSizingMode = "AUTO"; d.effects = shadow(0.18, 10, 30);
  await TS(d, l.delT(title), "type-card-title", INK, { fill: true });
  await TS(d, l.delB, "type-body", SEC, { fill: true });
  const r = AL(d, "按钮", "HORIZONTAL", { gap: 8, pad: [8, 0, 0, 0], align: "MAX" }); fillW(r);
  await pill(r, l.cancel, "secondary", false); await pill(r, l.del, "danger", false);
  d.x = Math.round((W - d.width) / 2); d.y = Math.round((H - d.height) / 2);
}
function toast(f, s) {
  const t = AL(f, "提示", "HORIZONTAL", { pad: [10, 16, 10, 16], fill: solid("#1F2023"), r: 20 }); t.layoutPositioning = "ABSOLUTE";
  return TS(t, s, "type-body", "#FFFFFF").then(() => { t.x = AND ? 20 : 212 + 24; t.y = H - t.height - (AND ? 40 : 28); });
}
const NAME = { doc: "文档（markdown）", menu: "⋯ 菜单展开", html: "HTML 演示（翻页）", image: "图片", code: "代码（高亮）", csv: "CSV 表格", pdf: "PDF",
  docx: AND ? "Office（docx，点“打开”交系统应用）" : "Office（docx，下载）", docxDl: "Office · 下载中", zip: "不能预览（zip）", confirm: "删除确认", loading: "加载中（骨架）",
  fail: "加载失败", deleted: "已删除", offline: "离线", empty: "内容为空", trunc: "大文件（只显示开头）", copied: "已复制提示" };
const ZH = ["doc", "menu", "html", "image", "code", "csv", "pdf", "docx", ...(AND ? ["docxDl"] : []), "zip", "confirm", "loading", "fail", "deleted", "offline", "empty", "trunc", "copied"];
const EN = ["doc", "menu", "docx", "confirm", "fail", "deleted", "offline"];
const pg = await figma.getNodeByIdAsync(AND ? "1:3" : "1:2");
await figma.setCurrentPageAsync(pg);
const bgSrc = await figma.getNodeByIdAsync(AND ? "45:2" : "20:2");
const BG = JSON.parse(JSON.stringify(bgSrc.fills));
let navComp = null;
if (!AND) { navComp = await figma.getNodeByIdAsync("121:274"); if (!navComp || navComp.type !== "COMPONENT") { const p0 = figma.root.children.find(p => p.name.startsWith("0 ")); await p0.loadAsync(); navComp = p0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面"); } }
for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();

async function screen(lang, key) {
  const l = L[lang], d = C[lang];
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${AND ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${NAME[key]}`;
  f.fills = BG; f.clipsContent = true;
  f.layoutMode = AND ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f;
  if (!AND) {
    const nav = navComp ? navComp.createInstance() : figma.createFrame(); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name === "选项卡 / 产物" ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏（整页，非弹层）", "VERTICAL"); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "18:35", "type-caption", INK);
  }
  const title = { html: d.html, image: d.img, code: d.code, csv: lang === "zh" ? "10 月账单.csv" : "october-bills.csv", pdf: d.pdf, docx: d.docx, docxDl: d.docx, zip: d.zip, empty: d.blank, trunc: C.zh.log }[key] ?? d.doc;
  await topBar(col, lang, title);
  if (key === "html") await slidePage(area(col, "canvas"), lang);
  else if (key === "image") {
    const a = area(col, "canvas", "#111112");
    const im = figma.createRectangle(); im.name = "图片（适应画布；点一下切 100%）"; const iw = AND ? 412 : 1000; im.resize(iw, Math.round(iw * 2 / 3));
    im.fills = [grad("#F6A35C", "#6B4BA8")]; a.appendChild(im);
  } else if (key === "pdf") await pdfPages(area(col, "canvas", "#E9EBEE"));
  else {
    const c = area(col, "doc");
    if (["doc", "menu", "confirm", "copied"].includes(key)) await docBody(c, lang);
    else if (key === "code") await codeBlock(c);
    else if (key === "csv") { await table(c, C.zh.csv, true); await TS(c, L.zh.csvTrunc, "type-caption", TER, { fill: true }); }
    else if (key === "docx" || key === "docxDl") {
      await fileBlock(c, lang, "docx");
      if (key === "docxDl") { const r = AL(c, "下载进度", "VERTICAL", { gap: 6 }); fillW(r); bar(r, COL, 0.42, solid(ACC)); await TS(r, l.downloading(42), "type-caption", TER); }
      else await pill(c, AND ? l.open : l.download, "primary");
    } else if (key === "zip") {
      await fileBlock(c, lang, "zip");
      if (AND) { const r = AL(c, "按钮", "HORIZONTAL", { gap: 8 }); fillW(r); const a = await pill(r, l.open, "primary"); const b = await pill(r, l.share, "secondary"); }
      else await pill(c, l.download, "primary");
    } else if (key === "loading") await skeleton(c);
    else if (["fail", "deleted", "offline", "empty"].includes(key)) await message(c, lang, key);
    else if (key === "trunc") {
      for (const x of C.zh.logLines) await TS(c, x, "type-body", INK, { fill: true });
      const n = AL(c, "截断说明", "VERTICAL", { pad: [12, 0, 0, 0] }); fillW(n); await TS(n, L.zh.trunc, "type-caption", TER, { fill: true });
    }
  }
  if (key === "menu") await menu(f, lang);
  if (key === "confirm") await confirmDlg(f, lang, title);
  if (key === "copied") await toast(f, lang === "zh" ? "已复制" : "Copied");
  return f;
}
const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height));
const left = Math.min(...pg.children.map(n => n.x));
const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
label.characters = "产物预览 · 各类型与状态（规格 specs/artifacts-preview.md §2–§3）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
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
return { page: pg.name, nav: !!navComp, codeStyle: styles["type-code"], frames: out };
