// 统一图标集（design/icons/svg，Lucide 1.64.0 ISC + custom）；由 figma-proto.py 按用到的概念注入，不要手改
const PI_SVG = {"check":["M20 6 9 17l-5-5"],"back":["m15 18-6-6 6-6"],"lock":["M5 11h14a2 2 0 0 1 2 2v7a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-7a2 2 0 0 1 2 -2Z","M7 11V7a5 5 0 0 1 10 0v4"]};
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
// 干什么：app-lock 原型（规格 specs/app-lock.md §3.2–§3.8、§3.14，照 Muse settings-re/muse-android.md §7）：`2 Android` 412×915、`1 macOS` 1440×900 各一组 应用锁页（关 / 开）、锁屏（默认 / 尝试次数过多 / Android 设备没有锁屏密码）、macOS 无登录密码对话框，中英各一套；名字前缀 "app-lock/"
// 怎么跑：python3 figma-proto.py app-lock shots（拼 lib.js + 本文件，注入统一图标集后直接调 figma MCP；幂等：先删两页上 "app-lock/" 开头的顶层节点再建）
// 需要：lib.js；本地 text styles type-*；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取底色。锁屏图标为示意圆
const PFX = "app-lock/";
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
// 图标：统一图标集（design/icons/svg，描边 1.5），PI() 由 figma-proto.py 注入；尺寸只用 16 / 20 / 24
const ic = (parent, k, size = 24, color = SEC) => PI(parent, k, size, color);
// 文案（规格 §4，照 Muse settings-re/muse-android.md §7）
const L = {
  zh: {
    back: "返回", title: "应用锁", swA: "要求使用生物特征", swM: "要求使用触控 ID",
    descA: "你需要使用面容或指纹来打开 Puse 应用。", descM: "你需要使用触控 ID 或 Mac 登录密码来打开 Puse 应用。",
    auto: "锁定", opts: ["立即", "1 分钟后", "5 分钟后", "15 分钟后"],
    locked: "应用已锁定", hint: "解锁即可继续使用 Puse。", noPin: "设置设备 PIN 码、图案或密码，以使用生物特征数据解锁。", openSet: "打开设置",
    tooMany: "尝试次数过多，请稍后再试。", unlock: "解锁",
    macT: "这台 Mac 没有设置登录密码", macB: "应用锁要用触控 ID 或 Mac 登录密码验证。设置登录密码后再开启。", gotIt: "知道了",
  },
  en: {
    back: "Back", title: "App lock", swA: "Require biometrics", swM: "Require Touch ID",
    descA: "You'll need to use your face or fingerprint to open Puse.", descM: "You'll need to use Touch ID or your Mac login password to open Puse.",
    auto: "Lock", opts: ["Immediately", "After 1 minute", "After 5 minutes", "After 15 minutes"],
    locked: "App Locked", hint: "Unlock to continue using Puse.", noPin: "Set a device PIN, pattern or password to unlock with biometrics.", openSet: "Open settings",
    tooMany: "Too many attempts. Try again later.", unlock: "Unlock",
    macT: "This Mac doesn't have a login password", macB: "App lock uses Touch ID or your Mac login password. Set a login password, then turn it on.", gotIt: "OK",
  },
};
function rule(parent) { const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid(LINE)]; parent.appendChild(d); fillW(d); return d; }
function group(parent, name) { return fillW(AL(parent, "分组 · " + name, "VERTICAL", { fill: solid("#FFFFFF"), r: 18, stroke: "#E3E5E8" })); }
function toggle(parent, on) {
  const tr = box(parent, on ? "开关 · 开" : "开关 · 关", 52, 32, solid(on ? BLUE : "#E6E7EA"), 16);
  tr.primaryAxisAlignItems = on ? "MAX" : "MIN"; tr.paddingLeft = 4; tr.paddingRight = 4;
  if (!on) { tr.strokes = [solid("#D5D7DB")]; tr.strokeWeight = 1; }
  box(tr, "滑块", on ? 24 : 16, on ? 24 : 16, solid(on ? "#FFFFFF" : TER), 12);
  return tr;
}
async function pageBody(sc, t, and, on) {
  const g = group(sc, t.title);
  const sw = and ? t.swA : t.swM;
  const r = AL(g, "行 · " + sw, "HORIZONTAL", { gap: 14, pad: [12, 16, 12, 16], cross: "CENTER" }); fillW(r);
  const lb = await TS(r, sw, "type-body", INK, { fill: true }); lb.layoutSizingHorizontal = "FILL";
  toggle(r, on);
  const d = AL(sc, "说明", "HORIZONTAL", { pad: [0, 16, 0, 16] }); fillW(d);
  (await TS(d, and ? t.descA : t.descM, "type-caption", SEC, { fill: true })).layoutSizingHorizontal = "FILL";
  if (!on) return;
  const h = AL(sc, "分区 · " + t.auto, "HORIZONTAL", { pad: [8, 4, 0, 4] }); fillW(h); await TS(h, t.auto, "type-section", INK);
  const og = group(sc, t.auto);
  for (let i = 0; i < 4; i++) {
    if (i) rule(og);
    const o = AL(og, "单选 · " + t.opts[i], "HORIZONTAL", { gap: 14, pad: [16, 16, 16, 16], cross: "CENTER" }); fillW(o);
    (await TS(o, t.opts[i], "type-body", INK, { fill: true })).layoutSizingHorizontal = "FILL";
    if (i === 3) ic(o, "check", 20, BLUE); // 默认 15 分钟（Muse AppLockTimeout）
  }
}
// 锁屏：居中限宽内容栏，栏内居左；Logo 用 Puse App 图标示意（代替 Muse hatch_logo）
async function lockBody(f, t, and, hint, btn) {
  const col = AL(f, "锁屏", "VERTICAL", { cross: "CENTER", pad: [96, 24, 0, 24] }); fillW(col); col.layoutSizingVertical = "FILL";
  const c = AL(col, "内容（居左）", "VERTICAL", {}); c.counterAxisSizingMode = "FIXED"; c.resize(and ? 364 : 760, 10); c.primaryAxisSizingMode = "AUTO";
  box(c, "Puse 图标（示意）", 64, 64, solid("#E9E2D6"), 32);
  const sp0 = box(c, "间距", 10, 24, null, 0); sp0.fills = [];
  await TS(c, t.locked, "type-page-title", INK);
  const sp1 = box(c, "间距", 10, 8, null, 0); sp1.fills = [];
  const h = await TS(c, hint, "type-caption", SEC, { fill: true }); h.layoutSizingHorizontal = "FILL";
  const sp = box(c, "间距", 10, 24, null, 0); sp.fills = [];
  const b = AL(c, "主按钮 · " + btn, "HORIZONTAL", { pad: [12, 24, 12, 24], fill: grad(), r: 999, cross: "CENTER" });
  await TS(b, btn, "type-body", "#FFFFFF");
}
async function dialog(f, title, body, btns) {
  f.layoutMode = "NONE";
  const sc = figma.createRectangle(); f.appendChild(sc); sc.name = "遮罩"; sc.resize(f.width, f.height); sc.fills = [solid("#000000", 0.32)];
  const W = Math.min(340, f.width - 48);
  const d = AL(f, "对话框", "VERTICAL", { gap: 12, pad: [24, 24, 16, 24], fill: solid("#FFFFFF"), r: 28 }); d.counterAxisSizingMode = "FIXED"; d.resize(W, 10); d.primaryAxisSizingMode = "AUTO";
  (await TS(d, title, "type-card-title", INK, { fill: true })).layoutSizingHorizontal = "FILL";
  (await TS(d, body, "type-body", SEC, { fill: true })).layoutSizingHorizontal = "FILL";
  const row = AL(d, "按钮", "HORIZONTAL", { gap: 8, align: "MAX", pad: [8, 0, 0, 0] }); fillW(row);
  for (const [s, c] of btns) { const b = AL(row, "按钮 · " + s, "HORIZONTAL", { pad: [10, 12, 10, 12] }); await TS(b, s, "type-body", c); }
  d.x = Math.round((f.width - W) / 2); d.y = Math.round((f.height - d.height) / 2);
}
// [帧名, 类型 page|lock|dialog, 参数]
const S = {
  off: ["应用锁页 · 关", "page", { on: false }], on: ["应用锁页 · 开（含锁定时间）", "page", { on: true }],
  lock: ["锁屏", "lock", { hint: "def" }], tooMany: ["锁屏 · 尝试次数过多", "lock", { hint: "tooMany" }],
  noPin: ["锁屏 · 设备没有锁屏密码", "lock", { hint: "noPin" }], need: ["对话框 · 无登录密码", "dialog", {}],
};
const KA = ["off", "on", "lock", "tooMany", "noPin"], KM = ["off", "on", "lock", "tooMany", "need"];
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
  if (and) { const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "07:42", "type-caption", INK); }
  if (kind === "lock") { // 锁屏盖住整窗（macOS 连侧边栏一起盖）
    if (!and) f.layoutMode = "VERTICAL";
    const hint = v.hint === "tooMany" ? t.tooMany : v.hint === "noPin" ? t.noPin : t.hint;
    await lockBody(f, t, and, hint, v.hint === "noPin" ? t.openSet : t.unlock);
    return f;
  }
  let col = f;
  if (!and) {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name.includes("设置") ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [28, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  }
  const sc = AL(col, and ? "滚动区" : "内容栏 760", "VERTICAL", { gap: 12, pad: [0, padX, 32, padX] });
  if (and) fillW(sc); else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO"; }
  const top = AL(sc, "导航行", "HORIZONTAL", { gap: 8, pad: [6, 2, 0, 2], cross: "CENTER" }); fillW(top);
  const b = box(top, t.back, and ? 46 : 40, and ? 46 : 40, solid("#FFFFFF"), and ? 23 : 20); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, "back", 20, INK);
  const tt = await TS(top, t.title, "type-card-title", INK, { center: true }); tt.layoutSizingHorizontal = "FILL";
  const sp = box(top, "占位", and ? 46 : 40, 10, null, 0); sp.fills = [];
  await pageBody(sc, t, and, kind === "page" ? v.on : false);
  if (kind === "dialog") await dialog(f, t.macT, t.macB, [[t.gotIt, BLUE]]);
  return f;
}
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
// #360 设置原型里与本项重叠的帧：以本项为准，旧帧名后加取代标记
const OLD = "（旧，见 app-lock/）", old = [];
for (const id of ["233:10301"]) { const n = await figma.getNodeByIdAsync(id); if (n) { if (!n.name.endsWith(OLD)) n.name += OLD; old.push(`${n.name} ${n.id}`); } }
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "应用锁 · 各状态（规格 specs/app-lock.md §3.2–§3.8；F42）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const lang of ["zh", "en"]) {
    let x = left, rowH = 0;
    for (const k of and ? KA : KM) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push([f.id, f.name]);
    }
    y += rowH + 200;
  }
}
return { nav: !!navComp, styles: Object.keys(ST).length, old, n: out.length, frames: out };
