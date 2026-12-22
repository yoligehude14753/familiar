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
// 干什么：ideas-cards 原型：A4 点子（Android）/ M6 点子（桌面）改成 Muse 三件套列表行（表情 + 加粗主张 + 灰字依据 + 来源·日期），无按钮/分数/标签；新增英文版、空态、加载、加载失败、聊天里的点子卡；D 组件「点子卡」改成列表行
// 怎么跑：sh build.sh ideas-cards 生成 out/ideas-cards.js，整段作为 use_figma code 执行（幂等：A4/M6 只重建内容；ideas-cards/ 前缀的帧和标签按名先删再建）
// 需要：lib.js；本地 text styles type-*；A1 聊天（45:2）、底栏变体 选中=点子（61:26）/ 选中=聊天（61:2）、M6 点子（30:2）、D 组件「点子卡」（88:165）
const P2 = page, P1 = await figma.getNodeByIdAsync("1:2"), P0 = await figma.getNodeByIdAsync("0:1");
await P1.loadAsync(); await P0.loadAsync();
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
const EMO = R; // 显式用 Noto Color Emoji 时截图为空白；用正文字体让 Figma 回退到系统 emoji（旧 a4 已验证可显示）
const SECC = solid("#000409", 0.59), CAP = solid("#000711", 0.55), SEC2 = solid(GREY), ACC = "#0860F0", SK = "#ECEDEF";
const L = {
  zh: {
    title: "点子", sec: { productivity: "效率", more: "更多点子" },
    rows: [
      ["✈️", "我可以帮你跟进机票退款", "10 月 14 日的航班取消邮件里说会退款，到现在还没到账。要我写封跟进邮件，一直盯到退款到账吗？", "聊天 · 本周", "hero"],
      ["🛍️", "我可以帮你找一台更大的婴儿车", "你说孩子快坐不下现在这台了。我在看 2000 元以内、能折叠带上飞机的款。", "正在做…", "hero"],
      ["👟", "为你的半马排一份每日训练计划", "你最近的配速快了 12 秒，离比赛还有 10 周。我把每周的训练排进你的日历。", "目标 · 11 月 23 日前", "hero"],
      ["🍽️", "我可以帮你订纪念日晚餐", "你上个月收藏的那家餐厅，周六晚上 8 点还有位。要我订一张两人桌吗？", "动态 · 周六", "hero"],
      ["🗂️", "我可以把这周的会议纪要整理成待办", "你这周开了 6 个会，纪要散在三个聊天里。我把行动项汇总成一张清单。", "没做成，打开看看原因", "productivity"],
      ["📚", "我可以帮你挑下一本书", "你说想多读点历史。我按你的口味挑三本，附上每本的一句话介绍。", "网页 · 本周", "more"],
    ],
    empty: "还没有点子。多跟我聊聊你在忙什么，我会想想能替你做哪些事。", gen: "正在想点子…", err: "点子没加载出来。", retry: "重试",
    chatLead: "看了下你最近的邮件，有件事我可以接手：", doit: "就这么办", doing: "正在做…",
  },
  en: {
    title: "Ideas", sec: { productivity: "Productivity", more: "More ideas" },
    rows: [
      ["✈️", "I can follow up on your flight refund", "The cancellation email for your Oct 14 flight promised a refund, and it hasn't arrived. Want me to follow up and track it?", "Chat · This week", "hero"],
      ["🛍️", "I can find a bigger stroller for your kid", "You said the current one is getting tight. I'm looking at foldable, cabin-friendly options under $300.", "Working on it…", "hero"],
      ["👟", "Build a daily training plan for your half marathon", "Your pace is 12 seconds faster lately and the race is 10 weeks out. I'll put each week's runs on your calendar.", "Goal · By Nov 23", "hero"],
      ["🍽️", "I can book your anniversary dinner", "The restaurant you saved last month has a table Saturday at 8 PM. Want me to reserve it for two?", "Feed · Saturday", "hero"],
      ["🗂️", "I can turn this week's meeting notes into to-dos", "You had 6 meetings this week and the notes are spread across three chats. I'll pull the action items into one list.", "Didn't finish. Open it to see why", "productivity"],
      ["📚", "I can pick your next book", "You said you want to read more history. I'll pick three titles that fit your taste, each with a one-line pitch.", "Web · This week", "more"],
    ],
    empty: "No ideas yet. Tell me what you're working on and I'll come up with things I can take on for you.", gen: "Thinking of ideas…", err: "Couldn't load ideas.", retry: "Try again",
    chatLead: "I looked through your recent email. Here's something I can take on:", doit: "Let's do it", doing: "Working on it…",
  },
};
const EN_UI = { "Puse": "Puse", "选项卡": "Tabs", "你可以长按来重新排序": "Press and hold to reorder", "主要聊天": "Main chat", "动态": "Feed", "点子": "Ideas", "目标": "Goals", "产物": "Artifacts", "旁聊": "Side chats", "搜索": "Search", "聊天": "Chat",
  "周末露营装备清单": "Weekend camping gear list", "整理 10 月账单": "Sort out October bills", "比较两款降噪耳机": "Compare two noise-canceling headphones", "给妈妈挑生日礼物": "Pick a birthday gift for Mom" };
async function tx(parent, s, style, paint = solid(INK), o = {}) {
  const t = T(parent, s, 14, INK, R, o);
  await t.setTextStyleIdAsync(ST[style]);
  t.fills = [paint];
  return t;
}
async function retext(root, map) {
  for (const t of root.findAll(n => n.type === "TEXT")) {
    const v = map[t.characters]; if (v === undefined || v === t.characters) continue;
    try { for (const f of t.getRangeAllFontNames(0, t.characters.length)) await figma.loadFontAsync(f); t.characters = v; } catch (e) {}
  }
}
function divider(parent) { const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid("#000000", 0.08)]; parent.appendChild(d); fillW(d); return d; }
async function row(parent, [emo, title, sum, meta], padX, padY = 14) {
  const r = AL(parent, "ideas-cards/行 · " + title, "HORIZONTAL", { gap: 12, pad: [padY, padX, padY, padX] }); fillW(r);
  const ib = box(r, "图标", 40, 40, null, 0); T(ib, emo, 32, INK, EMO, { lh: 100 });
  const col = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(col);
  await tx(col, title, "type-card-title", solid(INK), { fill: true, maxLines: 2 });
  await tx(col, sum, "type-body", SEC2, { fill: true, maxLines: 3 });
  if (meta) { const m = AL(col, "来源 · 日期", "HORIZONTAL", { pad: [2, 0, 0, 0] }); fillW(m); await tx(m, meta, "type-caption", CAP, { fill: true, maxLines: 1 }); }
  return r;
}
async function list(parent, lang, padX) {
  const c = AL(parent, "ideas-cards/列表", "VERTICAL"); fillW(c);
  let prev = "hero", first = true;
  for (const r of L[lang].rows) {
    if (r[4] !== prev) { const h = AL(c, "分区 / " + r[4], "HORIZONTAL", { pad: [24, padX, 8, padX] }); fillW(h); await tx(h, L[lang].sec[r[4]], "type-section", SECC); first = true; }
    else if (!first) divider(c);
    prev = r[4]; first = false;
    await row(c, r, padX);
  }
  return c;
}
function rect(parent, w, h, r) { const x = figma.createRectangle(); x.name = "骨架"; x.resize(w, h); x.cornerRadius = r; x.fills = [solid(SK)]; parent.appendChild(x); return x; }
async function skeleton(parent, padX, colW) {
  const c = AL(parent, "ideas-cards/骨架", "VERTICAL"); fillW(c);
  for (let i = 0; i < 3; i++) {
    const r = AL(c, "骨架行", "HORIZONTAL", { gap: 12, pad: [14, padX, 14, padX] }); fillW(r);
    rect(r, 40, 40, 10);
    const col = AL(r, "骨架文字", "VERTICAL", { gap: 8, pad: [4, 0, 0, 0] });
    rect(col, Math.round(colW * 0.7), 12, 6); rect(col, Math.round(colW * 0.9), 12, 6);
  }
  return c;
}
// 页面主体（标题 + 各状态），Android 和桌面共用；padX = 行左右内边距
async function body(col, lang, kind, padX, colW) {
  const l = L[lang];
  const tp = AL(col, "页面标题", "HORIZONTAL", { pad: [0, padX, 16, padX] }); fillW(tp); await tx(tp, l.title, "type-page-title");
  const line = async (s, paint = SEC2) => { const w = AL(col, "说明", "HORIZONTAL", { pad: [0, padX, 0, padX] }); fillW(w); return tx(w, s, "type-body", paint, { fill: true }); };
  if (kind === "list") await list(col, lang, padX);
  else if (kind === "empty") await line(l.empty);
  else if (kind === "gen") await line(l.gen);
  else if (kind === "loading") await skeleton(col, padX, colW);
  else if (kind === "error") {
    await line(l.err);
    const b = AL(col, "重试", "HORIZONTAL", { pad: [8, padX, 0, padX] }); fillW(b); await tx(b, l.retry, "type-body", solid(ACC));
  }
}
async function label(P, s, x, y) {
  const name = "ideas-cards/标签 · " + s;
  for (const n of P.children.filter(n => n.name === name)) n.remove();
  const t = figma.createText(); P.appendChild(t); t.fontName = MD; t.fontSize = 24; t.characters = s; t.fills = [solid(INK)]; t.name = name; t.x = x; t.y = y; return t;
}
async function puse(root) { await retext(root, { "Muse": "Puse" }); }
async function androidBody(root, lang, kind) {
  const col = AL(root, "ideas-cards/页面", "VERTICAL", { pad: [8, 0, 0, 0] }); col.counterAxisSizingMode = "FIXED"; col.resize(412, 10); col.x = 0; col.y = 106;
  await body(col, lang, kind, 16, 412 - 32 - 52);
  return col;
}
async function aFrame(name, x, y, variant) {
  for (const n of P2.children.filter(n => n.name === name)) n.remove();
  const a1 = await figma.getNodeByIdAsync("45:2");
  const f = figma.createFrame(); P2.appendChild(f); f.name = name; f.resize(412, 915); f.x = x; f.y = y;
  f.fills = JSON.parse(JSON.stringify(a1.fills)); f.clipsContent = true;
  cloneHeader(f, a1); await puse(f);
  const bar = (await figma.getNodeByIdAsync(variant)).createInstance();
  return { root: f, bar };
}
const out = {};
// A4 点子（原帧原地重建）
{
  const { root, barInst, a1 } = await resetScreen("61:99");
  cloneHeader(root, a1); await puse(root);
  await androidBody(root, "zh", "list"); finish(root, barInst); out.a4 = root.id;
}
// Android 新帧：英文版 + 状态 + 聊天点子卡
const AS = [
  ["ideas-cards/A4 Ideas · English", 7356, 60, "en", "list", "61:26"],
  ["ideas-cards/A4b 空态", 6000, 1135, "zh", "empty", "61:26"],
  ["ideas-cards/A4c 生成中（列表为空）", 6452, 1135, "zh", "gen", "61:26"],
  ["ideas-cards/A4d 加载中", 6904, 1135, "zh", "loading", "61:26"],
  ["ideas-cards/A4e 加载失败", 7356, 1135, "zh", "error", "61:26"],
  ["ideas-cards/A4b Empty · English", 7808, 1135, "en", "empty", "61:26"],
];
for (const [name, x, y, lang, kind, v] of AS) {
  const { root, bar } = await aFrame(name, x, y, v);
  await androidBody(root, lang, kind); finish(root, bar);
  if (lang === "en") await retext(root, EN_UI);
  await label(P2, name.slice(12), x, y - 44); out[name] = root.id;
}
// 聊天里的点子卡（中英各一帧）
for (const [lang, x] of [["zh", 8260], ["en", 8712]]) {
  const name = lang === "zh" ? "ideas-cards/A4f 聊天里的点子卡" : "ideas-cards/A4f Idea card in chat · English";
  const { root, bar } = await aFrame(name, x, 1135, "61:2");
  const c = content(root, 120); c.itemSpacing = 12;
  const lead = AL(c, "agent 消息", "HORIZONTAL", { pad: [0, 4, 0, 4] }); fillW(lead); await tx(lead, L[lang].chatLead, "type-body", solid(INK), { fill: true });
  for (const [i, state] of [[0, "do"], [3, "doing"]]) {
    const k = card(c, "ideas-cards/聊天点子卡 · " + state, { gap: 12 });
    const r = L[lang].rows[i]; await row(k, [r[0], r[1], r[2], state === "doing" ? null : r[3]], 0, 0);
    const b = box(k, "主按钮", 100, 44, state === "do" ? grad() : solid("#F1F2F4"), 22); fillW(b);
    await tx(b, state === "do" ? L[lang].doit : L[lang].doing, "type-card-title", state === "do" ? solid("#FFFFFF") : SEC2);
  }
  finish(root, bar); if (lang === "en") await retext(root, EN_UI);
  await label(P2, name.slice(12), x, 1091); out[name] = root.id;
}
// 桌面 M6 点子：右侧内容区换成 760 内容栏
async function desk(container, lang, kind) {
  const w = container.width, h = container.height;
  for (const k of [...container.children]) k.remove();
  container.layoutMode = "VERTICAL"; container.primaryAxisSizingMode = "FIXED"; container.counterAxisSizingMode = "FIXED"; container.resize(w, h);
  container.counterAxisAlignItems = "CENTER"; container.primaryAxisAlignItems = "MIN";
  container.paddingTop = 40; container.paddingBottom = 40; container.paddingLeft = 0; container.paddingRight = 0; container.itemSpacing = 0; container.clipsContent = true;
  const col = AL(container, "ideas-cards/内容栏", "VERTICAL"); col.counterAxisSizingMode = "FIXED"; col.resize(760, 10);
  await body(col, lang, kind, 0, 760 - 52);
}
const m6 = await figma.getNodeByIdAsync("30:2");
await desk(await figma.getNodeByIdAsync("30:63"), "zh", "list"); out.m6 = m6.id;
const MS = [["ideas-cards/M6 Ideas · English", 6560, "en", "list"], ["ideas-cards/M6b 空态", 8200, "zh", "empty"], ["ideas-cards/M6c 加载失败", 9840, "zh", "error"]];
for (const [name, x, lang, kind] of MS) {
  for (const n of P1.children.filter(n => n.name === name)) n.remove();
  const k = m6.clone(); P1.appendChild(k); k.name = name; k.x = x; k.y = 1300;
  const colOld = k.findOne(n => n.name === "ideas-cards/内容栏");
  await desk(colOld.parent, lang, kind);
  if (lang === "en") await retext(k, EN_UI);
  await label(P1, name.slice(12), x, 1240); out[name] = k.id;
}
// D 组件「点子卡」改成列表行
{
  const comp = await figma.getNodeByIdAsync("88:165");
  for (const k of [...comp.children]) k.remove();
  comp.layoutMode = "VERTICAL"; comp.itemSpacing = 0; comp.paddingTop = comp.paddingBottom = comp.paddingLeft = comp.paddingRight = 0;
  comp.fills = []; comp.strokes = []; comp.effects = []; comp.cornerRadius = 0;
  comp.resize(360, Math.max(1, comp.height)); comp.counterAxisSizingMode = "FIXED"; comp.primaryAxisSizingMode = "AUTO";
  await row(comp, L.zh.rows[0], 0);
  comp.description = "点子列表行：表情图标 40 + 主张（type-card-title，≤2 行）+ 灰字依据（type-body，≤3 行）+ 来源 · 日期（type-caption）。行上不放按钮、分数、标签、时间戳、关闭；行之间 1px 分隔线；点一行进详情。";
  out.comp = comp.id;
}
return out;
