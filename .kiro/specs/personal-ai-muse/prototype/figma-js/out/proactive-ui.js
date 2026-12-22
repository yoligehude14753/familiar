// 统一图标集（design/icons/svg，Lucide 1.64.0 ISC + custom）；由 figma-direct.py 按用到的概念注入，不要手改
const PI_SVG = {"chat":["M2.992 16.342a2 2 0 0 1 .094 1.167l-1.065 3.29a1 1 0 0 0 1.236 1.168l3.413-.998a2 2 0 0 1 1.099.092 10 10 0 1 0-4.777-4.719"],"goal":["M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1 -2 2h-14a2 2 0 0 1 -2 -2v-14a2 2 0 0 1 2 -2Z","m16 9-5.5 5.5L8 12"],"back":["m15 18-6-6 6-6"],"chev":["m9 18 6-6-6-6"],"bell":["M10.268 21a2 2 0 0 0 3.464 0","M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326"]};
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
// 干什么：proactive-ui 原型（规格 specs/proactive-ui.md §4、§6、§10、§11.1）：`2 Android` 412×915、`1 macOS` 1440×900 各一组「通知」「主动消息」及落点帧，`3 流程` 页一条通知落点流程；名字前缀 "proactive-ui/"
// 怎么跑：python3 figma-direct.py proactive-ui shots（拼 lib.js + 本文件，注入统一图标集后直接调 figma MCP；幂等：先删三页上 "proactive-ui/" 开头的顶层节点再建，不动别人的帧）
// 需要：lib.js；本地 text styles type-*；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取底色
const PFX = "proactive-ui/";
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
// 图标：统一图标集（design/icons/svg，描边 1.5），PI() 由 figma-direct.py 注入；尺寸只用 16 / 20 / 24
const ic = (parent, k, size = 24, color = TER) => PI(parent, k, size, color);
// 文案（§10、§4.6）。示例数据为自定内容
const L = {
  zh: {
    back: "返回", notif: "通知", title: "主动消息",
    sumOn: "每天最多 4 条 · 23:00–08:00 安静", sumOff: "已关闭",
    banner: "系统通知已关闭，Puse 的消息不会弹出来。", turnOn: "去开启", browserHint: "在浏览器地址栏左边的网站设置里允许通知",
    master: "主动找你", masterOn: "有值得你知道的事，Puse 会主动发消息给你。", masterOff: "Puse 不会主动找你。你让它设的提醒和定时任务照常发。",
    when: "什么时候找你", cap: "每天最多", segs: ["少一点", "适中", "多一点"], custom: n => `自定 ${n}`,
    capNote: n => `每天最多发 ${n} 条主动消息。刚开始会少一些，越熟越接近这个数；你常不回时也会少发。紧急的事另算，每天最多 3 条。`,
    today: n => `今天最多 ${n} 条（刚开始）。`, interval: "两条之间至少隔 2 小时。",
    urgentOnly: "只发紧急的", urgentSum: "只发紧急的事", urgentNote: "只在紧急的事上找你，每天最多 3 条。",
    learned: "按你平时的作息定的，改了起止就按你选的",
    bannerAsk: "还没允许 Puse 发系统通知，它的消息不会弹出来。",
    snooze: "暂停到 11月2日周日 09:00", snoozeNote: "这段时间 Puse 不主动找你。你设的提醒和定时任务照常发。", unsnooze: "取消暂停",
    catPaused: "你点了 👎，11月7日周五 09:00 前先不发这一类。", resume: "恢复这一类",
    quiet: "安静时段", quietNote: "这段时间 Puse 不主动找你，紧急的事除外。你设的提醒和定时任务照常发。",
    starts: "开始", ends: "结束", same: "开始和结束不能相同", tz: "按中国标准时间计算",
    what: "想收到哪些",
    cats: [["目标进展", "目标落后或有风险时提醒你"], ["目标简报", "夜里研究你的目标，有新发现时写一封简报"], ["新点子", "有特别适合你的点子时告诉你"], ["动态里的截止日期", "动态里有事快到期限时提醒你"], ["你提过的事", "你说过的计划和变化，到时候提一句"], ["没聊完的事", "聊天停下后，还有值得接着帮你的一步时提一句"], ["让 Puse 盯着的事", "你让它常驻检查的事有了发现"], ["定时任务出错", "定时任务没跑成功时告诉你"], ["等你确认的事", "有请求一直在等你批准时提醒你"], ["和你兴趣有关的小发现", "很熟以后，偶尔分享一件和你兴趣有关、有出处的小事，每周最多一条"]],
    noted: "Puse 记下的偏好", notedEmpty: "还没有。你在聊天里说一句，比如“早上别提醒我”，就会记在这里。", showAll: "展开全部",
    prefs: ["工作日 9 点前别发消息", "跑步相关的提醒可以多一点", "不用提醒我还没批准的报销"],
    adjust: "在聊天里调整", prefill: "我想调整你主动找我的方式：",
    loadErr: "没能读到设置", retry: "重试", offline: "连上 Puse 后才能修改", saveErr: "没能保存，稍后再试",
    connecting: "正在连接…", gone: "这条消息已不在聊天记录里", openErr: "没能打开那条消息，稍后再试",
    chat: "主聊天", user: "这周帮我盯一下跑量", bot: "这周你跑了 22 公里，离 30 公里的目标还差 8 公里。周六天气不错，适合补一次 10 公里的长距离。",
    navTitle: "每周跑量到 30 公里", navSum: "这周 22 公里，还差 8 公里", now: "07:42", yday: "昨天 21:10",
    push: ["Puse", "这周你跑了 22 公里，离 30 公里的目标还差 8 公里…", "现在"],
  },
  en: {
    back: "Back", notif: "Notifications", title: "Proactive messages",
    sumOn: "Up to 4 a day · Quiet 11:00 PM–8:00 AM", sumOff: "Off",
    banner: "System notifications are off, so Puse's messages won't pop up.", turnOn: "Turn on", browserHint: "Allow notifications in your browser's site settings, next to the address bar",
    master: "Reach out on its own", masterOn: "Puse messages you when something is worth knowing.", masterOff: "Puse won't reach out on its own. Reminders and scheduled tasks you set up still come through.",
    when: "When to reach out", cap: "Daily limit", segs: ["Fewer", "Balanced", "More"], custom: n => `Custom ${n}`,
    capNote: n => `Up to ${n} proactive messages a day. Fewer at first, closer to this as Puse gets to know you, and fewer if you often don't reply. Urgent things are counted separately, up to 3 a day.`,
    today: n => ` Today, up to ${n} (we're just getting started).`, interval: " At least 2 h between messages.",
    urgentOnly: "Urgent only", urgentSum: "Urgent only", urgentNote: "Puse only reaches out about urgent things, up to 3 a day.",
    learned: "Based on when you usually message. Change the times to set your own.",
    bannerAsk: "Puse isn't allowed to send system notifications yet, so its messages won't pop up.",
    snooze: "Paused until Sun, Nov 2, 09:00", snoozeNote: "Puse won't reach out until then. Reminders and scheduled tasks you set up still come through.", unsnooze: "Resume",
    catPaused: "You gave one of these a 👎, so they're paused until Fri, Nov 7, 09:00.", resume: "Turn back on",
    quiet: "Quiet hours", quietNote: "Puse won't reach out during these hours unless it's urgent. Reminders and scheduled tasks still come through.",
    starts: "Starts", ends: "Ends", same: "Start and end can't be the same", tz: "Times are in China Standard Time",
    what: "What to hear about",
    cats: [["Goal progress", "When a goal falls behind or is at risk"], ["Goal briefings", "A short letter when overnight research finds something new on a goal"], ["New ideas", "When there's an idea that fits you especially well"], ["Deadlines in Feed", "When something in your Feed is coming due"], ["Things you mentioned", "Plans and changes you mentioned, at the right time"], ["Unfinished conversations", "When a chat trailed off and there's a next step worth helping with"], ["Things you asked Puse to watch", "When something on your watch list needs you"], ["Scheduled task problems", "When a scheduled task doesn't succeed"], ["Waiting for your OK", "A reminder when a request is still waiting for your approval"], ["Small finds about your interests", "Once you know each other well, now and then a small, sourced find about your interests, at most one a week"]],
    noted: "What Puse has noted", notedEmpty: "Nothing yet. Tell Puse in chat, like \"don't remind me in the mornings\", and it shows up here.", showAll: "Show all",
    prefs: ["No messages before 9 AM on weekdays", "More running reminders are fine", "Don't remind me about expense approvals"],
    adjust: "Adjust in chat", prefill: "I'd like to change how you reach out to me: ",
    loadErr: "Couldn't load settings", retry: "Retry", offline: "Connect to Puse to change these", saveErr: "Couldn't save. Try again later.",
    connecting: "Connecting…", gone: "This message is no longer in the chat history", openErr: "Couldn't open that message. Try again later.",
    chat: "Main chat", user: "Keep an eye on my running this week", bot: "You've run 22 km this week, 8 km short of your 30 km goal. Saturday looks clear, a good day for a 10 km long run.",
    navTitle: "Reach 30 km a week", navSum: "22 km this week, 8 km to go", now: "7:42 AM", yday: "Yesterday 9:10 PM",
    push: ["Puse", "You've run 22 km this week, 8 km short of your 30 km goal…", "now"],
  },
};
// ---------- 部件 ----------
function rule(parent) { const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid(LINE)]; parent.appendChild(d); fillW(d); return d; }
function toggle(parent, on) {
  const tr = box(parent, on ? "开关（开）" : "开关（关）", 44, 26, solid(on ? INK : "#D5D7DA"), 13);
  tr.primaryAxisAlignItems = on ? "MAX" : "MIN"; tr.paddingLeft = 3; tr.paddingRight = 3;
  const k = figma.createEllipse(); k.name = "滑块"; k.resize(20, 20); k.fills = [solid("#FFFFFF")]; tr.appendChild(k);
  return tr;
}
async function segmented(parent, labels, sel) {
  const g = AL(parent, "分段控件", "HORIZONTAL", { gap: 2, pad: [2, 2, 2, 2], fill: solid("#000000", 0.05), r: 10, cross: "CENTER" });
  for (let i = 0; i < labels.length; i++) {
    const s = AL(g, "段 · " + labels[i] + (i === sel ? "（选中）" : ""), "HORIZONTAL", { pad: [5, 12, 5, 12], r: 8, fill: i === sel ? solid("#FFFFFF") : null, cross: "CENTER" });
    if (i === sel) s.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.1 }, offset: { x: 0, y: 1 }, radius: 3, spread: 0, visible: true, blendMode: "NORMAL" }];
    await TS(s, labels[i], "type-caption", i === sel ? INK : SEC);
  }
  return g;
}
// 行：标题 + 可选说明 + 右侧（toggle | seg | value | chev | none）
async function row(parent, title, o = {}) {
  const r = AL(parent, "行 · " + title, "HORIZONTAL", { gap: 12, pad: [12, 16, 12, 16], cross: "CENTER" }); fillW(r);
  if (o.icon) ic(r, o.icon, 24, INK);
  const col = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(col);
  await TS(col, title, "type-card-title", o.color ?? INK, { fill: true });
  if (o.note) await TS(col, o.note, "type-caption", o.noteColor ?? TER, { fill: true });
  if (o.btn) { const b = AL(r, "按钮 · " + o.btn, "HORIZONTAL", { pad: [5, 12, 5, 12], fill: solid("#FFFFFF"), r: 14, stroke: "#DADCE0" }); await TS(b, o.btn, "type-caption", INK); }
  if (o.value) await TS(r, o.value, "type-body", SEC);
  if (o.toggle !== undefined) toggle(r, o.toggle);
  if (o.seg) await segmented(r, o.seg[0], o.seg[1]);
  if (o.chev) ic(r, "chev", 20, TER);
  return r;
}
function group(parent, name) { return fillW(AL(parent, "分组 · " + name, "VERTICAL", { fill: solid("#FFFFFF"), r: 18, stroke: "#E3E5E8" })); }
async function sectionTitle(parent, s) { const w = AL(parent, "分区标题 · " + s, "HORIZONTAL", { pad: [18, 4, 8, 4] }); fillW(w); await TS(w, s, "type-section", SEC); }
async function banner(parent, t, browser, ask) {
  const b = AL(parent, "系统通知提示条", "VERTICAL", { gap: 6, pad: [12, 16, 12, 16], fill: solid("#FFF4E5"), r: 14 }); fillW(b);
  const r = AL(b, "提示行", "HORIZONTAL", { gap: 12, cross: "CENTER" }); fillW(r);
  await TS(r, ask ? t.bannerAsk : t.banner, "type-body", INK, { fill: true });
  const btn = AL(r, "按钮 · " + t.turnOn, "HORIZONTAL", { pad: [6, 14, 6, 14], fill: solid(INK), r: 16 }); await TS(btn, t.turnOn, "type-caption", "#FFFFFF");
  if (browser) await TS(b, t.browserHint, "type-caption", SEC, { fill: true });
}
function skel(parent, w, h, c = "#ECEDEF") { return box(parent, "骨架条", w, h, solid(c), h / 2); }
function toast(frame, s) {
  const t = AL(frame, "提示 toast", "HORIZONTAL", { pad: [10, 18, 10, 18], fill: solid("#1F2023"), r: 20 });
  t.layoutPositioning = "ABSOLUTE";
  return TS(t, s, "type-body", "#FFFFFF").then(() => { t.x = Math.round((frame.width - t.width) / 2); t.y = frame.height - t.height - 40; });
}
// ---------- 页面内容 ----------
// 主动消息页；v: { off, capSel, custom, quiet, same, tz, empty, offline, banner, browser }
async function proactiveBody(sc, t, v) {
  if (v.banner) await banner(sc, t, v.browser, v.ask);
  if (v.offline) { const w = AL(sc, "未连接说明", "HORIZONTAL", { pad: [0, 4, 4, 4] }); fillW(w); await TS(w, t.offline, "type-caption", SEC); }
  const dis = v.off || v.offline;
  const g0 = group(sc, "总开关"); if (v.offline) g0.opacity = 0.38;
  await row(g0, t.master, { note: v.off ? t.masterOff : t.masterOn, toggle: !v.off });
  if (v.snooze && !v.off) { rule(g0); await row(g0, t.snooze, { note: t.snoozeNote, btn: t.unsnooze }); }
  const wrap = AL(sc, "受总开关控制", "VERTICAL"); fillW(wrap); if (dis) wrap.opacity = 0.38;
  await sectionTitle(wrap, t.when);
  const g1 = group(wrap, t.when);
  const n = v.custom ?? [2, 4, 8][v.capSel ?? 1];
  const extra = v.urgent ? t.urgentOnly : v.custom ? t.custom(v.custom) : null;
  const segs = extra ? [...t.segs, extra] : t.segs;
  const capNote = v.urgent ? t.urgentNote : t.capNote(n) + (v.today ? t.today(v.today) : "") + t.interval;
  await row(g1, t.cap, { note: capNote, seg: [segs, extra ? 3 : (v.capSel ?? 1)] }); rule(g1);
  const quietOn = v.quiet !== false;
  await row(g1, t.quiet, { note: t.quietNote, toggle: quietOn });
  if (quietOn) {
    rule(g1); await row(g1, t.starts, { value: "23:00" }); rule(g1);
    const er = await row(g1, t.ends, { value: v.same ? "23:00" : "08:00" });
    if (v.same || v.tz || v.learned) {
      const nt = AL(g1, "时间说明", "VERTICAL", { gap: 2, pad: [0, 16, 12, 16] }); fillW(nt);
      if (v.same) await TS(nt, t.same, "type-caption", RED, { fill: true });
      if (v.learned && !v.same) await TS(nt, t.learned, "type-caption", TER, { fill: true });
      if (v.tz) await TS(nt, t.tz, "type-caption", TER, { fill: true });
    }
  }
  await sectionTitle(wrap, t.what);
  const g2 = group(wrap, t.what);
  for (let i = 0; i < t.cats.length; i++) {
    if (i) rule(g2);
    const p = (v.catPaused ?? []).includes(i);
    await row(g2, t.cats[i][0], { note: p ? t.catPaused : t.cats[i][1], btn: p ? t.resume : null, toggle: !(v.catOff ?? []).includes(i) });
  }
  await sectionTitle(sc, t.noted);
  const g3 = group(sc, t.noted); if (v.offline) g3.opacity = 0.38;
  const pl = AL(g3, "偏好列表", "VERTICAL", { gap: 8, pad: [14, 16, 14, 16] }); fillW(pl);
  if (v.empty) await TS(pl, t.notedEmpty, "type-body", SEC, { fill: true });
  else for (const p of t.prefs) await TS(pl, p, "type-body", INK, { fill: true });
  rule(g3); await row(g3, t.adjust, { chev: true });
}
async function loadingBody(sc) {
  for (const h of [64, 0, 120, 0, 300]) {
    if (!h) { skel(sc, 120, 12, "#F1F2F4"); continue; }
    const g = box(sc, "骨架卡", 10, h, solid("#FFFFFF"), 18); fillW(g); g.strokes = [solid("#E3E5E8")]; g.strokeWeight = 1;
  }
}
async function errorBody(sc, t) {
  const w = AL(sc, "读取失败", "VERTICAL", { gap: 12, pad: [8, 4, 0, 4] }); fillW(w);
  await TS(w, t.loadErr, "type-body", SEC);
  const b = AL(w, "按钮 · " + t.retry, "HORIZONTAL", { pad: [8, 16, 8, 16], fill: solid("#FFFFFF"), r: 20, stroke: "#DADCE0" }); await TS(b, t.retry, "type-body", INK);
}
async function notifBody(sc, t, v) {
  await banner(sc, t, false);
  const g = group(sc, t.notif);
  await row(g, t.title, { icon: "chat", value: v.off ? t.sumOff : v.snooze ? t.snooze : v.urgent ? t.urgentSum + " · 23:00–08:00" : t.sumOn, chev: true });
}
// 聊天落点：用户气泡、高亮的主动消息 + navigation 卡
async function chatBody(sc, t, v) {
  if (v.connecting) { const c = AL(sc, "连接状态条", "HORIZONTAL", { pad: [6, 12, 6, 12], fill: solid("#000000", 0.05), r: 12 }); await TS(c, t.connecting, "type-caption", SEC); }
  const ur = AL(sc, "用户消息", "HORIZONTAL", { align: "MAX" }); fillW(ur);
  const ub = AL(ur, "气泡", "HORIZONTAL", { pad: [10, 14, 10, 14], fill: solid("#000000", 0.06), r: 18 }); await TS(ub, t.user, "type-body", INK);
  await TS(sc, t.yday, "type-caption", TER);
  const hl = AL(sc, v.gone ? "最新消息" : "落点消息（高亮）", "VERTICAL", { gap: 10, pad: [12, 12, 12, 12], r: 16, fill: v.gone ? null : solid(BLUE, 0.07) }); fillW(hl);
  if (!v.gone) { hl.strokes = [solid(BLUE, 0.35)]; hl.strokeWeight = 1; hl.strokeAlign = "INSIDE"; }
  await TS(hl, t.bot, "type-body", INK, { fill: true });
  const nc = AL(hl, "导航卡 · 目标", "HORIZONTAL", { gap: 12, pad: [12, 14, 12, 14], fill: solid("#FFFFFF"), r: 14, stroke: "#E3E5E8", cross: "CENTER" }); fillW(nc);
  ic(nc, "goal", 20, INK);
  const col = AL(nc, "文字", "VERTICAL", { gap: 2 }); fillW(col);
  await TS(col, t.navTitle, "type-card-title", INK, { fill: true }); await TS(col, t.navSum, "type-caption", SEC, { fill: true });
  ic(nc, "chev", 20, TER);
  await TS(hl, t.now, "type-caption", TER);
}
// 系统通知横幅（落点流程第一步）
async function pushCard(parent, t, w) {
  const p = AL(parent, "系统通知横幅", "HORIZONTAL", { gap: 12, pad: [12, 14, 12, 14], fill: solid("#FFFFFF"), r: 20, stroke: "#E3E5E8" });
  p.counterAxisSizingMode = "AUTO"; p.primaryAxisSizingMode = "FIXED"; p.resize(w, 10);
  const ib = box(p, "应用图标", 36, 36, grad(), 9); ic(ib, "bell", 20, "#FFFFFF");
  const col = AL(p, "文字", "VERTICAL", { gap: 2 }); fillW(col);
  const h = AL(col, "标题行", "HORIZONTAL", { gap: 6 }); fillW(h);
  await TS(h, t.push[0], "type-card-title", INK, { fill: true }); await TS(h, t.push[2], "type-caption", TER);
  await TS(col, t.push[1], "type-body", INK, { fill: true, maxLines: 2 });
  return p;
}
// ---------- 屏幕 ----------
// [帧名, 类型 notif|pro|loading|error|chat, 参数, toast 文案键]
const S = {
  notif: ["通知 · 主动消息入口", "notif", {}], notifOff: ["通知 · 主动消息已关闭", "notif", { off: true }],
  notifSnooze: ["通知 · 主动消息暂停中", "notif", { snooze: true }],
  full: ["主动消息 · 全开", "pro", { today: 2, learned: true }], banner: ["主动消息 · 系统通知关着", "pro", { banner: true }],
  ask: ["主动消息 · 还没允许系统通知", "pro", { banner: true, ask: true }],
  snooze: ["主动消息 · 暂停中", "pro", { snooze: true }], catPaused: ["主动消息 · 某类点了 👎 暂停", "pro", { catPaused: [2] }],
  urgent: ["主动消息 · 只发紧急的", "pro", { urgent: true }],
  browser: ["主动消息 · 浏览器里系统通知关着", "pro", { banner: true, browser: true }],
  off: ["主动消息 · 总开关关", "pro", { off: true }], custom: ["主动消息 · 自定条数、关两类", "pro", { custom: 6, catOff: [3, 7] }],
  quietOff: ["主动消息 · 安静时段关", "pro", { quiet: false, capSel: 0 }], same: ["主动消息 · 开始结束相同", "pro", { same: true }],
  tz: ["主动消息 · 时区不同", "pro", { tz: true }], empty: ["主动消息 · 偏好空态", "pro", { empty: true }],
  loading: ["主动消息 · 加载中", "loading", {}], error: ["主动消息 · 读取失败", "error", {}],
  offline: ["主动消息 · 没连上", "pro", { offline: true }], saveErr: ["主动消息 · 保存失败", "pro", {}, "saveErr"],
  land: ["落点 · 主聊天高亮那条消息", "chat", {}], connecting: ["落点 · 冷启动等连接", "chat", { connecting: true }],
  gone: ["落点 · 消息已不在", "chat", { gone: true }, "gone"], openErr: ["落点 · 超时打不开", "chat", { gone: true }, "openErr"],
};
const ZH_AND = ["notif", "notifOff", "notifSnooze", "full", "banner", "ask", "off", "snooze", "catPaused", "urgent", "custom", "quietOff", "same", "tz", "empty", "loading", "error", "offline", "saveErr", "land", "connecting", "gone", "openErr"];
const ZH_MAC = ["notif", "notifSnooze", "full", "banner", "ask", "browser", "off", "snooze", "catPaused", "urgent", "custom", "quietOff", "same", "tz", "empty", "loading", "error", "offline", "saveErr", "land", "connecting", "gone", "openErr"];
const EN = ["notif", "full", "banner", "off", "snooze", "catPaused", "land", "gone"];
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const p3 = figma.root.children.find(p => p.name.startsWith("3 ")); if (p3) await p3.loadAsync();
const navComp = await figma.getNodeByIdAsync("121:274");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
async function screen(and, lang, k) {
  const [label, kind, v, toastKey] = S[k], t = L[lang];
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900, padX = and ? 12 : 0;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${label}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f;
  const isChat = kind === "chat";
  if (and) {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "07:42", "type-caption", INK);
    const top = AL(f, "导航行", "HORIZONTAL", { gap: 10, pad: [6, 14, 6, 14], cross: "CENTER" }); fillW(top);
    if (isChat) await TS(top, t.chat, "type-card-title", INK);
    else { const b = box(top, t.back, 44, 44, solid("#FFFFFF"), 22); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, "back", 20, INK); }
  } else {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = (isChat ? r.name.includes("聊天") : r.name.includes("设置")) ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [28, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  }
  const sc = AL(col, and ? "滚动区" : "内容栏 760", "VERTICAL", { gap: isChat ? 12 : 8, pad: [0, padX, 32, padX] });
  if (and) fillW(sc); else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO"; }
  if (!and && !isChat) {
    const top = AL(sc, "导航行", "HORIZONTAL", { pad: [0, 0, 4, 0], cross: "CENTER" }); fillW(top);
    const b = box(top, t.back, 36, 36, solid("#000000", 0.05), 18); ic(b, "back", 20, INK);
  }
  if (!and && isChat) await TS(sc, t.chat, "type-card-title", INK);
  if (!isChat) { const h = AL(sc, "页面标题", "HORIZONTAL", { pad: [4, 4, 8, 4] }); fillW(h); await TS(h, kind === "notif" ? t.notif : t.title, "type-page-title", INK); }
  if (kind === "notif") await notifBody(sc, t, v);
  else if (kind === "pro") await proactiveBody(sc, t, v);
  else if (kind === "loading") await loadingBody(sc);
  else if (kind === "error") await errorBody(sc, t);
  else await chatBody(sc, t, v);
  const need = and ? f.children.reduce((a, c) => a + c.height, 0) : sc.height + 56;
  if (need > H) f.resize(W, Math.ceil(need));
  if (and) { sc.layoutSizingVertical = "FILL"; sc.clipsContent = true; }
  if (toastKey) await toast(f, t[toastKey]);
  return f;
}
// 幂等：删三页上本项的顶层节点
for (const pg of [p1, p2, p3]) if (pg) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const out = [], made = {};
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "主动消息设置与通知落点 · 各状态（规格 specs/proactive-ui.md §4、§6、§10；F31）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [lang, keys] of [["zh", and ? ZH_AND : ZH_MAC], ["en", EN]]) {
    let x = left, rowH = 0;
    for (const k of keys) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      made[`${and ? "a" : "m"}-${lang}-${k}`] = f;
      out.push({ id: f.id, name: f.name, h: Math.round(f.height) });
    }
    y += rowH + 200;
  }
}
// `3 流程`：系统通知 → 主聊天高亮那条 → 消息里的卡片 → 目标详情 / 点子详情
let flowId = null;
if (p3) {
  await figma.setCurrentPageAsync(p3);
  const SC = 0.6, CW = 412 * SC, STEP = CW + 140;
  const bottom = Math.max(0, ...p3.children.map(n => n.y + n.height));
  const row = figma.createFrame(); row.name = PFX + "流程 · 点开通知落到那条消息"; row.fills = [solid("#FFFFFF")]; row.cornerRadius = 24; row.clipsContent = false;
  p3.appendChild(row); row.x = 0; row.y = bottom + 120;
  const tt = T(row, "流程 · 点开通知落到那条消息，再由卡片去目标或点子（proactive-ui §6）", 28, INK, MD, { lh: 120 }); tt.x = 40; tt.y = 28;
  const find = async name => { await p2.loadAsync(); return p2.children.find(n => n.name === name) || null; };
  const steps = [
    ["push", "系统通知：主动消息"],
    [made["a-zh-land"], "打开主聊天，滚到那条消息，高亮闪 2 秒"],
    [await find("goals-detail/Android · 中文 · 有内容"), "点消息里的目标卡 → 目标详情"],
    [await find("ideas-detail/Android · 中文 · 有内容") || p2.children.find(n => n.name.startsWith("ideas-detail/Android · 中文")), "点子卡「查看详情」→ 点子详情"],
  ];
  const trig = ["点通知", "点卡片", "（点子来源时）"];
  let maxH = 0;
  for (let i = 0; i < steps.length; i++) {
    const [src, cap] = steps[i], x = 40 + i * STEP;
    let node;
    if (src === "push") { node = await pushCard(row, L.zh, CW); }
    else if (src) { node = src.clone(); row.appendChild(node); node.rescale(SC); node.strokes = [solid("#E3E5E8")]; node.strokeWeight = 1; }
    else { node = box(row, "缺帧占位", CW, 200, solid("#F1F2F4"), 16); await TS(node, "未找到对应帧", "type-caption", TER); }
    node.x = x; node.y = 100; maxH = Math.max(maxH, node.height);
    const c = T(row, cap, 15, INK, R, { w: CW }); c.x = x; c.y = 100 + node.height + 14; c.name = "说明 · " + cap;
    if (i < steps.length - 1) {
      const a = T(row, "→", 40, TER, R); a.x = x + CW + 50; a.y = 160;
      const tg = T(row, trig[i], 13, SEC, R); tg.x = x + CW + 24; tg.y = 216;
    }
  }
  row.resize(40 + steps.length * STEP - 140 + 40, 100 + maxH + 90);
  flowId = row.id;
}
return { nav: !!navComp, styles: Object.keys(ST).length, n: out.length, flow: flowId, frames: out.map(f => [f.id, f.name, f.h]) };
