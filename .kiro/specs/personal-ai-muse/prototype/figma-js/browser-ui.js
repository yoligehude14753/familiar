// 干什么：browser-ui 云电脑浏览器原型（规格 specs/browser-ui.md BU-01–BU-21、§3 文案）：`2 Android` 412 宽、`1 macOS` 1440 宽各一组状态帧，名字前缀 "browser-ui/"
// 怎么跑：sh browser-ui-run.sh（拼 lib.js + 本文件后经 codex figma MCP 执行；幂等：先删两页上 "browser-ui/" 开头的顶层节点再建，不动 M3/A9 等旧帧）
// 需要：lib.js；本地 text styles type-*；底栏组件集 61:62（选中=聊天）；桌面侧边栏组件 121:274；头像 78:223；A1 45:2、M1 20:2 取底色
const PFX = "browser-ui/";
const SEC = "#5B5E62", TER = "#8E9196", LINE = "#EAEAEA", RED = "#D9343A", BLUE = "#0860F0", CARD = "#E9EAEB", SOFT = "#E3EEFF", WASH = "#F1F2F4";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = o.align ?? "LEFT";
  return t;
}
const PATH = {
  back: "M15 18l-6-6 6-6", chev: "M9 6l6 6-6 6", more: "M5 12h.01M12 12h.01M19 12h.01", menu: "M5 9h14M5 15h14", plus: "M12 5v14M5 12h14",
  globe: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM3 12h18M12 3c2.5 2.6 3.8 5.6 3.8 9s-1.3 6.4-3.8 9c-2.5-2.6-3.8-5.6-3.8-9S9.5 5.6 12 3Z",
  send: "M12 19V5M5 12l7-7 7 7", kbd: "M3 7h18v10H3zM7 11h.01M11 11h.01M15 11h.01M8 14h8",
};
function ic(parent, k, size = 24, color = TER, sw = 1.6) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"><path d="${PATH[k]}"/></svg>`, "图标/" + k);
}
// 文案（§3，与 web i18n/en.ts、Android strings_browser.xml 一致）。示例数据为自定内容
const L = {
  zh: {
    kind: "浏览器", stop: "停止任务", open: "打开浏览器", take: "接管", back: "交还给 Puse", close: "关闭浏览器", remove: "从列表移除", nw: "新浏览器", more: "更多", kbd: "键盘",
    st: { working: "进行中", waiting: "等你处理", paused: "已暂停", completed: "已完成", failed: "失败", stopped: "已停止" },
    act: { working: "正在选择座位…", waiting: "等你接管：需要登录订餐网站", paused: "正在选择座位…", completed: "已订好周六 19:00 两位靠窗", stopped: "正在选择座位…" },
    title: "订周六晚餐 · 两位靠窗", domain: "tablefor2.cn",
    ctl: "你在控制，Puse 已暂停", connecting: "正在连接…", disc: "连接已断开", reconnect: "重新连接", noLive: "暂时看不到实时画面，先显示截图", ended: "任务已结束，这是最后的画面",
    toastStop: "已停止任务", toastTake: "你在控制这个浏览器",
    emptyT: "现在没有在用的浏览器。", emptyB: "我用浏览器替你办事时，会显示在这里。",
    bOne: a => `浏览器 · ${a}`, bNeed: "浏览器需要你处理", input: "问点什么",
    chat: [["user", "帮我订周六晚上 7 点两位的餐厅，要靠窗"], ["agent", "好，我去订餐网站看看周六 19:00 还有没有靠窗的两人位。"]],
    chatDone: "订好了：周六 11 月 1 日 19:00，两位，靠窗 12 号桌。确认短信会发到你的手机。",
    older: [["user", "这周还有什么要办的？"], ["agent", "周五交物业费，周日下午三点约了牙医。"], ["user", "牙医那个提前一天提醒我"], ["agent", "好，周六下午三点提醒你。"]],
    rows: [["订周六晚餐 · 两位靠窗", "正在选择座位…", "tablefor2.cn · 进行中", 1, "agent"], ["查东京往返机票", "等你接管：需要登录航司账号", "skyfare.cn · 等你处理", 1, "agent"], ["我的浏览器", "新浪新闻首页", "news.sina.com.cn", 1, "user"], ["比较三款空气净化器", "正在对比滤网价格…", "jd.com · 已停止", 0, "agent"]],
    page: { h: "周六 11月1日 · 19:00 · 2 位", sub: "选择座位", btn: "下一步", login: "登录后继续预订", user: "手机号", pwd: "验证码" },
  },
  en: {
    kind: "Browser", stop: "Stop task", open: "Open browser", take: "Take over", back: "Hand back to Puse", close: "Close browser", remove: "Remove from list", nw: "New browser", more: "More", kbd: "Keyboard",
    st: { working: "Working", waiting: "Waiting for you", paused: "Paused", completed: "Completed", failed: "Failed", stopped: "Stopped" },
    act: { working: "Selecting seats…", waiting: "Needs you: sign in to the booking site", paused: "Selecting seats…", completed: "Booked a window table for 2, Sat 7:00 PM", stopped: "Selecting seats…" },
    title: "Saturday dinner · window table for 2", domain: "tablefor2.com",
    ctl: "You're in control. Puse is paused.", connecting: "Connecting…", disc: "Disconnected", reconnect: "Reconnect", noLive: "Live view unavailable, showing screenshots", ended: "This task has ended. This is the last screen.",
    toastStop: "Task stopped", toastTake: "You're now controlling this browser",
    emptyT: "No browser in use right now.", emptyB: "When I use a browser for you, it shows up here.",
    bOne: a => `Browser · ${a}`, bNeed: "The browser needs you", input: "Ask anything",
    chat: [["user", "Book a table for two this Saturday at 7 PM, by the window"], ["agent", "Sure. I'll check the booking site for a window table for two at 7:00 PM Saturday."]],
    chatDone: "Done: Saturday, Nov 1, 7:00 PM, table 12 by the window for two. A confirmation text is on its way to your phone.",
    older: [["user", "Anything else on this week?"], ["agent", "The building fee is due Friday, and you have the dentist Sunday at 3 PM."], ["user", "Remind me about the dentist a day ahead"], ["agent", "Sure, I'll remind you Saturday at 3 PM."]],
    rows: [["Saturday dinner · window table for 2", "Selecting seats…", "tablefor2.com · Working", 1, "agent"], ["Round-trip fares to Tokyo", "Needs you: sign in to the airline", "skyfare.com · Waiting for you", 1, "agent"], ["My browser", "BBC News home", "news.bbc.co.uk", 1, "user"], ["Compare three air purifiers", "Comparing filter prices…", "amazon.com · Stopped", 0, "agent"]],
    page: { h: "Sat, Nov 1 · 7:00 PM · 2 guests", sub: "Choose a seat", btn: "Next", login: "Sign in to finish booking", user: "Phone number", pwd: "Code" },
  },
};
L.zh.bMany = n => `${n} 个浏览器任务进行中`; L.en.bMany = n => `${n} browser tasks running`;
// ---------- 网页示意（缩略图、卡片预览、查看器画面共用；16:10，非真实站点素材）----------
// kind: seats（选座）| login（登录）；w < 120 时只画色块
function mockPage(parent, lang, w, kind = "seats") {
  const p = L[lang].page, h = Math.round(w * 0.625), s = w / 320, tiny = w < 120;
  const f = figma.createFrame(); f.name = "网页示意 · " + (kind === "login" ? "登录" : "选座"); f.resize(w, h); f.fills = [solid("#FFFFFF")]; f.clipsContent = true; parent.appendChild(f);
  const rect = (x, y, rw, rh, c, r = 3) => { const n = figma.createRectangle(); n.resize(Math.max(1, rw), Math.max(1, rh)); n.x = x; n.y = y; n.fills = [solid(c)]; n.cornerRadius = r * s; f.appendChild(n); return n; };
  const txt = (str, x, y, size, color, fnt = R) => { const t = figma.createText(); f.appendChild(t); t.fontName = fnt; t.fontSize = size; t.characters = str; t.fills = [solid(color)]; t.x = x; t.y = y; return t; };
  rect(0, 0, w, 22 * s, WASH, 0);
  rect(8 * s, 5 * s, w - 16 * s, 12 * s, "#FFFFFF", 6);
  if (!tiny) txt(L[lang].domain, 14 * s, 6.5 * s, 7 * s, TER);
  if (kind === "login") {
    if (tiny) { rect(w * 0.25, h * 0.42, w * 0.5, 4 * s, "#D5D7DB"); rect(w * 0.25, h * 0.56, w * 0.5, 4 * s, "#D5D7DB"); rect(w * 0.25, h * 0.72, w * 0.5, 6 * s, BLUE); return f; }
    txt(p.login, w * 0.25, 44 * s, 11 * s, INK, BD);
    for (const [i, lab] of [[0, p.user], [1, p.pwd]]) { const b = rect(w * 0.25, (68 + i * 26) * s, w * 0.5, 20 * s, "#FFFFFF", 5); b.strokes = [solid("#D5D7DB")]; b.strokeWeight = Math.max(0.5, s); txt(lab, w * 0.25 + 6 * s, (73 + i * 26) * s, 7.5 * s, TER); }
    rect(w * 0.25, 124 * s, w * 0.5, 20 * s, BLUE, 10);
    return f;
  }
  if (!tiny) { txt(p.h, 16 * s, 32 * s, 11 * s, INK, BD); txt(p.sub, 16 * s, 50 * s, 8 * s, SEC); }
  else rect(10 * s, 34 * s, w * 0.5, 8 * s, "#C9CBD0");
  const cols = 10, rows = 4, gx = 16 * s, gy = 66 * s, cw = (w - 32 * s - (cols - 1) * 6 * s) / cols;
  for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) {
    const pick = r === 1 && (c === 0 || c === 1), taken = (r * 7 + c * 3) % 5 === 0;
    rect(gx + c * (cw + 6 * s), gy + r * (14 * s), cw, 10 * s, pick ? BLUE : taken ? "#D5D7DB" : "#EEF1F5", 2);
  }
  if (!tiny) { rect(w - 80 * s, h - 30 * s, 64 * s, 20 * s, INK, 10); txt(p.btn, w - 62 * s, h - 25.5 * s, 8 * s, "#FFFFFF", MD); }
  return f;
}
// ---------- 部件 ----------
// 胶囊按钮：primary | secondary | danger | soft（Android 卡底部胶囊，等宽、文字居中）
async function pill(parent, label, kind, o = {}) {
  const fill = kind === "primary" ? solid(INK) : kind === "danger" ? solid(RED) : kind === "soft" ? solid("#DCDDDF") : solid("#FFFFFF");
  const b = AL(parent, "按钮 · " + label, "HORIZONTAL", { gap: 6, pad: o.pad ?? [7, 14, 7, 14], fill, r: 20, cross: "CENTER", align: kind === "soft" ? "CENTER" : "MIN", stroke: kind === "secondary" ? "#DADCE0" : null });
  const col = kind === "primary" || kind === "danger" ? "#FFFFFF" : INK;
  if (o.icon) ic(b, o.icon, 16, col, 1.8);
  await TS(b, label, "type-body", col, { align: kind === "soft" ? "CENTER" : "LEFT" });
  if (o.fill) { fillW(b); b.paddingTop = b.paddingBottom = 10; }
  return b;
}
async function iconBtn(parent, name, k, d = 36, sw = 1.8) { const b = box(parent, name, d, d, null, d / 2); ic(b, k, 20, INK, k === "more" ? 2.8 : sw); return b; }
const SHADOW = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.12 }, offset: { x: 0, y: 4 }, radius: 16, spread: 0, visible: true, blendMode: "NORMAL" }];
// 卡片按显示态出现的东西（BU-06）：[状态 caption 键 | null, 桌面按钮, Android 胶囊, 有截图, 可停止]
const CARD_ST = {
  working: [null, [["take", "secondary"], ["stop", "danger"]], [["open", "soft"], ["take", "soft"]], true, true],
  waiting: ["waiting", [["take", "primary"], ["stop", "danger"]], [["open", "soft"], ["take", "primary"]], true, true],
  paused: ["paused", [["back", "secondary"], ["stop", "danger"]], [["open", "soft"], ["back", "soft"]], true, true],
  completed: ["completed", [], [], true, false],
  stopped: ["stopped", [], [], true, false],
};
// 桌面任务卡（BU-01）：左缩略图 64×44 + 「浏览器」/ 当前动作 / 状态 + 右侧按钮；外壳 = 灰底无阴影（cards-widgets §3）
async function cardMac(parent, lang, st) {
  const t = L[lang], [cap, btns] = CARD_ST[st];
  const c = AL(parent, `浏览器任务卡 · ${st}`, "HORIZONTAL", { gap: 12, pad: [14, 16, 14, 16], fill: solid(CARD), r: 24, cross: "CENTER" });
  c.counterAxisSizingMode = "AUTO"; c.primaryAxisSizingMode = "FIXED"; c.resize(560, 10);
  const th = AL(c, "缩略图", "HORIZONTAL", { r: 8 }); th.clipsContent = true; mockPage(th, lang, 64, st === "waiting" ? "login" : "seats");
  const col = AL(c, "文字", "VERTICAL", { gap: 1 }); fillW(col);
  await TS(col, t.kind, "type-card-title", INK, { fill: true, maxLines: 1 });
  await TS(col, t.act[st], "type-body", SEC, { fill: true, maxLines: 1 });
  if (cap) await TS(col, t.st[cap], "type-caption", st === "waiting" ? BLUE : TER, { fill: true, maxLines: 1 });
  for (const [k, kind] of btns) await pill(c, t[k], kind);
  return c;
}
// Android 任务卡（BU-02）：浅蓝底地球图标 + 「浏览器」/ 当前动作 / 状态 + 红色「停止任务」；16:10 截图；底部等宽胶囊
async function cardAnd(parent, lang, st) {
  const t = L[lang], [cap, , pills, shot, canStop] = CARD_ST[st];
  const c = AL(parent, `浏览器任务卡 · ${st}`, "VERTICAL", { gap: 12, pad: [16, 16, 16, 16], fill: solid(CARD), r: 24 }); fillW(c);
  const h = AL(c, "卡头", "HORIZONTAL", { gap: 12, cross: "CENTER" }); fillW(h);
  const tile = box(h, "地球图标", 40, 40, solid(SOFT), 12); ic(tile, "globe", 22, BLUE, 1.7);
  const col = AL(h, "文字", "VERTICAL", { gap: 1 }); fillW(col);
  await TS(col, t.kind, "type-card-title", INK, { fill: true, maxLines: 1 });
  await TS(col, t.act[st], "type-body", SEC, { fill: true, maxLines: 1 });
  if (cap) await TS(col, t.st[cap], "type-caption", st === "waiting" ? BLUE : TER, { fill: true, maxLines: 1 });
  if (canStop) { const s = AL(h, "停止任务（文字按钮）", "HORIZONTAL", { pad: [6, 4, 6, 8] }); await TS(s, t.stop, "type-body", RED); }
  if (shot) { const pv = AL(c, "截图预览 16:10", "HORIZONTAL", { r: 12 }); pv.clipsContent = true; mockPage(pv, lang, 356, st === "waiting" ? "login" : "seats"); }
  if (pills.length) { const r = AL(c, "胶囊行", "HORIZONTAL", { gap: 8 }); fillW(r); for (const [k, kind] of pills) { const p = await pill(r, t[k], kind === "primary" ? "primary" : "soft", { fill: true }); p.primaryAxisAlignItems = "CENTER"; } }
  return c;
}
// ---------- 聊天（任务卡在消息流里；横幅只在卡片滚出可视区时出现，BU-21）----------
async function bubble(parent, text, who, maxW) {
  const row = AL(parent, "消息行 · " + (who === "user" ? "用户" : "agent"), "HORIZONTAL", { align: who === "user" ? "MAX" : "MIN" }); fillW(row);
  const b = AL(row, who === "user" ? "气泡 / 用户" : "气泡 / agent", "VERTICAL", { pad: [10, 14, 10, 14], fill: solid(who === "user" ? "#CBE5FF" : CARD), r: 18 });
  const tx = await TS(b, text, "type-body", INK);
  if (tx.width > maxW - 28) { tx.textAutoResize = "HEIGHT"; tx.resize(maxW - 28, tx.height); }
}
async function chatBody(sc, lang, st, o) {
  const t = L[lang];
  const m = AL(sc, "消息列表", "VERTICAL", { gap: 8, pad: [12, o.padX, 12, o.padX] }); fillW(m);
  if (/^banner/.test(st)) { for (const [w, x] of t.older) await bubble(m, x, w, o.maxW); return; }
  for (const [w, x] of t.chat) await bubble(m, x, w, o.maxW);
  const wrap = AL(m, "卡片行", "HORIZONTAL", { pad: [4, 0, 4, 0] }); fillW(wrap);
  const c = o.and ? await cardAnd(wrap, lang, st) : await cardMac(wrap, lang, st);
  if (o.and) fillW(c);
  if (st === "completed") await bubble(m, t.chatDone, "agent", o.maxW);
  if (st === "working" || st === "paused") { const d = AL(m, "生成中（三点）", "HORIZONTAL", { gap: 4, pad: [12, 14, 12, 14], fill: solid(CARD), r: 18, cross: "CENTER" }); for (let i = 0; i < 3; i++) dot(d, TER, 6); }
}
async function composer(parent, lang, padX) {
  const w = AL(parent, "输入区", "HORIZONTAL", { pad: [8, padX, 12, padX] }); fillW(w);
  const c = AL(w, "输入框", "HORIZONTAL", { gap: 8, pad: [10, 10, 10, 16], fill: solid("#FFFFFF"), r: 24, stroke: "#E3E5E8", cross: "CENTER" }); fillW(c);
  const tx = await TS(c, L[lang].input, "type-body", TER); fillW(tx);
  const s = box(c, "发送", 32, 32, solid("#ECEDEF"), 16); ic(s, "send", 16, TER, 2);
}
async function banner(f, lang, st, x, y, w) {
  const t = L[lang], need = st === "bannerNeed";
  const text = st === "bannerMany" ? t.bMany(2) : need ? t.bNeed : t.bOne(t.act.working);
  const b = AL(f, "运行中横幅 · " + text, "HORIZONTAL", { gap: 8, pad: [9, 12, 9, 12], fill: solid("#FFFFFF"), r: 12, cross: "CENTER", stroke: need ? "#9DBDF8" : null });
  b.layoutPositioning = "ABSOLUTE"; b.primaryAxisSizingMode = "FIXED"; b.resize(w, 10); b.counterAxisSizingMode = "AUTO"; b.effects = SHADOW;
  const color = need ? BLUE : SEC;
  ic(b, "globe", 16, color, 1.8);
  await TS(b, text, "type-body", color, { fill: true, maxLines: 1 });
  ic(b, "chev", 14, color, 1.8);
  b.x = Math.round(x); b.y = Math.round(y);
}
// ---------- 查看器（BU-09–BU-16：顶栏 + 提示行 + 黑底画面）----------
const VIEW = {
  viewing: { cap: null, btn: ["take", "secondary"], kind: "seats" },
  waiting: { cap: "waiting", btn: ["take", "primary"], kind: "login" },
  controlling: { cap: "paused", btn: ["back", "secondary"], note: "ctl", kbd: true, kind: "seats" },
  failed: { cap: null, btn: ["take", "secondary"], note: "disc", reconnect: true, kind: "seats", dim: true },
  noLive: { cap: null, btn: null, note: "noLive", kind: "seats" },
  ended: { cap: "completed", btn: null, note: "ended", kind: "seats" },
};
async function viewerBody(col, lang, st, and) {
  const t = L[lang], v = VIEW[st];
  const h = AL(col, "查看器顶栏", "HORIZONTAL", { gap: 8, pad: and ? [4, 8, 4, 4] : [0, 0, 0, 0], cross: "CENTER" }); fillW(h);
  await iconBtn(h, "返回", "back", and ? 44 : 36);
  const tc = AL(h, "标题与网址", "VERTICAL", { gap: 1 }); fillW(tc);
  await TS(tc, t.title, "type-card-title", INK, { fill: true, maxLines: 1 });
  await TS(tc, [t.domain, v.cap && t.st[v.cap]].filter(Boolean).join(" · "), "type-caption", TER, { fill: true, maxLines: 1 });
  if (v.btn) await pill(h, t[v.btn[0]], v.btn[1]);
  await iconBtn(h, "更多（停止任务）", "more", and ? 44 : 36);
  if (v.note) {
    const n = AL(col, "提示行", "HORIZONTAL", { gap: 8, pad: and ? [0, 16, 8, 16] : [0, 0, 0, 0], cross: "CENTER" }); fillW(n);
    await TS(n, t[v.note], "type-caption", SEC);
    if (v.reconnect) await pill(n, t.reconnect, "secondary", { pad: [4, 12, 4, 12] });
  }
  const wrap = AL(col, "画面区", "VERTICAL", { pad: and ? [0, 12, 16, 12] : [0, 0, 0, 0] }); fillW(wrap); wrap.layoutSizingVertical = "FILL";
  const scr = figma.createFrame(); scr.name = "实时画面（noVNC，保持比例缩放）"; scr.fills = [solid("#000000")]; scr.cornerRadius = 16; scr.clipsContent = true; wrap.appendChild(scr);
  scr.layoutSizingHorizontal = "FILL"; scr.layoutSizingVertical = "FILL";
  const sw = scr.width, sh = scr.height, mw = Math.floor(Math.min(sw, sh / 0.625));
  const pg = mockPage(scr, lang, mw, v.kind); pg.x = Math.round((sw - mw) / 2); pg.y = Math.round((sh - pg.height) / 2);
  if (v.dim) pg.opacity = 0.35;
  return v;
}
// ---------- 列表页（BU-18）----------
async function listBody(col, lang, st, and, padX) {
  const t = L[lang], empty = st === "empty";
  const h = AL(col, "页面标题行", "HORIZONTAL", { gap: 4, pad: [4, padX, 12, and ? 4 : 0], cross: "CENTER" }); fillW(h);
  await iconBtn(h, "返回", "back", and ? 44 : 36);
  await TS(h, t.kind, "type-page-title", INK);
  spacer(h);
  if (!empty) await pill(h, t.nw, "primary", { icon: "plus" });
  if (empty) {
    const e = AL(col, "空态", "VERTICAL", { gap: 6, pad: [12, padX, 0, padX] }); fillW(e);
    await TS(e, t.emptyT, "type-card-title", INK, { fill: true });
    await TS(e, t.emptyB, "type-body", SEC, { fill: true });
    const b = AL(e, "按钮行", "HORIZONTAL", { pad: [10, 0, 0, 0] }); await pill(b, t.nw, "primary", { icon: "plus" });
    return null;
  }
  const list = AL(col, "窗口列表", "VERTICAL", { gap: 4, pad: [0, and ? 8 : 0, 0, and ? 8 : 0] }); fillW(list);
  let firstMore = null, i = 0;
  for (const [title, act, cap, live] of t.rows) {
    const r = AL(list, "窗口行 · " + title, "HORIZONTAL", { gap: 12, pad: [8, 4, 8, 8], r: 12, cross: "CENTER" }); fillW(r);
    if (!live) r.opacity = 0.6;
    const th = AL(r, "缩略图", "HORIZONTAL", { r: 8 }); th.clipsContent = true; mockPage(th, lang, 64, i === 1 ? "login" : "seats");
    const c = AL(r, "文字", "VERTICAL", { gap: 1 }); fillW(c);
    await TS(c, title, "type-card-title", INK, { fill: true, maxLines: 1 });
    await TS(c, act, "type-body", SEC, { fill: true, maxLines: 1 });
    await TS(c, cap, "type-caption", TER, { fill: true, maxLines: 1 });
    const m = await iconBtn(r, "更多", "more", 36); if (!firstMore) firstMore = m;
    i++;
  }
  return firstMore;
}
function rel(n, f) { const a = n.absoluteBoundingBox, b = f.absoluteBoundingBox; return { x: a.x - b.x, y: a.y - b.y, w: a.width, h: a.height }; }
async function rowMenu(f, lang, anchor) {
  const t = L[lang], p = rel(anchor, f);
  const m = AL(f, "行尾菜单", "VERTICAL", { pad: [6, 0, 6, 0], fill: solid("#FFFFFF"), r: 12 }); m.layoutPositioning = "ABSOLUTE"; m.effects = SHADOW;
  m.counterAxisSizingMode = "FIXED"; m.resize(200, 10); m.primaryAxisSizingMode = "AUTO";
  const it = AL(m, "菜单项 · " + t.stop, "HORIZONTAL", { pad: [10, 16, 10, 16] }); fillW(it); await TS(it, t.stop, "type-body", RED);
  m.x = Math.round(p.x + p.w - 200); m.y = Math.round(p.y + p.h + 4);
}
async function toast(f, text, cx, bottomGap) {
  const b = AL(f, "提示 · " + text, "HORIZONTAL", { pad: [12, 18, 12, 18], fill: solid("#1F2024"), r: 14, cross: "CENTER" });
  b.layoutPositioning = "ABSOLUTE"; await TS(b, text, "type-body", "#FFFFFF");
  b.x = Math.round(cx - b.width / 2); b.y = f.height - bottomGap - b.height;
}
// ---------- 屏幕 ----------
// [帧名, 页面 chat|viewer|list, 状态, 浮层...]；浮层 ["toast", 文案键] | ["menu"]
const S = {
  working: ["聊天 · 任务卡 · 进行中", "chat", "working"],
  waiting: ["聊天 · 任务卡 · 等你处理", "chat", "waiting"],
  paused: ["聊天 · 任务卡 · 你在控制", "chat", "paused"],
  stopped: ["聊天 · 任务卡 · 停止后（本地补丁）", "chat", "stopped", ["toast", "toastStop"]],
  completed: ["聊天 · 任务卡 · 已完成", "chat", "completed"],
  bannerOne: ["聊天 · 卡片滚出可视区 · 运行中横幅", "chat", "bannerOne"],
  bannerNeed: ["聊天 · 运行中横幅 · 需要你处理", "chat", "bannerNeed"],
  bannerMany: ["聊天 · 运行中横幅 · 多个任务", "chat", "bannerMany"],
  viewing: ["查看器 · 只看", "viewer", "viewing"],
  vWaiting: ["查看器 · 等你处理", "viewer", "waiting"],
  controlling: ["查看器 · 你在控制", "viewer", "controlling", ["toast", "toastTake"]],
  failed: ["查看器 · 连接已断开", "viewer", "failed"],
  noLive: ["查看器 · 没有实时画面", "viewer", "noLive"],
  ended: ["查看器 · 任务已结束", "viewer", "ended"],
  list: ["浏览器列表 · 多窗口", "list", "list"],
  listMenu: ["浏览器列表 · 行尾菜单", "list", "list", ["menu"]],
  empty: ["浏览器列表 · 空态", "list", "empty"],
};
const ZH = Object.keys(S);
const EN = ["working", "waiting", "completed", "bannerNeed", "viewing", "controlling", "list", "empty"];
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const barSet = await figma.getNodeByIdAsync("61:62");
const barOf = k => barSet && barSet.children.find(v => v.name === "选中=" + k);
const navComp = await figma.getNodeByIdAsync("121:274");
const avatarSrc = await figma.getNodeByIdAsync("78:223");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
async function statusBar(f) { const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "19:28", "type-caption", INK); }
async function andChatTop(f) {
  await statusBar(f);
  const t = AL(f, "顶部栏", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER" }); fillW(t);
  const m = box(t, "菜单（汉堡）", 44, 44, solid("#FFFFFF"), 22); m.strokes = [solid("#000000", 0.08)]; m.strokeWeight = 1; ic(m, "menu", 20, INK, 1.8);
  spacer(t);
  if (avatarSrc) { const a = avatarSrc.clone(); t.appendChild(a); for (const x of a.findAll(n => n.type === "TEXT" && /Muse/.test(n.characters))) { await figma.loadFontAsync(x.fontName); x.characters = x.characters.replace(/Muse/g, "Puse"); for (const p of a.findAll(n => n.name === "标题胶囊")) p.fills = []; } }
  spacer(t); box(t, "占位（主要聊天右上不放 ⋯）", 44, 44, null, 0);
  return t;
}
async function screen(and, lang, key) {
  const [label, pgk, st, ...ovs] = S[key];
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${label}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f, navW = 0, top = null;
  if (!and) {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = (pgk === "chat" && /^选项卡 \/ .*聊天$/.test(r.name)) ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL"; navW = nav.width;
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: pgk === "viewer" ? [16, 24, 24, 24] : [28, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  } else if (pgk === "chat") top = await andChatTop(f);
  else await statusBar(f);
  let anchor = null;
  if (pgk === "chat") {
    const sc = AL(col, and ? "滚动区" : "内容栏 760", "VERTICAL", {});
    if (and) { fillW(sc); sc.layoutSizingVertical = "FILL"; sc.clipsContent = true; } else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO"; }
    await chatBody(sc, lang, st, { padX: and ? 12 : 0, and, maxW: and ? 320 : 560 });
    if (and) await composer(f, lang, 12);
    else { spacer(col, "V"); const w = AL(col, "输入栏 760", "VERTICAL"); w.counterAxisSizingMode = "FIXED"; w.resize(760, 10); w.primaryAxisSizingMode = "AUTO"; await composer(w, lang, 0); }
    const bar = and && barOf("聊天"); if (bar) { const b = bar.createInstance(); f.appendChild(b); fillW(b); }
    if (/^banner/.test(st)) {
      if (and) await banner(f, lang, st, 16, rel(top, f).y + top.height + 6, W - 32);
      else await banner(f, lang, st, navW + (W - navW - 560) / 2, 12, 560);
    }
  } else {
    const inner = and ? col : AL(col, pgk === "list" ? "内容栏 760" : "查看器", "VERTICAL", { gap: 8 });
    if (!and) { inner.layoutSizingHorizontal = "FILL"; if (pgk === "list") { inner.layoutSizingHorizontal = "FIXED"; inner.counterAxisSizingMode = "FIXED"; inner.resize(760, 10); inner.primaryAxisSizingMode = "AUTO"; } else inner.layoutSizingVertical = "FILL"; }
    if (pgk === "list") anchor = await listBody(inner, lang, st, and, and ? 16 : 0);
    else {
      const v = await viewerBody(inner, lang, st, and);
      if (and && v.kbd) { const k = box(f, "键盘", 52, 52, solid("#FFFFFF"), 26); k.layoutPositioning = "ABSOLUTE"; k.effects = SHADOW; ic(k, "kbd", 22, INK, 1.7); k.x = W - 52 - 24; k.y = H - 52 - 40; }
    }
  }
  const cx = and ? W / 2 : navW + (W - navW) / 2;
  for (const ov of ovs) {
    if (ov[0] === "toast") await toast(f, L[lang][ov[1]], cx, pgk === "chat" ? (and ? 170 : 110) : (and ? 110 : 48));
    else if (ov[0] === "menu" && anchor) await rowMenu(f, lang, anchor);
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
  label.characters = "云电脑浏览器 · 任务卡 / 横幅 / 查看器 / 多窗口列表（规格 specs/browser-ui.md BU-01–BU-21；F25 F51 F23 F14）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [lang, keys] of [["zh", ZH], ["en", EN]]) {
    let x = left, rowH = 0;
    for (const k of keys) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push({ id: f.id, name: f.name });
    }
    y += rowH + 200;
  }
}
return { bar: !!barSet, nav: !!navComp, avatar: !!avatarSrc, styles: Object.keys(ST).length, n: out.length, frames: out };
