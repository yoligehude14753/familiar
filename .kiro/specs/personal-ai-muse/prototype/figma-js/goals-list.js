// 干什么：goals-list 目标页列表原型（规格 specs/goals-list.md §1–§5）：`2 Android` 412 宽、`1 macOS` 1440 宽各一组状态帧，名字前缀 "goals-list/"
// 怎么跑：sh goals-list-run.sh goals-list（拼 lib.js + 本文件后经 codex figma MCP 执行；幂等：先删两页上 "goals-list/" 开头的顶层节点再建，不动 A5/M7 等旧帧）
// 需要：lib.js；本地 text styles type-*（type-group-title 没有就建，删掉旧的 goals-list/组标题、goals-list/分类名）；底栏组件集 61:62（选中=目标 61:38）；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取底色
const PFX = "goals-list/";
const SEC = "#5B5E62", TER = "#8E9196", LINE = "#EAEAEA", G_TRK = "#00A538", G_GOAL = "#0067DE";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
// 组标题用全局 token type-group-title（17/22/700，同 web --type-group-title、Android MuseType.groupTitle，#353）；分类名同一 token、字重改 Regular（web .goal-cat-name font-weight:400）
// type-styles.js 还没收这个 token：这里按同名原地建/更新；旧的页内 style「goals-list/组标题」「goals-list/分类名」删掉，不再出现第二套名字
const REG_GT = await (async () => {
  const base = (await figma.getLocalTextStylesAsync()).find(s => s.name === "type-card-title");
  const fam = base ? base.fontName.family : R.family, avf = await figma.listAvailableFontsAsync();
  const pick = ss => { for (const x of ss) { const f = avf.find(a => a.fontName.family === fam && a.fontName.style === x); if (f) return f.fontName; } return ss[0] === "Bold" ? BD : R; };
  const all = await figma.getLocalTextStylesAsync(), bold = pick(["Bold", "Semibold", "SemiBold"]), reg = pick(["Regular"]);
  await figma.loadFontAsync(bold); await figma.loadFontAsync(reg);
  const st = all.find(s => s.name === "type-group-title") || figma.createTextStyle();
  st.name = "type-group-title"; st.fontName = bold; st.fontSize = 17; st.lineHeight = { unit: "PIXELS", value: 22 }; st.letterSpacing = { unit: "PERCENT", value: -1 };
  st.description = "组标题：目标页 追踪 / 目标 / 创建目标，侧栏面板名字 · 17/22/700 · text-primary";
  ST["type-group-title"] = st.id;
  for (const old of all.filter(s => s.name === "goals-list/组标题" || s.name === "goals-list/分类名")) old.remove();
  return reg;
})();
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  if (o.font) t.fontName = o.font; // 只改字重，字号 / 行高仍跟 token
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = "LEFT";
  return t;
}
const PATH = {
  heart: "M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10Z",
  people: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7ZM2.5 20c0-3.3 2.9-6 6.5-6s6.5 2.7 6.5 6M16 4.3a3.5 3.5 0 0 1 0 6.4M18 14.4c2.1.8 3.5 2.9 3.5 5.6",
  dollar: "M12 3v18M16.5 7.5C16 6 14.3 5 12 5 9.5 5 7.5 6.3 7.5 8.3c0 4.4 9 2.6 9 7.2 0 2-2 3.5-4.5 3.5-2.4 0-4.3-1.1-4.8-2.8",
  building: "M3 21h18M5 21V4h9v17M14 9h5v12M8 8h3M8 12h3M8 16h3M16.5 13h.01M16.5 17h.01",
  palette: "M12 3a9 9 0 0 0 0 18c1.4 0 2-1 1.6-2.1-.5-1.3.4-2.4 1.8-2.4H18a3 3 0 0 0 3-3c0-5.6-4-10.5-9-10.5ZM7.5 11.5h.01M10 7.5h.01M15 7.5h.01",
  laptop: "M5 6h14v10H5zM2.5 19h19",
  ring: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8Z",
  plus: "M12 5v14M5 12h14", back: "M15 18l-6-6 6-6", chev: "M9 6l6 6-6 6", more: "M5 12h.01M12 12h.01M19 12h.01", menu: "M5 9h14M5 15h14",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 7v5l3 2", check: "M5 12.5l4.5 4.5L19 7", grip: "M9 6h.01M15 6h.01M9 12h.01M15 12h.01M9 18h.01M15 18h.01", close: "M6 6l12 12M18 6L6 18",
};
function ic(parent, k, size = 24, color = TER, sw = 1.6) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"><path d="${PATH[k]}"/></svg>`, "图标/" + k);
}
// 文案（§4）。示例数据为自定内容
const L = {
  zh: {
    title: "目标", trk: "追踪", trkEmpty: "尚未追踪任何内容", goals: "目标", create: "创建目标",
    intro: "选择一个类别，告诉我你想要的目标，我将为你量身定制一个计划，并随着你的成长不断改进。",
    cats: [["heart", "健康"], ["people", "人际关系"], ["dollar", "金融"], ["building", "事业"], ["palette", "兴趣"], ["laptop", "效率"], ["ring", "其他"]],
    more: n => `再显示 ${n} 项`, less: "收起",
    trkRows: [["东京往返机票价格", "现在最低 3,280 元，比上周低 400 元。降到 3,000 元以下我会告诉你"]],
    taskRows: [["每天的 AI 简报", "每天 8:00 · 下次 明天 8:00"]],
    goalRows: [["11 月跑完半马", "这周跑了 3 次，配速比上个月快 12 秒"], ["年底前理清个人账目", "10 月账单已归类，还差两张信用卡"], ["每周给爸妈打一次电话", "上周日打过，这周还没打"], ["学会做 5 道家常菜", "已经会了番茄炒蛋和红烧肉"], ["每天睡够 7 小时", "这周平均 6 小时 40 分"]],
    menu: { first: "优先显示", sub: "显示副标题", sort: "自动排序", done: "已完成的目标", tr: "追踪", go: "目标" },
    dlgBody: "我们先在聊天里一起把目标定清楚。我会问你几个问题，弄明白你想要什么。定好之后，我会在这里跟踪你的进展。", dlgBtn: "开始吧",
    doneT: "已完成的目标", doneRows: [["读完《人类简史》", "10 月 20 日完成"], ["整理衣柜", "10 月 3 日完成"]], doneEmpty: "还没有已完成的目标",
    toast: "已完成「整理衣柜」", err: "目标暂时加载不出来", retry: "重试", prefill: "我想开始一个健康目标 ", trkPrefill: "我想让你帮我追踪 ", sideChat: "新旁聊", input: "问点什么",
  },
  en: {
    title: "Goals", trk: "Tracking", trkEmpty: "Not tracking anything yet", goals: "Goals", create: "Create a goal",
    intro: "Pick a category and tell me what you're after, and I'll build a personalized plan that evolves with you.",
    cats: [["heart", "Health"], ["people", "Relationships"], ["dollar", "Finance"], ["building", "Career"], ["palette", "Interests"], ["laptop", "Productivity"], ["ring", "Something else"]],
    more: n => `Show ${n} more`, less: "Show less",
    trkRows: [["Round-trip fares to Tokyo", "Lowest is $452 now, $55 less than last week. I'll tell you if it drops below $420"]],
    taskRows: [["Daily AI briefing", "Every day 8:00 AM · Next tomorrow 8:00 AM"]],
    goalRows: [["Run a half marathon in November", "3 runs this week, 12 seconds faster per km than last month"], ["Sort out my finances by year end", "October bills are categorized, two credit cards to go"], ["Call my parents once a week", "Called last Sunday, not yet this week"], ["Learn to cook 5 home dishes", "Tomato egg stir-fry and braised pork done"], ["Sleep 7 hours a night", "Averaging 6 h 40 min this week"]],
    menu: { first: "Show first", sub: "Show subtitles", sort: "Sort automatically", done: "Completed goals", tr: "Tracking", go: "Goals" },
    dlgBody: "First, we'll refine the goal together in chat. I'll ask you a few questions to clarify what you're after. Once it's set, I'll track your progress here.", dlgBtn: "Let's do it",
    doneT: "Completed goals", doneRows: [["Finish reading Sapiens", "Completed Oct 20"], ["Declutter the closet", "Completed Oct 3"]], doneEmpty: "No completed goals yet",
    toast: "Completed “Declutter the closet”", err: "Couldn't load your goals", retry: "Retry", prefill: "I want to start a health goal ", trkPrefill: "I want you to keep track of ", sideChat: "New side chat", input: "Ask anything",
  },
};
// ---------- 部件 ----------
function checkbox(parent, checked = false) {
  const b = box(parent, checked ? "复选框（已勾）" : "复选框", 20, 20, checked ? solid(INK) : null, 5);
  if (!checked) { b.strokes = [solid("#000000", 0.35)]; b.strokeWeight = 1.5; b.strokeAlign = "INSIDE"; }
  else ic(b, "check", 14, "#FFFFFF", 2.2);
  return b;
}
const IND = o => [o.padY ?? 10, o.padX, o.padY ?? 10, o.padX];
// 分组标题：空态黑色粗体 + 右侧 +；非空态加状态色圆点与彩色文字（推断，见规格 U03）
async function groupHead(parent, text, o) {
  const h = AL(parent, "组标题 · " + text, "HORIZONTAL", { gap: 8, pad: [0, o.padX, 0, o.padX], cross: "CENTER" }); fillW(h);
  h.minHeight = 44;
  if (o.color) { const d = dot(h, o.color, 8); d.name = "状态点"; }
  await TS(h, text, "type-group-title", o.color || INK);
  if (o.plus) { spacer(h); const b = box(h, "追踪新内容（+）", 44, 44, null, 0); b.counterAxisAlignItems = "CENTER"; b.primaryAxisAlignItems = "MAX"; ic(b, "plus", 24, TER, 1.5); }
  return h;
}
async function itemRow(parent, [title, sub], o) {
  const r = AL(parent, "行 · " + title, "HORIZONTAL", { gap: 12, pad: IND(o) }); fillW(r);
  if (o.drag) { r.fills = [solid("#FFFFFF")]; r.cornerRadius = 12; r.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.14 }, offset: { x: 0, y: 6 }, radius: 18, spread: 0, visible: true, blendMode: "NORMAL" }]; }
  const lead = AL(r, "行首", "HORIZONTAL", { pad: [1, 0, 0, 0] });
  if (o.task) ic(lead, "clock", 20, TER); else checkbox(lead, o.checked);
  const col = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(col);
  await TS(col, title, "type-card-title", INK, { fill: true, maxLines: 2 });
  if (sub && o.subs !== false) await TS(col, sub, "type-body", SEC, { fill: true, maxLines: 2 });
  const tail = AL(r, "行尾", "HORIZONTAL", { pad: [1, 0, 0, 0] });
  if (o.grip) ic(tail, "grip", 20, TER, 2.4); else if (!o.noChev) ic(tail, "chev", 18, TER);
  return r;
}
async function moreRow(parent, text, o) {
  const r = AL(parent, "折叠行 · " + text, "HORIZONTAL", { gap: 12, pad: IND(o), cross: "CENTER" }); fillW(r);
  const g = box(r, "点阵", 20, 20, null, 0); ic(g, "grip", 16, TER, 2.6);
  await TS(r, text, "type-body", SEC);
  return r;
}
function skel(parent, o) {
  const r = AL(parent, "骨架行", "HORIZONTAL", { gap: 12, pad: IND(o) }); fillW(r);
  box(r, "复选框占位", 20, 20, solid("#ECEDEF"), 5);
  const col = AL(r, "横条", "VERTICAL", { gap: 8, pad: [2, 0, 0, 0] });
  box(col, "标题条", 180, 12, solid("#ECEDEF"), 6); box(col, "副标题条", 260, 10, solid("#F1F2F4"), 5);
}
function rule(parent, name = "分隔线") { const d = figma.createRectangle(); d.name = name; d.resize(10, 1); d.fills = [solid(LINE)]; parent.appendChild(d); fillW(d); return d; }
function gapV(parent, h) { const g = figma.createFrame(); g.name = "间距 " + h; g.fills = []; g.resize(1, h); parent.appendChild(g); return g; }
async function catRow(parent, [k, name], o) {
  const r = AL(parent, "分类 · " + name, "HORIZONTAL", { gap: 12, pad: [0, o.padX, 0, o.padX], cross: "CENTER" }); fillW(r);
  r.primaryAxisSizingMode = "FIXED"; r.counterAxisSizingMode = "FIXED"; r.resize(100, 56); fillW(r);
  ic(r, k, 24, TER);
  await TS(r, name, "type-group-title", INK, { op: 1, font: REG_GT });
  spacer(r); ic(r, "plus", 24, TER, 1.5);
  return r;
}
// ---------- 页面内容 ----------
// k: empty | full | expanded | menu | dialog | prefill | completed | toast | loading | error | reorder | goalsFirst
async function body(sc, lang, k, o) {
  const t = L[lang], padX = o.padX;
  const data = !["empty", "loading", "error"].includes(k);
  const subs = k !== "goalsFirst";
  const ro = { padX, subs };
  const ttl = AL(sc, "页面标题", "HORIZONTAL", { pad: [8, padX, 16, padX], cross: "CENTER" }); fillW(ttl);
  await TS(ttl, t.title, "type-page-title", INK);
  if (!o.and) { spacer(ttl); const m = box(ttl, "更多选项（⋯）", 36, 36, solid("#000000", 0.05), 18); ic(m, "more", 20, INK, 2.6); }
  const trk = async () => {
    const g = AL(sc, "组 · 追踪", "VERTICAL"); fillW(g);
    await groupHead(g, t.trk, { padX, plus: true, color: data ? G_TRK : null });
    if (k === "loading") { skel(g, ro); skel(g, ro); }
    else if (k === "error") {
      const e = AL(g, "错误行", "HORIZONTAL", { gap: 12, pad: [2, padX, 8, padX], cross: "CENTER" }); fillW(e);
      await TS(e, t.err, "type-body", SEC); await TS(e, t.retry, "type-body", "#0860F0");
    } else if (!data) { const e = AL(g, "空态", "HORIZONTAL", { pad: [0, padX, 8, padX] }); fillW(e); await TS(e, t.trkEmpty, "type-body", SEC); }
    else {
      for (const r of t.trkRows) await itemRow(g, r, ro);
      for (const r of t.taskRows) await itemRow(g, r, { ...ro, task: true });
    }
    return g;
  };
  const goals = async () => {
    const g = AL(sc, "组 · 目标", "VERTICAL"); fillW(g);
    await groupHead(g, t.goals, { padX, color: G_GOAL });
    const rows = t.goalRows, n = k === "expanded" ? rows.length : 3;
    for (let i = 0; i < n; i++) {
      if (k === "toast" && i === 1) continue;
      await itemRow(g, rows[i], { ...ro, grip: k === "reorder", drag: k === "reorder" && i === 1 });
    }
    if (k === "loading") return g;
    await moreRow(g, k === "expanded" ? t.less : t.more(rows.length - 3), ro);
    return g;
  };
  const sep = () => { const w = AL(sc, "分隔", "VERTICAL", { pad: [12, o.and ? 0 : padX, 12, o.and ? 0 : padX] }); fillW(w); rule(w); };
  const order = k === "goalsFirst" ? ["g", "t"] : ["t", "g"];
  for (const x of order) {
    if (x === "t") { await trk(); sep(); }
    else if (data || k === "loading") {
      if (k === "loading") { const g = AL(sc, "组 · 目标（加载中）", "VERTICAL"); fillW(g); skel(g, ro); skel(g, ro); }
      else await goals();
      sep();
    }
  }
  const c = AL(sc, "组 · 创建目标", "VERTICAL"); fillW(c);
  await groupHead(c, t.create, { padX });
  if (!data) { const d = AL(c, "说明", "HORIZONTAL", { pad: [0, padX, 12, padX] }); fillW(d); await TS(d, t.intro, "type-body", SEC, { fill: true }); }
  for (const cat of t.cats) await catRow(c, cat, { padX });
}
// ⋯ 菜单（展开）：优先显示（单选）/ 显示副标题 / 自动排序（勾选）/ 已完成的目标
async function menu(frame, lang, anchor) {
  const t = L[lang].menu;
  const m = AL(frame, "⋯ 菜单（展开）", "VERTICAL", { pad: [6, 6, 6, 6], fill: solid("#FFFFFF"), r: 14, stroke: "#E3E5E8" });
  m.layoutPositioning = "ABSOLUTE";
  m.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.12 }, offset: { x: 0, y: 6 }, radius: 20, spread: 0, visible: true, blendMode: "NORMAL" }];
  const item = async (label, mark, o = {}) => {
    const it = AL(m, "菜单项 · " + label, "HORIZONTAL", { gap: 10, pad: [9, 16, 9, o.indent ? 34 : 12], r: 10, cross: "CENTER" });
    it.counterAxisSizingMode = "AUTO"; it.primaryAxisSizingMode = "FIXED"; it.resize(240, 38);
    const b = box(it, "勾", 18, 18, null, 0); if (mark) ic(b, "check", 16, INK, 2);
    await TS(it, label, o.head ? "type-caption" : "type-body", o.head ? SEC : INK);
  };
  await item(t.first, false, { head: true });
  await item(t.tr, true, { indent: true }); await item(t.go, false, { indent: true });
  const r1 = AL(m, "分隔", "VERTICAL", { pad: [4, 6, 4, 6] }); r1.counterAxisSizingMode = "FIXED"; r1.resize(240, 9); r1.primaryAxisSizingMode = "AUTO"; rule(r1);
  await item(t.sub, true); await item(t.sort, true);
  const r2 = AL(m, "分隔", "VERTICAL", { pad: [4, 6, 4, 6] }); r2.counterAxisSizingMode = "FIXED"; r2.resize(240, 9); r2.primaryAxisSizingMode = "AUTO"; rule(r2);
  await item(t.done, false);
  const fb = frame.absoluteBoundingBox, ab = anchor.absoluteBoundingBox;
  m.x = ab.x - fb.x + ab.width - m.width; m.y = ab.y - fb.y + ab.height + 6;
}
function scrim(frame) {
  const s = figma.createRectangle(); s.name = "遮罩"; frame.appendChild(s); s.layoutPositioning = "ABSOLUTE";
  s.resize(frame.width, frame.height); s.x = 0; s.y = 0; s.fills = [solid("#000000", 0.32)]; return s;
}
async function dialog(frame, lang, kind, and) {
  const t = L[lang]; scrim(frame);
  const w = and ? 340 : 440;
  const d = AL(frame, kind === "cat" ? "分类引导对话框 · " + t.cats[0][1] : "已完成的目标对话框", "VERTICAL", { gap: 14, pad: [22, 24, 18, 24], fill: solid("#FFFFFF"), r: and ? 28 : 18 });
  d.layoutPositioning = "ABSOLUTE"; d.counterAxisSizingMode = "FIXED"; d.resize(w, 10); d.primaryAxisSizingMode = "AUTO";
  const h = AL(d, "标题行", "HORIZONTAL", { cross: "CENTER" }); fillW(h);
  await TS(h, kind === "cat" ? t.cats[0][1] : t.doneT, "type-page-title", INK);
  if (!and) { spacer(h); ic(h, "close", 20, TER, 1.8); }
  if (kind === "cat") {
    await TS(d, t.dlgBody, "type-body", SEC, { fill: true });
    const f = AL(d, "按钮行", "HORIZONTAL", { align: "MAX", pad: [6, 0, 0, 0] }); fillW(f);
    if (and) { const b = AL(f, "按钮 · " + t.dlgBtn, "HORIZONTAL", { pad: [10, 12, 10, 12] }); await TS(b, t.dlgBtn, "type-card-title", "#0860F0"); }
    else { const b = AL(f, "按钮 · " + t.dlgBtn, "HORIZONTAL", { pad: [9, 18, 9, 18], fill: solid(INK), r: 20 }); await TS(b, t.dlgBtn, "type-card-title", "#FFFFFF"); }
  } else {
    const list = AL(d, "列表", "VERTICAL"); fillW(list);
    for (const r of t.doneRows) await itemRow(list, r, { padX: 0, checked: true, noChev: true });
    if (and) { const f = AL(d, "按钮行", "HORIZONTAL", { align: "MAX" }); fillW(f); const b = AL(f, "按钮 · 关闭", "HORIZONTAL", { pad: [10, 12, 10, 12] }); await TS(b, lang === "zh" ? "关闭" : "Close", "type-card-title", "#0860F0"); }
  }
  d.x = Math.round((frame.width - (and ? 0 : 0) - w) / 2); d.y = Math.round((frame.height - d.height) / 2);
}
async function toast(frame, lang, and, cx) {
  const b = AL(frame, "toast · 完成", "HORIZONTAL", { pad: [12, 18, 12, 18], fill: solid("#1F2024"), r: 14, cross: "CENTER" });
  b.layoutPositioning = "ABSOLUTE"; await TS(b, L[lang].toast, "type-body", "#FFFFFF");
  b.x = Math.round(cx - b.width / 2); b.y = frame.height - (and ? 88 : 0) - b.height - 24;
}
// ---------- 屏幕 ----------
const NAME = { empty: "空态", full: "有目标与追踪", expanded: "目标组展开（收起）", menu: "⋯ 菜单展开", dialog: "分类引导对话框（健康）", prefill: "开始吧之后 · 新旁聊预填",
  completed: "已完成的目标", toast: "勾选完成后 toast", loading: "加载中", error: "加载失败", reorder: "自动排序关闭 · 拖动重排", goalsFirst: "优先显示目标 · 关闭副标题" };
const ZH = ["empty", "full", "expanded", "menu", "dialog", "prefill", "completed", "toast", "loading", "error", "reorder", "goalsFirst"];
const EN = ["empty", "full", "menu", "dialog", "completed", "error"];
const p0 = figma.root.children.find(p => p.name.startsWith("0 ")); await p0.loadAsync();
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const barSet = await figma.getNodeByIdAsync("61:62");
const barComp = barSet && barSet.children.find(v => v.name === "选中=目标");
const navComp = await figma.getNodeByIdAsync("121:274");
const avatarSrc = await figma.getNodeByIdAsync("78:223");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
async function circleBtn(parent, name, k) { const b = box(parent, name, 44, 44, solid("#FFFFFF"), 22); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, k, 20, INK, k === "more" ? 2.8 : 1.8); return b; }
async function andTop(f, title) {
  const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "19:28", "type-caption", INK);
  const t = AL(f, "顶部栏", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER" }); fillW(t);
  if (title) { await circleBtn(t, "返回", "back"); spacer(t); await TS(t, title, "type-card-title", INK); spacer(t); box(t, "占位", 44, 44, null, 0); return { t }; }
  await circleBtn(t, "菜单（汉堡）", "menu"); spacer(t);
  if (avatarSrc) { const a = avatarSrc.clone(); t.appendChild(a); for (const x of a.findAll(n => n.type === "TEXT" && /Muse/.test(n.characters))) { await figma.loadFontAsync(x.fontName); x.characters = x.characters.replace(/Muse/g, "Puse"); for (const p of a.findAll(n => n.name === "标题胶囊")) p.fills = []; } }
  spacer(t); const more = await circleBtn(t, "更多选项（⋯）", "more");
  return { t, more };
}
async function composer(parent, lang, padX) {
  const w = AL(parent, "输入区", "HORIZONTAL", { pad: [8, padX, 16, padX] }); fillW(w);
  const c = AL(w, "输入框（已预填，聚焦，未发送）", "HORIZONTAL", { gap: 2, pad: [14, 16, 14, 16], fill: solid("#FFFFFF"), r: 24, stroke: "#0860F0", cross: "CENTER" }); fillW(c);
  await TS(c, L[lang].prefill, "type-body", INK);
  const cur = figma.createRectangle(); cur.name = "光标"; cur.resize(1.5, 18); cur.fills = [solid("#0860F0")]; c.appendChild(cur);
}
async function screen(and, lang, k) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900, padX = and ? 16 : 0;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${NAME[k]}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f, nav = null, more = null, navW = 0;
  if (!and) {
    nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name === "选项卡 / 目标" ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL"; navW = nav.width;
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [28, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  }
  if (k === "prefill") {
    if (and) await andTop(f, L[lang].sideChat);
    else { const h = AL(col, "标题行", "HORIZONTAL", { pad: [0, 0, 0, 0] }); h.counterAxisSizingMode = "FIXED"; h.resize(760, 40); await TS(h, L[lang].sideChat, "type-card-title", INK); }
    const g = figma.createFrame(); g.name = "空白（新旁聊无消息）"; g.fills = []; g.resize(1, 1); (and ? f : col).appendChild(g); g.layoutSizingVertical = "FILL";
    if (and) await composer(f, lang, 12);
    else { const w = AL(col, "内容栏 760", "VERTICAL"); w.counterAxisSizingMode = "FIXED"; w.resize(760, 10); w.primaryAxisSizingMode = "AUTO"; await composer(w, lang, 0); }
    return f;
  }
  if (and) more = (await andTop(f)).more;
  const sc = AL(and ? f : col, and ? "滚动区" : "内容栏 760", "VERTICAL", { pad: [0, 0, 24, 0] });
  if (and) { fillW(sc); sc.layoutSizingVertical = "FILL"; sc.clipsContent = true; } else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO"; }
  await body(sc, lang, k, { padX, and });
  if (and && barComp) { const b = barComp.createInstance(); f.appendChild(b); fillW(b); }
  if (!and) more = sc.findOne(n => n.name === "更多选项（⋯）");
  if (k === "menu") await menu(f, lang, more);
  if (k === "dialog") await dialog(f, lang, "cat", and);
  if (k === "completed") await dialog(f, lang, "done", and);
  if (k === "toast") await toast(f, lang, and, and ? W / 2 : navW + (W - navW) / 2);
  return f;
}
// 幂等：删两页上本项的顶层节点
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "目标页列表 · 各状态（规格 specs/goals-list.md §1–§5；F23 F41）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [lang, keys] of [["zh", ZH], ["en", EN]]) {
    let x = left;
    for (const k of keys) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP;
      out.push({ id: f.id, name: f.name });
    }
    y += (and ? 915 : 900) + 200;
  }
}
return { bar: !!barComp, nav: !!navComp, avatar: !!avatarSrc, n: out.length, frames: out };
