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
// 干什么：记忆页各状态 frame（companion/design.md §3.6、§6 #12，叠在 memory-ui 记忆页上）：搜索 →「我了解的你」→ 关于你 → 你记得我什么 → 长期记忆五节（原话、日期、⋯ 修改/别再提/删除）→ 性格与身份，名字前缀 "memory-page/"
// 怎么跑：sh build.sh memory-page@android memory-page@mac 生成 out/，再 sh memory-page-run.sh android|mac 执行（幂等：先删本页 "memory-page/" 开头的顶层节点再建）
// 需要：lib.js；本地 text styles type-*（type-styles.js）；第 0 页组件「导航 / 侧边栏 · 桌面」（nav.js）；A1 45:2、M1 20:2 取底色
const PFX = "memory-page/";
const ACC = "#0860F0", SEC = "#5B5E62", TER = "#7A7C80", LINE = "#E3E5E8", RED = "#C4352B";
const styles = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); styles[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (styles[st]) await t.setTextStyleIdAsync(styles[st]);
  t.textAlignHorizontal = o.align ?? "LEFT";
  return t;
}
const P = { back: "M15 18l-6-6 6-6", more: "M5 12h.01M12 12h.01M19 12h.01", expand: "M6 9l6 6 6-6", search: "M21 21l-4.3-4.3M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16Z", chev: "M9 6l6 6-6 6" };
function ic(parent, k, size = 20, color = INK) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${P[k]}"/></svg>`, "图标/" + k);
}
// 文案（中英；与 web/src/pages/Memory.tsx、Android MemoryScreen.kt 一致）
const L = {
  zh: { top: "记忆", know: "我了解的你", upd: "更新于 10月30日 03:30", note: "每晚根据下面的记忆更新，不含边界和敏感内容。", more: "展开",
    sec: ["近况", "偏好", "长期事实", "进行中", "边界"], menu: ["修改", "别再提", "删除"], until: "到 {0}",
    editT: "修改这条记忆", cancel: "取消", save: "保存", delT: "删除这条记忆？", del: "删除",
    delB: "我会忘掉这条，以后整理也不会再记回来。聊天记录里的原话还在，要删可以去删那几条消息。",
    search: "搜索记忆", about: "关于你", edit: "编辑", aboutBody: "称呼：小林\n时区：Asia/Shanghai", ask: "你记得我什么？", long: "长期记忆", persona: "性格与身份", personaRows: ["说话方式", "身份", "做事的约定和教训", "设备与工具备注"],
    emptyT: "我还不太了解你", emptyB: "多聊几次，我记下的事会放在这里。每条都能改、能删。", toast: "好的，以后不主动提这件事" },
  en: { top: "Memory", know: "What I know about you", upd: "Updated Oct 30, 3:30 AM", note: "Refreshed every night from the memories below. Boundaries and sensitive items are left out.", more: "Show more",
    sec: ["Recent", "Preferences", "Long-term facts", "In progress", "Boundaries"], menu: ["Edit", "Don't bring up", "Delete"], until: "until {0}",
    editT: "Edit this memory", cancel: "Cancel", save: "Save", delT: "Delete this memory?", del: "Delete",
    delB: "I'll forget this and won't pick it up again. Your original words are still in the chat history; you can delete those messages there.",
    search: "Search memories", about: "About you", edit: "Edit", aboutBody: "What to call them: Lin\nTimezone: Asia/Shanghai", ask: "What do you remember about me?", long: "Long-term memory", persona: "Personality and identity", personaRows: ["How I talk", "Identity", "Working agreements and lessons", "Device and tool notes"],
    emptyT: "I don't know much about you yet", emptyB: "As we talk, the things I remember will show up here. You can edit or delete any of them.", toast: "Got it. I won't bring this up." },
};
// 示例（自定内容，不用 Meta / Today 素材）
const C = {
  zh: { portrait: "你在上海做产品经理，11 月 14 日下午有一场面试，这几天晚上都在准备。你只喝美式，不吃香菜，希望我回消息短一点。家里有一只叫团子的橘猫。周末你常去江边跑步，正在把半马配速练进 6 分。",
    items: [
      [0, "这周在杭州出差，周五回上海", "这周在杭州出差，周五才回", "10月28日", "11月1日"],
      [1, "回复要短一点", "你回我短一点就行", "10月20日"],
      [1, "不吃香菜", "我不吃香菜哈", "10月12日"],
      [2, "养了一只叫团子的橘猫", "团子今天又把杯子推下去了", "10月5日"],
      [3, "11 月 14 日下午有一场面试", "14号下午面试，帮我记着", "10月27日"],
      [4, "别主动提老东家的事", "以后别跟我提老东家了", "10月18日"],
    ] },
  en: { portrait: "You're a product manager in Shanghai with an interview on the afternoon of Nov 14, and you've been prepping most evenings. You only drink americanos, skip cilantro, and want my replies short. You have an orange cat named Tuanzi. On weekends you run by the river and are working your half-marathon pace under 6:00.",
    items: [
      [0, "On a work trip in Hangzhou this week, back Friday", "I'm in Hangzhou for work this week, back Friday", "Oct 28", "Nov 1"],
      [1, "Wants short replies", "Just keep it short with me", "Oct 20"],
      [1, "Doesn't eat cilantro", "I don't eat cilantro btw", "Oct 12"],
      [2, "Has an orange cat named Tuanzi", "Tuanzi knocked my cup off the table again", "Oct 5"],
      [3, "Interview on the afternoon of Nov 14", "Interview on the 14th, afternoon. Keep it in mind for me", "Oct 27"],
      [4, "Don't bring up the old company", "Please don't mention my old company anymore", "Oct 18"],
    ] },
};
function circle(parent, name, k, show = true) {
  const b = box(parent, name, 40, 40, show ? solid("#000000", 0.05) : null, 20);
  if (show) ic(b, k, 20); return b;
}
async function topBar(parent, lang, padX) {
  const t = AL(parent, "顶栏", "HORIZONTAL", { pad: [8, padX, 8, padX], cross: "CENTER" }); fillW(t);
  circle(t, "返回（返回 / Back）", "back"); spacer(t);
  await TS(t, L[lang].top, "type-card-title"); spacer(t);
  circle(t, "占位", "more", false);
  return t;
}
function whiteCard(parent, name, gap = 0, pad = [4, 16, 4, 16]) {
  const c = AL(parent, name, "VERTICAL", { gap, pad, fill: solid("#FFFFFF"), r: 18, stroke: LINE }); fillW(c); return c;
}
async function portrait(parent, lang) {
  const l = L[lang];
  const c = whiteCard(parent, "画像卡 · " + l.know, 8, [16, 16, 14, 16]);
  await TS(c, l.know, "type-card-title", INK, { fill: true });
  await TS(c, l.upd, "type-caption", TER, { fill: true });
  const ln = figma.createRectangle(); ln.name = "分隔线"; ln.resize(10, 1); ln.fills = [solid(LINE)]; c.appendChild(ln); ln.layoutSizingHorizontal = "FILL";
  await TS(c, C[lang].portrait, "type-body", INK, { fill: true, maxLines: 5 });
  const m = AL(c, "展开", "HORIZONTAL", { gap: 2, cross: "CENTER" }); await TS(m, l.more, "type-body", ACC); ic(m, "expand", 16, ACC);
  await TS(c, l.note, "type-caption", TER, { fill: true });
  return c;
}
// 一条：正文 / 原话（左侧竖线，照 Pally 人物卡出处）/ 日期 · ⋯
async function item(parent, lang, it, last, menuOpen) {
  const l = L[lang];
  const r = AL(parent, "条目 · " + it[1], "HORIZONTAL", { gap: 8, pad: [12, 0, 12, 0] }); fillW(r);
  if (!last) { r.strokes = [solid(LINE)]; r.strokeTopWeight = 0; r.strokeLeftWeight = 0; r.strokeRightWeight = 0; r.strokeBottomWeight = 1; }
  const col = AL(r, "文字", "VERTICAL", { gap: 6 }); fillW(col);
  await TS(col, it[1], "type-body", INK, { fill: true });
  const q = AL(col, "原话", "HORIZONTAL", { pad: [0, 0, 0, 10] }); fillW(q);
  q.strokes = [solid("#D5D7DB")]; q.strokeLeftWeight = 2; q.strokeTopWeight = 0; q.strokeRightWeight = 0; q.strokeBottomWeight = 0;
  await TS(q, (lang === "zh" ? "“" : "“") + it[2] + (lang === "zh" ? "”" : "”"), "type-caption", SEC, { fill: true });
  await TS(col, it[4] ? `${it[3]} · ${l.until.replace("{0}", it[4])}` : it[3], "type-caption", TER, { fill: true });
  const b = box(r, menuOpen ? "更多（展开）" : "更多（更多 / More）", 32, 32, menuOpen ? solid("#000000", 0.06) : null, 16); ic(b, "more", 18, TER);
  return r;
}
async function searchBox(parent, lang) {
  const b = AL(parent, "搜索框", "HORIZONTAL", { gap: 8, pad: [10, 14, 10, 14], fill: solid("#000000", 0.05), r: 22, cross: "CENTER" }); fillW(b);
  ic(b, "search", 18, TER); await TS(b, L[lang].search, "type-body", TER);
}
async function about(parent, lang) {
  const l = L[lang];
  const c = whiteCard(parent, "关于你（USER.md）", 8, [16, 16, 14, 16]);
  const h = AL(c, "标题行", "HORIZONTAL", { cross: "CENTER" }); fillW(h);
  await TS(h, l.about, "type-card-title"); spacer(h); await TS(h, l.edit, "type-body", ACC);
  const ln = figma.createRectangle(); ln.name = "分隔线"; ln.resize(10, 1); ln.fills = [solid(LINE)]; c.appendChild(ln); ln.layoutSizingHorizontal = "FILL";
  await TS(c, l.aboutBody, "type-body", INK, { fill: true });
  const a = AL(parent, "你记得我什么？", "HORIZONTAL", { pad: [8, 16, 8, 16], fill: solid("#000000", 0.06), r: 20, cross: "CENTER" });
  await TS(a, l.ask, "type-body", INK);
  const lh = AL(parent, "长期记忆 · 编辑", "HORIZONTAL", { cross: "CENTER" }); fillW(lh);
  await TS(lh, l.long, "type-section", SEC); spacer(lh); await TS(lh, l.edit, "type-body", ACC);
}
async function persona(parent, lang) {
  const l = L[lang];
  const w = AL(parent, "分区 · " + l.persona, "VERTICAL", { gap: 8 }); fillW(w);
  await TS(w, l.persona, "type-section", SEC);
  const c = whiteCard(w, "白卡");
  for (const [i, s] of l.personaRows.entries()) {
    const r = AL(c, "行 · " + s, "HORIZONTAL", { pad: [14, 0, 14, 0], cross: "CENTER" }); fillW(r);
    if (i < l.personaRows.length - 1) { r.strokes = [solid(LINE)]; r.strokeTopWeight = 0; r.strokeLeftWeight = 0; r.strokeRightWeight = 0; r.strokeBottomWeight = 1; }
    await TS(r, s, "type-body"); spacer(r); ic(r, "chev", 16, TER);
  }
}
async function sections(parent, lang, menuIdx) {
  const l = L[lang], items = C[lang].items;
  for (let s = 0; s < 5; s++) {
    const mine = items.filter(x => x[0] === s);
    if (!mine.length) continue;
    const w = AL(parent, "分区 · " + l.sec[s], "VERTICAL", { gap: 8 }); fillW(w);
    await TS(w, l.sec[s], "type-section", SEC);
    const c = whiteCard(w, "白卡");
    for (const [i, it] of mine.entries()) await item(c, lang, it, i === mine.length - 1, items.indexOf(it) === menuIdx);
  }
}
async function empty(parent, lang) {
  const l = L[lang];
  const c = whiteCard(parent, "空态", 6, [16, 16, 16, 16]);
  await TS(c, l.emptyT, "type-card-title", INK, { fill: true });
  await TS(c, l.emptyB, "type-body", SEC, { fill: true });
}
function shadow(n) { n.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.14 }, offset: { x: 0, y: 8 }, radius: 24, spread: 0, visible: true, blendMode: "NORMAL" }]; }
async function menu(frame, lang, anchor) {
  const l = L[lang];
  const m = AL(frame, "⋯ 菜单（展开）", "VERTICAL", { pad: [6, 6, 6, 6], fill: solid("#FFFFFF"), r: 14, stroke: LINE });
  m.layoutPositioning = "ABSOLUTE"; shadow(m);
  for (const [i, s] of l.menu.entries()) {
    const it = AL(m, "菜单项 · " + s, "HORIZONTAL", { pad: [10, 48, 10, 12], r: 10, cross: "CENTER" });
    await TS(it, s, "type-body", i === 2 ? RED : INK);
  }
  const fb = frame.absoluteBoundingBox, ab = anchor.absoluteBoundingBox;
  m.x = ab.x - fb.x + ab.width - m.width; m.y = ab.y - fb.y + ab.height + 4;
}
function scrim(frame) {
  const s = figma.createRectangle(); s.name = "压暗"; frame.appendChild(s); s.layoutPositioning = "ABSOLUTE";
  s.resize(frame.width, frame.height); s.x = 0; s.y = 0; s.fills = [solid("#000000", 0.32)]; return s;
}
function pill(parent, name, bg) { const p = AL(parent, name, "HORIZONTAL", { pad: [10, 20, 10, 20], fill: solid(bg.c, bg.o ?? 1), r: 20, cross: "CENTER" }); return p; }
async function editSheet(frame, lang, AND) {
  const l = L[lang], it = C[lang].items[1];
  scrim(frame);
  const w = AND ? frame.width : 520;
  const s = AL(frame, "修改条目（底部弹层 / 对话框）", "VERTICAL", { gap: 12, pad: [20, 20, AND ? 28 : 20, 20], fill: solid("#FFFFFF"), r: 22 });
  s.layoutPositioning = "ABSOLUTE"; s.counterAxisSizingMode = "FIXED"; s.resize(w, 10); shadow(s);
  await TS(s, l.editT, "type-card-title", INK, { fill: true });
  const f = AL(s, "输入框", "VERTICAL", { pad: [12, 14, 12, 14], r: 12, stroke: ACC }); fillW(f); f.minHeight = 88;
  await TS(f, it[1], "type-body", INK, { fill: true });
  const q = AL(s, "原话", "HORIZONTAL", { pad: [0, 0, 0, 10] }); fillW(q);
  q.strokes = [solid("#D5D7DB")]; q.strokeLeftWeight = 2; q.strokeTopWeight = 0; q.strokeRightWeight = 0; q.strokeBottomWeight = 0;
  await TS(q, "“" + it[2] + "”  ·  " + it[3], "type-caption", SEC, { fill: true });
  const b = AL(s, "按钮", "HORIZONTAL", { gap: 8 }); fillW(b); spacer(b);
  await TS(pill(b, l.cancel, { c: "#000000", o: 0.06 }), l.cancel, "type-body", INK);
  await TS(pill(b, l.save, { c: ACC }), l.save, "type-body", "#FFFFFF");
  s.x = AND ? 0 : (frame.width - w) / 2 + 106; s.y = AND ? frame.height - s.height : 240;
}
async function delDialog(frame, lang, AND) {
  const l = L[lang];
  scrim(frame);
  const w = AND ? 340 : 420;
  const d = AL(frame, "删除确认", "VERTICAL", { gap: 10, pad: [22, 22, 18, 22], fill: solid("#FFFFFF"), r: 22 });
  d.layoutPositioning = "ABSOLUTE"; d.counterAxisSizingMode = "FIXED"; d.resize(w, 10); shadow(d);
  await TS(d, l.delT, "type-card-title", INK, { fill: true });
  await TS(d, l.delB, "type-body", SEC, { fill: true });
  const b = AL(d, "按钮", "HORIZONTAL", { gap: 8, pad: [6, 0, 0, 0] }); fillW(b); spacer(b);
  await TS(pill(b, l.cancel, { c: "#000000", o: 0.06 }), l.cancel, "type-body", INK);
  await TS(pill(b, l.del, { c: RED }), l.del, "type-body", "#FFFFFF");
  d.x = (frame.width - w) / 2 + (AND ? 0 : 106); d.y = AND ? 300 : 260;
}
async function toastBar(frame, lang, AND) {
  const t = AL(frame, "轻提示", "HORIZONTAL", { pad: [10, 16, 10, 16], fill: solid("#1F2023"), r: 20, cross: "CENTER" });
  t.layoutPositioning = "ABSOLUTE"; await TS(t, L[lang].toast, "type-body", "#FFFFFF");
  t.x = (frame.width - t.width) / 2 + (AND ? 0 : 106); t.y = frame.height - (AND ? 120 : 80);
}
const NAME = { home: "有内容", menu: "⋯ 菜单展开", edit: "修改条目", del: "删除确认", muted: "别再提之后（条目移到边界）", empty: "新用户空态" };
const ZH = ["home", "menu", "edit", "del", "muted", "empty"];
const EN = ["home", "del"];
const AND = VARIANT === "android";
const pg = await figma.getNodeByIdAsync(AND ? "1:3" : "1:2");
await figma.setCurrentPageAsync(pg);
const bgSrc = await figma.getNodeByIdAsync(AND ? "45:2" : "20:2");
const BG = JSON.parse(JSON.stringify(bgSrc.fills));
let navComp = null;
if (!AND) { navComp = await figma.getNodeByIdAsync("121:274"); if (!navComp || navComp.type !== "COMPONENT") { const p0 = figma.root.children.find(p => p.name.startsWith("0 ")); await p0.loadAsync(); navComp = p0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面"); } }
for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const W = AND ? 412 : 1440, MINH = AND ? 915 : 900, SIDE = AND ? 16 : 24;
// 「别再提」之后：偏好里那条移进边界，文字前加“别主动提：”
function mutedItems(lang) {
  const its = C[lang].items.map(x => [...x]);
  const i = its.findIndex(x => x[0] === 2);
  const m = its.splice(i, 1)[0];
  its.push([4, (lang === "zh" ? "别主动提：" : "Don't bring up: ") + m[1], m[2], "10月30日"]);
  return its;
}
async function screen(lang, key) {
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${AND ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${NAME[key]}`;
  f.fills = BG; f.clipsContent = true;
  f.layoutMode = AND ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = AND ? "AUTO" : "FIXED"; f.counterAxisSizingMode = AND ? "FIXED" : "AUTO"; f.resize(W, 100);
  let nav = null, col = f;
  if (!AND) {
    nav = navComp ? navComp.createInstance() : figma.createFrame(); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = [];
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER" }); col.layoutSizingHorizontal = "FILL";
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "18:35", "type-caption", INK);
  }
  // 内容栏：桌面最大宽 760 居中，栏内居左
  const wrap = AND ? col : AL(col, "内容栏 760", "VERTICAL");
  if (!AND) { wrap.counterAxisSizingMode = "FIXED"; wrap.resize(760, 10); }
  await topBar(wrap, lang, AND ? 12 : 0);
  const sc = AL(wrap, "滚动区", "VERTICAL", { gap: 20, pad: [8, AND ? SIDE : 0, 28, AND ? SIDE : 0] }); fillW(sc);
  const saveItems = C[lang].items;
  if (key === "muted") C[lang].items = mutedItems(lang);
  if (key === "empty") { await searchBox(sc, lang); await empty(sc, lang); }
  else { await searchBox(sc, lang); await portrait(sc, lang); await about(sc, lang); await sections(sc, lang, key === "menu" ? 2 : -1); await persona(sc, lang); }
  C[lang].items = saveItems;
  const h = Math.max(MINH, AND ? f.height : col.height);
  if (AND) f.primaryAxisSizingMode = "FIXED"; else f.counterAxisSizingMode = "FIXED";
  f.resize(W, h);
  if (!AND) { if (navComp) nav.layoutSizingVertical = "FILL"; col.layoutSizingVertical = "FILL"; }
  if (key === "menu") await menu(f, lang, f.findOne(n => n.name === "更多（展开）"));
  if (key === "edit") await editSheet(f, lang, AND);
  if (key === "del") await delDialog(f, lang, AND);
  if (key === "muted") await toastBar(f, lang, AND);
  return f;
}
const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height));
const left = Math.min(...pg.children.map(n => n.x));
const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
label.characters = "记忆页 · 我了解的你 + 五节条目（companion/design.md §3.6）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
const out = [];
let y = label.y + 120;
for (const [lang, keys] of [["zh", AND ? ZH : ["home", "menu", "del"]], ["en", AND ? EN : ["home"]]]) {
  let x = left, rowH = 0;
  for (const k of keys) {
    const f = await screen(lang, k); f.x = x; f.y = y; x += W + (AND ? 80 : 120); rowH = Math.max(rowH, f.height);
    out.push({ id: f.id, name: f.name, w: Math.round(f.width), h: Math.round(f.height) });
  }
  y += rowH + 200;
}
return { page: pg.name, nav: !!navComp, frames: out };
