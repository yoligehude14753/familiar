// 干什么：cards-approval 审批卡原型（规格 ~/Documents/pam-muse-ref/specs/cards-approval.md §3–§4，F25）：`2 Android` 412 宽、`1 macOS` 1440 宽各一组聊天画面；名字前缀 "cards-approval/"
// 怎么跑：sh cards-approval-run.sh cards-approval（拼 lib.js + chat-messages-lib.js + chat-messages-content.js + 本文件；幂等：先删两页上 "cards-approval/" 开头的顶层节点再建，不动其他帧）
// 需要：本地 text styles type-*；底栏组件集 61:62；桌面侧边栏组件 121:274；头像胶囊 78:223；A1 45:2、M1 20:2 取底色
const CA = "cards-approval/";
const AP_W = "#FFFFFF", AP_OK = "#1E8E3E", AP_LBL = 56;
Object.assign(PATH, {
  menu: "M4 7h16M4 12h16M4 17h16", more: "M5 12h.01M12 12h.01M19 12h.01", plus: "M12 5v14M5 12h14", up: "M12 19V5M6 11l6-6 6 6",
  cart: "M3 4h2l2.4 11h10.2L20 8H6.2M9 20a1 1 0 1 0 0-2a1 1 0 1 0 0 2M17 20a1 1 0 1 0 0-2a1 1 0 1 0 0 2",
  plane: "M21 3L10 14M21 3l-7 18-4-7-7-4z", ext: "M14 4h6v6M20 4l-9 9M18 14v6H4V6h6", chevD: "M6 9l6 6 6-6",
  check: "M5 12l5 5 9-10", x: "M7 7l10 10M17 7L7 17", clock: "M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18M12 7v5l3 2",
});
const ap0 = await figma.getNodeByIdAsync("1:2"); await ap0.loadAsync();
const ap1 = await figma.getNodeByIdAsync("1:3"); await ap1.loadAsync();
const apBarSet = await figma.getNodeByIdAsync("61:62");
const apBarOf = k => apBarSet && apBarSet.children && apBarSet.children.find(v => v.name === "选中=" + k);
const apNav = await figma.getNodeByIdAsync("121:274");
const apAvatar = await figma.getNodeByIdAsync("78:223");
const AP_BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const AP_BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));

// 文案（规格 §4 文案表；两端共用）
const AT = {
  zh: {
    tPay: m => `结账 · Puse 想在 ${m} 下单`, tEmail: r => `发邮件 · Puse 想给 ${r} 发一封邮件`, tText: r => `发短信 · Puse 想给 ${r} 发短信`,
    disclaimer: "批准前，请在商户网站上仔细核对订单详情和条款。",
    to: "收件人", via: "渠道", subject: "主题", body: "正文", att: "附件", items: "商品", total: "预计总价",
    chEmail: "邮件", chText: "短信", more: "展开", less: "收起", edit: "改写", done: "完成", revert: "恢复原文", edited: "已改写",
    deny: "拒绝", allow: "批准", sendEdited: "按改写后发送", working: "正在处理…", options: "更多选项", review: "核对订单 ↗",
    oTask: "只对这个任务允许", oSched: "对这个定时任务始终允许", oAlways: r => `始终允许发给 ${r}`, oDenySched: "对这个定时任务拒绝", oDenyAlways: r => `始终拒绝发给 ${r}`,
    pending: n => `${n} 项待批准`, denyAll: "全部拒绝", allowAll: "全部允许",
    fromSched: s => `来自定时任务「${s}」`,
    sAllowed: "已批准", sTask: "已批准 · 只对这个任务", sAlways: r => `已批准 · 始终允许发给 ${r}`, sSched: "已批准 · 这个定时任务以后不再询问", sPay: "已批准付款", asEdited: " · 按你改写的内容",
    sDenied: "已拒绝，没有发送", sDeniedPay: "已拒绝，没有下单", sDeniedAlways: r => `已拒绝 · 以后不再发给 ${r}`,
    sExpired: "已过期，没有发送。需要的话让 Puse 再试一次。", sExpiredPay: "已过期，没有下单。",
    failAll: "没能提交，请再试一次", failN: n => `有 ${n} 项没能提交，请再试一次`,
  },
  en: {
    tPay: m => `Checkout · Puse wants to place an order at ${m}`, tEmail: r => `Email · Puse wants to email ${r}`, tText: r => `Text · Puse wants to text ${r}`,
    disclaimer: "Verify the details and terms of your order on the merchant website carefully before approving.",
    to: "To", via: "Via", subject: "Subject", body: "Message", att: "Attachments", items: "Items", total: "Estimated total",
    chEmail: "Email", chText: "Text", more: "Show more", less: "Show less", edit: "Edit", done: "Done", revert: "Revert", edited: "Edited",
    deny: "Deny", allow: "Allow", sendEdited: "Send edited", working: "Working…", options: "More options", review: "Review order ↗",
    oTask: "Allow for this task", oSched: "Always allow for this scheduled task", oAlways: r => `Always allow for ${r}`, oDenySched: "Deny for this scheduled task", oDenyAlways: r => `Always deny for ${r}`,
    pending: n => `${n} pending`, denyAll: "Deny all", allowAll: "Allow all",
    fromSched: s => `From scheduled task "${s}"`,
    sAllowed: "Allowed", sTask: "Allowed for this task", sAlways: r => `Always allowed for ${r}`, sSched: "Allowed for this scheduled task", sPay: "Payment allowed", asEdited: " · as edited",
    sDenied: "Denied · not sent", sDeniedPay: "Denied · no order placed", sDeniedAlways: r => `Always denied for ${r}`,
    sExpired: "Expired · not sent. Ask Puse to try again if you still want it.", sExpiredPay: "Expired · no order placed.",
    failAll: "Couldn't submit. Try again.", failN: n => `${n} couldn't be submitted. Try again.`,
  },
};
// 示例内容（自定，不用 Meta 素材）
const AD = {
  zh: {
    mail: { kind: "send", ch: "email", to: "王老师", addr: "wang.li@school.edu.cn", subject: "关于周四家长会的请假",
      body: "王老师您好：\n周四晚上我出差回不来，家长会没法参加，很抱歉。会上发的材料方便的话请让小宇带回来，或者发到这个邮箱。\n如果有需要家长配合的事，您随时告诉我。\n谢谢！\n李明",
      edited: "王老师您好：\n周四晚上我出差，家长会请假一次。材料麻烦发到这个邮箱，谢谢！\n李明" },
    mail2: { kind: "send", ch: "email", to: "陈经理", addr: "chen@acme.cn", subject: "周报：第 44 周", body: "陈经理好，本周进度如下：接口联调完成，下周一开始灰度。风险一项：第三方支付回调偶发超时，已和对方约了周二排查。", att: "第44周周报.pdf · 文档" },
    sms: { kind: "send", ch: "text", to: "妈妈", addr: "138 0013 8000", body: "妈，明天杭州小雨转阴，12 到 18 度，出门带把伞，早上冷记得加件外套。", sched: "每周五给妈妈发天气" },
    pay: { kind: "pay", merchant: "hualiflower.cn", items: "白玫瑰 19 枝 · 周六上午送达", total: "¥268.00" },
  },
  en: {
    mail: { kind: "send", ch: "email", to: "Ms. Wang", addr: "wang.li@school.edu.cn", subject: "Missing Thursday's parent meeting",
      body: "Hi Ms. Wang,\nI'm away on a work trip Thursday evening, so I can't make the parent meeting. Sorry about that. Could Leo bring home any handouts, or could you email them to me?\nIf there's anything you need from us, just let me know.\nThanks,\nMing Li",
      edited: "Hi Ms. Wang,\nI'm traveling Thursday and will miss the parent meeting. Could you email me the handouts? Thanks!\nMing Li" },
    mail2: { kind: "send", ch: "email", to: "Mr. Chen", addr: "chen@acme.cn", subject: "Weekly update: week 44", body: "Hi Mr. Chen, this week we finished API integration and start the staged rollout Monday. One risk: the payment callback times out now and then. We're debugging it with the vendor on Tuesday.", att: "Week 44 update.pdf · Document" },
    sms: { kind: "send", ch: "text", to: "Mom", addr: "138 0013 8000", body: "Mom, light rain in Hangzhou tomorrow, 12 to 18°C. Take an umbrella and a jacket for the morning.", sched: "Friday weather for Mom" },
    pay: { kind: "pay", merchant: "hualiflower.cn", items: "19 white roses · Sat morning delivery", total: "¥268.00" },
  },
};
let apL = "zh"; const at = () => AT[apL], ad = () => AD[apL];
// ---------- 审批卡部件（CA-05/07/09/11/12/15/16/18：白卡、圆角 24、轻阴影；线性单色图标无色块；文字居左，只有预计总价右对齐）----------
const AP_SHADOW = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.08 }, offset: { x: 0, y: 2 }, radius: 12, spread: 0, visible: true, blendMode: "NORMAL" }];
function apShell(parent, name, W) {
  const c = AL(parent, name, "VERTICAL", { fill: solid(AP_W), pad: [16, 16, 16, 16], gap: 12, r: 24 });
  c.effects = AP_SHADOW; c.counterAxisSizingMode = "FIXED"; c.resize(W, 10); c.primaryAxisSizingMode = "AUTO";
  return c;
}
async function apHead(c, icon, title, src) {
  const h = AL(c, "标题行", "HORIZONTAL", { gap: 10 }); fillW(h);
  const w = AL(h, "图标", "VERTICAL", { pad: [1, 0, 0, 0] }); ic(w, icon, 24, INK, 1.7);
  const tx = AL(h, "文字", "VERTICAL", { gap: 2 }); tx.layoutSizingHorizontal = "FILL";
  await TS(tx, title, "type-card-title", INK, { fill: true });
  if (src) await TS(tx, src, "type-caption", TER, { fill: true });
}
// 字段行：标签列宽 56（灰 type-caption），值 type-body；addr 为值后面的灰字
async function apField(c, label, value, o = {}) {
  const r = AL(c, "字段 · " + label, "HORIZONTAL", { gap: 8 }); fillW(r);
  const lw = AL(r, "标签", "VERTICAL", { pad: [2, 0, 0, 0] }); lw.counterAxisSizingMode = "FIXED"; lw.resize(AP_LBL, 10); lw.primaryAxisSizingMode = "AUTO";
  await TS(lw, label, "type-caption", TER, { fill: true });
  const vw = AL(r, "值", "VERTICAL", { gap: 4 }); vw.layoutSizingHorizontal = "FILL";
  const s = o.addr ? `${value}  ${o.addr}` : value;
  const t = await TS(vw, s, "type-body", INK, { fill: true, maxLines: o.maxLines });
  if (o.addr) t.setRangeFills(value.length + 2, s.length, [solid(TER)]);
  return vw;
}
// 正文：默认折叠 4 行 +「展开」；edit 时变成输入框 + 恢复原文 / 完成
async function apBody(c, k, o) {
  if (o.st === "edit") {
    const r = AL(c, "字段 · 正文（改写中）", "VERTICAL", { gap: 8 }); fillW(r);
    const lr = AL(r, "标签", "HORIZONTAL", { gap: 6 }); await TS(lr, at().body, "type-caption", TER); await TS(lr, "· " + at().edited, "type-caption", ACC);
    const box2 = AL(r, "输入框", "VERTICAL", { pad: [10, 12, 10, 12], fill: solid(AP_W), r: 12, stroke: ACC }); fillW(box2);
    await TS(box2, k.edited, "type-body", INK, { fill: true });
    const br = AL(r, "改写操作", "HORIZONTAL", { gap: 16 }); await TS(br, at().revert, "type-body", SEC); await TS(br, at().done, "type-body", ACC);
    return;
  }
  const decided = !!o.status;
  const vw = await apField(c, at().body, o.useEdited ? k.edited : k.body, { maxLines: decided ? 2 : (o.expanded ? undefined : 4) });
  if (!decided && k.body.length > 60) {
    const row = AL(vw, "展开 / 收起", "HORIZONTAL", { gap: 12 });
    await TS(row, o.expanded ? at().less : at().more, "type-body", ACC);
    if (!o.noEdit) await TS(row, at().edit, "type-body", ACC);
  }
}
// 付款：免责句、页面截图（右下角叠「核对订单 ↗」）、预计总价（右对齐、加粗）
async function apShot(c, W) {
  const s = AL(c, "页面截图（点开看大图）", "VERTICAL", { pad: [14, 14, 14, 14], gap: 8, fill: solid("#F2F3F5"), r: 14 });
  s.counterAxisSizingMode = "FIXED"; s.resize(W - 32, 10); s.primaryAxisSizingMode = "AUTO";
  const bar2 = (w, h, col = "#DCDEE2") => { const r = figma.createRectangle(); r.name = "页面块"; r.resize(w, h); r.cornerRadius = 4; r.fills = [solid(col)]; s.appendChild(r); return r; };
  bar2(120, 10); const hero = AL(s, "商品图", "HORIZONTAL", { gap: 10 });
  const img = figma.createRectangle(); img.name = "商品图"; img.resize(72, 72); img.cornerRadius = 8; img.fills = [solid("#E8D3E6")]; hero.appendChild(img);
  const col = AL(hero, "商品信息", "VERTICAL", { gap: 6 });
  for (const w of [140, 96, 60]) { const r = figma.createRectangle(); r.name = "文字块"; r.resize(w, 9); r.cornerRadius = 4; r.fills = [solid("#DCDEE2")]; col.appendChild(r); }
  bar2(W - 60, 9); bar2(W - 120, 9); bar2(W - 60, 30, "#D3D6DB");
  const pill = AL(s, at().review, "HORIZONTAL", { pad: [6, 12, 6, 12], fill: solid(AP_W), r: 16, cross: "CENTER" });
  pill.effects = AP_SHADOW; await TS(pill, at().review, "type-caption", INK);
  pill.layoutPositioning = "ABSOLUTE"; pill.x = s.width - pill.width - 10; pill.y = s.height - pill.height - 10;
}
async function apTotal(c, k) {
  const r = AL(c, "预计总价", "HORIZONTAL", { cross: "CENTER" }); fillW(r);
  await TS(r, at().total, "type-body", SEC); spacer(r);
  const t = await TS(r, k.total, "type-card-title", INK, { align: "RIGHT" }); t.fontName = BD;
}
// 按钮：拒绝（灰）/ 批准（主色）等宽；busy 时两键置灰、主键显示「正在处理…」
async function apButtons(c, o) {
  const r = AL(c, "按钮", "HORIZONTAL", { gap: 10 }); fillW(r);
  const mk = async (s, primary) => {
    const b = AL(r, (primary ? "批准 · " : "拒绝 · ") + s, "HORIZONTAL", { fill: primary ? grad() : solid("#000000", 0.06), r: 22, align: "CENTER", cross: "CENTER" });
    b.layoutSizingHorizontal = "FILL"; b.layoutSizingVertical = "FIXED"; b.resize(b.width, 44);
    const t = await TS(b, s, "type-body", primary ? AP_W : INK, { align: "CENTER" }); t.fontName = MD;
    if (o.busy) b.opacity = 0.5;
  };
  await mk(at().deny, false);
  await mk(o.busy ? at().working : o.st === "edit" ? at().sendEdited : at().allow, true);
  if (o.options) {
    const m = AL(c, "更多选项", "HORIZONTAL", { gap: 4, cross: "CENTER" }); await TS(m, at().options, "type-body", SEC); ic(m, "chevD", 16, SEC, 1.8);
    if (o.busy) m.opacity = 0.5;
  }
}
// 决定后：按钮区换成一行状态（图标 + 灰字，居左）
async function apStatus(c, s, kind) {
  const r = AL(c, "状态行", "HORIZONTAL", { gap: 6, cross: "CENTER" }); fillW(r);
  ic(r, kind === "ok" ? "check" : kind === "exp" ? "clock" : "x", 16, kind === "ok" ? AP_OK : TER, 2);
  await TS(r, s, "type-body", SEC, { fill: true });
}
// o: { st: pending|busy|edit, expanded, status, sk: ok|deny|exp, useEdited }
async function apCard(parent, k, W, o = {}) {
  const A = at(), pay = k.kind === "pay";
  const nm = o.status ? "已决定 · " + o.status : { pending: "待批准", busy: "处理中", edit: "改写中" }[o.st || "pending"];
  const c = apShell(parent, `审批卡 · ${pay ? "付款" : "对外发送"} · ${nm}`, W);
  const title = pay ? A.tPay(k.merchant) : k.ch === "email" ? A.tEmail(k.to) : A.tText(k.to);
  await apHead(c, pay ? "cart" : "plane", title, k.sched ? A.fromSched(k.sched) : null);
  if (pay) {
    if (!o.status) await TS(c, A.disclaimer, "type-caption", TER, { fill: true });
    if (!o.status) await apShot(c, W); else await apField(c, A.items, k.items, { maxLines: 1 });
    await apTotal(c, k);
  } else {
    const f = AL(c, "字段", "VERTICAL", { gap: 8 }); fillW(f);
    await apField(f, A.to, k.to, { addr: k.addr });
    await apField(f, A.via, k.ch === "email" ? A.chEmail : A.chText);
    if (k.subject) await apField(f, A.subject, k.subject);
    await apBody(f, k, o);
    if (k.att) await apField(f, A.att, k.att);
  }
  if (o.status) await apStatus(c, o.status, o.sk);
  else await apButtons(c, { busy: o.st === "busy", st: o.st, options: !pay });
  return c;
}
// 更多选项菜单（web Menu / Android DropdownMenu）：允许在上、拒绝在下、中间分隔线；始终拒绝用 destructive 红
async function apMenu(parent, k, src) {
  const A = at();
  const m = AL(parent, "更多选项菜单 · " + (src === "sched" ? "定时任务来源" : "聊天来源"), "VERTICAL", { pad: [6, 0, 6, 0], fill: solid(AP_W), r: 16 });
  m.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.16 }, offset: { x: 0, y: 8 }, radius: 24, spread: 0, visible: true, blendMode: "NORMAL" }];
  m.counterAxisSizingMode = "FIXED"; m.resize(280, 10); m.primaryAxisSizingMode = "AUTO";
  const allow = src === "sched" ? [A.oSched, A.oAlways(k.to)] : [A.oTask, A.oAlways(k.to)];
  const deny = src === "sched" ? [A.oDenySched, A.oDenyAlways(k.to)] : [A.oDenyAlways(k.to)];
  const item = async (s, red) => { const r = AL(m, "选项 · " + s, "HORIZONTAL", { pad: [10, 16, 10, 16] }); fillW(r); await TS(r, s, "type-body", red ? RED : INK, { fill: true }); };
  for (const s of allow) await item(s, false);
  const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid("#000000", 0.08)]; m.appendChild(d); d.layoutSizingHorizontal = "FILL";
  for (const s of deny) await item(s, /始终|Always/.test(s));
  return m;
}
// 批量行：≥2 张待批发送卡时在第一张上方；付款不参与
async function apBatch(parent, n, W) {
  const r = AL(parent, "批量行", "HORIZONTAL", { pad: [0, 4, 0, 4], gap: 16, cross: "CENTER" }); r.counterAxisSizingMode = "AUTO"; r.primaryAxisSizingMode = "FIXED"; r.resize(W, 10);
  const t = await TS(r, at().pending(n), "type-body", SEC); t.layoutSizingHorizontal = "FILL";
  await TS(r, at().denyAll, "type-body", SEC); const a = await TS(r, at().allowAll, "type-body", ACC); a.fontName = MD;
}
async function apToast(parent, s) {
  const t = AL(parent, "提示条 · " + s, "HORIZONTAL", { pad: [8, 16, 8, 16], fill: solid(RED), r: 18, cross: "CENTER" });
  await TS(t, s, "type-body", AP_W); return t;
}
// ---------- 消息流：卡紧跟发起它的那条 Puse 回复（CA-04）----------
// 条目：{t:"time",s} {t:"a",c} {t:"u",c} {t:"card",k,o} {t:"batch",n} {t:"menu",k,src} {t:"toast",s}
const apWho = it => it.t === "u" ? "user" : it.t === "a" ? "agent" : null;
async function apThread(col, items, maxW, cardW) {
  for (let i = 0; i < items.length; i++) {
    const a = apWho(items[i]); if (!a) continue;
    const pa = i > 0 ? apWho(items[i - 1]) : null, na = i < items.length - 1 ? apWho(items[i + 1]) : null;
    items[i].pos = pa === a ? (na === a ? "中" : "末") : (na === a ? "首" : "单");
  }
  let prev = null;
  for (const it of items) {
    if (it.t === "time") { await timeSep(col, it.s); prev = it; continue; }
    const a = apWho(it), mt = !prev ? 0 : prev.t === "time" ? 4 : (a && a === apWho(prev)) ? 4 : it.t === "menu" ? 4 : (prev.t === "a" || prev.t === "batch") ? 8 : 12;
    const row = AL(col, "行", "HORIZONTAL", { pad: [mt, 0, 0, 0], align: a === "user" ? "MAX" : "MIN" }); fillW(row);
    if (a) { row.name = a === "agent" ? "行 · Puse" : "行 · 用户"; await bubble(row, a, it.pos, it.c, { maxW }); }
    else if (it.t === "card") { row.name = "行 · 审批卡"; await apCard(row, it.k, cardW, it.o || {}); }
    else if (it.t === "batch") { row.name = "行 · 批量"; await apBatch(row, it.n, cardW); }
    else if (it.t === "menu") { row.name = "行 · 更多选项菜单（浮在卡上，贴「更多选项」下方）"; row.paddingLeft = 16; await apMenu(row, it.k, it.src); }
    else if (it.t === "toast") { row.name = "行 · 提示"; row.primaryAxisAlignItems = "CENTER"; await apToast(row, it.s); }
    prev = it;
  }
}
// 场景（示例对话自定）
function apScenes(L) {
  const d = AD[L], A = AT[L], zh = L === "zh";
  return {
    send: { label: zh ? "对外发送 · 邮件待批准" : "Send · email pending", items: [
      { t: "time", s: zh ? "今天 21:05" : "Today 9:05 PM" }, { t: "u", c: zh ? "帮我给王老师写封邮件，周四家长会请个假，让她把材料发我" : "Email Ms. Wang that I'll miss Thursday's parent meeting and ask her to send the handouts" },
      { t: "a", c: zh ? "写好了，你看一下，没问题就发。" : "Here's a draft. Take a look and I'll send it." }, { t: "card", k: d.mail }] },
    pay: { label: zh ? "付款 · 结账待批准" : "Payment · checkout pending", items: [
      { t: "time", s: zh ? "周五 19:40" : "Fri 7:40 PM" }, { t: "u", c: zh ? "周六上午给我妈订一束白玫瑰，300 以内" : "Order white roses for my mom, Saturday morning, under ¥300" },
      { t: "a", c: zh ? "花礼网有 19 枝白玫瑰，周六上午能送到，到结账这一步了。" : "Hualiflower has 19 white roses with Saturday morning delivery. I'm at checkout." }, { t: "card", k: d.pay }] },
    batch: { label: zh ? "全部允许 / 全部拒绝 · 2 项待批准" : "Allow all / Deny all · 2 pending", items: [
      { t: "time", s: zh ? "周五 17:30" : "Fri 5:30 PM" }, { t: "u", c: zh ? "把周报发给陈经理，再给妈妈发下明天天气" : "Send the weekly update to Mr. Chen, and text Mom tomorrow's weather" },
      { t: "a", c: zh ? "两条都准备好了。" : "Both are ready." }, { t: "batch", n: 2 }, { t: "card", k: d.mail2 }, { t: "card", k: { ...d.sms, sched: null } }] },
    menu: { label: zh ? "更多选项 · 聊天来源" : "More options · from chat", items: [
      { t: "time", s: zh ? "今天 21:05" : "Today 9:05 PM" },
      { t: "a", c: zh ? "写好了，你看一下，没问题就发。" : "Here's a draft. Take a look and I'll send it." }, { t: "card", k: d.mail, o: { expanded: true } }, { t: "menu", k: d.mail, src: "chat" }] },
    sched: { label: zh ? "定时任务来源 · 更多选项" : "From a scheduled task · More options", items: [
      { t: "time", s: zh ? "周四 20:00" : "Thu 8:00 PM" },
      { t: "a", c: zh ? "到点给妈妈发明天的天气了。" : "Time to text Mom tomorrow's weather." }, { t: "card", k: d.sms }, { t: "menu", k: d.sms, src: "sched" }] },
    edit: { label: zh ? "改写正文 · 按改写后发送" : "Edit message · Send edited", items: [
      { t: "a", c: zh ? "写好了，你看一下，没问题就发。" : "Here's a draft. Take a look and I'll send it." }, { t: "card", k: d.mail, o: { st: "edit" } }] },
    decided: { label: zh ? "决定之后 · 已批准 / 已拒绝" : "After deciding · allowed / denied", items: [
      { t: "time", s: zh ? "周五 17:30" : "Fri 5:30 PM" },
      { t: "a", c: zh ? "两条都准备好了。" : "Both are ready." },
      { t: "card", k: d.mail2, o: { status: A.sTask, sk: "ok" } }, { t: "card", k: { ...d.sms, sched: null }, o: { status: A.sDeniedAlways(d.sms.to), sk: "deny" } },
      { t: "time", s: zh ? "19:42" : "7:42 PM" },
      { t: "card", k: d.pay, o: { status: A.sPay, sk: "ok" } }, { t: "a", c: zh ? "下单了，周六上午送到。" : "Ordered. It arrives Saturday morning." }] },
    decided2: { label: zh ? "决定之后 · 按改写批准 / 常设允许 / 拒绝付款" : "After deciding · as edited / always / payment denied", items: [
      { t: "card", k: d.mail, o: { status: A.sAllowed + A.asEdited, sk: "ok", useEdited: true } },
      { t: "card", k: d.sms, o: { status: A.sSched, sk: "ok" } },
      { t: "card", k: d.pay, o: { status: A.sDeniedPay, sk: "deny" } }] },
    expired: { label: zh ? "审批超时 · 已过期" : "Approval timed out · expired", items: [
      { t: "time", s: zh ? "昨天 21:05" : "Yesterday 9:05 PM" },
      { t: "a", c: zh ? "写好了，你看一下，没问题就发。" : "Here's a draft. Take a look and I'll send it." }, { t: "card", k: d.mail, o: { status: A.sExpired, sk: "exp" } },
      { t: "time", s: zh ? "昨天 19:40" : "Yesterday 7:40 PM" },
      { t: "card", k: d.pay, o: { status: A.sExpiredPay, sk: "exp" } }] },
    busy: { label: zh ? "批准处理中" : "Working", items: [
      { t: "a", c: zh ? "写好了，你看一下，没问题就发。" : "Here's a draft. Take a look and I'll send it." }, { t: "card", k: d.mail, o: { st: "busy" } }] },
    partial: { label: zh ? "全部允许后有 1 项没能提交" : "Allow all · 1 couldn't be submitted", items: [
      { t: "a", c: zh ? "两条都准备好了。" : "Both are ready." }, { t: "card", k: d.mail2, o: { status: A.sAllowed, sk: "ok" } }, { t: "card", k: { ...d.sms, sched: null } }, { t: "toast", s: A.failN(1) }] },
  };
}
// ---------- 画面 ----------
function apCircle(parent, name, k) { const b = box(parent, name, 44, 44, solid(AP_W), 22); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, k, 20, INK, k === "more" ? 2.8 : 1.8); return b; }
async function apAv(parent) {
  if (!apAvatar) { await TS(parent, "Puse", "type-card-title"); return; }
  const a = apAvatar.clone(); parent.appendChild(a);
  for (const x of a.findAll(n => n.type === "TEXT" && /Muse/.test(n.characters))) { await figma.loadFontAsync(x.fontName); x.characters = x.characters.replace(/Muse/g, "Puse"); }
}
async function apComposer(parent, padX) {
  const w = AL(parent, "输入栏（归 chat-composer）", "HORIZONTAL", { pad: [8, padX, 8, padX] }); fillW(w);
  const c = AL(w, "输入框", "HORIZONTAL", { pad: [6, 6, 6, 6], gap: 8, fill: solid(AP_W), r: 24, stroke: "#E3E5E8", cross: "CENTER" }); c.layoutSizingHorizontal = "FILL";
  const p = box(c, "添加", 36, 36, null, 18); ic(p, "plus", 20, SEC);
  const t = await TS(c, LBL.ph, "type-body", TER); t.layoutSizingHorizontal = "FILL";
  const s = box(c, "发送", 36, 36, solid("#000000", 0.08), 18); ic(s, "up", 18, TER, 2);
}
async function apScreen(and, L, key) {
  apL = L; LBL = TXT[L];
  const scn = apScenes(L)[key];
  const pg = and ? ap1 : ap0, W = and ? 412 : 1440, H = and ? 915 : 900;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${CA}${and ? "Android" : "桌面"} · ${L === "zh" ? "中文" : "English"} · ${scn.label}`;
  f.fills = and ? AP_BG_AND : AP_BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f;
  if (!and) {
    const nav = apNav ? apNav.createInstance() : AL(f, "侧边栏", "VERTICAL"); if (apNav) f.appendChild(nav);
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [16, 32, 20, 32], gap: 8 }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
    const top = AL(col, "顶部", "HORIZONTAL", { cross: "CENTER", gap: 10 }); await apAv(top);
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "21:06", "type-caption", INK);
    const t = AL(f, "顶部栏", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER", gap: 10 }); fillW(t);
    apCircle(t, "菜单", "menu"); spacer(t); await apAv(t); spacer(t); apCircle(t, "更多", "more");
  }
  const sc = AL(col, "消息列表", "VERTICAL", { pad: [8, and ? 16 : 0, 12, and ? 16 : 0], align: "MAX" });
  sc.clipsContent = true;
  if (and) fillW(sc); else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); }
  sc.layoutSizingVertical = "FILL";
  const list = AL(sc, "消息", "VERTICAL"); fillW(list);
  await apThread(list, scn.items.map(x => ({ ...x })), and ? 334 : 600, and ? 364 : 520);
  if (and) await apComposer(f, 12);
  else { const w = AL(col, "输入栏 760", "VERTICAL"); w.counterAxisSizingMode = "FIXED"; w.resize(760, 10); w.primaryAxisSizingMode = "AUTO"; await apComposer(w, 0); }
  const b0 = and && apBarOf("聊天");
  if (b0) { const b = b0.createInstance(); f.appendChild(b); fillW(b); }
  return f;
}
// 幂等：删两页上本项的顶层节点
for (const pg of [ap0, ap1]) for (const n of [...pg.children]) if (n.name.startsWith(CA)) n.remove();
const AP_ZH = ["send", "pay", "batch", "menu", "sched", "edit", "busy", "decided", "decided2", "partial", "expired"];
const AP_EN = ["send", "pay", "batch", "menu", "decided", "expired"];
const apOut = [];
for (const and of [true, false]) {
  const pg = and ? ap1 : ap0, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "审批卡（规格 specs/cards-approval.md §3–§4；F25）"; label.name = CA + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [L, keys] of [["zh", AP_ZH], ["en", AP_EN]]) {
    let x = left, rowH = 0;
    for (const k of keys) {
      const f = await apScreen(and, L, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      apOut.push({ id: f.id, name: f.name });
    }
    y += rowH + 200;
  }
}
return { bar: !!apBarSet, nav: !!apNav, avatar: !!apAvatar, styles: Object.keys(ST).length, n: apOut.length, frames: apOut };
