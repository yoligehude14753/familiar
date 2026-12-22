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
// 干什么：人设改动一键撤销（companion/design.md §1.6）的 frame：记忆页「性格与身份」下面加「最近的变化」列表（照 iOS 设置历史记录行：一行人话 + 日期 · 原话，右侧「撤销」）、撤销确认、撤销后（行变灰 + 轻提示），名字前缀 "persona-undo/"
// 怎么跑：sh build.sh persona-undo@android persona-undo@mac，再 node ~/Documents/channel-hub/prototype/figma/figma-call.mjs use_figma <args.json>（args: {"codeFile":"out/persona-undo-android.js","skillNames":"resource:figma-use"}）；幂等：先删本页 "persona-undo/" 开头的顶层节点再建
// 需要：lib.js；本地 text styles type-*；第 0 页组件「导航 / 侧边栏 · 桌面」；A1 45:2、M1 20:2 取底色
const PFX = "persona-undo/";
const ACC = "#0860F0", SEC = "#5B5E62", TER = "#7A7C80", LINE = "#E3E5E8";
const styles = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await Promise.race([figma.loadFontAsync(s.fontName), new Promise(r => setTimeout(r, 3000))]); styles[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (styles[st]) await t.setTextStyleIdAsync(styles[st]);
  t.textAlignHorizontal = o.align ?? "LEFT";
  return t;
}
const P = { back: "M15 18l-6-6 6-6", more: "M5 12h.01M12 12h.01M19 12h.01", chev: "M9 6l6 6-6 6", expand: "M6 9l6 6 6-6" };
function ic(parent, k, size = 20, color = INK) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${P[k]}"/></svg>`, "图标/" + k);
}
// 文案（中英；与 web/src/pages/Memory.tsx、Android MemoryScreen.kt 一致）
const L = {
  zh: { top: "记忆", persona: "性格与身份", personaRows: ["说话方式", "身份", "做事的约定和教训", "设备与工具备注"],
    recent: "最近的变化", recentNote: "夜里根据你们的相处做的小调整。不合适可以撤销，撤销后 7 天内不会再这样改。",
    undo: "撤销", undone: "已撤销", more: "显示更多", because: "因为你说过", cancel: "取消",
    confT: "撤销这个变化？", confB: "会改回之前的样子，7 天内不会再朝这个方向调。其他变化不受影响。", toast: "已撤销" },
  en: { top: "Memory", persona: "Personality and identity", personaRows: ["How I talk", "Identity", "Working agreements and lessons", "Device and tool notes"],
    recent: "Recent changes", recentNote: "Small adjustments made overnight from how we get along. Undo any that don't fit; I won't make the same change again for 7 days.",
    undo: "Undo", undone: "Undone", more: "Show more", because: "You said", cancel: "Cancel",
    confT: "Undo this change?", confB: "This puts it back the way it was, and I won't adjust it in this direction for 7 days. Other changes stay as they are.", toast: "Undone" },
};
// 示例（自定内容）：[一句人话, 日期, [原话…]]
const C = {
  zh: [["说得更简短", "10月31日", ["简短点", "太长了", "说重点"]], ["记下一种说法：先给结论，再讲原因", "10月31日", ["先说结论"]],
       ["更放得开、多开点玩笑", "10月29日", ["哈哈哈", "你可以皮一点"]], ["记下一个偏好：周末不聊工作", "10月26日", ["周末别跟我说工作"]]],
  en: [["Keeping replies shorter", "Oct 31", ["keep it short", "too long", "get to the point"]], ["Picked up a way of talking: conclusion first, then reasons", "Oct 31", ["bottom line first"]],
       ["Joking a bit more", "Oct 29", ["lol", "you can be cheeky"]], ["Noted a preference: no work talk on weekends", "Oct 26", ["no work stuff on weekends"]]],
};
function circle(parent, name, k, show = true) { const b = box(parent, name, 40, 40, show ? solid("#000000", 0.05) : null, 20); if (show) ic(b, k, 20); return b; }
async function topBar(parent, lang, padX) {
  const t = AL(parent, "顶栏", "HORIZONTAL", { pad: [8, padX, 8, padX], cross: "CENTER" }); fillW(t);
  circle(t, "返回（返回 / Back）", "back"); spacer(t); await TS(t, L[lang].top, "type-card-title"); spacer(t); circle(t, "占位", "more", false);
}
function whiteCard(parent, name, gap = 0, pad = [4, 16, 4, 16]) { const c = AL(parent, name, "VERTICAL", { gap, pad, fill: solid("#FFFFFF"), r: 18, stroke: LINE }); fillW(c); return c; }
function divider(r) { r.strokes = [solid(LINE)]; r.strokeTopWeight = 0; r.strokeLeftWeight = 0; r.strokeRightWeight = 0; r.strokeBottomWeight = 1; }
async function persona(parent, lang) {
  const l = L[lang];
  const w = AL(parent, "分区 · " + l.persona, "VERTICAL", { gap: 8 }); fillW(w);
  await TS(w, l.persona, "type-section", SEC);
  const c = whiteCard(w, "白卡");
  for (const [i, s] of l.personaRows.entries()) {
    const r = AL(c, "行 · " + s, "HORIZONTAL", { pad: [14, 0, 14, 0], cross: "CENTER" }); fillW(r);
    if (i < l.personaRows.length - 1) divider(r);
    await TS(r, s, "type-body"); spacer(r); ic(r, "chev", 16, TER);
  }
}
const quote = (lang, qs) => (lang === "zh" ? qs.map(q => `“${q}”`).join("") : qs.map(q => `“${q}”`).join(", "));
// 一行（照 iOS 设置历史记录）：左边人话 + 日期 · 因为你说过“…”；右边「撤销」文字按钮；撤过的整行变灰、右边写「已撤销」
async function row(parent, lang, it, last, undone) {
  const l = L[lang];
  const r = AL(parent, "变化 · " + it[0] + (undone ? "（已撤销）" : ""), "HORIZONTAL", { gap: 12, pad: [12, 0, 12, 0], cross: "CENTER" }); fillW(r);
  if (!last) divider(r);
  const col = AL(r, "文字", "VERTICAL", { gap: 4 }); fillW(col);
  await TS(col, it[0], "type-body", undone ? TER : INK, { fill: true, maxLines: 2 });
  await TS(col, `${it[1]} · ${l.because}${lang === "zh" ? "" : " "}${quote(lang, it[2])}`, "type-caption", TER, { fill: true, maxLines: 1 });
  if (undone) await TS(r, l.undone, "type-body", TER);
  else { const b = AL(r, "撤销（撤销 / Undo）", "HORIZONTAL", { pad: [6, 4, 6, 4], cross: "CENTER" }); await TS(b, l.undo, "type-body", ACC); }
}
async function recent(parent, lang, undoneIdx) {
  const l = L[lang];
  const w = AL(parent, "分区 · " + l.recent, "VERTICAL", { gap: 8 }); fillW(w);
  await TS(w, l.recent, "type-section", SEC);
  await TS(w, l.recentNote, "type-caption", TER, { fill: true });
  const c = whiteCard(w, "白卡");
  for (const [i, it] of C[lang].entries()) await row(c, lang, it, false, i === undoneIdx);
  const m = AL(c, "显示更多", "HORIZONTAL", { gap: 2, pad: [12, 0, 12, 0], cross: "CENTER" }); fillW(m);
  await TS(m, l.more, "type-body", ACC); ic(m, "expand", 16, ACC);
}
function shadow(n) { n.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.14 }, offset: { x: 0, y: 8 }, radius: 24, spread: 0, visible: true, blendMode: "NORMAL" }]; }
function scrim(frame) { const s = figma.createRectangle(); s.name = "压暗"; frame.appendChild(s); s.layoutPositioning = "ABSOLUTE"; s.resize(frame.width, frame.height); s.x = 0; s.y = 0; s.fills = [solid("#000000", 0.32)]; }
function pill(parent, name, bg) { return AL(parent, name, "HORIZONTAL", { pad: [10, 20, 10, 20], fill: solid(bg.c, bg.o ?? 1), r: 20, cross: "CENTER" }); }
async function confirm(frame, lang, AND) {
  const l = L[lang];
  scrim(frame);
  const w = AND ? 340 : 420;
  const d = AL(frame, "撤销确认", "VERTICAL", { gap: 10, pad: [22, 22, 18, 22], fill: solid("#FFFFFF"), r: 22 });
  d.layoutPositioning = "ABSOLUTE"; d.counterAxisSizingMode = "FIXED"; d.resize(w, 10); d.primaryAxisSizingMode = "AUTO"; shadow(d);
  await TS(d, l.confT, "type-card-title", INK, { fill: true });
  await TS(d, `“${C[lang][0][0]}”`, "type-body", INK, { fill: true });
  await TS(d, l.confB, "type-body", SEC, { fill: true });
  const b = AL(d, "按钮", "HORIZONTAL", { gap: 8, pad: [6, 0, 0, 0] }); fillW(b); spacer(b);
  await TS(pill(b, l.cancel, { c: "#000000", o: 0.06 }), l.cancel, "type-body", INK);
  await TS(pill(b, l.undo, { c: ACC }), l.undo, "type-body", "#FFFFFF");
  d.x = (frame.width - w) / 2 + (AND ? 0 : 106); d.y = AND ? 300 : 260;
}
async function toastBar(frame, lang, AND) {
  const t = AL(frame, "轻提示", "HORIZONTAL", { pad: [10, 16, 10, 16], fill: solid("#1F2023"), r: 20, cross: "CENTER" });
  t.layoutPositioning = "ABSOLUTE"; await TS(t, L[lang].toast, "type-body", "#FFFFFF");
  t.x = (frame.width - t.width) / 2 + (AND ? 0 : 106); t.y = frame.height - (AND ? 120 : 80);
}
const NAME = { list: "最近的变化（记忆页滚到底）", confirm: "撤销确认", done: "撤销之后" };
const AND = VARIANT === "android";
const pg = await figma.getNodeByIdAsync(AND ? "1:3" : "1:2");
await figma.setCurrentPageAsync(pg);
const bgSrc = await figma.getNodeByIdAsync(AND ? "45:2" : "20:2");
const BG = JSON.parse(JSON.stringify(bgSrc.fills));
let navComp = null;
if (!AND) { navComp = await figma.getNodeByIdAsync("121:274"); if (!navComp || navComp.type !== "COMPONENT") { const p0 = figma.root.children.find(p => p.name.startsWith("0 ")); await p0.loadAsync(); navComp = p0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面"); } }
for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const W = AND ? 412 : 1440, MINH = AND ? 915 : 900, SIDE = AND ? 16 : 24;
async function screen(lang, key) {
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${AND ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${NAME[key]}`;
  f.fills = BG; f.clipsContent = true;
  f.layoutMode = AND ? "VERTICAL" : "HORIZONTAL"; f.resize(W, 100); f.primaryAxisSizingMode = AND ? "AUTO" : "FIXED"; f.counterAxisSizingMode = AND ? "FIXED" : "AUTO";
  let nav = null, col = f;
  if (!AND) {
    nav = navComp ? navComp.createInstance() : figma.createFrame(); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = [];
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER" }); col.layoutSizingHorizontal = "FILL";
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "18:35", "type-caption", INK);
  }
  const wrap = AND ? col : AL(col, "内容栏 760", "VERTICAL");
  if (!AND) { wrap.counterAxisSizingMode = "FIXED"; wrap.resize(760, 10); wrap.primaryAxisSizingMode = "AUTO"; }  // resize 后高度设回 AUTO，否则塌成 10px
  await topBar(wrap, lang, AND ? 12 : 0);
  const sc = AL(wrap, "滚动区（滚到底）", "VERTICAL", { gap: 20, pad: [8, AND ? SIDE : 0, 28, AND ? SIDE : 0] }); fillW(sc);
  await persona(sc, lang);
  await recent(sc, lang, key === "done" ? 0 : -1);
  const h = Math.max(MINH, AND ? f.height : col.height);
  if (AND) f.primaryAxisSizingMode = "FIXED"; else f.counterAxisSizingMode = "FIXED";
  f.resize(W, h);
  if (!AND) { if (navComp) nav.layoutSizingVertical = "FILL"; col.layoutSizingVertical = "FILL"; }
  if (key === "confirm") await confirm(f, lang, AND);
  if (key === "done") await toastBar(f, lang, AND);
  return f;
}
const others = pg.children.filter(n => !n.name.startsWith(PFX));
const bottom = Math.max(0, ...others.map(n => n.y + n.height));
const left = Math.min(...others.map(n => n.x));
const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
label.characters = "人设改动一键撤销 · 最近的变化（companion/design.md §1.6）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
const out = [];
let y = label.y + 120;
for (const [lang, keys] of [["zh", ["list", "confirm", "done"]], ["en", AND ? ["list", "confirm"] : ["list"]]]) {
  let x = left, rowH = 0;
  for (const k of keys) {
    const f = await screen(lang, k); f.x = x; f.y = y; x += W + (AND ? 80 : 120); rowH = Math.max(rowH, f.height);
    out.push({ id: f.id, name: f.name, w: Math.round(f.width), h: Math.round(f.height) });
  }
  y += rowH + 200;
}
return { page: pg.name, nav: !!navComp, frames: out };
