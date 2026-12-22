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
// 干什么：tasks-tracking 定时任务追踪原型（规格 specs/tasks-tracking.md §3、§6）：`2 Android` 412 宽、`1 macOS` 1440 宽各一组状态帧，名字前缀 "tasks-tracking/"
// 怎么跑：sh tasks-tracking-run.sh tasks-tracking（拼 lib.js + 本文件后经 codex figma MCP 执行；幂等：先删两页上 "tasks-tracking/" 开头的顶层节点再建，不动 A5/M7/M7b/M1 旧帧）
// 需要：lib.js；本地 text styles type-*；底栏组件集 61:62（选中=目标 / 选中=聊天）；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取底色
const PFX = "tasks-tracking/";
const SEC = "#5B5E62", TER = "#8E9196", LINE = "#EAEAEA", RED = "#D9343A", BLUE = "#0860F0", G_TRK = "#00A538", G_GOAL = "#0067DE";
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
  back: "M15 18l-6-6 6-6", chev: "M9 6l6 6-6 6", more: "M5 12h.01M12 12h.01M19 12h.01", menu: "M5 9h14M5 15h14", plus: "M12 5v14M5 12h14",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 7v5l3 2", check: "M5 12.5l4.5 4.5L19 7", grip: "M9 6h.01M15 6h.01M9 12h.01M15 12h.01M9 18h.01M15 18h.01",
  pulse: "M3 12h4l2-5 4 10 2-5h6", play: "M8 5.5v13l10.5-6.5L8 5.5Z", edit: "M4 20h4L19 9l-4-4L4 16v4ZM13.5 6.5l4 4", trash: "M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3",
  close: "M6 6l12 12M18 6L6 18", send: "M12 19V5M5 12l7-7 7 7",
};
function ic(parent, k, size = 24, color = TER, sw = 1.6) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"><path d="${PATH[k]}"/></svg>`, "图标/" + k);
}
// 文案（§6）。示例数据为自定内容；“今天”设为 10 月 28 日周三
const L = {
  zh: {
    title: "目标", trk: "追踪", goals: "目标", create: "创建目标", more: n => `再显示 ${n} 项`, less: "收起",
    trkRows: [["东京往返机票价格", "现在最低 3,280 元，比上周低 400 元。降到 3,000 元以下我会告诉你"]],
    goalRows: [["11 月跑完半马", "这周跑了 3 次，配速比上个月快 12 秒"], ["年底前理清个人账目", "10 月账单已归类，还差两张信用卡"], ["每周给爸妈打一次电话", "上周日打过，这周还没打"]],
    goalMore: 2, cats: [["健康"], ["人际关系"], ["金融"], ["事业"], ["兴趣"], ["效率"], ["其他"]],
    // [名字, 副标题, 状态 on|paused|running]
    tasks: [["每天的 AI 简报", "每天 8:00 · 下次 明天 8:00", "on"], ["提醒交物业费", "一次 · 10月30日周五 9:00", "on"], ["每周跑步小结", "每周日 21:00 · 下次 11月1日周日 21:00", "on"], ["每月账单汇总", "已暂停", "paused"]],
    taskRunning: "正在运行…", hb: ["留意清单", "3 项 · 每 30 分钟"], autoPaused: "连续几次没运行成功，已暂停，明天 3:00 再试一次", autoStopped: "连续几次没运行成功，已暂停，打开开关可恢复",
    probe: { name: "每天的 AI 简报", runs: [["failed", "今天 9:00", "dependency_probe", 0, false], ["failed", "今天 3:00", "dependency_probe", 0, false], ["failed", "昨天 21:00", "dependency_probe", 0, false], ["failed", "昨天 15:00", "dependency_probe", 0, false], ["failed", "昨天 9:00", null, 0, false]] },
    done: { name: "提醒交物业费", sub: "已运行完成，不会再运行", runs: [["succeeded", "10月30日周五 9:00", null, 0, true]] },
    sw: (on, n) => `${on ? "暂停" : "恢复"} ${n}`,
    runNow: "立即运行", running: "正在运行…", edit: "编辑", del: "删除", cancel: "取消", runs: "运行记录", watch: "留意的事项", viewMsg: "查看消息", grantsH: "这个任务记住的选择", revoke: "撤销", grants: ["始终允许：发给 妈妈"],
    runsEmpty: "还没有运行过", runsErr: "运行记录没加载出来", listErr: "定时任务没加载出来", retry: "重试",
    st: { succeeded: "成功", failed: "失败", timeout: "超时", cancelled: "已取消", running: "正在运行" },
    trig: { manual: "手动", retry: n => `第 ${n} 次重试`, probe: "试运行" },
    detail: { name: "每周跑步小结", sub: "每周日 21:00 · 下次 11月1日周日 21:00",
      runs: [["running", "今天 19:28", "manual", 0, false], ["succeeded", "10月25日周日 21:00", null, 0, true], ["succeeded", "10月18日周日 21:00", null, 0, true], ["failed", "10月11日周日 21:00", "retry", 2, false], ["succeeded", "10月11日周日 21:00", null, 0, true], ["cancelled", "10月4日周日 21:00", null, 0, false]] },
    hbDetail: { checklist: ["东京机票降到 3,000 元以下就告诉我", "妈妈体检报告出来了提醒我看", "季度报告周五截止，周四还没动笔就提醒我"],
      runs: [["succeeded", "今天 19:00", null, 0, false], ["succeeded", "今天 18:30", null, 0, false], ["timeout", "今天 18:00", null, 0, false], ["succeeded", "今天 17:30", null, 0, false]] },
    delT: "删除这个定时任务？", delBody: n => `删除后无法恢复，「${n}」不会再运行。已经发到聊天里的结果会保留。`,
    toast: { swFail: "没改成，再试一次", busy: "已经在运行了", finished: "已运行完成", deleted: "已删除", gone: "这个定时任务已经删除了" },
    tag: n => `定时任务 · ${n}`, viewRuns: "查看运行记录", input: "问点什么", editPrefill: n => `修改我的定时任务「${n}」：`,
    chat: [["user", "每周日晚上 9 点帮我总结一下这周跑步的情况"], ["agent", "好，每周日 21:00 我会把这周的跑量、配速和下周建议发给你。第一次是这周日。"],
      ["task", ["这周跑了 3 次，共 22 公里，比上周多 4 公里。", "周四间歇 6 × 400 米，平均每公里 4 分 52 秒，比上次快 6 秒。", "下周建议：周日长距离加到 16 公里，周二、周四照常轻松跑。膝盖这周没再提不舒服，可以保持。"]]],
  },
  en: {
    title: "Goals", trk: "Tracking", goals: "Goals", create: "Create a goal", more: n => `Show ${n} more`, less: "Show less",
    trkRows: [["Round-trip fares to Tokyo", "Lowest is $452 now, $55 less than last week. I'll tell you if it drops below $420"]],
    goalRows: [["Run a half marathon in November", "3 runs this week, 12 seconds faster per km than last month"], ["Sort out my finances by year end", "October bills are categorized, two credit cards to go"], ["Call my parents once a week", "Called last Sunday, not yet this week"]],
    goalMore: 2, cats: [["Health"], ["Relationships"], ["Finance"], ["Career"], ["Interests"], ["Productivity"], ["Something else"]],
    tasks: [["Daily AI briefing", "Daily at 8:00 AM · Next tomorrow 8:00 AM", "on"], ["Pay the building fee", "Once · Fri, Oct 30, 9:00 AM", "on"], ["Weekly running recap", "Sundays at 9:00 PM · Next Sun, Nov 1, 9:00 PM", "on"], ["Monthly bills summary", "Paused", "paused"]],
    taskRunning: "Running…", hb: ["Watch list", "3 items · Every 30 minutes"], autoPaused: "Paused after several failed runs · Next try Tomorrow 3:00 AM", autoStopped: "Paused after several failed runs · Turn on to resume",
    probe: { name: "Daily AI briefing", runs: [["failed", "Today 9:00 AM", "dependency_probe", 0, false], ["failed", "Today 3:00 AM", "dependency_probe", 0, false], ["failed", "Yesterday 9:00 PM", "dependency_probe", 0, false], ["failed", "Yesterday 3:00 PM", "dependency_probe", 0, false], ["failed", "Yesterday 9:00 AM", null, 0, false]] },
    done: { name: "Pay the building fee", sub: "Finished. It won't run again.", runs: [["succeeded", "Fri, Oct 30, 9:00 AM", null, 0, true]] },
    sw: (on, n) => `${on ? "Pause" : "Resume"} ${n}`,
    runNow: "Run now", running: "Running…", edit: "Edit", del: "Delete", cancel: "Cancel", runs: "Run history", watch: "What I'm keeping an eye on", viewMsg: "View message", grantsH: "Saved choices for this task", revoke: "Revoke", grants: ["Always allowed: send to Mom"],
    runsEmpty: "Hasn't run yet", runsErr: "Couldn't load run history", listErr: "Couldn't load scheduled tasks", retry: "Try again",
    st: { succeeded: "Succeeded", failed: "Failed", timeout: "Timed out", cancelled: "Cancelled", running: "Running" },
    trig: { manual: "Manual", retry: n => `Retry ${n}`, probe: "Trial run" },
    detail: { name: "Weekly running recap", sub: "Sundays at 9:00 PM · Next Sun, Nov 1, 9:00 PM",
      runs: [["running", "Today 7:28 PM", "manual", 0, false], ["succeeded", "Sun, Oct 25, 9:00 PM", null, 0, true], ["succeeded", "Sun, Oct 18, 9:00 PM", null, 0, true], ["failed", "Sun, Oct 11, 9:00 PM", "retry", 2, false], ["succeeded", "Sun, Oct 11, 9:00 PM", null, 0, true], ["cancelled", "Sun, Oct 4, 9:00 PM", null, 0, false]] },
    hbDetail: { checklist: ["Tell me when Tokyo fares drop below $420", "Remind me to read Mom's checkup report when it's out", "Quarterly report is due Friday; nudge me Thursday if I haven't started"],
      runs: [["succeeded", "Today 7:00 PM", null, 0, false], ["succeeded", "Today 6:30 PM", null, 0, false], ["timeout", "Today 6:00 PM", null, 0, false], ["succeeded", "Today 5:30 PM", null, 0, false]] },
    delT: "Delete this scheduled task?", delBody: n => `This can't be undone. "${n}" won't run again. Results already in chat will stay.`,
    toast: { swFail: "Couldn't change that. Try again.", busy: "Already running", finished: "Run finished", deleted: "Deleted", gone: "This scheduled task was deleted" },
    tag: n => `Scheduled task · ${n}`, viewRuns: "View run history", input: "Ask anything", editPrefill: n => `Edit my scheduled task "${n}":`,
    chat: [["user", "Every Sunday at 9 PM, sum up how my running went that week"], ["agent", "Sure. Every Sunday at 9:00 PM I'll send you the week's distance, pace and a plan for next week. The first one is this Sunday."],
      ["task", ["3 runs this week, 22 km total, 4 km more than last week.", "Thursday intervals 6 × 400 m averaged 4:52 per km, 6 seconds faster than last time.", "Next week: stretch Sunday's long run to 16 km, keep Tuesday and Thursday easy. No knee complaints this week, so keep it up."]]],
  },
};
// ---------- 部件 ----------
function checkbox(parent) { const b = box(parent, "复选框", 20, 20, null, 5); b.strokes = [solid("#000000", 0.35)]; b.strokeWeight = 1.5; b.strokeAlign = "INSIDE"; return b; }
function rule(parent, name = "分隔线") { const d = figma.createRectangle(); d.name = name; d.resize(10, 1); d.fills = [solid(LINE)]; parent.appendChild(d); fillW(d); return d; }
// 启用开关：Android 52×32（Material3），桌面 40×24
function toggle(parent, on, and, label) {
  const w = and ? 52 : 40, h = and ? 32 : 24, k = and ? (on ? 24 : 16) : 18;
  const tr = figma.createFrame(); tr.name = `开关（${on ? "开" : "关"}）· ${label}`; tr.resize(w, h); tr.cornerRadius = h / 2;
  tr.fills = [solid(on ? BLUE : "#E3E5E8")]; tr.clipsContent = false; parent.appendChild(tr);
  if (!on && and) { tr.strokes = [solid("#8E9196")]; tr.strokeWeight = 2; tr.strokeAlign = "INSIDE"; }
  const kn = figma.createEllipse(); kn.name = "旋钮"; kn.resize(k, k); kn.fills = [solid(on ? "#FFFFFF" : (and ? "#8E9196" : "#FFFFFF"))];
  if (!and) kn.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.2 }, offset: { x: 0, y: 1 }, radius: 2, spread: 0, visible: true, blendMode: "NORMAL" }];
  tr.appendChild(kn); kn.y = (h - k) / 2; kn.x = on ? w - k - (h - k) / 2 : (h - k) / 2;
  return tr;
}
const IND = o => [o.padY ?? 10, o.padX, o.padY ?? 10, o.padX];
async function groupHead(parent, text, o) {
  const h = AL(parent, "组标题 · " + text, "HORIZONTAL", { gap: 8, pad: [0, o.padX, 0, o.padX], cross: "CENTER" }); fillW(h); h.minHeight = 44;
  if (o.color) dot(h, o.color, 8);
  await TS(h, text, "type-card-title", o.color || INK);
  if (o.plus) { spacer(h); const b = box(h, "追踪新内容（+）", 44, 44, null, 0); b.primaryAxisAlignItems = "MAX"; ic(b, "plus", 20, TER); }
  return h;
}
async function goalRow(parent, [title, sub], o) {
  const r = AL(parent, "行 · " + title, "HORIZONTAL", { gap: 12, pad: IND(o) }); fillW(r);
  const lead = AL(r, "行首", "HORIZONTAL", { pad: [1, 0, 0, 0] }); checkbox(lead);
  const col = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(col);
  await TS(col, title, "type-card-title", INK, { fill: true, maxLines: 2 });
  await TS(col, sub, "type-body", SEC, { fill: true, maxLines: 2 });
  const tail = AL(r, "行尾", "HORIZONTAL", { pad: [1, 0, 0, 0] }); ic(tail, "chev", 18, TER);
}
// 定时任务行（B1）：时钟/脉冲图标 + 标题一行 + 副标题一行 + 右侧开关；暂停时图标和文字变淡
async function taskRow(parent, [name, sub, state], o) {
  const r = AL(parent, (o.hb ? "留意清单行 · " : "定时任务行 · ") + name, "HORIZONTAL", { gap: 12, pad: IND(o), cross: "CENTER" }); fillW(r);
  const dim = state === "paused" ? 0.45 : 1;
  const lead = AL(r, "行首", "HORIZONTAL"); ic(lead, o.hb ? "pulse" : "clock", 20, TER); lead.opacity = dim;
  const col = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(col); col.opacity = dim;
  await TS(col, name, "type-card-title", INK, { fill: true, maxLines: 1 });
  await TS(col, sub, "type-body", SEC, { fill: true, maxLines: 1 });
  toggle(r, state !== "paused", o.and, L[o.lang].sw(state !== "paused", name));
  return r;
}
async function moreRow(parent, text, o) {
  const r = AL(parent, "折叠行 · " + text, "HORIZONTAL", { gap: 12, pad: IND(o), cross: "CENTER" }); fillW(r);
  const g = box(r, "点阵", 20, 20, null, 0); ic(g, "grip", 16, TER, 2.6);
  await TS(r, text, "type-body", SEC);
}
function skel(parent, o, w1 = 180, w2 = 260) {
  const r = AL(parent, "骨架行", "HORIZONTAL", { gap: 12, pad: IND(o), cross: "CENTER" }); fillW(r);
  box(r, "图标占位", 20, 20, solid("#ECEDEF"), 10);
  const col = AL(r, "横条", "VERTICAL", { gap: 8 }); box(col, "标题条", w1, 12, solid("#ECEDEF"), 6); box(col, "副标题条", w2, 10, solid("#F1F2F4"), 5);
}
const CHIP = { succeeded: ["#E6F4EA", "#137333"], failed: ["#FDECEC", "#C01F37"], timeout: ["#FFF4E5", "#9A5B00"], cancelled: ["#F1F2F4", "#5B5E62"], running: ["#E8F0FE", "#0860F0"] };
async function stChip(parent, s, bg, fg) { const c = AL(parent, "状态 · " + s, "HORIZONTAL", { pad: [2, 8, 2, 8], fill: solid(bg), r: 10, cross: "CENTER" }); await TS(c, s, "type-caption", fg); return c; }
// 运行记录一条（C5）：状态 + 时间 + 触发方式（定时不写）+ 右侧“查看消息 ›”
async function runRow(parent, lang, [st, when, trig, n, msg], o = {}) {
  const t = L[lang];
  const r = AL(parent, "运行记录 · " + when, "HORIZONTAL", { gap: 10, pad: [10, o.padX ?? 0, 10, o.padX ?? 0], cross: "CENTER", fill: o.hl ? solid(BLUE, 0.08) : null, r: o.hl ? 10 : 0 }); fillW(r);
  await stChip(r, t.st[st], CHIP[st][0], CHIP[st][1]);
  const tx = when + (trig === "manual" ? " · " + t.trig.manual : trig === "retry" ? " · " + t.trig.retry(n) : trig === "dependency_probe" ? " · " + t.trig.probe : "");
  await TS(r, tx, "type-body", INK, { maxLines: 1 });
  spacer(r);
  if (msg) { const v = AL(r, "查看消息", "HORIZONTAL", { gap: 2, cross: "CENTER" }); await TS(v, t.viewMsg, "type-caption", BLUE); ic(v, "chev", 14, BLUE, 1.8); }
}
// 胶囊按钮：primary | secondary | ghost | danger | text | dangerText
async function pill(parent, label, kind, o = {}) {
  const out = kind === "secondary" || kind === "dangerText";
  const fill = kind === "primary" ? solid(INK) : kind === "danger" ? solid(RED) : out ? solid("#FFFFFF") : null;
  const b = AL(parent, "按钮 · " + label, "HORIZONTAL", { gap: 6, pad: o.pad ?? [8, 16, 8, 16], fill, r: 20, cross: "CENTER", stroke: out ? "#DADCE0" : null });
  const col = kind === "primary" || kind === "danger" ? "#FFFFFF" : kind === "text" ? BLUE : kind === "dangerText" ? RED : kind === "ghost" ? SEC : INK;
  if (o.icon) ic(b, o.icon, 18, col, 1.7);
  await TS(b, label, kind === "text" ? "type-card-title" : "type-body", col);
  if (o.disabled) b.opacity = 0.4;
  return b;
}
async function section(parent, text, padX) {
  const s = AL(parent, "小节 · " + text, "VERTICAL", { gap: 4, pad: [20, padX, 0, padX] }); fillW(s);
  await TS(s, text, "type-section", SEC);
  return s;
}
// ---------- 目标页（追踪分区里的任务行）----------
// k: list | expanded | running | loading | error
async function goalsBody(sc, lang, k, o) {
  const t = L[lang], padX = o.padX, ro = { padX, and: o.and, lang };
  const ttl = AL(sc, "页面标题", "HORIZONTAL", { pad: [8, padX, 16, padX], cross: "CENTER" }); fillW(ttl);
  await TS(ttl, t.title, "type-page-title", INK);
  if (!o.and) { spacer(ttl); const m = box(ttl, "更多选项（⋯）", 36, 36, solid("#000000", 0.05), 18); ic(m, "more", 20, INK, 2.6); }
  const g = AL(sc, "组 · 追踪", "VERTICAL"); fillW(g);
  await groupHead(g, t.trk, { padX, plus: true, color: k === "loading" ? null : G_TRK });
  if (k === "loading") { skel(g, ro); skel(g, ro, 140, 220); }
  else {
    for (const r of t.trkRows) await goalRow(g, r, ro);
    if (k === "error") {
      const e = AL(g, "错误行 · 定时任务", "HORIZONTAL", { gap: 12, pad: [6, padX, 10, padX], cross: "CENTER" }); fillW(e);
      await TS(e, t.listErr, "type-body", SEC); await TS(e, t.retry, "type-body", BLUE);
    } else {
      const rows = t.tasks.map(r => (k === "running" && r[0] === t.detail.name) ? [r[0], t.taskRunning, "on"]
        : ((k === "autoPaused" || k === "autoStopped") && r[0] === t.tasks[0][0]) ? [r[0], k === "autoStopped" ? t.autoStopped : t.autoPaused, "paused"] : r)
        .filter(r => !(k === "done" && r[0] === t.done.name)); // 跑完的一次性任务不在列表里（A5）
      const all = [...rows.map(r => [r, false]), [[t.hb[0], t.hb[1], "on"], true]];
      const n = k === "list" ? 3 - t.trkRows.length : all.length; // 折叠：追踪分区默认露 3 行，任务行计入（A8）
      for (const [r, hb] of all.slice(0, n)) await taskRow(g, r, { ...ro, hb });
      if (n < all.length) await moreRow(g, t.more(all.length - n), ro); else await moreRow(g, t.less, ro);
    }
  }
  const sep = () => { const w = AL(sc, "分隔", "VERTICAL", { pad: [12, o.and ? 0 : padX, 12, o.and ? 0 : padX] }); fillW(w); rule(w); };
  sep();
  const gg = AL(sc, "组 · 目标", "VERTICAL"); fillW(gg);
  await groupHead(gg, t.goals, { padX, color: k === "loading" ? null : G_GOAL });
  if (k === "loading") { skel(gg, ro); skel(gg, ro, 160, 240); }
  else { for (const r of t.goalRows) await goalRow(gg, r, ro); await moreRow(gg, t.more(t.goalMore), ro); }
  sep();
  const c = AL(sc, "组 · 创建目标", "VERTICAL"); fillW(c);
  await groupHead(c, t.create, { padX });
  for (const [name] of t.cats) {
    const r = AL(c, "分类 · " + name, "HORIZONTAL", { gap: 12, pad: [0, padX, 0, padX], cross: "CENTER" });
    r.primaryAxisSizingMode = "FIXED"; r.counterAxisSizingMode = "FIXED"; r.resize(100, 56); fillW(r);
    await TS(r, name, "type-card-title", INK); spacer(r); ic(r, "plus", 20, TER);
  }
}
// ---------- 浮层 ----------
const SHADOW = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.14 }, offset: { x: 0, y: 8 }, radius: 28, spread: 0, visible: true, blendMode: "NORMAL" }];
function scrim(frame) {
  const s = figma.createRectangle(); s.name = "遮罩"; frame.appendChild(s); s.layoutPositioning = "ABSOLUTE";
  s.resize(frame.width, frame.height); s.x = 0; s.y = 0; s.fills = [solid("#000000", 0.32)]; return s;
}
// 任务详情（C1）：桌面对话框 / Android 底部表。kind: normal | running | hb | empty | err | hl | finished | done | probe（自动暂停、试运行都失败、已停止试运行）
async function detail(frame, lang, kind, and) {
  const t = L[lang]; scrim(frame);
  const hb = kind === "hb", empty = kind === "empty", done = kind === "done", probe = kind === "probe";
  const name = hb ? t.hb[0] : empty ? t.tasks[1][0] : done ? t.done.name : probe ? t.probe.name : t.detail.name;
  const sub = hb ? t.hb[1] : empty ? t.tasks[1][1] : done ? t.done.sub : probe ? t.autoStopped : kind === "running" ? t.running : t.detail.sub;
  const W = and ? frame.width : 520, padX = and ? 24 : 28;
  const d = AL(frame, (and ? "底部表 · " : "对话框 · ") + "任务详情 · " + name, "VERTICAL", { pad: and ? [10, 0, 28, 0] : [24, 0, 20, 0], fill: solid("#FFFFFF"), r: and ? 28 : 18 });
  d.layoutPositioning = "ABSOLUTE"; d.counterAxisSizingMode = "FIXED"; d.resize(W, 10); d.primaryAxisSizingMode = "AUTO";
  if (and) { d.bottomLeftRadius = 0; d.bottomRightRadius = 0; const hw = AL(d, "拖动条", "HORIZONTAL", { align: "CENTER", pad: [0, 0, 12, 0] }); fillW(hw); box(hw, "把手", 36, 4, solid("#000000", 0.18), 2); }
  else d.effects = SHADOW;
  const h = AL(d, "标题行", "HORIZONTAL", { gap: 12, pad: [0, padX, 0, padX], cross: "CENTER" }); fillW(h);
  const hc = AL(h, "标题与副标题", "VERTICAL", { gap: 4 }); fillW(hc);
  await TS(hc, name, "type-page-title", INK, { fill: true, maxLines: 2 });
  await TS(hc, sub, "type-body", SEC, { fill: true, maxLines: 1 });
  if (!done) toggle(h, !probe, and, t.sw(!probe, name)); // 跑完的一次性任务不显示开关；自动暂停的开关是关的
  if (!and) { const x = box(h, "关闭", 32, 32, solid("#000000", 0.05), 16); ic(x, "close", 16, INK, 1.8); }
  const a = AL(d, "操作行", "HORIZONTAL", { gap: 8, pad: [16, padX, 0, padX], cross: "CENTER" }); fillW(a);
  const busy = kind === "running";
  if (!done) await pill(a, busy ? t.running : t.runNow, "secondary", { icon: busy ? "clock" : "play", disabled: busy }); // 跑完的一次性任务不能再运行（#221）
  await pill(a, t.edit, "secondary", { icon: "edit" });
  if (!hb) await pill(a, t.del, "dangerText", { icon: "trash" });
  if (hb) {
    const s = await section(d, t.watch, padX);
    for (const c of t.hbDetail.checklist) {
      const r = AL(s, "清单条目 · " + c, "HORIZONTAL", { gap: 10, pad: [6, 0, 6, 0] }); fillW(r);
      const bl = AL(r, "圆点", "HORIZONTAL", { pad: [8, 0, 0, 0] }); dot(bl, TER, 5);
      await TS(r, c, "type-body", INK, { fill: true });
    }
  }
  if (kind === "normal" || kind === "hl") { // 按任务记住的选择（C11，#221），有才显示
    const g = await section(d, t.grantsH, padX);
    for (const x of t.grants) {
      const r = AL(g, "记住的选择 · " + x, "HORIZONTAL", { gap: 12, pad: [6, 0, 6, 0], cross: "CENTER" }); fillW(r);
      await TS(r, x, "type-body", INK, { fill: true, maxLines: 1 }); await TS(r, t.revoke, "type-caption", BLUE);
    }
  }
  const s = await section(d, t.runs, padX);
  if (empty) await TS(s, t.runsEmpty, "type-body", SEC);
  else if (kind === "err") {
    const e = AL(s, "错误行", "HORIZONTAL", { gap: 12, pad: [4, 0, 4, 0], cross: "CENTER" }); fillW(e);
    await TS(e, t.runsErr, "type-body", SEC); await TS(e, t.retry, "type-body", BLUE);
  } else {
    const rows = hb ? t.hbDetail.runs : done ? t.done.runs : probe ? t.probe.runs : t.detail.runs.filter(r => busy || r[0] !== "running");
    let i = 0;
    for (const r of rows) await runRow(s, lang, r, { hl: (kind === "hl" || done) && i++ === 0, padX: (kind === "hl" || done) ? 8 : 0 });
  }
  d.x = Math.round((frame.width - W) / 2);
  d.y = and ? frame.height - d.height : Math.round((frame.height - d.height) / 2);
  return d;
}
async function delDialog(frame, lang, and) {
  const t = L[lang]; scrim(frame);
  const w = and ? 340 : 440;
  const d = AL(frame, "对话框 · " + t.delT, "VERTICAL", { gap: 14, pad: [22, 24, 18, 24], fill: solid("#FFFFFF"), r: and ? 28 : 18 });
  d.layoutPositioning = "ABSOLUTE"; d.counterAxisSizingMode = "FIXED"; d.resize(w, 10); d.primaryAxisSizingMode = "AUTO";
  await TS(d, t.delT, "type-page-title", INK, { fill: true });
  await TS(d, t.delBody(t.detail.name), "type-body", SEC, { fill: true });
  const f = AL(d, "按钮行", "HORIZONTAL", { gap: 8, align: "MAX", pad: [6, 0, 0, 0], cross: "CENTER" }); fillW(f);
  if (and) { await pill(f, t.cancel, "text", { pad: [10, 12, 10, 12] }); await pill(f, t.del, "danger", { pad: [10, 20, 10, 20] }); }
  else { await pill(f, t.cancel, "secondary"); await pill(f, t.del, "danger"); }
  d.x = Math.round((frame.width - w) / 2); d.y = Math.round((frame.height - d.height) / 2);
}
async function toast(frame, text, action, cx, bottomGap) {
  const b = AL(frame, "提示 · " + text, "HORIZONTAL", { gap: 16, pad: [12, 18, 12, 18], fill: solid("#1F2024"), r: 14, cross: "CENTER" });
  b.layoutPositioning = "ABSOLUTE"; await TS(b, text, "type-body", "#FFFFFF");
  if (action) await TS(b, action, "type-card-title", "#8AB4FF");
  b.x = Math.round(cx - b.width / 2); b.y = frame.height - bottomGap - b.height;
}
// ---------- 主聊天（D3/D4：结果消息上方小标签 + 旁边「查看运行记录」，气泡与普通 agent 气泡相同）----------
async function bubble(parent, text, who, maxW, rad) {
  const row = AL(parent, "消息行 · " + (who === "user" ? "用户" : "agent"), "HORIZONTAL", { align: who === "user" ? "MAX" : "MIN" }); fillW(row);
  const b = AL(row, who === "user" ? "气泡 / 用户" : "气泡 / agent", "VERTICAL", { pad: [10, 14, 10, 14], fill: solid(who === "user" ? "#CBE5FF" : "#E9EAEB"), r: 18 });
  if (rad) { b.topLeftRadius = rad[0]; b.bottomLeftRadius = rad[1]; }
  const tx = await TS(b, text, "type-body", INK);
  if (tx.width > maxW - 28) { tx.textAutoResize = "HEIGHT"; tx.resize(maxW - 28, tx.height); }
  return b;
}
async function chatBody(sc, lang, o) {
  const t = L[lang];
  const m = AL(sc, "消息列表", "VERTICAL", { gap: 6, pad: [12, o.padX, 12, o.padX] }); fillW(m);
  for (const [who, text] of t.chat) {
    if (who !== "task") { await bubble(m, text, who, o.maxW); continue; }
    const grp = AL(m, "定时任务结果 · 一次运行", "VERTICAL", { gap: 3, pad: [14, 0, 0, 0] }); fillW(grp);
    const tg = AL(grp, "定时任务标签行", "HORIZONTAL", { gap: 6, pad: [0, 4, 3, 4], cross: "CENTER" });
    ic(tg, "clock", 14, TER, 1.8);
    await TS(tg, t.tag(t.detail.name), "type-caption", TER, { maxLines: 1 });
    const v = AL(tg, "查看运行记录（链接）", "HORIZONTAL", { pad: [0, 0, 0, 4] }); await TS(v, t.viewRuns, "type-caption", BLUE);
    const n = text.length;
    for (let i = 0; i < n; i++) await bubble(grp, text[i], "agent", o.maxW, [i === 0 ? 18 : 6, i === n - 1 ? 18 : 6]);
  }
}
async function composer(parent, lang, padX, prefill) {
  const w = AL(parent, "输入区", "HORIZONTAL", { pad: [8, padX, 12, padX] }); fillW(w);
  const c = AL(w, prefill ? "输入框（已预填，聚焦，未发送）" : "输入框", "HORIZONTAL", { gap: 8, pad: [10, 10, 10, 16], fill: solid("#FFFFFF"), r: 24, stroke: prefill ? BLUE : "#E3E5E8", cross: "CENTER" }); fillW(c);
  const tx = AL(c, "文字", "HORIZONTAL", { gap: 2, cross: "CENTER" }); fillW(tx);
  if (prefill) { await TS(tx, prefill, "type-body", INK); const cur = figma.createRectangle(); cur.name = "光标"; cur.resize(1.5, 18); cur.fills = [solid(BLUE)]; tx.appendChild(cur); }
  else await TS(tx, L[lang].input, "type-body", TER);
  const s = box(c, "发送", 32, 32, solid(prefill ? INK : "#ECEDEF"), 16); ic(s, "send", 16, prefill ? "#FFFFFF" : TER, 2);
}
// ---------- 屏幕 ----------
// [帧名, 页面 goals|chat, 页面状态, 浮层...]；浮层 ["detail", kind] | ["del"] | ["toast", 文案 key, 动作 key?]
const S = {
  list: ["追踪分区 · 任务行（折叠）", "goals", "list"],
  expanded: ["追踪分区 · 展开（任务行 + 留意清单）", "goals", "expanded"],
  running: ["任务正在运行", "goals", "running"],
  swFail: ["开关失败回滚", "goals", "expanded", ["toast", "swFail"]],
  loading: ["加载中", "goals", "loading"],
  error: ["定时任务加载失败", "goals", "error"],
  detail: ["任务详情", "goals", "expanded", ["detail", "normal"]],
  detailRunning: ["任务详情 · 正在运行", "goals", "running", ["detail", "running"]],
  finished: ["立即运行完成提示", "goals", "expanded", ["detail", "normal"], ["toast", "finished", "viewMsg"]],
  hb: ["留意清单详情", "goals", "expanded", ["detail", "hb"]],
  runsEmpty: ["运行记录空", "goals", "expanded", ["detail", "empty"]],
  runsErr: ["运行记录加载失败", "goals", "expanded", ["detail", "err"]],
  del: ["删除确认", "goals", "expanded", ["del"]],
  chat: ["主聊天 · 定时任务结果消息", "chat", null],
  fromChat: ["从「查看运行记录」打开 · 高亮这次", "goals", "expanded", ["detail", "hl"]],
  chatGone: ["任务已删除时点「查看运行记录」", "chat", null, ["toast", "gone"]],
  editPrefill: ["编辑 · 主聊天预填", "chat", "prefill"],
  autoPaused: ["连续失败自动暂停 · 还会试运行", "goals", "autoPaused"],
  autoStopped: ["连续失败自动暂停 · 已停止试运行", "goals", "autoStopped", ["detail", "probe"]],
  done: ["一次性任务已跑完 · 从「查看运行记录」打开", "goals", "done", ["detail", "done"]],
};
const ZH = ["list", "expanded", "running", "swFail", "loading", "error", "detail", "detailRunning", "finished", "hb", "runsEmpty", "runsErr", "del", "chat", "fromChat", "chatGone", "editPrefill", "autoPaused", "autoStopped", "done"];
const EN = ["expanded", "detail", "hb", "del", "chat", "editPrefill", "autoPaused", "autoStopped", "done"];
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const barSet = await figma.getNodeByIdAsync("61:62");
const barOf = k => barSet && barSet.children.find(v => v.name === "选中=" + k);
const navComp = await figma.getNodeByIdAsync("121:274");
const avatarSrc = await figma.getNodeByIdAsync("78:223");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
async function circleBtn(parent, name, k) { const b = box(parent, name, 44, 44, solid("#FFFFFF"), 22); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, k, 20, INK, k === "more" ? 2.8 : 1.8); return b; }
async function andTop(f) {
  const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "19:28", "type-caption", INK);
  const t = AL(f, "顶部栏", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER" }); fillW(t);
  await circleBtn(t, "菜单（汉堡）", "menu"); spacer(t);
  if (avatarSrc) { const a = avatarSrc.clone(); t.appendChild(a); for (const x of a.findAll(n => n.type === "TEXT" && /Muse/.test(n.characters))) { await figma.loadFontAsync(x.fontName); x.characters = x.characters.replace(/Muse/g, "Puse"); for (const p of a.findAll(n => n.name === "标题胶囊")) p.fills = []; } }
  spacer(t); await circleBtn(t, "更多选项（⋯）", "more");
}
async function screen(and, lang, key) {
  const [label, pgk, st, ...ovs] = S[key], t = L[lang];
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900, padX = and ? 16 : 0;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${label}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f, navW = 0;
  if (!and) {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
    const tab = pgk === "chat" ? /^选项卡 \/ .*聊天$/ : /^选项卡 \/ 目标$/;
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = tab.test(r.name) ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL"; navW = nav.width;
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [28, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  } else await andTop(f);
  const sc = AL(col, and ? "滚动区" : "内容栏 760", "VERTICAL", { pad: [0, 0, 24, 0] });
  if (and) { fillW(sc); sc.layoutSizingVertical = "FILL"; sc.clipsContent = true; }
  else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO"; }
  if (pgk === "goals") await goalsBody(sc, lang, st, { padX, and });
  else {
    await chatBody(sc, lang, { padX: and ? 12 : 0, and, maxW: and ? 320 : 560 });
    const pre = st === "prefill" ? t.editPrefill(t.detail.name) : null;
    if (and) await composer(f, lang, 12, pre);
    else { spacer(col, "V"); const w = AL(col, "输入栏 760", "VERTICAL"); w.counterAxisSizingMode = "FIXED"; w.resize(760, 10); w.primaryAxisSizingMode = "AUTO"; await composer(w, lang, 0, pre); }
  }
  const bar = and && barOf(pgk === "chat" ? "聊天" : "目标");
  if (bar) { const b = bar.createInstance(); f.appendChild(b); fillW(b); }
  if (!and && !ovs.length && pgk === "goals" && sc.height + 56 > H) f.resize(W, Math.ceil(sc.height + 56));
  const cx = and ? W / 2 : navW + (W - navW) / 2;
  for (const ov of ovs) {
    if (ov[0] === "detail") await detail(f, lang, ov[1], and);
    else if (ov[0] === "del") await delDialog(f, lang, and);
    else if (ov[0] === "toast") {
      const gap = ovs.some(x => x[0] === "detail") ? 24 : pgk === "chat" ? (and ? 170 : 110) : (and ? 100 : 32);
      await toast(f, t.toast[ov[1]], ov[2] ? t[ov[2]] : null, cx, gap);
    }
  }
  return f;
}
// 幂等：删两页上本项的顶层节点
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "定时任务追踪 · 各状态（规格 specs/tasks-tracking.md §3、§6；F02 F23 F14）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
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
return { bar: !!barSet, nav: !!navComp, avatar: !!avatarSrc, styles: Object.keys(ST).length, n: out.length, frames: out };
