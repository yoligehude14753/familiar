// 统一图标集（design/icons/svg，Lucide 1.64.0 ISC + custom）；由 figma-direct.py 按用到的概念注入，不要手改
const PI_SVG = {"memory":["M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H19a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H6.5a1 1 0 0 1 0-5H20","M8.62 9.8A2.25 2.25 0 1 1 12 6.836a2.25 2.25 0 1 1 3.38 2.966l-2.626 2.856a.998.998 0 0 1-1.507 0z"],"back":["m15 18-6-6 6-6"],"chev":["m9 18 6-6-6-6"],"tool":["M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.106-3.105c.32-.322.863-.22.983.218a6 6 0 0 1-8.259 7.057l-7.91 7.91a1 1 0 0 1-2.999-3l7.91-7.91a6 6 0 0 1 7.057-8.259c.438.12.54.662.219.984z"],"bell":["M10.268 21a2 2 0 0 0 3.464 0","M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326"],"lock":["M5 11h14a2 2 0 0 1 2 2v7a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-7a2 2 0 0 1 2 -2Z","M7 11V7a5 5 0 0 1 10 0v4"],"info":["M2 12a10 10 0 1 0 20 0a10 10 0 1 0 -20 0Z","M12 16v-4","M12 8h.01"],"grid4":["M4 3h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z","M15 3h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z","M15 14h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z","M4 14h5a1 1 0 0 1 1 1v5a1 1 0 0 1 -1 1h-5a1 1 0 0 1 -1 -1v-5a1 1 0 0 1 1 -1Z"],"hand":["M18 11V6a2 2 0 0 0-2-2a2 2 0 0 0-2 2","M14 10V4a2 2 0 0 0-2-2a2 2 0 0 0-2 2v2","M10 10.5V6a2 2 0 0 0-2-2a2 2 0 0 0-2 2v8","M18 8a2 2 0 1 1 4 0v6a8 8 0 0 1-8 8h-2c-2.8 0-4.5-.86-5.99-2.34l-3.6-3.6a2 2 0 0 1 2.83-2.82L7 15"],"device-glasses":["M4.5 2h6a1.5 1.5 0 0 1 1.5 1.5v12a1.5 1.5 0 0 1 -1.5 1.5h-6a1.5 1.5 0 0 1 -1.5 -1.5v-12a1.5 1.5 0 0 1 1.5 -1.5Z","M7.5 14h.01","M8.5 19a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0Z","M16.5 19a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0 -5 0Z","M13.5 19c.5-.7 2.5-.7 3 0","M21.5 18.5 20.6 15"],"brush":["m11 10 3 3","M6.5 21A3.5 3.5 0 1 0 3 17.5a2.62 2.62 0 0 1-.708 1.792A1 1 0 0 0 3 21z","M9.969 17.031 21.378 5.624a1 1 0 0 0-3.002-3.002L6.967 14.031"],"house-keyhole":["M3 10a2 2 0 0 1 .709-1.528l7-6a2 2 0 0 1 2.582 0l7 6A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z","M10 12.5a2 2 0 1 0 4 0a2 2 0 1 0 -4 0Z","M12 14.5v3"],"phone-badge":["M13 2H7a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2v-8","M11 18h.01","M15 6a3 3 0 1 0 6 0a3 3 0 1 0 -6 0Z"]};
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
// 干什么：settings-structure 原型（规格 specs/settings-structure.md §3–§6、§12）：`2 Android` 412×915、`1 macOS` 1440×900 各一组设置根页与关于页（中英）；名字前缀 "settings-structure/"；旧 M10 / M10b 和 #360 的 R1 / MS1 / D5 帧名后加「（旧，见 settings-structure/）」
// 怎么跑：python3 figma-direct.py settings-structure shots（拼 lib.js + 本文件，注入统一图标集后直接调 figma MCP；幂等：先删两页上 "settings-structure/" 开头的顶层节点再建）
// 需要：lib.js；本地 text styles type-*；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取底色
const PFX = "settings-structure/";
const SEC = "#5B5E62", TER = "#8E9196", LINE = "#EAEAEA", BLUE = "#0860F0";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = o.center ? "CENTER" : "LEFT";
  return t;
}
// 自绘线性图标（24 网格、1.6 描边），不用 Meta 素材
// 图标：统一图标集（design/icons/svg，描边 1.5），PI() 由 figma-direct.py 注入；尺寸只用 16 / 20 / 24；概念名与 web Settings.tsx、Android SettingsScreen.kt 同表
const ic = (parent, k, size = 24, color = SEC) => PI(parent, k, size, color);
// 文案（§11）。账号卡名字为示例数据
const L = {
  zh: {
    settings: "设置", back: "返回", name: "小王", noName: "未设置称呼",
    rows: [[["grid4", "连接器"], ["hand", "权限"], ["device-glasses", "设备"]],
      [["bell", "通知"], ["brush", "外观"], ["house-keyhole", "应用锁"], ["phone-badge", "设为默认助手", "and"]],
      [["memory", "记忆"], ["tool", "技能"]],
      [["lock", "数据控制"], ["info", "报告问题"], ["info", "关于", "about"]]],
    ready: "新版本已就绪", about: "关于", version: "版本 0.1.0 (434099)",
    st: { idle: "检查更新", checking: "正在检查…", latest: "已是最新版本", downloading: "正在下载 0.1.0…", ready: "安装更新（0.1.0）", failed: "检查失败，点按重试" },
    dev: "开发者选项", devOff: "关闭开发者选项",
  },
  en: {
    settings: "Settings", back: "Back", name: "Sam", noName: "No name yet",
    rows: [[["grid4", "Connectors"], ["hand", "Permissions"], ["device-glasses", "Devices"]],
      [["bell", "Notifications"], ["brush", "Appearance"], ["house-keyhole", "App lock"], ["phone-badge", "Set as default assistant", "and"]],
      [["memory", "Memory"], ["tool", "Skills"]],
      [["lock", "Data controls"], ["info", "Report an issue"], ["info", "About", "about"]]],
    ready: "Update ready", about: "About", version: "Version 0.1.0 (434099)",
    st: { idle: "Check for updates", checking: "Checking…", latest: "You're up to date", downloading: "Downloading 0.1.0…", ready: "Install update (0.1.0)", failed: "Couldn't check. Tap to retry." },
    dev: "Developer options", devOff: "Turn off developer options",
  },
};
function rule(parent) { const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid(LINE)]; parent.appendChild(d); fillW(d); return d; }
function group(parent, name) { return fillW(AL(parent, "分组 · " + name, "VERTICAL", { fill: solid("#FFFFFF"), r: 18, stroke: "#E3E5E8" })); }
async function navRow(parent, icon, label, o = {}) {
  const r = AL(parent, "行 · " + label, "HORIZONTAL", { gap: 14, pad: [16, 16, 16, 16], cross: "CENTER" }); fillW(r);
  if (icon) ic(r, icon, 24, SEC);
  const t = await TS(r, label, "type-body", INK, { fill: true }); t.layoutSizingHorizontal = "FILL";
  if (o.ready) { const d = AL(r, "新版本已就绪", "HORIZONTAL", { gap: 6, cross: "CENTER" }); dot(d, BLUE, 7); await TS(d, o.ready, "type-caption", BLUE); }
  ic(r, "chev", 20, TER);
  return r;
}
async function valueRow(parent, label, value, accent) {
  const r = AL(parent, "行 · " + label, "HORIZONTAL", { gap: 14, pad: [16, 16, 16, 16], cross: "CENTER" }); fillW(r);
  const t = await TS(r, label, "type-body", INK, { fill: true }); t.layoutSizingHorizontal = "FILL";
  await TS(r, value, "type-body", accent ? BLUE : SEC);
  return r;
}
async function rootBody(sc, t, and, v) {
  const acc = group(sc, "账号卡");
  const ar = AL(acc, "账号", "HORIZONTAL", { gap: 14, pad: [12, 16, 12, 16], cross: "CENTER" }); fillW(ar);
  const av = box(ar, "头像", 48, 48, solid("#ECEDEF"), 24);
  if (v.noName) ic(av, "info", 24, SEC); else await TS(av, [...t.name][0], "type-card-title", SEC, { center: true });
  await TS(ar, v.noName ? t.noName : t.name, "type-card-title", INK);
  for (const g of t.rows) {
    const rows = g.filter(r => and || r[2] !== "and");
    const gp = group(sc, rows[0][1]);
    for (let i = 0; i < rows.length; i++) { if (i) rule(gp); await navRow(gp, rows[i][0], rows[i][1], { ready: rows[i][2] === "about" && v.ready ? t.ready : null }); }
  }
}
async function aboutBody(sc, t, and, v) {
  const g = group(sc, t.about);
  // 一行「版本 x (build)」+ 右侧文字按钮（照 Muse 桌面 About，muse-desktop.md §2）
  await valueRow(g, t.version, t.st[v.st], ["idle", "latest", "ready", "failed"].includes(v.st));
  if (v.dev) { const d = group(sc, t.dev); await navRow(d, "tool", t.dev); }
}
// [帧名, 类型 root|about, 参数]
const S = {
  root: ["设置根页", "root", {}], rootReady: ["设置根页 · 新版本已就绪", "root", { ready: true }], rootNoName: ["设置根页 · 未设置称呼", "root", { noName: true }],
  idle: ["关于 · 空闲", "about", { st: "idle" }], checking: ["关于 · 正在检查", "about", { st: "checking" }], latest: ["关于 · 已是最新", "about", { st: "latest" }],
  downloading: ["关于 · 正在下载", "about", { st: "downloading" }], ready: ["关于 · 新版本已就绪", "about", { st: "ready" }], failed: ["关于 · 检查失败", "about", { st: "failed" }],
  dev: ["关于 · 开发者选项已打开", "about", { st: "latest", dev: true }],
};
const ZH = ["root", "rootReady", "rootNoName", "idle", "checking", "latest", "downloading", "ready", "failed", "dev"];
const EN = ["root", "rootReady", "idle", "latest", "ready"];
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const navComp = await figma.getNodeByIdAsync("121:274");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
async function screen(and, lang, k) {
  const [label, kind, v] = S[k], t = L[lang];
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900, padX = and ? 12 : 0;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${label}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f;
  if (and) {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "07:42", "type-caption", INK);
  } else {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name.includes("设置") ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [28, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  }
  const sc = AL(col, and ? "滚动区" : "内容栏 760", "VERTICAL", { gap: 16, pad: [0, padX, 32, padX] });
  if (and) fillW(sc); else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO"; }
  // 页头：根页 = 圆形返回（仅 Android）+ 下方居左大标题；子页 = 圆形返回 + 居中标题（§3，同连接器页）
  const backBtn = p => { const b = box(p, t.back, and ? 46 : 40, and ? 46 : 40, solid("#FFFFFF"), and ? 23 : 20); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, "back", 20, INK); return b; };
  if (kind === "root") {
    if (and) { const top = AL(sc, "导航行", "HORIZONTAL", { pad: [6, 2, 0, 2] }); fillW(top); backBtn(top); }
    const h = AL(sc, "页面标题", "HORIZONTAL", { pad: [4, 4, 0, 4] }); fillW(h); await TS(h, t.settings, "type-page-title", INK);
    await rootBody(sc, t, and, v);
    // 根页行多（第三组 数据控制 / 报告问题 / 关于），帧高按内容加长，免得「关于」和就绪标记被裁掉
    const need = and ? f.children.reduce((a, c) => a + c.height, 0) : sc.height + 56;
    if (need > H) f.resize(W, Math.ceil(need));
  } else {
    const top = AL(sc, "导航行", "HORIZONTAL", { gap: 8, pad: [6, 2, 0, 2], cross: "CENTER" }); fillW(top);
    backBtn(top);
    const tt = await TS(top, t.about, "type-card-title", INK, { center: true }); tt.layoutSizingHorizontal = "FILL";
    const sp = box(top, "占位", and ? 46 : 40, 10, null, 0); sp.fills = [];
    await aboutBody(sc, t, and, v);
  }
  return f;
}
// 幂等：删两页上本项的顶层节点；旧帧标注已取代：M10 / M10b（10-29 设置），#360 设置原型里与本项重叠的设置根页 R1、桌面根页 MS1、关于 D5
// （以本项为准：行清单按 §0' + F55 与产品 Settings.tsx / SettingsScreen.kt 一致，云主机、模型、声音和虚拟形象 ready=false 不画）
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const OLD = "（旧，见 settings-structure/）", old = [];
for (const id of ["37:2", "38:2", "243:3222", "233:10409", "233:11151"]) { const n = await figma.getNodeByIdAsync(id); if (n) { if (!n.name.endsWith(OLD)) n.name += OLD; old.push(`${n.name} ${n.id}`); } }
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "设置页结构与关于 · 各状态（规格 specs/settings-structure.md §3–§6；F34 F42）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [lang, keys] of [["zh", ZH], ["en", EN]]) {
    let x = left, rowH = 0;
    for (const k of keys) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push([f.id, f.name]);
    }
    y += rowH + 200;
  }
}
return { nav: !!navComp, styles: Object.keys(ST).length, old, n: out.length, frames: out };
