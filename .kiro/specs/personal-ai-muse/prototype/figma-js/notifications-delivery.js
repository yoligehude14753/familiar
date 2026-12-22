// 干什么：notifications-delivery 原型（规格 specs/notifications-delivery.md §3–§9）：`2 Android` 412×915 通知栏 / 回复 / 审批 / 锁屏 / 常驻 / 系统渠道 / 角标 / 落点，`1 macOS` 1440×900 web 浏览器通知与落点；中文全套、关键页补英文；名字前缀 "notifications-delivery/"
// 怎么跑：sh notifications-delivery-run.sh notifications-delivery（拼 lib.js + 本文件后经 codex figma MCP 执行；幂等：先删两页上本前缀的顶层节点再建，不动其他帧）
// 需要：lib.js；本地 text styles type-*；桌面侧边栏组件 121:274；cards-approval 已建的审批卡帧（落点页克隆它，找不到就自绘）。系统通知外框是 Android / 浏览器系统样式示意，Puse 图标为示意圆，不用 Meta / Google 素材
const PFX = "notifications-delivery/";
const SEC = "#5B5E62", TER = "#8E9196", ACC = "#0860F0", BLUE = "#0860F0";
const SH = { bg: "#EEF0F3", card: "#FFFFFF", ink: "#1B1C1E", sec: "#4A4D52", ter: "#7A7E84", chip: "#E4E7EC", pill: "#DCE4F5", pillInk: "#0B3B8C", field: "#EEF1F6", line: "#E3E5E8" };
const LK = { card: ["#FFFFFF", 0.16], ink: "#FFFFFF", sec: "#E6E8EC", ter: "#C4C8CF", chip: ["#FFFFFF", 0.2], pill: ["#FFFFFF", 0.22], pillInk: "#FFFFFF", field: ["#FFFFFF", 0.14] };
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = o.center ? "CENTER" : "LEFT";
  return t;
}
const PATH = {
  back: "M15 18l-6-6 6-6", chevD: "M6 9l6 6 6-6", chev: "M9 6l6 6-6 6", send: "M21 3L10 14M21 3l-7 18-4-7-7-4z",
  bell: "M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15L6 16ZM10 20a2 2 0 0 0 4 0", lock: "M7 11V8a5 5 0 0 1 10 0v3M5 11h14v10H5z",
  menu: "M4 7h16M4 12h16M4 17h16", plus: "M12 5v14M5 12h14", up: "M12 19V5M6 11l6-6 6 6",
};
function ic(parent, k, size, color, sw = 1.6) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"><path d="${PATH[k]}"/></svg>`, "图标/" + k);
}
const sp = (p, w, h) => { const s = box(p, "间距", w, h, null, 0); s.fills = []; return s; };
// 文案：取自 android strings_notify.xml / strings.xml（cn、global）与 web i18n；样例内容和 cards-approval 原型一致
const L = {
  zh: {
    app: "Puse", now: "现在", m1: "1 分钟前", m2: "2 分钟前", m5: "5 分钟前", me: "你", name: "Puse",
    time: "07:42", date: "10月31日 周五", silent: "静默", manage: "管理", clear: "全部清除",
    pro: ["明天早上有雨，出门前记得带伞。我把提醒放在 7:30 了。"],
    task: "定时任务", taskBody: "今天要处理的 3 件事：交水电费、回复房东、取快递。",
    side: "周末去杭州", sideBody: "高铁票周六 8:05 那班还有座，要不要我先帮你把行程排出来？",
    feedT: "早报已更新", feedB: "新的 6 条内容",
    sum: "3 条新消息", sumLines: ["Puse：明天早上有雨，出门前记得带伞。", "定时任务：今天要处理的 3 件事：交水电费…", "周末去杭州：高铁票周六 8:05 那班还有座…"],
    apSum: "2 项待你批准",
    reply: "回复", replyHint: "回复 Puse", typed: "改到 7 点吧，我早上要早点走", replyAns: "好，提醒改到 7:00 了。",
    notSent: "没发出去，点开 Puse 再发一次。", unsure: "可能没发出去，点开 Puse 看看。",
    apMail: "需要你批准：发邮件", apMailB: [["收件人", "王老师"], ["主题", "关于周四家长会的请假"], ["正文", "王老师您好：周四晚上我出差回不来，家长会没法参加，很抱歉……"]],
    apPay: "需要你批准：付款", apPayB: [null, ["商家", "hualiflower.cn"], ["预计总价", "¥268.00"], ["要提交的内容", "白玫瑰 19 枝 · 周六上午送达"]], payEach: "付款 · 逐笔审批",
    deny: "拒绝", approve: "批准", approving: "正在批准…", denying: "正在拒绝…", retry: "刚才没送达，请再按一次，或打开 Puse 处理。",
    lockOpen: "应用锁已开启，请打开 Puse 处理。", pubMsg: "Puse 有新消息", pubAp: "Puse 需要你批准一件事",
    fgs: [["Puse 在后台保持连接", "已连接"], ["正在连接…", "刚启动、还没连上过"], ["正在重新连接…", "刚断开"], ["暂时连不上 Puse，正在重试。", "断开较久"], ["这台设备已从 Puse 移除", "在别的设备上移除了这台"]],
    chTitle: "通知", allN: "所有 Puse 通知", gN: "通知", gB: "后台",
    chs: [["主动消息提醒", true], ["定时任务结果", true], ["审批请求", true], ["动态更新", false], ["Puse 消息", true]], chsB: [["后台运行", true], ["设备操作", true]],
    badgeApps: ["相机", "相册", "日历", "Puse"], badgeMenu: ["3 条新消息", "应用信息"],
    handled: "这项审批已经处理过了", locateFailed: "没能打开那条消息，稍后再试",
    chatTitle: "Puse", typedPrefill: "改到 7 点吧，我早上要早点走",
    hello: "帮我跟王老师请个假，周四家长会去不了。", helloA: "好，邮件写好了，发之前请你确认一下。",
  },
  en: {
    app: "Puse", now: "now", m1: "1m", m2: "2m", m5: "5m", me: "You", name: "Puse",
    time: "07:42", date: "Fri, Oct 31", silent: "Silent", manage: "Manage", clear: "Clear all",
    pro: ["Rain tomorrow morning, so take an umbrella. I set a reminder for 7:30."],
    task: "Scheduled task", taskBody: "3 things for today: pay the utility bill, reply to the landlord, pick up the parcel.",
    side: "Weekend in Hangzhou", sideBody: "The 8:05 train on Saturday still has seats. Want me to plan the day first?",
    feedT: "Morning edition is ready", feedB: "6 new posts",
    sum: "3 new messages", sumLines: ["Puse: Rain tomorrow morning, so take an umbrella.", "Scheduled task: 3 things for today: pay the utility bill…", "Weekend in Hangzhou: The 8:05 train on Saturday…"],
    apSum: "2 approvals waiting",
    reply: "Reply", replyHint: "Reply to Puse", typed: "Make it 7, I need to leave early", replyAns: "Done, the reminder is now at 7:00.",
    notSent: "Couldn't send. Open Puse to try again.", unsure: "It may not have sent. Open Puse to check.",
    apMail: "Needs your approval: Email", apMailB: [["Recipient", "Ms. Wang"], ["Subject", "Missing Thursday's parent meeting"], ["Message", "Hi Ms. Wang, I'm away on a work trip Thursday evening, so I can't make…"]],
    apPay: "Needs your approval: Payment", apPayB: [null, ["Merchant", "hualiflower.cn"], ["Estimated total", "¥268.00"], ["Content to submit", "19 white roses · Sat morning delivery"]], payEach: "Payment · approve each",
    deny: "Deny", approve: "Approve", approving: "Approving…", denying: "Denying…", retry: "That didn't go through. Try again, or open Puse to handle it.",
    lockOpen: "App lock is on. Open Puse to continue.", pubMsg: "New message from Puse", pubAp: "Puse needs your approval",
    fgs: [["Puse is staying connected", "Connected"], ["Connecting…", "Just started"], ["Reconnecting…", "Just disconnected"], ["Can't reach Puse right now. Retrying.", "Disconnected for a while"], ["This device was removed from Puse", "Removed from another device"]],
    chTitle: "Notifications", allN: "All Puse notifications", gN: "Notifications", gB: "Background",
    chs: [["Proactive message alerts", true], ["Scheduled task results", true], ["Approval requests", true], ["Feed updates", false], ["Puse messages", true]], chsB: [["Background activity", true], ["Device actions", true]],
    badgeApps: ["Camera", "Photos", "Calendar", "Puse"], badgeMenu: ["3 new messages", "App info"],
    handled: "This approval has already been handled", locateFailed: "Couldn't open that message. Try again later.",
    chatTitle: "Puse", typedPrefill: "Make it 7, I need to leave early",
    hello: "Please excuse me from Thursday's parent meeting with Ms. Wang.", helloA: "Done. The email is ready, please check it before I send.",
  },
};
let t = L.zh, LK_ON = false;
const c = (k) => LK_ON ? (LK[k] ?? SH[k]) : SH[k];
const pf = v => Array.isArray(v) ? solid(v[0], v[1]) : solid(v);
// ---------- Android 通知卡（系统样式示意）----------
function appIcon(parent, d = 36) {
  const b = box(parent, "Puse 图标（示意）", d, d, grad(), d / 2);
  const tx = T(b, "P", Math.round(d * 0.46), "#FFFFFF", BD, { lh: 100 }); tx.textAlignHorizontal = "CENTER";
  return b;
}
// o: {head, count, title, body, lines:[[who,text]], convo, actions:[s], field:{text?}, sys, w, collapsed}
async function ncard(parent, o) {
  const w = o.w ?? 388;
  const k = AL(parent, "通知 · " + (o.label ?? o.title ?? o.head ?? ""), "HORIZONTAL", { gap: 12, pad: [14, 14, 14, 14], fill: pf(c("card")), r: 24 });
  k.primaryAxisSizingMode = "FIXED"; k.resize(w, 10); k.counterAxisSizingMode = "AUTO";
  appIcon(k, 36);
  const col = AL(k, "内容", "VERTICAL", { gap: 4 }); col.layoutSizingHorizontal = "FILL";
  const h = AL(col, "抬头", "HORIZONTAL", { gap: 6, cross: "CENTER" }); fillW(h);
  await TS(h, (o.head ?? t.app) + (o.when === "" ? "" : " · " + (o.when ?? t.now)), "type-caption", c("ter"));
  if (o.count) { const ch = AL(h, "条数", "HORIZONTAL", { pad: [1, 7, 1, 7], fill: pf(c("chip")), r: 9 }); await TS(ch, String(o.count), "type-caption", c("sec")); }
  spacer(h); ic(h, "chevD", 18, c("ter"), 1.8);
  if (o.title) await TS(col, o.title, "type-card-title", c("ink"), { fill: true });
  if (o.body) await TS(col, o.body, "type-body", c("sec"), { fill: true, maxLines: o.max ?? 4 });
  if (o.lines) {
    let prev = null;
    for (const [who, s, sys] of o.lines) {
      const r = AL(col, "消息行 · " + who, "VERTICAL", { gap: 1 }); fillW(r);
      if (who !== prev) await TS(r, who, "type-caption", c("ter"));
      await TS(r, s, "type-body", sys ? c("ter") : c("ink"), { fill: true, maxLines: 3 });
      prev = who;
    }
  }
  if (o.field) {
    const fd = AL(col, "回复输入框", "HORIZONTAL", { gap: 8, pad: [10, 8, 10, 14], fill: pf(c("field")), r: 22, cross: "CENTER" }); fillW(fd);
    const tx = await TS(fd, o.field.text ?? t.replyHint, "type-body", o.field.text ? c("ink") : c("ter")); tx.layoutSizingHorizontal = "FILL";
    const sb = box(fd, "发送", 32, 32, o.field.text ? solid(ACC) : null, 16); ic(sb, "send", 18, o.field.text ? "#FFFFFF" : c("ter"), 1.8);
  }
  if (o.actions && o.actions.length) {
    const a = AL(col, "按钮", "HORIZONTAL", { gap: 8, pad: [6, 0, 0, 0] }); fillW(a);
    for (const s of o.actions) { const p = AL(a, "按钮 · " + s, "HORIZONTAL", { pad: [8, 16, 8, 16], fill: pf(c("pill")), r: 18 }); await TS(p, s, "type-body", c("pillInk")); }
  }
  return k;
}
const apText = (rows, first) => { const sep = t === L.en ? ": " : "："; return [first, ...rows.filter(Boolean).map(([x, y]) => x + sep + y)].filter(Boolean).join("\n"); };
async function capt(parent, s) { const h = AL(parent, "说明 · " + s, "HORIZONTAL", { pad: [6, 6, 0, 6] }); fillW(h); await TS(h, s, "type-caption", c("ter"), { fill: true }); }
// 画面：通知栏 / 锁屏
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const navComp = await figma.getNodeByIdAsync("121:274");
function newFrame(pg, name, W, H) {
  const f = figma.createFrame(); pg.appendChild(f); f.name = name; f.clipsContent = true;
  f.layoutMode = "VERTICAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  return f;
}
async function shade(lang, label, o = {}) {
  LK_ON = !!o.lock;
  const f = newFrame(p2, `${PFX}Android · ${lang === "zh" ? "中文" : "English"} · ${label}`, 412, 915);
  f.fills = o.lock ? [{ type: "GRADIENT_LINEAR", gradientTransform: [[0, 1, 0], [-1, 0, 1]], gradientStops: [{ position: 0, color: { ...rgb("#2B3550"), a: 1 } }, { position: 1, color: { ...rgb("#141821"), a: 1 } }] }] : [solid(o.bg ?? SH.bg)];
  f.itemSpacing = 8; f.paddingLeft = f.paddingRight = 12; f.paddingBottom = 16;
  const sb = AL(f, "状态栏（系统）", "HORIZONTAL", { pad: [10, 12, 4, 12] }); fillW(sb); await TS(sb, o.lock ? "" : t.time, "type-caption", c("ink"));
  if (o.lock) {
    const ck = AL(f, "锁屏时钟（系统）", "VERTICAL", { cross: "CENTER", pad: [40, 0, 40, 0], gap: 4 }); fillW(ck);
    const tm = T(ck, t.time, 72, "#FFFFFF", R, { lh: 110 }); tm.textAlignHorizontal = "CENTER";
    await TS(ck, t.date, "type-body", "#E6E8EC", { center: true });
  } else if (!o.app) {
    const hd = AL(f, "通知栏抬头（系统）", "VERTICAL", { gap: 2, pad: [8, 12, 12, 12] }); fillW(hd);
    T(hd, t.time, 40, SH.ink, R, { lh: 110 }); await TS(hd, t.date, "type-body", SH.sec);
  }
  return f;
}
async function shadeFoot(f) {
  const a = AL(f, "通知栏底部按钮（系统）", "HORIZONTAL", { gap: 8, pad: [8, 0, 0, 0], align: "MAX" }); fillW(a);
  for (const s of [t.manage, t.clear]) { const p = AL(a, s, "HORIZONTAL", { pad: [8, 16, 8, 16], fill: solid(SH.chip), r: 18 }); await TS(p, s, "type-body", SH.ink); }
}
function keyboard(f) {
  const kb = figma.createRectangle(); kb.name = "键盘（系统）"; kb.resize(412, 300); kb.fills = [solid("#D9DCE1")]; f.appendChild(kb);
  kb.layoutPositioning = "ABSOLUTE"; kb.x = 0; kb.y = 915 - 300;
}
const proCard = (o = {}) => ({ label: "主动消息提醒", lines: [[t.name, t.pro[0]]], actions: [t.reply], ...o });
const taskCard = (o = {}) => ({ label: "定时任务结果", title: t.task, lines: [[t.name, t.taskBody]], when: t.m1, actions: [t.reply], ...o });
const mailCard = (o = {}) => ({ label: "审批请求 · 发邮件", title: t.apMail, body: apText(t.apMailB), when: t.m2, actions: [t.deny, t.approve], ...o });
const payCard = (o = {}) => ({ label: "审批请求 · 付款", title: t.apPay, body: apText(t.apPayB, t.payEach), when: t.m2, actions: [t.deny, t.approve], ...o });
const feedCard = (o = {}) => ({ label: "动态更新", title: t.feedT, body: t.feedB, when: t.m5, ...o });
const fgsCard = (i, o = {}) => ({ label: "后台运行 · " + t.fgs[i][1], title: "Puse", body: t.fgs[i][0], when: "", ...o });
// 找 cards-approval 已建的审批卡画面，克隆后高亮那张卡；找不到返回 null（调用方自绘）
function srcFrame(pg, and, lang) {
  const want = `cards-approval/${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${lang === "zh" ? "对外发送 · 邮件待批准" : "Send · email pending"}`;
  return pg.children.find(n => n.name === want) || null;
}
async function landing(and, lang, label, o = {}) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900;
  const src = srcFrame(pg, and, lang);
  let f;
  if (src) { f = src.clone(); pg.appendChild(f); }
  else {
    f = newFrame(pg, "", W, H); f.fills = [solid("#FFFFFF")]; f.itemSpacing = 12; f.paddingLeft = f.paddingRight = and ? 16 : 360; f.paddingTop = 80;
    const u = AL(f, "行 · 用户", "HORIZONTAL", { align: "MAX" }); fillW(u); const ub = AL(u, "气泡", "HORIZONTAL", { pad: [10, 14, 10, 14], fill: solid("#000000", 0.06), r: 18 }); await TS(ub, t.hello, "type-body");
    await TS(f, t.helloA, "type-body", INK, { fill: true });
    const row = AL(f, "行 · 审批卡", "VERTICAL"); fillW(row);
    const k = AL(row, "审批卡", "VERTICAL", { gap: 6, pad: [14, 16, 14, 16], fill: solid("#FFFFFF"), r: 18, stroke: "#E3E5E8" }); fillW(k);
    await TS(k, t.apMail, "type-card-title"); await TS(k, apText(t.apMailB), "type-body", SEC, { fill: true });
    const a = AL(k, "按钮", "HORIZONTAL", { gap: 8, align: "MAX" }); fillW(a);
    for (const s of [t.deny, t.approve]) { const p = AL(a, s, "HORIZONTAL", { pad: [8, 16, 8, 16], fill: solid(s === t.approve ? INK : "#F1F2F4"), r: 18 }); await TS(p, s, "type-body", s === t.approve ? "#FFFFFF" : INK); }
  }
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${label}`;
  const row = f.findOne(n => n.name === "行 · 审批卡");
  const cardN = row && (row.children.find(n => n.type === "FRAME" || n.type === "INSTANCE") || row);
  if (cardN && o.hl) { cardN.strokes = [solid(BLUE, 0.6)]; cardN.strokeWeight = 2; cardN.strokeAlign = "OUTSIDE"; cardN.effects = [{ type: "DROP_SHADOW", color: { ...rgb(BLUE), a: 0.18 }, offset: { x: 0, y: 0 }, radius: 0, spread: 6, visible: true, blendMode: "NORMAL" }]; }
  if (o.prefill) {
    const inp = f.findOne(n => n.name === "输入框");
    const tx = inp && inp.findOne(n => n.type === "TEXT");
    if (tx) { await figma.loadFontAsync(tx.fontName === figma.mixed ? R : tx.fontName); tx.characters = o.prefill; tx.fills = [solid(INK)]; }
  }
  if (o.toast) {
    const ts = AL(f, "提示 · " + o.toast, "HORIZONTAL", { pad: [10, 18, 10, 18], fill: solid("#2B2C2F"), r: 20, cross: "CENTER" });
    await TS(ts, o.toast, "type-body", "#FFFFFF");
    if (f.layoutMode !== "NONE") ts.layoutPositioning = "ABSOLUTE";
    const side = and ? 0 : (navComp ? navComp.width : 0); ts.x = Math.round(side + (W - side - ts.width) / 2); ts.y = H - (and ? 170 : 130);
  }
  return f;
}
// Android 画面：[帧名, 构造]
const AND = {
  shade: ["通知栏 · 四类通知", async (lang, label) => {
    const f = await shade(lang, label);
    await ncard(f, proCard()); await ncard(f, taskCard()); await ncard(f, mailCard()); await ncard(f, feedCard());
    await capt(f, t.silent); await ncard(f, fgsCard(0)); await shadeFoot(f); return f;
  }],
  group: ["通知栏 · 分组收起", async (lang, label) => {
    const f = await shade(lang, label);
    await ncard(f, { label: "消息组 summary", title: t.sum, body: t.sumLines.join("\n"), count: 3 });
    await ncard(f, { label: "审批组 summary", title: t.apSum, body: [t.apMail, t.apPay].join("\n"), when: t.m2, count: 2 });
    await ncard(f, feedCard()); await capt(f, t.silent); await ncard(f, fgsCard(0)); await shadeFoot(f); return f;
  }],
  side: ["通知栏 · 旁聊会话", async (lang, label) => {
    const f = await shade(lang, label);
    await ncard(f, { label: "Puse 消息 · 旁聊", title: t.side, lines: [[t.name, t.sideBody]], actions: [t.reply] });
    await ncard(f, proCard({ when: t.m1 })); await shadeFoot(f); return f;
  }],
  reply: ["直接回复 · 输入中", async (lang, label) => {
    const f = await shade(lang, label);
    await ncard(f, proCard({ actions: [], field: { text: t.typed } })); keyboard(f); return f;
  }],
  replied: ["直接回复 · 回答追加", async (lang, label) => {
    const f = await shade(lang, label);
    await ncard(f, proCard({ lines: [[t.name, t.pro[0]], [t.me, t.typed], [t.name, t.replyAns]] })); await shadeFoot(f); return f;
  }],
  replyFail: ["直接回复 · 没发出去", async (lang, label) => {
    const f = await shade(lang, label);
    await ncard(f, proCard({ lines: [[t.name, t.pro[0]], [t.me, t.typed], [t.name, t.notSent, true]] }));
    await ncard(f, proCard({ label: "可能没发出去", when: t.m1, lines: [[t.name, t.pro[0]], [t.me, t.typed], [t.name, t.unsure, true]] }));
    return f;
  }],
  approval: ["审批 · 发邮件与付款", async (lang, label) => {
    const f = await shade(lang, label);
    await ncard(f, mailCard()); await ncard(f, payCard()); await shadeFoot(f); return f;
  }],
  approving: ["审批 · 按下以后", async (lang, label) => {
    const f = await shade(lang, label);
    await ncard(f, mailCard({ label: "正在批准", body: t.approving, actions: [] }));
    await ncard(f, payCard({ label: "正在拒绝", body: t.denying, actions: [] }));
    await ncard(f, mailCard({ label: "没送达", when: t.m1, body: t.retry + "\n" + apText(t.apMailB) }));
    return f;
  }],
  lock: ["锁屏 · 公开版", async (lang, label) => {
    const f = await shade(lang, label, { lock: true });
    await ncard(f, { label: "消息 · 公开版", title: t.name, body: t.pubMsg }); await ncard(f, { label: "审批 · 公开版", title: t.name, body: t.pubAp, when: t.m2 }); return f;
  }],
  locked: ["应用锁开着 · 只留拒绝", async (lang, label) => {
    const f = await shade(lang, label);
    await ncard(f, proCard({ actions: [] })); await ncard(f, mailCard({ actions: [t.deny] }));
    await ncard(f, mailCard({ label: "旧通知按了批准", when: t.m5, body: t.lockOpen, actions: [] })); return f;
  }],
  fgs: ["常驻通知 · 连接状态", async (lang, label) => {
    const f = await shade(lang, label);
    for (let i = 0; i < t.fgs.length; i++) { await capt(f, t.fgs[i][1]); await ncard(f, fgsCard(i)); }
    return f;
  }],
  channels: ["系统设置 · 通知渠道", async (lang, label) => {
    LK_ON = false;
    const f = newFrame(p2, `${PFX}Android · ${lang === "zh" ? "中文" : "English"} · ${label}`, 412, 915); f.fills = [solid(SH.bg)]; f.itemSpacing = 10; f.paddingLeft = f.paddingRight = 16;
    const sb = AL(f, "状态栏（系统）", "HORIZONTAL", { pad: [10, 8, 4, 8] }); fillW(sb); await TS(sb, t.time, "type-caption", SH.ink);
    const top = AL(f, "顶栏（系统）", "HORIZONTAL", { gap: 12, pad: [8, 0, 8, 0], cross: "CENTER" }); fillW(top); ic(top, "back", 24, SH.ink, 1.8); await TS(top, t.chTitle, "type-page-title", SH.ink);
    const ap = AL(f, "应用", "HORIZONTAL", { gap: 12, cross: "CENTER", pad: [4, 0, 8, 0] }); fillW(ap); appIcon(ap, 40); await TS(ap, "Puse", "type-card-title", SH.ink);
    const sw = (parent, on) => { const tr = box(parent, on ? "开关 · 开" : "开关 · 关", 52, 32, solid(on ? ACC : "#C9CCD1"), 16); tr.primaryAxisAlignItems = on ? "MAX" : "MIN"; tr.paddingLeft = tr.paddingRight = 4; const e = figma.createEllipse(); e.resize(24, 24); e.fills = [solid("#FFFFFF")]; tr.appendChild(e); };
    const grp = async (name, rows) => {
      if (name) await capt(f, name);
      const g = AL(f, "分组 · " + (name || t.allN), "VERTICAL", { fill: solid("#FFFFFF"), r: 20 }); fillW(g);
      for (const [s, on] of rows) { const r = AL(g, "行 · " + s, "HORIZONTAL", { pad: [16, 16, 16, 16], cross: "CENTER", gap: 12 }); fillW(r); const x = await TS(r, s, "type-body", SH.ink); x.layoutSizingHorizontal = "FILL"; sw(r, on); }
    };
    await grp(null, [[t.allN, true]]); await grp(t.gN, t.chs); await grp(t.gB, t.chsB); return f;
  }],
  badge: ["桌面角标 · 长按预览", async (lang, label) => {
    LK_ON = false;
    const f = newFrame(p2, `${PFX}Android · ${lang === "zh" ? "中文" : "English"} · ${label}`, 412, 915);
    f.fills = [{ type: "GRADIENT_LINEAR", gradientTransform: [[0, 1, 0], [-1, 0, 1]], gradientStops: [{ position: 0, color: { ...rgb("#C9D6F2"), a: 1 } }, { position: 1, color: { ...rgb("#F2E3D6"), a: 1 } }] }];
    f.paddingLeft = f.paddingRight = 28; f.paddingTop = 520; f.itemSpacing = 12;
    const menu = AL(f, "长按菜单（系统）", "VERTICAL", { fill: solid("#FFFFFF"), r: 20, pad: [6, 0, 6, 0] }); menu.counterAxisSizingMode = "FIXED"; menu.resize(240, 10); menu.primaryAxisSizingMode = "AUTO";
    for (const s of t.badgeMenu) { const r = AL(menu, s, "HORIZONTAL", { pad: [12, 16, 12, 16] }); fillW(r); await TS(r, s, "type-body", SH.ink); }
    const grid = AL(f, "图标行（系统）", "HORIZONTAL", { gap: 28 }); fillW(grid);
    for (const s of t.badgeApps) {
      const a = AL(grid, "应用 · " + s, "VERTICAL", { gap: 6, cross: "CENTER" });
      const wrap = figma.createFrame(); wrap.name = "图标"; wrap.resize(60, 60); wrap.fills = []; wrap.clipsContent = false; a.appendChild(wrap);
      if (s === "Puse") {
        const ib = appIcon(wrap, 60); ib.x = 0; ib.y = 0;
        const dt = box(wrap, "角标 · 3", 22, 22, solid("#E5484D"), 11); T(dt, "3", 12, "#FFFFFF", BD, { lh: 100 }); dt.x = 44; dt.y = -6;
      } else { const r = figma.createRectangle(); r.resize(60, 60); r.cornerRadius = 30; r.fills = [solid("#FFFFFF", 0.7)]; wrap.appendChild(r); }
      await TS(a, s, "type-caption", SH.ink, { center: true });
    }
    return f;
  }],
  land: ["点审批通知 · 审批卡高亮", (lang, label) => landing(true, lang, label, { hl: true })],
  handled: ["点审批通知 · 已经处理过", (lang, label) => landing(true, lang, label, { toast: t.handled })],
  prefill: ["点没发出去 · 输入框预填", (lang, label) => landing(true, lang, label, { prefill: t.typedPrefill })],
};
// ---------- 桌面：web 浏览器通知（只有标题 + 正文，无按钮；macOS 原生通知归 macos-native）----------
const WN = {
  zh: [["Puse", "明天早上有雨，出门前记得带伞。我把提醒放在 7:30 了。"], ["定时任务", "今天要处理的 3 件事：交水电费、回复房东、取快递。"], ["需要你批准：发邮件", "收件人：王老师\n主题：关于周四家长会的请假"], ["早报已更新", "新的 6 条内容"]],
  en: [["Puse", "Rain tomorrow morning, so take an umbrella. I set a reminder for 7:30."], ["Scheduled task", "3 things for today: pay the utility bill, reply to the landlord, pick up the parcel."], ["Needs your approval: Email", "Recipient: Ms. Wang\nSubject: Missing Thursday's parent meeting"], ["Morning edition is ready", "6 new posts"]],
};
async function webNotes(lang, label) {
  const f = await landing(false, lang, label, {});
  const st = AL(f, "浏览器系统通知（系统样式示意）", "VERTICAL", { gap: 10 });
  st.layoutPositioning = "ABSOLUTE"; st.counterAxisSizingMode = "FIXED"; st.resize(360, 10); st.primaryAxisSizingMode = "AUTO";
  for (const [ti, b] of WN[lang]) {
    const n = AL(st, "通知 · " + ti, "HORIZONTAL", { gap: 12, pad: [12, 14, 12, 14], fill: solid("#FFFFFF", 0.96), r: 16, stroke: "#E3E5E8" }); fillW(n);
    n.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.14 }, offset: { x: 0, y: 6 }, radius: 20, spread: 0, visible: true, blendMode: "NORMAL" }];
    appIcon(n, 32);
    const col = AL(n, "文字", "VERTICAL", { gap: 2 }); col.layoutSizingHorizontal = "FILL";
    await TS(col, ti, "type-card-title", INK, { fill: true }); await TS(col, b, "type-body", SEC, { fill: true, maxLines: 3 });
  }
  st.x = 1440 - 360 - 16; st.y = 16;
  return f;
}
const MAC = {
  notes: ["浏览器通知 · 四类", (lang, label) => webNotes(lang, label)],
  land: ["点审批通知 · 审批卡高亮", (lang, label) => landing(false, lang, label, { hl: true })],
  handled: ["点审批通知 · 已经处理过", (lang, label) => landing(false, lang, label, { toast: t.handled })],
  failed: ["点通知 · 没连上", (lang, label) => landing(false, lang, label, { toast: t.locateFailed })],
};
const SETS = {
  and: { zh: ["shade", "group", "side", "reply", "replied", "replyFail", "approval", "approving", "lock", "locked", "fgs", "channels", "badge", "land", "handled", "prefill"], en: ["shade", "reply", "replyFail", "approval", "lock", "channels", "land"] },
  mac: { zh: ["notes", "land", "handled", "failed"], en: ["notes", "land"] },
};
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const out = [], miss = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120, set = SETS[and ? "and" : "mac"], DEF = and ? AND : MAC;
  if (!srcFrame(pg, and, "zh")) miss.push(and ? "android-zh" : "mac-zh");
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = and ? "系统通知送达 · Android（规格 specs/notifications-delivery.md §3–§9；F06、F42）" : "系统通知送达 · 桌面 web 浏览器通知与落点（规格 specs/notifications-delivery.md §7、§9；macOS 原生通知见 macos-native）";
  label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const lang of ["zh", "en"]) {
    t = L[lang]; let x = left, rowH = 0;
    for (const k of set[lang]) {
      const [lb, fn] = DEF[k];
      const f = await fn(lang, lb); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push([f.id, f.name]);
    }
    y += rowH + 200;
  }
}
LK_ON = false;
return { styles: Object.keys(ST).length, nav: !!navComp, cloneMissing: miss, n: out.length, frames: out };
