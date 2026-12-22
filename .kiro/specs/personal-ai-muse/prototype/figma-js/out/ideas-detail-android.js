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
// 干什么：点子详情各状态 frame（规格 specs/ideas-detail.md §4 D02–D18、§6 文案）：`2 Android` 412 宽、`1 macOS` 1440 宽各一排，名字前缀 "ideas-detail/"
// 怎么跑：sh build.sh ideas-detail 生成 out/ideas-detail.js，整段作为 use_figma code 执行（幂等：先删两页上所有 "ideas-detail/" 开头的顶层节点再建）
// 需要：lib.js；本地 text styles type-*（type-styles.js）；第 0 页组件「导航 / 侧边栏 · 桌面」（nav.js）；A1 45:2、M1 20:2 取底色
const PFX = "ideas-detail/";
const ACC = "#0860F0", SEC = "#5B5E62", TER = "#7A7C80", LINE = "#E3E5E8";
const styles = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); styles[s.name] = s.id; }
// 文字一律走 text style，居左
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (styles[st]) await t.setTextStyleIdAsync(styles[st]);
  t.textAlignHorizontal = o.align ?? "LEFT";
  return t;
}
const P = {
  back: "M15 18l-6-6 6-6", more: "M5 12h.01M12 12h.01M19 12h.01", bulb: "M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.4 1 1.1 1 1.9V16h5v-.2c0-.8.4-1.5 1-1.9A6 6 0 0 0 12 3Z",
  chat: "M4 12a8 8 0 1 1 3.4 6.5L4 20l1.1-3.6A8 8 0 0 1 4 12Z", mail: "M3 6h18v12H3zM3 7l9 6 9-6", cal: "M4 5h16v15H4zM4 10h16M9 3v4M15 3v4",
  goal: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Zm0-4a5 5 0 1 0 0-10 5 5 0 0 0 0 10Z", file: "M7 3h7l5 5v13H7zM14 3v5h5", clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 7v5l3 2",
  up: "M7 11v9H4v-9h3Zm0 0 4-8c1.7 0 2.5 1 2.2 2.6L12.6 9H19a2 2 0 0 1 2 2.3l-1.2 7A2 2 0 0 1 17.8 20H7",
  down: "M17 13V4h3v9h-3Zm0 0-4 8c-1.7 0-2.5-1-2.2-2.6l.6-3.4H5a2 2 0 0 1-2-2.3l1.2-7A2 2 0 0 1 6.2 4H17",
  chev: "M9 6l6 6-6 6",
};
function ic(parent, k, size = 20, color = INK, fill = "none") {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="${fill}" stroke="${color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${P[k]}"/></svg>`, "图标/" + k);
}
function spin(parent, color = ACC) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="2.4" stroke-linecap="round"><path d="M12 3a9 9 0 1 0 9 9"/></svg>`, "转圈");
}
// 中英文案（§6）
const L = {
  zh: { top: "点子", why: "为什么提这个", what: "我会怎么做", pre: "开始前需要你", src: "来源", res: "结果", goal: "关联目标：", nc: "未连接", conv: "对话：", task: "定时任务：",
    go: "就这么办", st: { in_progress: "进行中", waiting: "等你确认", complete: "已完成", failed: "没做成", dismissed: "已忽略", expired: "已过期", retired: "已失效" },
    btn: { in_progress: "查看进度", waiting: "去确认", complete: "查看结果", failed: "再试一次" }, open: "查看对话", dismiss: "忽略",
    err: "没能打开这个点子", retry: "重试", nf: "这个点子已经不在了", backList: "回到点子" },
  en: { top: "Idea", why: "Why I suggested this", what: "What I'll do", pre: "Before I start", src: "Sources", res: "Result", goal: "Related goal: ", nc: "Not connected", conv: "Conversation: ", task: "Scheduled task: ",
    go: "Let's do it", st: { in_progress: "In progress", waiting: "Waiting for you", complete: "Completed", failed: "Didn't finish", dismissed: "Dismissed", expired: "Expired", retired: "No longer relevant" },
    btn: { in_progress: "See progress", waiting: "Review", complete: "See result", failed: "Try again" }, open: "Open the chat", dismiss: "Dismiss",
    err: "Couldn't open this idea", retry: "Retry", nf: "This idea is no longer here", backList: "Back to ideas" },
};
// 示例点子（自定内容，不用 Meta 素材）
const C = {
  zh: { icon: "✈️", meta: "出行 · 10 月 29 日", title: "我可以帮你跟进机票退款",
    summary: "邮箱里有 10 月 14 日航班取消的确认邮件，但到现在还没看到退款到账。要我起草一封跟进邮件，并一直盯到退款到账吗？",
    why: "你上周在聊天里说过“退款怎么还没到”。航空公司承诺 7 个工作日内原路退回，现在已经过了 11 个工作日。",
    plan: "先核对取消确认邮件里的订单号和金额，再按航空公司的退款流程写一封跟进邮件给你过目。你确认发出后，我每两天看一次邮箱，到账就告诉你。",
    items: [["核对订单与金额", "从取消确认邮件里取订单号、票价和税费"], ["起草跟进邮件", "写好后先给你看，你确认了才发"], ["盯到退款到账", "每两天检查一次邮箱，到账后通知你"]],
    pre: "需要你确认用哪个邮箱发跟进邮件。",
    srcs: [["chat", "聊天", "你问过退款进度", false], ["mail", "邮箱", "10 月 14 日的航班取消确认", false], ["cal", "日历", "核对原定出发日期", true]],
    goalT: "年底前理清个人账目", convT: "点子：我可以帮你跟进机票退款", art: "机票退款跟进邮件（草稿）", taskT: "每两天检查退款是否到账" },
  en: { icon: "✈️", meta: "Travel · Oct 29", title: "I can follow up on your airline refund",
    summary: "There's a cancellation confirmation for your Oct 14 flight in your inbox, but no refund has shown up yet. Want me to draft a follow-up and track it until it lands?",
    why: "Last week you asked in chat why the refund still hadn't arrived. The airline promised it within 7 business days, and it's been 11.",
    plan: "I'll check the booking number and amount in the cancellation email, then draft a follow-up for you to review. Once you send it, I'll check your inbox every two days and tell you when the money arrives.",
    items: [["Check the booking and amount", "Pull the booking number, fare and taxes from the cancellation email"], ["Draft the follow-up", "You review it first, and it only goes out once you approve"], ["Track it until it lands", "Check your inbox every two days and tell you when it arrives"]],
    pre: "Tell me which email account to send the follow-up from.",
    srcs: [["chat", "Chat", "You asked about the refund", false], ["mail", "Email", "Cancellation confirmation from Oct 14", false], ["cal", "Calendar", "To check the original departure date", true]],
    goalT: "Sort out my finances before year end", convT: "Idea: I can follow up on your airline refund", art: "Airline refund follow-up (draft)", taskT: "Check every two days for the refund" },
};
// 状态 → 有无 ⋯ 菜单（只剩“忽略”一项，进行中/完成/终局不出现，菜单空就不显示 ⋯）
const HAS_MENU = s => s === "not_started" || s === "failed";
function circle(parent, name, k, show = true) {
  const b = box(parent, name, 40, 40, show ? solid("#000000", 0.05) : null, 20);
  if (show) ic(b, k, 20); return b;
}
async function topBar(parent, lang, state, padX) {
  const t = AL(parent, "顶栏", "HORIZONTAL", { pad: [8, padX, 8, padX], cross: "CENTER" }); fillW(t);
  circle(t, "返回（返回 / Back）", "back"); spacer(t);
  await TS(t, L[lang].top, "type-card-title"); spacer(t);
  circle(t, HAS_MENU(state) ? "更多（更多 / More）" : "占位（菜单为空不显示）", "more", HAS_MENU(state));
  return t;
}
async function sec(parent, title) {
  const s = AL(parent, "分区 · " + title, "VERTICAL", { gap: 8 }); fillW(s);
  await TS(s, title, "type-section", SEC);
  const c = AL(s, "白卡", "VERTICAL", { gap: 12, pad: [14, 16, 14, 16], fill: solid("#FFFFFF"), r: 18, stroke: LINE }); fillW(c);
  return c;
}
async function row(parent, k, main, sub, right, chev) {
  const r = AL(parent, "行 · " + main, "HORIZONTAL", { gap: 12, cross: "CENTER" }); fillW(r);
  ic(r, k, 20, SEC);
  const col = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(col);
  await TS(col, main, "type-body", INK, { fill: true });
  if (sub) await TS(col, sub, "type-caption", TER, { fill: true });
  if (right) await TS(r, right, "type-caption", TER);
  if (chev) ic(r, "chev", 16, TER);
  return r;
}
async function body(parent, lang, state) {
  const l = L[lang], c = C[lang];
  const b = AL(parent, "内容", "VERTICAL", { gap: 20 }); fillW(b);
  const head = AL(b, "头部 · 图标 分类 日期", "HORIZONTAL", { gap: 12, cross: "CENTER" }); fillW(head);
  const ib = box(head, "图标", 40, 40, solid("#F1F2F4"), 12); T(ib, c.icon, 22, INK, R, { lh: 110, align: "CENTER" });
  await TS(head, c.meta, "type-caption", TER);
  const tt = AL(b, "标题与摘要", "VERTICAL", { gap: 8 }); fillW(tt);
  await TS(tt, c.title, "type-page-title", INK, { fill: true });
  await TS(tt, c.summary, "type-body", SEC, { fill: true });
  await TS(await sec(b, l.why), c.why, "type-body", INK, { fill: true });
  const w = await sec(b, l.what);
  await TS(w, c.plan, "type-body", INK, { fill: true });
  for (const [i, [it, is]] of c.items.entries()) {
    const r = AL(w, "步骤 " + (i + 1), "HORIZONTAL", { gap: 10 }); fillW(r);
    const n = box(r, "序号", 22, 22, solid("#000000", 0.06), 11); await TS(n, String(i + 1), "type-caption", SEC, { align: "CENTER" });
    const col = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(col);
    await TS(col, it, "type-card-title", INK, { fill: true });
    await TS(col, is, "type-caption", TER, { fill: true });
  }
  await TS(await sec(b, l.pre), c.pre, "type-body", INK, { fill: true });
  const s = await sec(b, l.src);
  for (const [k, name, why, nc] of c.srcs) await row(s, k, name, why, nc ? l.nc : null, false);
  await row(s, "goal", l.goal + c.goalT, null, null, true);
  if (state === "complete") {
    const r = await sec(b, l.res);
    await row(r, "chat", l.conv + c.convT, null, null, true);
    await row(r, "file", c.art, null, null, true);
    await row(r, "clock", l.task + c.taskT, null, null, true);
  }
  const fb = AL(b, "赞踩", "HORIZONTAL", { gap: 8 }); fillW(fb);
  const sel = state === "complete";
  const up = box(fb, sel ? "多来点这种（已选）" : "多来点这种", 40, 40, sel ? solid("#000000", 0.06) : null, 20); up.strokes = [solid(LINE)]; up.strokeWeight = 1;
  ic(up, "up", 20, sel ? INK : SEC, sel ? "#111112" : "none");
  const dn = box(fb, "少来点这种", 40, 40, null, 20); dn.strokes = [solid(LINE)]; dn.strokeWeight = 1; ic(dn, "down", 20, SEC);
  return b;
}
function pill(parent, name, primary) {
  const p = AL(parent, name, "HORIZONTAL", { fill: primary ? solid(ACC) : solid("#000000", 0.06), r: 24, align: "CENTER", cross: "CENTER" });
  p.layoutSizingVertical = "FIXED"; p.resize(p.width, 48); fillW(p); return p;
}
async function footer(parent, lang, state, pad) {
  const l = L[lang];
  const f = AL(parent, "底部固定区", "VERTICAL", { gap: 10, pad, fill: solid("#FFFFFF", 0.92) }); fillW(f);
  f.strokes = [solid(LINE)]; f.strokeTopWeight = 1; f.strokeBottomWeight = 0; f.strokeLeftWeight = 0; f.strokeRightWeight = 0;
  const key = state === "waiting" ? "waiting" : state;
  if (l.st[key]) {
    const s = AL(f, "状态行（role=status）", "HORIZONTAL", { gap: 6, cross: "CENTER" });
    if (state === "in_progress" || state === "waiting") spin(s);
    await TS(s, l.st[key], "type-caption", state === "failed" ? "#C4352B" : TER);
  }
  if (state === "not_started") { const p = pill(f, "主按钮 · " + l.go, true); await TS(p, l.go, "type-card-title", "#FFFFFF"); }
  else if (l.btn[key]) { const p = pill(f, "主按钮 · " + l.btn[key], true); await TS(p, l.btn[key], "type-card-title", "#FFFFFF"); }
  if (state === "failed") { const p = pill(f, "次按钮 · " + l.open, false); await TS(p, l.open, "type-card-title", INK); }
  return f;
}
async function message(parent, lang, state) {
  const l = L[lang];
  const m = AL(parent, state === "error" ? "加载失败" : "不存在", "VERTICAL", { gap: 12 }); fillW(m);
  await TS(m, state === "error" ? l.err : l.nf, "type-card-title", INK, { fill: true });
  const b = AL(m, "按钮", "HORIZONTAL", { pad: [10, 18, 10, 18], fill: solid("#000000", 0.06), r: 20, cross: "CENTER" });
  await TS(b, state === "error" ? l.retry : l.backList, "type-body", INK);
}
function menu(frame, lang, x, y) {
  const m = AL(frame, "⋯ 菜单（展开）", "VERTICAL", { pad: [6, 6, 6, 6], fill: solid("#FFFFFF"), r: 14, stroke: LINE });
  m.layoutPositioning = "ABSOLUTE";
  m.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.12 }, offset: { x: 0, y: 6 }, radius: 20, spread: 0, visible: true, blendMode: "NORMAL" }];
  const it = AL(m, "菜单项 · " + L[lang].dismiss, "HORIZONTAL", { pad: [10, 40, 10, 12], r: 10, cross: "CENTER" });
  return { m, it };
}
// 终局与错误状态：内容照常显示（可回看），只是没有主按钮
const NAME = { not_started: "未开始", menu: "未开始 · ⋯ 菜单展开", in_progress: "进行中", waiting: "等你确认", complete: "已完成（结果分区）", failed: "没做成",
  dismissed: "已忽略", expired: "已过期", retired: "已失效", error: "加载失败", notfound: "不存在" };
const ZH = ["not_started", "menu", "in_progress", "waiting", "complete", "failed", "dismissed", "expired", "retired", "error", "notfound"];
const EN = ["not_started", "waiting", "complete", "failed", "error", "notfound"];
const AND = VARIANT === "android";
const pg = await figma.getNodeByIdAsync(AND ? "1:3" : "1:2");
await figma.setCurrentPageAsync(pg);
const bgSrc = await figma.getNodeByIdAsync(AND ? "45:2" : "20:2");
const BG = JSON.parse(JSON.stringify(bgSrc.fills));
let navComp = null;
if (!AND) { navComp = await figma.getNodeByIdAsync("121:274"); if (!navComp || navComp.type !== "COMPONENT") { const p0 = figma.root.children.find(p => p.name.startsWith("0 ")); await p0.loadAsync(); navComp = p0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面"); } }
for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const W = AND ? 412 : 1440, MINH = AND ? 915 : 900, SIDE = AND ? 20 : 212;

async function screen(lang, key) {
  const state = key === "menu" ? "not_started" : key;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${AND ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${NAME[key]}`;
  f.fills = BG; f.clipsContent = true;
  f.layoutMode = AND ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = AND ? "AUTO" : "FIXED"; f.counterAxisSizingMode = AND ? "FIXED" : "AUTO"; f.resize(W, 100);
  let nav = null, col = f;
  if (!AND) {
    nav = navComp ? navComp.createInstance() : figma.createFrame(); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name === "选项卡 / 点子" ? [solid("#000000", 0.06)] : [];
    col = AL(f, "主栏", "VERTICAL"); col.layoutSizingHorizontal = "FILL";
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "18:35", "type-caption", INK);
  }
  await topBar(col, lang, state, AND ? 12 : 24);
  const sc = AL(col, "滚动区", "VERTICAL", { pad: [8, SIDE, 28, SIDE] }); fillW(sc);
  if (state === "error" || state === "notfound") await message(sc, lang, state);
  else await body(sc, lang, state);
  let ft = null;
  if (!["error", "notfound"].includes(state)) ft = await footer(col, lang, state, [12, SIDE, AND ? 28 : 24, SIDE]);
  // 撑满一屏：内容不够高时在底部固定区上方垫一个弹性空白
  const h = Math.max(MINH, AND ? f.height : col.height);
  if (AND) { f.primaryAxisSizingMode = "FIXED"; } else { f.counterAxisSizingMode = "FIXED"; }
  f.resize(W, h);
  if (!AND) { if (navComp) nav.layoutSizingVertical = "FILL"; col.layoutSizingVertical = "FILL"; }
  const gap = figma.createFrame(); gap.name = "弹性空白"; gap.fills = []; gap.resize(1, 1);
  col.insertChild(ft ? col.children.indexOf(ft) : col.children.length, gap); gap.layoutSizingVertical = "FILL";
  if (key === "menu") {
    const more = f.findOne(n => n.name.startsWith("更多（"));
    const { m, it } = menu(f, lang); await TS(it, L[lang].dismiss, "type-body", INK);
    const fb = f.absoluteBoundingBox, mb = more.absoluteBoundingBox;
    m.x = mb.x - fb.x + mb.width - m.width; m.y = mb.y - fb.y + mb.height + 6;
  }
  return f;
}
const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height));
const left = Math.min(...pg.children.map(n => n.x));
const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
label.characters = "点子详情与执行 · 各状态（规格 specs/ideas-detail.md D02–D18）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
const out = [];
let y = label.y + 120;
for (const [lang, keys] of [["zh", ZH], ["en", EN]]) {
  let x = left, rowH = 0;
  for (const k of keys) {
    const f = await screen(lang, k); f.x = x; f.y = y; x += W + (AND ? 80 : 120); rowH = Math.max(rowH, f.height);
    out.push({ id: f.id, name: f.name, w: Math.round(f.width), h: Math.round(f.height) });
  }
  y += rowH + 200;
}
return { page: pg.name, nav: !!navComp, frames: out };
