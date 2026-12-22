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
// 干什么：goals-detail 目标详情原型（规格 specs/goals-detail.md §3、§6）：`2 Android` 412 宽、`1 macOS` 1440 宽各一组 push 页状态帧，名字前缀 "goals-detail/"
// 怎么跑：sh goals-detail-run.sh goals-detail（拼 lib.js + 本文件后经 codex figma MCP 执行；幂等：先删两页上 "goals-detail/" 开头的顶层节点再建，不动 M8 等旧帧）
// 需要：lib.js；本地 text styles type-*；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取底色
const PFX = "goals-detail/";
const SEC = "#5B5E62", TER = "#8E9196", LINE = "#EAEAEA", RED = "#D9343A", BLUE = "#0860F0";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = "LEFT";
  return t;
}
const PATH = {
  back: "M15 18l-6-6 6-6", chev: "M9 6l6 6-6 6", more: "M5 12h.01M12 12h.01M19 12h.01",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 7v5l3 2", check: "M5 12.5l4.5 4.5L19 7",
  discuss: "M4 5h16v11H9l-5 4V5Z",
};
function ic(parent, k, size = 24, color = TER, sw = 1.6) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"><path d="${PATH[k]}"/></svg>`, "图标/" + k);
}
// 文案（§6）。示例数据为自定内容；“今天”设为 10 月 28 日周三
const L = {
  zh: {
    back: "返回", opts: "目标选项", done: "已完成", discuss: "讨论", subs: "子目标", sugg: "建议", tasks: "定时任务", act: "活动", actEmpty: "尚无活动。",
    m: { complete: "完成", undo: "标为未完成", add: "添加子目标", make: "设为子目标", out: "移出父目标", rename: "重命名", del: "删除" },
    addT: "添加子目标", addPh: "子目标名称", addBtn: "添加", renT: "重命名", save: "保存", cancel: "取消",
    delT: "删除目标？", delBody: "此操作无法撤销。这个目标和它的历史记录都会被删除。",
    makeT: "设为子目标", makeRow: s => `设为「${s}」的子目标`,
    accept: "就这么办", dismiss: "忽略", gone: "这个目标已不存在。", err: "无法加载这个目标。", retry: "重试",
    main: {
      title: "11 月跑完半马", summary: "11 月 22 日上海半程马拉松，目标 2 小时 10 分内完赛。",
      momentum: "这周跑了 3 次，配速比上个月快 12 秒。",
      desc: "每周跑 4 次：两次轻松跑、一次间歇、周日长距离。\n膝盖不舒服就停一天，不硬撑。",
      subs: [["每周跑量到 30 公里", "这周 22 公里，还差 8 公里", false], ["长距离跑到 18 公里", "上周日跑到 15 公里", false], ["报名上海半马", "已报名，11 月 20 日领物", true]],
      sugg: [["把间歇跑挪到周二", "你周四常加班，最近两次间歇都没跑成"]],
      tasks: [["每周跑步小结", "每周日 21:00 · 下次 11月1日周日 21:00"]],
      act: [["今天", [["进展更新", "这周跑了 3 次，配速比上个月快 12 秒。", "08:12"]]],
        ["昨天", [["接受了建议", "睡前十分钟拉伸", "21:40"], ["简报：半马配速计划", "按 6 分 10 秒每公里配速，前 10 公里别冲。", "07:30"]]],
        ["10月26日周一", [["创建了目标", "", "19:05"]]]],
    },
    sleep: { title: "每天睡够 7 小时", summary: "这周平均 6 小时 40 分。", cands: ["11 月跑完半马", "年底前理清个人账目", "学会做 5 道家常菜"] },
    reg: { title: "报名上海半马", summary: "已报名，11 月 20 日领物。", act: [["10月20日周二", [["进展更新", "报名成功，号码布 11 月 20 日去世博展馆领。", "12:31"], ["创建了目标", "", "09:02"]]]] },
  },
  en: {
    back: "Back", opts: "Goal options", done: "Completed", discuss: "Discuss", subs: "Subgoals", sugg: "Suggestions", tasks: "Scheduled tasks", act: "Activity", actEmpty: "No activity yet.",
    m: { complete: "Complete", undo: "Mark as not complete", add: "Add subgoal", make: "Make subgoal", out: "Move out of parent", rename: "Rename", del: "Delete" },
    addT: "Add subgoal", addPh: "Subgoal name", addBtn: "Add", renT: "Rename", save: "Save", cancel: "Cancel",
    delT: "Delete goal?", delBody: "This can't be undone. The goal and its history will be removed.",
    makeT: "Make subgoal", makeRow: s => `Make subgoal of ${s}`,
    accept: "Let's do it", dismiss: "Dismiss", gone: "This goal no longer exists.", err: "Couldn't load this goal.", retry: "Retry",
    main: {
      title: "Run a half marathon in November", summary: "Shanghai Half Marathon on Nov 22, aiming to finish under 2:10.",
      momentum: "3 runs this week, 12 seconds faster per km than last month.",
      desc: "Run 4 times a week: two easy runs, one interval session, a long run on Sunday.\nIf my knee hurts, take a day off.",
      subs: [["Reach 30 km a week", "22 km this week, 8 km to go", false], ["Long run up to 18 km", "Got to 15 km last Sunday", false], ["Sign up for the Shanghai Half", "Registered, bib pickup Nov 20", true]],
      sugg: [["Move intervals to Tuesday", "You often work late on Thursdays and missed the last two sessions"]],
      tasks: [["Weekly running recap", "Sundays 9:00 PM · Next Sun, Nov 1, 9:00 PM"]],
      act: [["Today", [["Progress update", "3 runs this week, 12 seconds faster per km than last month.", "8:12 AM"]]],
        ["Yesterday", [["Accepted a suggestion", "Stretch for ten minutes before bed", "9:40 PM"], ["Briefing: Half marathon pacing plan", "Hold 6:10 per km and don't push the first 10 km.", "7:30 AM"]]],
        ["Mon, Oct 26", [["Created the goal", "", "7:05 PM"]]]],
    },
    sleep: { title: "Sleep 7 hours a night", summary: "Averaging 6 h 40 min this week.", cands: ["Run a half marathon in November", "Sort out my finances by year end", "Learn to cook 5 home dishes"] },
    reg: { title: "Sign up for the Shanghai Half", summary: "Registered, bib pickup Nov 20.", act: [["Tue, Oct 20", [["Progress update", "Registered. Pick up the bib at the Expo hall on Nov 20.", "12:31 PM"], ["Created the goal", "", "9:02 AM"]]]] },
  },
};
// ---------- 部件 ----------
function checkbox(parent, checked = false) {
  const b = box(parent, checked ? "复选框（已勾）" : "复选框", 20, 20, checked ? solid(INK) : null, 5);
  if (!checked) { b.strokes = [solid("#000000", 0.35)]; b.strokeWeight = 1.5; b.strokeAlign = "INSIDE"; }
  else ic(b, "check", 14, "#FFFFFF", 2.2);
  return b;
}
function rule(parent, name = "分隔线") { const d = figma.createRectangle(); d.name = name; d.resize(10, 1); d.fills = [solid(LINE)]; parent.appendChild(d); fillW(d); return d; }
async function circleBtn(parent, name, k) { const b = box(parent, name, 44, 44, solid("#FFFFFF"), 22); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, k, 20, INK, k === "more" ? 2.8 : 1.8); return b; }
// 胶囊按钮：kind = primary（黑底白字）| secondary（描边）| ghost（无底）| danger（红底白字）| text（安卓对话框文字按钮）
async function pill(parent, label, kind, o = {}) {
  const fill = kind === "primary" ? solid(INK) : kind === "danger" ? solid(RED) : kind === "secondary" ? solid("#FFFFFF") : null;
  const b = AL(parent, "按钮 · " + label, "HORIZONTAL", { gap: 6, pad: o.pad ?? [8, 16, 8, 16], fill, r: 20, cross: "CENTER", stroke: kind === "secondary" ? "#DADCE0" : null });
  if (o.icon) ic(b, o.icon, 18, INK, 1.7);
  const col = kind === "primary" || kind === "danger" ? "#FFFFFF" : kind === "text" ? (o.color ?? BLUE) : kind === "ghost" ? SEC : INK;
  await TS(b, label, kind === "text" ? "type-card-title" : "type-body", col, { op: o.disabled && !fill ? 0.38 : 1 });
  if (o.disabled && fill) b.opacity = 0.4;
  return b;
}
async function section(parent, text, padX) {
  const s = AL(parent, "分区 · " + text, "VERTICAL", { gap: 8, pad: [20, padX, 0, padX] }); fillW(s);
  await TS(s, text, "type-section", SEC);
  return s;
}
async function goalRow(parent, [title, sub, done]) {
  const r = AL(parent, "子目标行 · " + title, "HORIZONTAL", { gap: 12, pad: [10, 0, 10, 0] }); fillW(r);
  const lead = AL(r, "行首", "HORIZONTAL", { pad: [1, 0, 0, 0] }); checkbox(lead, done);
  const col = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(col);
  await TS(col, title, "type-card-title", done ? TER : INK, { fill: true, maxLines: 2 });
  if (sub) await TS(col, sub, "type-body", SEC, { fill: true, maxLines: 1 });
  const tail = AL(r, "行尾", "HORIZONTAL", { pad: [1, 0, 0, 0] }); ic(tail, "chev", 18, TER);
}
function skelBar(parent, w, h, c = "#ECEDEF") { return box(parent, "骨架条", w, h, solid(c), h / 2); }
// ---------- 页面内容 ----------
// g: 目标数据（main | sleep | reg）；k: full | empty | completed | loading | gone | error
async function body(sc, lang, k, g, padX, and) {
  const t = L[lang];
  if (k === "loading") {
    const w = AL(sc, "加载中（骨架）", "VERTICAL", { gap: 12, pad: [8, padX, 0, padX] }); fillW(w);
    skelBar(w, and ? 220 : 320, 20); skelBar(w, and ? 340 : 560, 12, "#F1F2F4"); skelBar(w, and ? 280 : 480, 12, "#F1F2F4");
    return;
  }
  if (k === "gone" || k === "error") {
    const w = AL(sc, k === "gone" ? "不存在" : "加载失败", "VERTICAL", { gap: 12, pad: [8, padX, 0, padX] }); fillW(w);
    await TS(w, k === "gone" ? t.gone : t.err, "type-body", SEC, { fill: true });
    await pill(w, k === "gone" ? t.back : t.retry, "secondary");
    return;
  }
  const head = AL(sc, "标题区", "VERTICAL", { gap: 6, pad: [8, padX, 0, padX] }); fillW(head);
  await TS(head, g.title, "type-page-title", INK, { fill: true });
  if (k === "completed") await TS(head, t.done, "type-caption", TER);
  const txt = AL(sc, "摘要 · 进展 · 描述", "VERTICAL", { gap: 8, pad: [12, padX, 0, padX] }); fillW(txt);
  if (g.summary) await TS(txt, g.summary, "type-body", SEC, { fill: true });
  if (g.momentum) await TS(txt, g.momentum, "type-body", INK, { fill: true });
  if (g.desc) await TS(txt, g.desc, "type-body", SEC, { fill: true });
  const dw = AL(sc, "讨论", "HORIZONTAL", { pad: [16, padX, 0, padX] }); fillW(dw);
  await pill(dw, t.discuss, "secondary", { icon: "discuss" });
  if (g.subs) {
    const s = await section(sc, t.subs, padX);
    const list = AL(s, "列表", "VERTICAL"); fillW(list);
    const subs = [...g.subs].sort((a, b) => a[2] - b[2]);
    for (const r of subs) await goalRow(list, k === "completed" ? [r[0], r[1], true] : r);
  }
  if (g.sugg && k !== "completed") {
    const s = await section(sc, t.sugg, padX);
    for (const [ttl, why] of g.sugg) {
      const r = AL(s, "建议 · " + ttl, "VERTICAL", { gap: 4, pad: [4, 0, 4, 0] }); fillW(r);
      await TS(r, ttl, "type-card-title", INK, { fill: true });
      await TS(r, why, "type-body", SEC, { fill: true, maxLines: 1 });
      const btns = AL(r, "按钮行", "HORIZONTAL", { gap: 4, pad: [8, 0, 0, 0], cross: "CENTER" });
      await pill(btns, t.accept, "primary", { pad: [7, 16, 7, 16] }); await pill(btns, t.dismiss, "ghost", { pad: [7, 12, 7, 12] });
    }
  }
  if (g.tasks) {
    const s = await section(sc, t.tasks, padX);
    for (const [name, when] of g.tasks) {
      const r = AL(s, "定时任务行 · " + name, "HORIZONTAL", { gap: 12, pad: [6, 0, 6, 0] }); fillW(r);
      const lead = AL(r, "行首", "HORIZONTAL", { pad: [1, 0, 0, 0] }); ic(lead, "clock", 20, TER);
      const col = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(col);
      await TS(col, name, "type-body", INK, { fill: true }); await TS(col, when, "type-caption", TER, { fill: true });
      const tail = AL(r, "行尾", "HORIZONTAL", { pad: [1, 0, 0, 0] }); ic(tail, "chev", 18, TER);
    }
  }
  const s = await section(sc, t.act, padX);
  if (!g.act || k === "empty") { await TS(s, t.actEmpty, "type-body", SEC); return; }
  for (const [day, items] of g.act) {
    const grp = AL(s, "日期组 · " + day, "VERTICAL", { gap: 10, pad: [6, 0, 6, 0] }); fillW(grp);
    await TS(grp, day, "type-section", SEC);
    for (const [ttl, sum, tm] of items) {
      const it = AL(grp, "活动条目 · " + ttl, "VERTICAL", { gap: 2 }); fillW(it);
      await TS(it, ttl, "type-body", INK, { fill: true });
      if (sum) await TS(it, sum, "type-body", SEC, { fill: true });
      await TS(it, tm, "type-caption", TER);
    }
  }
}
// ---------- 浮层 ----------
const SHADOW = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.12 }, offset: { x: 0, y: 6 }, radius: 20, spread: 0, visible: true, blendMode: "NORMAL" }];
// ⋯ 菜单：顺序照档案原文，按条件显示（§3.8）
async function menu(frame, lang, anchor, keys) {
  const t = L[lang].m;
  const m = AL(frame, "⋯ 菜单（展开）", "VERTICAL", { pad: [6, 6, 6, 6], fill: solid("#FFFFFF"), r: 14, stroke: "#E3E5E8" });
  m.layoutPositioning = "ABSOLUTE"; m.effects = SHADOW;
  for (const k of keys) {
    if (k === "del") { const r = AL(m, "分隔", "VERTICAL", { pad: [4, 6, 4, 6] }); r.counterAxisSizingMode = "FIXED"; r.resize(232, 9); r.primaryAxisSizingMode = "AUTO"; rule(r); }
    const it = AL(m, "菜单项 · " + t[k], "HORIZONTAL", { pad: [9, 14, 9, 14], r: 10, cross: "CENTER" });
    it.counterAxisSizingMode = "AUTO"; it.primaryAxisSizingMode = "FIXED"; it.resize(232, 38);
    await TS(it, t[k], "type-body", k === "del" ? RED : INK);
  }
  const fb = frame.absoluteBoundingBox, ab = anchor.absoluteBoundingBox;
  m.x = ab.x - fb.x + ab.width - m.width; m.y = ab.y - fb.y + ab.height + 6;
}
function scrim(frame) {
  const s = figma.createRectangle(); s.name = "遮罩"; frame.appendChild(s); s.layoutPositioning = "ABSOLUTE";
  s.resize(frame.width, frame.height); s.x = 0; s.y = 0; s.fills = [solid("#000000", 0.32)]; return s;
}
async function field(parent, text, o = {}) {
  const f = AL(parent, o.ph ? "输入框（空，占位）" : "输入框（预填，全选）", "HORIZONTAL", { pad: [11, 14, 11, 14], fill: solid("#FFFFFF"), r: 12, stroke: BLUE, cross: "CENTER" }); fillW(f);
  if (o.ph) { const c = figma.createRectangle(); c.name = "光标"; c.resize(1.5, 18); c.fills = [solid(BLUE)]; f.appendChild(c); await TS(f, text, "type-body", TER); }
  else { const hl = AL(f, "选中高亮", "HORIZONTAL", { fill: solid(BLUE, 0.18), r: 2 }); await TS(hl, text, "type-body", INK); }
  return f;
}
// kind: add | rename | del | make
async function dialog(frame, lang, kind, and, g) {
  const t = L[lang]; scrim(frame);
  const sheet = and && kind === "make";
  const w = sheet ? frame.width : and ? 340 : 440;
  const title = { add: t.addT, rename: t.renT, del: t.delT, make: t.makeT }[kind];
  const d = AL(frame, (sheet ? "底部弹层 · " : "对话框 · ") + title, "VERTICAL", { gap: 14, pad: sheet ? [10, 0, 28, 0] : [22, 24, 18, 24], fill: solid("#FFFFFF"), r: and ? 28 : 18 });
  d.layoutPositioning = "ABSOLUTE"; d.counterAxisSizingMode = "FIXED"; d.resize(w, 10); d.primaryAxisSizingMode = "AUTO";
  if (sheet) { d.bottomLeftRadius = 0; d.bottomRightRadius = 0; const hw = AL(d, "拖动条", "HORIZONTAL", { align: "CENTER" }); fillW(hw); box(hw, "把手", 36, 4, solid("#000000", 0.18), 2); }
  const h = AL(d, "标题", "HORIZONTAL", { pad: sheet ? [0, 24, 0, 24] : [0, 0, 0, 0] }); fillW(h);
  await TS(h, title, "type-page-title", INK, { fill: true });
  if (kind === "make") {
    const list = AL(d, "候选父目标", "VERTICAL"); fillW(list);
    for (const c of g.cands) {
      const r = AL(list, "候选 · " + c, "HORIZONTAL", { pad: [13, 24, 13, 24], cross: "CENTER" }); fillW(r);
      await TS(r, t.makeRow(c), "type-body", INK, { fill: true });
    }
    if (!sheet) { const f = AL(d, "按钮行", "HORIZONTAL", { align: "MAX" }); fillW(f); await pill(f, t.cancel, "ghost"); }
  } else {
    if (kind === "del") await TS(d, t.delBody, "type-body", SEC, { fill: true });
    if (kind === "add") await field(d, t.addPh, { ph: true });
    if (kind === "rename") await field(d, g.title);
    const f = AL(d, "按钮行", "HORIZONTAL", { gap: 8, align: "MAX", pad: [6, 0, 0, 0], cross: "CENTER" }); fillW(f);
    const ok = { add: t.addBtn, rename: t.save, del: t.m.del }[kind];
    const disabled = kind !== "del"; // 空输入 / 与原标题相同 → 不可点
    if (and) {
      await pill(f, t.cancel, "text", { pad: [10, 12, 10, 12] });
      if (kind === "del") await pill(f, ok, "danger", { pad: [10, 20, 10, 20] });
      else await pill(f, ok, "text", { pad: [10, 12, 10, 12], disabled });
    } else {
      await pill(f, t.cancel, "secondary");
      await pill(f, ok, kind === "del" ? "danger" : "primary", { disabled });
    }
  }
  d.x = Math.round((frame.width - w) / 2);
  d.y = sheet ? frame.height - d.height : Math.round((frame.height - d.height) / 2);
}
// ---------- 屏幕 ----------
// 每个状态：[帧名, 用哪个目标, 页面状态, 浮层]
const S = {
  full: ["有内容", "main", "full"], empty: ["全空（只有活动空态）", "sleep", "full"], completed: ["已完成", "reg", "completed"],
  loading: ["加载中", "main", "loading"], gone: ["不存在", "main", "gone"], error: ["加载失败", "main", "error"],
  menu: ["⋯ 菜单展开", "main", "full", ["menu", ["complete", "add", "make", "rename", "del"]]],
  menuDone: ["⋯ 菜单展开 · 已完成的子目标", "reg", "completed", ["menu", ["undo", "add", "make", "out", "rename", "del"]]],
  add: ["添加子目标", "main", "full", ["add"]], make: ["设为子目标选择器", "sleep", "full", ["make"]],
  rename: ["重命名", "main", "full", ["rename"]], del: ["删除确认", "main", "full", ["del"]],
};
const ZH = ["full", "empty", "completed", "loading", "gone", "error", "menu", "menuDone", "add", "make", "rename", "del"];
const EN = ["full", "empty", "gone", "menu", "del"];
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const navComp = await figma.getNodeByIdAsync("121:274");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
async function screen(and, lang, k) {
  const [label, gk, pk, ov] = S[k], g = L[lang][gk], t = L[lang];
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900, padX = and ? 16 : 0;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${label}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f, more;
  if (and) {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "19:28", "type-caption", INK);
    const top = AL(f, "导航行", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER" }); fillW(top);
    await circleBtn(top, t.back, "back"); spacer(top);
    if (!["loading", "gone", "error"].includes(pk)) more = await circleBtn(top, t.opts + "（⋯）", "more");
  } else {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name === "选项卡 / 目标" ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [28, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  }
  const sc = AL(col, and ? "滚动区" : "内容栏 760", "VERTICAL", { pad: [0, 0, 32, 0] });
  if (and) fillW(sc); else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO"; }
  if (!and) {
    const top = AL(sc, "导航行", "HORIZONTAL", { pad: [0, 0, 12, 0], cross: "CENTER" }); fillW(top);
    const b = box(top, t.back, 36, 36, solid("#000000", 0.05), 18); ic(b, "back", 20, INK, 1.8); spacer(top);
    if (!["loading", "gone", "error"].includes(pk)) { more = box(top, t.opts + "（⋯）", 36, 36, solid("#000000", 0.05), 18); ic(more, "more", 20, INK, 2.6); }
  }
  await body(sc, lang, pk, g, padX, and);
  // 无浮层的状态把帧拉长到能看全内容；有浮层的保持一屏高
  if (!ov) {
    const need = and ? f.children.reduce((a, c) => a + c.height, 0) : sc.height + 56;
    if (need > H) f.resize(W, Math.ceil(need));
  }
  if (and) { sc.layoutSizingVertical = "FILL"; sc.clipsContent = true; }
  if (ov && ov[0] === "menu") await menu(f, lang, more, ov[1]);
  else if (ov) await dialog(f, lang, ov[0], and, g);
  return f;
}
// 幂等：删两页上本项的顶层节点
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "目标详情 · 各状态（规格 specs/goals-detail.md §3、§6；F41）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [lang, keys] of [["zh", ZH], ["en", EN]]) {
    let x = left, rowH = 0;
    for (const k of keys) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push({ id: f.id, name: f.name, h: Math.round(f.height) });
    }
    y += rowH + 200;
  }
}
return { nav: !!navComp, styles: Object.keys(ST).length, n: out.length, frames: out };
