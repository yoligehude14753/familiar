// 统一图标集（design/icons/svg，Lucide 1.64.0 ISC + custom）；由 figma-direct.py 按用到的概念注入，不要手改
const PI_SVG = {"chat":["M2.992 16.342a2 2 0 0 1 .094 1.167l-1.065 3.29a1 1 0 0 0 1.236 1.168l3.413-.998a2 2 0 0 1 1.099.092 10 10 0 1 0-4.777-4.719"],"check":["M20 6 9 17l-5-5"],"back":["m15 18-6-6 6-6"],"chev":["m9 18 6-6-6-6"],"link":["M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71","M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"]};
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
// 干什么：settings-notify-appearance 原型（规格 specs/settings-notify-appearance.md §3、§4、§6）：`2 Android` 412×915、`1 macOS` 1440×900 各一组「设置 · 通知」「设置 · 外观」，浅色 / 深色，另加通知页“总开关关”“系统已关”（Android 再加“渠道被关”），英文与中文同一组状态；名字前缀 "settings-notify-appearance/"
// 怎么跑：python3 figma-direct.py settings-notify-appearance shots（拼 lib.js + 本文件，注入统一图标集后直接调 figma MCP；幂等：先删两页上本前缀的顶层节点再建）
// 需要：lib.js；本地 text styles type-*；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取浅色底
const PFX = "settings-notify-appearance/";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
// 两套语义色，取自 web/src/styles.css :root / .dark
const PAL = {
  light: { ink: "#111112", sec: "#5B5E62", ter: "#8E9196", card: "#FFFFFF", stroke: ["#E3E5E8", 1], line: ["#EAEAEA", 1], acc: "#0860F0", off: ["#E9EAEB", 1], btn: "#FFFFFF", btnLine: ["#000000", 0.08], side: null, sel: ["#000000", 0.06] },
  dark: { ink: "#FFFFFF", sec: "#C9CDD3", ter: "#8B8F96", card: "#28292B", stroke: ["#FFFFFF", 0.08], line: ["#FFFFFF", 0.12], acc: "#4B93FF", off: ["#FFFFFF", 0.15], btn: "#28292B", btnLine: ["#FFFFFF", 0.12], side: "#343435", sel: ["#FFFFFF", 0.1], bg: "#181819" },
};
let C = PAL.light;
async function TS(parent, s, st, color, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = o.center ? "CENTER" : "LEFT";
  return t;
}
// 图标：统一图标集（design/icons/svg，描边 1.5），PI() 由 figma-direct.py 注入；尺寸只用 16 / 20 / 24
const ic = (parent, k, size, color) => PI(parent, k, size, color);
// 文案（规格 §3.10、§4.8；与 strings_sna.xml / en.ts 一致）
const L = {
  zh: {
    back: "返回", notify: "通知", appearance: "外观",
    allow: "允许通知", allowDesc: "关闭后不再弹出通知，内容照常出现在 Puse 里。", sysOff: "系统设置里关闭了 Puse 的通知", turnOn: "去开启",
    cats: "通知类别", rows: [["主动推送", "Puse 主动找你说的消息；找你说哪些事，在下面的「主动消息」里选"], ["定时任务结果", "定时任务跑完、有结果时"], ["审批请求", "替你对外发消息或付款前，先等你确认"], ["动态更新", "新一期动态准备好时；在这台设备上自己点生成的不提醒"]],
    chOff: "已在系统设置里关闭", bg: "让 Puse 在后台保持运行", device: "只对这台设备生效。",
    proSec: "Puse 什么时候主动找你", pro: "主动消息", proSum: "每天最多 3 条 · 22:00–08:00 安静", proShared: "频率、安静时段和话题，所有设备共用。",
    themes: [["跟随系统", "和这台设备的浅色、深色设置保持一致"], ["浅色"], ["深色"]],
  },
  en: {
    back: "Back", notify: "Notifications", appearance: "Appearance",
    allow: "Allow notifications", allowDesc: "When off, you won't get notifications. Everything still shows up in Puse.", sysOff: "Notifications for Puse are off in system settings", turnOn: "Turn on",
    cats: "Categories", rows: [["Proactive updates", "Messages Puse sends on its own. Choose what it reaches out about in Proactive messages below."], ["Scheduled task results", "When a scheduled task finishes with a result"], ["Approval requests", "When Puse needs your OK before sending a message or paying for something"], ["Feed updates", "When a new edition of your feed is ready. Editions you generate on this device don't notify."]],
    chOff: "Turned off in system settings", bg: "Keep Puse running in the background", device: "Applies to this device only.",
    proSec: "When Puse reaches out", pro: "Proactive messages", proSum: "Up to 3 a day · Quiet 22:00–08:00", proShared: "How often, quiet hours and topics. Shared across all your devices.",
    themes: [["System", "Matches this device's light or dark setting"], ["Light"], ["Dark"]],
  },
};
function rule(parent) { const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid(...C.line)]; parent.appendChild(d); fillW(d); return d; }
function group(parent, name) { const g = fillW(AL(parent, "分组 · " + name, "VERTICAL", { fill: solid(C.card), r: 18 })); g.strokes = [solid(...C.stroke)]; g.strokeWeight = 1; g.strokeAlign = "INSIDE"; return g; }
function sw(parent, on) {
  const tr = box(parent, on ? "开关 · 开" : "开关 · 关", 51, 31, on ? solid(C.acc) : solid(...C.off), 15.5);
  tr.primaryAxisAlignItems = on ? "MAX" : "MIN"; tr.paddingLeft = tr.paddingRight = 2;
  const k = figma.createEllipse(); k.name = "滑块"; k.resize(27, 27); k.fills = [solid("#FFFFFF")];
  k.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.15 }, offset: { x: 0, y: 1 }, radius: 3, spread: 0, visible: true, blendMode: "NORMAL" }];
  tr.appendChild(k); return tr;
}
// 行：左侧文字列（名称 + 说明 / 状态），右侧开关、“去开启”或勾
async function row(parent, label, desc, right, o = {}) {
  const r = AL(parent, "行 · " + label, "HORIZONTAL", { gap: 14, pad: [14, 16, 14, 16], cross: "CENTER" }); fillW(r);
  if (o.icon) ic(r, o.icon, 24, C.sec);
  const col = AL(r, "文字", "VERTICAL", { gap: 2 }); col.layoutSizingHorizontal = "FILL";
  await TS(col, label, "type-body", C.ink, { fill: true });
  if (desc) await TS(col, desc, "type-caption", o.warn ? C.sec : C.sec, { fill: true });
  if (right === "on" || right === "off") sw(r, right === "on");
  else if (right === "link") await TS(r, o.link, "type-body", C.acc);
  else if (right === "check") ic(r, "check", 20, C.acc);
  else if (right === "chev") { if (o.sum) await TS(r, o.sum, "type-caption", C.sec); ic(r, "chev", 20, C.ter); }
  else if (right === "none") { const p = box(r, "占位", 22, 22, null, 0); p.fills = []; }
  if (o.dim) r.opacity = 0.4;
  return r;
}
async function sectionLabel(parent, s) { const h = AL(parent, "分区名 · " + s, "HORIZONTAL", { pad: [8, 16, 0, 16] }); fillW(h); await TS(h, s, "type-section", C.sec, { fill: true }); }
async function footer(parent, s) { const h = AL(parent, "页脚", "HORIZONTAL", { pad: [0, 16, 0, 16] }); fillW(h); await TS(h, s, "type-caption", C.sec, { fill: true }); }
async function notifyBody(sc, t, and, v) {
  const g = group(sc, t.allow);
  if (v.sys) await row(g, t.allow, t.sysOff, "link", { link: t.turnOn });
  else await row(g, t.allow, t.allowDesc, v.master === false ? "off" : "on");
  await sectionLabel(sc, t.cats);
  const cg = group(sc, t.cats);
  for (let i = 0; i < t.rows.length; i++) {
    if (i) rule(cg);
    const [n, d] = t.rows[i];
    if (v.chOff === i) await row(cg, n, t.chOff, "link", { link: t.turnOn });
    else await row(cg, n, d, (v.offIdx === i) ? "off" : "on", { dim: v.master === false || v.sys });
  }
  if (and) { const bg = group(sc, t.bg); await row(bg, t.bg, null, "chev"); }
  await footer(sc, t.device);
  await sectionLabel(sc, t.proSec);
  const pg = group(sc, t.proSec); await row(pg, t.pro, null, "chev", { icon: "chat", sum: t.proSum });
  await footer(sc, t.proShared);
}
async function appearanceBody(sc, t, and, v) {
  const g = group(sc, t.appearance);
  for (let i = 0; i < 3; i++) { if (i) rule(g); const [n, d] = t.themes[i]; await row(g, n, d, v.pick === i ? "check" : "none"); }
  await footer(sc, t.device);
}
// [帧名, 页 notify|appearance, 深色?, 参数]
const S = {
  nLight: ["通知 · 浅色", "notify", false, { offIdx: 3 }], nDark: ["通知 · 深色", "notify", true, { offIdx: 3 }],
  nMaster: ["通知 · 总开关关", "notify", false, { master: false, offIdx: 3 }], nSys: ["通知 · 系统已关", "notify", false, { sys: true, offIdx: 3 }],
  nCh: ["通知 · 渠道被关", "notify", false, { chOff: 2, offIdx: 3 }],
  aLight: ["外观 · 浅色", "appearance", false, { pick: 0 }], aDark: ["外观 · 深色", "appearance", true, { pick: 2 }],
};
const SETS = {
  and: { zh: ["nLight", "nDark", "nMaster", "nSys", "nCh", "aLight", "aDark"], en: ["nLight", "nDark", "nMaster", "nSys", "nCh", "aLight", "aDark"] },
  mac: { zh: ["nLight", "nDark", "nMaster", "nSys", "aLight", "aDark"], en: ["nLight", "nDark", "nMaster", "nSys", "aLight", "aDark"] },
};
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const navComp = await figma.getNodeByIdAsync("121:274");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
async function screen(and, lang, k) {
  const [label, kind, dark, v] = S[k], t = L[lang];
  C = dark ? PAL.dark : PAL.light;
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900, padX = and ? 12 : 0;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${label}`;
  f.fills = dark ? [solid(C.bg)] : (and ? BG_AND : BG_MAC); f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f;
  if (and) {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "07:42", "type-caption", C.ink);
  } else {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
    if (navComp) {
      for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name.includes("设置") ? [solid(...C.sel)] : [];
      if (dark) {
        nav.fills = [solid(C.side)];
        for (const n of nav.findAll(n => n.type === "TEXT")) n.fills = [solid(C.ink, 0.86)];
        for (const n of nav.findAll(n => n.type === "VECTOR" && n.strokes && n.strokes.length)) n.strokes = [solid(C.ink, 0.7)];
      }
    }
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [28, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  }
  const sc = AL(col, and ? "滚动区" : "内容栏 760", "VERTICAL", { gap: 12, pad: [0, padX, 32, padX] });
  if (and) fillW(sc); else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO"; }
  // 顶栏：圆形返回 + 居中标题（同 settings-structure 子页，照 Muse 二级页）
  const top = AL(sc, "导航行", "HORIZONTAL", { gap: 8, pad: [6, 2, 4, 2], cross: "CENTER" }); fillW(top);
  const bs = and ? 46 : 40;
  const b = box(top, t.back, bs, bs, solid(C.btn), bs / 2); b.strokes = [solid(...C.btnLine)]; b.strokeWeight = 1; ic(b, "back", 20, C.ink);
  const tt = await TS(top, kind === "notify" ? t.notify : t.appearance, "type-card-title", C.ink, { center: true }); tt.layoutSizingHorizontal = "FILL";
  const sp = box(top, "占位", bs, 10, null, 0); sp.fills = [];
  if (kind === "notify") await notifyBody(sc, t, and, v); else await appearanceBody(sc, t, and, v);
  return f;
}
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
// #360 设置原型里的 M3 通知、M4 外观与本项重叠：以本项为准（规格 settings-notify-appearance.md），旧帧名后加取代标记
const OLD = "（旧，见 settings-notify-appearance/）", old = [];
for (const id of ["233:10134", "233:10164"]) { const n = await figma.getNodeByIdAsync(id); if (n) { if (!n.name.endsWith(OLD)) n.name += OLD; old.push(`${n.name} ${n.id}`); } }
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120, set = SETS[and ? "and" : "mac"];
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "设置 · 通知与外观（规格 specs/settings-notify-appearance.md §3、§4、§6；F42）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const lang of ["zh", "en"]) {
    let x = left, rowH = 0;
    for (const k of set[lang]) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push([f.id, f.name]);
    }
    y += rowH + 200;
  }
}
return { nav: !!navComp, styles: Object.keys(ST).length, old, n: out.length, frames: out };
