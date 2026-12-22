// 干什么：sidechat 旁聊页原型（规格 specs/sidechat.md §3、§4）：`2 Android` 412 宽、`1 macOS` 1440 宽各一组状态帧，名字前缀 "sidechat/"
// 怎么跑：sh sidechat-run.sh（拼 lib.js + 本文件后经 codex figma MCP 执行；幂等：先删两页上 "sidechat/" 开头的顶层节点再建，不动其他帧）
// 需要：lib.js；本地 text styles type-*；底栏组件集 61:62；桌面侧边栏组件 121:274、Android 抽屉组件 121:332；头像 78:223；A1 45:2、M1 20:2 取底色
const PFX = "sidechat/";
const SEC = "#5B5E62", TER = "#8E9196", LINE = "#EAEAEA", BLUE = "#0860F0";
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
  back: "M15 18l-6-6 6-6", more: "M5 12h.01M12 12h.01M19 12h.01", menu: "M5 9h14M5 15h14", plus: "M12 5v14M5 12h14",
  close: "M6 6l12 12M18 6L6 18", send: "M12 19V5M5 12l7-7 7 7", mic: "M12 15a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3ZM6 11a6 6 0 0 0 12 0M12 17v3",
  stop: "M8 8h8v8H8z", reply: "M10 8 5 12l5 4M5 12h9a5 5 0 0 1 5 5v1",
};
function ic(parent, k, size = 24, color = TER, sw = 1.6) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"><path d="${PATH[k]}"/></svg>`, "图标/" + k);
}
// 文案（§4）；示例对话为自定内容
const CAMP = { zh: "周末露营装备清单", en: "Weekend camping gear list" };
const FORK = { zh: "帐篷 A 和 B 选哪个", en: "Tent A or tent B" };
const TRIP = { zh: "周末去杭州玩两天，怎么安排比较好", en: "How should I plan two days in Hangzhou this weekend" };
const L = {
  zh: {
    brand: "Puse", tabs: null, main: "主要聊天", side: "旁聊", newSide: "新旁聊", empty: "还没有旁聊", input: "消息", working: "努力工作中", replying: n => `正在回复 ${n}`,
    sides: ["整理 10 月账单", "比较两款降噪耳机", "给妈妈挑生日礼物"],
    slash: [["/status", "显示当前会话状态"], ["/compact", "压缩对话上下文"], ["/clear", "下一条消息起使用新的上下文"], ["/usage", "用量"], ["/subagents", "子任务列表"], ["/stop", "停止当前回复"], ["/latest", "最近一次回复"], ["/activity", "后台活动"], ["/side", "开一个旁聊，后面可以直接接问题"], ["/fork", "从这里分出一个旁聊"]],
    forkSep: t => `从「${t}」分出`, forkSepMain: "从主要聊天分出",
    toast: { draftCmd: "先发一条消息开始这个旁聊", gone: "这个旁聊已经不在了", busy: "还在回复，先停止或等它说完" },
    camp: [["user", "下周末去山里露营两晚，帮我列个装备清单"], ["agent", "按两晚、夜里 5 度左右准备：帐篷、睡袋（舒适温度 0 度）、防潮垫、头灯、炉头和气罐、保暖层和雨衣。要我按“必带 / 可选”分开列吗？"], ["user", "帐篷 A 和 B 选哪个？"], ["agent", "A 重 2.1 公斤，前厅大，开车到营地选它；B 只有 1.4 公斤，抗风差一点，要背着走一段就选 B。"]],
    forkNew: [["user", "背着走 3 公里，B 扛得住山顶的风吗？"]],
    trip: "周末去杭州玩两天，怎么安排比较好？",
    mainChat: [["user", "明天早上 8 点提醒我带伞"], ["agent", "好，明天 8:00 提醒你带伞。"]],
  },
  en: {
    brand: "Puse", tabs: { "主要聊天": "Main chat", "动态": "Feed", "点子": "Ideas", "目标": "Goals", "产物": "Artifacts", "选项卡": "Tabs", "你可以长按来重新排序": "Long-press to reorder", "旁聊": "Side chats", "搜索": "Search" },
    main: "Main chat", side: "Side chats", newSide: "New side chat", empty: "No side chats yet", input: "Message", working: "Working on it", replying: n => `Replying to ${n}`,
    sides: ["Sort out October bills", "Compare two noise-cancelling headphones", "Pick a birthday gift for Mom"],
    slash: [["/status", "Show current session status"], ["/compact", "Compact conversation context"], ["/clear", "Start a fresh context on the next message"], ["/usage", "Usage"], ["/subagents", "Subagents"], ["/stop", "Stop the current response"], ["/latest", "Latest reply"], ["/activity", "Background activity"], ["/side", "Start a side chat; you can add your question after it"], ["/fork", "Branch a side chat from here"]],
    forkSep: t => `Branched from “${t}”`, forkSepMain: "Branched from Main chat",
    toast: { draftCmd: "Send a message to start this side chat first", gone: "This side chat is no longer available", busy: "Still replying. Stop it or wait for it to finish" },
    camp: [["user", "I'm camping in the mountains for two nights next weekend. Make me a gear list"], ["agent", "For two nights around 5°C: tent, sleeping bag rated to 0°C, sleeping pad, headlamp, stove and gas, warm layers and a rain jacket. Want it split into must-have and optional?"], ["user", "Tent A or tent B?"], ["agent", "A weighs 2.1 kg with a big vestibule, good if you drive to the site. B is only 1.4 kg but handles wind a bit worse; pick B if you'll hike in."]],
    forkNew: [["user", "If I hike 3 km in, can B handle the wind at the top?"]],
    trip: "How should I plan two days in Hangzhou this weekend?",
    mainChat: [["user", "Remind me to bring an umbrella at 8 tomorrow morning"], ["agent", "Sure, I'll remind you at 8:00 AM tomorrow."]],
  },
};
L.zh.forkReply = "山顶阵风到 5 级以上 B 会晃得厉害。多带两根防风绳，营地选在背风一侧，就够用了。";
L.en.forkReply = "Above force-5 gusts B will shake a lot. Bring two extra guy lines and pitch on the sheltered side, and it'll be fine.";
// ---------- 导航实例（侧边栏 / 抽屉）：只改文字、选中底色、行显隐，不改结构 ----------
const SELF = solid("#000000", 0.06);
async function setText(n, s) { await figma.loadFontAsync(n.fontName); n.characters = s; }
// rows: [[标题, 未读, 选中], ...]；tabSel: 选中的选项卡中文名或 null
async function navSet(inst, lang, tabSel, rows) {
  const t = L[lang];
  if (t.tabs) for (const x of inst.findAll(n => n.type === "TEXT")) { const k = t.tabs[x.characters]; if (k) await setText(x, k); }
  for (const r of inst.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = tabSel && r.name === "选项卡 / " + tabSel ? [SELF] : [];
  const sideRows = inst.findAll(n => n.name.startsWith("旁聊 / "));
  for (let i = 0; i < sideRows.length; i++) {
    const r = sideRows[i], d = rows[i];
    if (!d) { r.visible = false; continue; }
    r.visible = true;
    const tx = r.findOne(n => n.type === "TEXT"); if (tx) await setText(tx, d[0]);
    const dt = r.findOne(n => n.name === "未读蓝点"); if (dt) dt.visible = !!d[1];
    r.fills = d[2] ? [SELF] : [];
  }
  return inst.findOne(n => n.name === "旁聊列表");
}
function rowsOf(lang, cur) {
  const t = L[lang], s = t.sides;
  if (cur === "empty") return [];
  if (cur === "forked") return [[FORK[lang], false, true], [CAMP[lang], false, false], [s[0], true, false], [s[1], false, false]];
  if (cur === "trip") return [[TRIP[lang], false, true], [CAMP[lang], false, false], [s[0], true, false], [s[1], false, false]];
  return [[CAMP[lang], false, cur === "camp"], [s[0], true, false], [s[1], false, false], [s[2], false, false]];
}
// ---------- 聊天部件 ----------
async function bubble(parent, text, who, maxW) {
  const row = AL(parent, "消息行 · " + (who === "user" ? "用户" : "agent"), "HORIZONTAL", { align: who === "user" ? "MAX" : "MIN" }); fillW(row);
  const b = AL(row, who === "user" ? "气泡 / 用户" : "气泡 / agent", "VERTICAL", { pad: [10, 14, 10, 14], fill: solid(who === "user" ? "#CBE5FF" : "#E9EAEB"), r: 18 });
  const tx = await TS(b, text, "type-body", INK);
  if (tx.width > maxW - 28) { tx.textAutoResize = "HEIGHT"; tx.resize(maxW - 28, tx.height); }
  return b;
}
function typing(parent) {
  const row = AL(parent, "消息行 · agent 回复中", "HORIZONTAL"); fillW(row);
  const b = AL(row, "气泡 / 三点（回复中）", "HORIZONTAL", { gap: 5, pad: [14, 16, 14, 16], fill: solid("#E9EAEB"), r: 18, cross: "CENTER" });
  for (const o of [0.35, 0.55, 0.8]) { const d = dot(b, INK, 7); d.opacity = o; }
}
async function sepRow(parent, text) {
  const r = AL(parent, "分叉分隔行（同时间分隔行）", "HORIZONTAL", { align: "CENTER", pad: [16, 0, 8, 0] }); fillW(r);
  await TS(r, text, "type-caption", TER, { align: "CENTER" });
}
async function titleRow(parent, lang, title, padX) {
  const r = AL(parent, "标题行 · ‹ 回到主要聊天 + 旁聊标题", "HORIZONTAL", { gap: 4, pad: [6, padX, 6, Math.max(0, padX - 8)], cross: "CENTER" }); fillW(r);
  const b = box(r, lang === "zh" ? "返回（读屏：回到主要聊天）" : "Back (Back to Main chat)", 32, 32, null, 16); ic(b, "back", 20, INK, 1.8);
  await TS(r, title, "type-card-title", INK, { fill: true, maxLines: 1 });
  return r;
}
async function avatarPill(parent, lang, working) {
  const w = AL(parent, "头像胶囊（头像 + 名字" + (working ? " + 状态）" : "）"), "VERTICAL", { gap: 0, cross: "CENTER" });
  if (avatarSrc) {
    const a = avatarSrc.clone(); w.appendChild(a);
    for (const x of a.findAll(n => n.type === "TEXT" && /Muse/.test(n.characters))) { await setText(x, x.characters.replace(/Muse/g, "Puse")); for (const p of a.findAll(n => n.name === "标题胶囊")) p.fills = []; }
  } else await TS(w, "Puse", "type-card-title", INK);
  if (working) await TS(w, L[lang].working, "type-caption", SEC, { align: "CENTER" });
  return w;
}
async function circleBtn(parent, name, k) { const b = box(parent, name, 44, 44, solid("#FFFFFF"), 22); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, k, 20, INK, k === "more" ? 2.8 : 1.8); return b; }
// 输入区：和主聊天同一个（+ 附件 / 占位「消息」/ 麦克风 / 发送或停止）；o.text 已输入文字，o.quote 引用条，o.working 回复中
async function composer(parent, lang, padX, o = {}) {
  const t = L[lang];
  const w = AL(parent, "输入区", "VERTICAL", { gap: 6, pad: [8, padX, 12, padX] }); fillW(w);
  if (o.quote) {
    const q = AL(w, "引用条 · " + t.replying(o.quote[0]), "HORIZONTAL", { gap: 10, pad: [8, 10, 8, 12], fill: solid("#000000", 0.04), r: 14, cross: "CENTER" }); fillW(q);
    const bar = figma.createRectangle(); bar.name = "引用竖线"; bar.resize(3, 32); bar.cornerRadius = 1.5; bar.fills = [solid(BLUE)]; q.appendChild(bar);
    const col = AL(q, "引用文字", "VERTICAL", { gap: 2 }); fillW(col);
    await TS(col, t.replying(o.quote[0]), "type-caption", BLUE, { maxLines: 1 });
    await TS(col, o.quote[1], "type-caption", SEC, { fill: true, maxLines: 1 });
    const x = box(q, lang === "zh" ? "取消引用" : "Cancel reply", 24, 24, null, 12); ic(x, "close", 14, SEC, 1.8);
  }
  const foc = o.text || o.focus;
  const c = AL(w, o.text ? "输入框（已输入，聚焦）" : o.focus ? "输入框（自动聚焦）" : "输入框", "HORIZONTAL", { gap: 8, pad: [8, 8, 8, 8], fill: solid("#FFFFFF"), r: 24, stroke: foc ? BLUE : "#E3E5E8", cross: "CENTER" }); fillW(c);
  const pl = box(c, lang === "zh" ? "添加附件（+）" : "Add attachment (+)", 32, 32, null, 16); ic(pl, "plus", 20, SEC, 1.8);
  const tx = AL(c, "文字", "HORIZONTAL", { gap: 2, cross: "CENTER" }); fillW(tx);
  if (o.text) { await TS(tx, o.text, "type-body", INK); const cur = figma.createRectangle(); cur.name = "光标"; cur.resize(1.5, 18); cur.fills = [solid(BLUE)]; tx.appendChild(cur); }
  else { if (o.focus) { const cur = figma.createRectangle(); cur.name = "光标"; cur.resize(1.5, 18); cur.fills = [solid(BLUE)]; tx.appendChild(cur); } await TS(tx, t.input, "type-body", TER); }
  const mic = box(c, lang === "zh" ? "语音输入" : "Voice input", 32, 32, null, 16); ic(mic, "mic", 20, SEC, 1.7);
  if (o.working) { const s = box(c, lang === "zh" ? "停止" : "Stop", 32, 32, solid(INK), 16); ic(s, "stop", 14, "#FFFFFF", 2); }
  else { const s = box(c, lang === "zh" ? "发送" : "Send", 32, 32, solid(o.text ? INK : "#ECEDEF"), 16); ic(s, "send", 16, o.text ? "#FFFFFF" : TER, 2); }
  return c;
}
const SHADOW = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.14 }, offset: { x: 0, y: 8 }, radius: 28, spread: 0, visible: true, blendMode: "NORMAL" }];
const rel = (n, f) => { const a = n.absoluteBoundingBox, b = f.absoluteBoundingBox; return { x: a.x - b.x, y: a.y - b.y, w: a.width, h: a.height }; };
async function slashMenu(frame, lang, inputBox, filter) {
  const t = L[lang], ib = rel(inputBox, frame);
  const m = AL(frame, lang === "zh" ? "斜杠菜单（斜杠命令）" : "Slash menu (Slash commands)", "VERTICAL", { gap: 0, pad: [6, 6, 6, 6], fill: solid("#FFFFFF"), r: 16 });
  m.layoutPositioning = "ABSOLUTE"; m.effects = SHADOW; m.counterAxisSizingMode = "FIXED"; m.resize(ib.w, 10); m.primaryAxisSizingMode = "AUTO";
  const items = t.slash.filter(([c]) => !filter || c.startsWith(filter));
  let i = 0;
  for (const [cmd, desc] of items) {
    const r = AL(m, "命令 · " + cmd, "HORIZONTAL", { gap: 12, pad: [7, 10, 7, 10], r: 8, cross: "CENTER", fill: i++ === 0 ? solid("#000000", 0.05) : null }); fillW(r);
    const cw = AL(r, "命令名", "HORIZONTAL"); cw.counterAxisSizingMode = "AUTO"; cw.primaryAxisSizingMode = "FIXED"; cw.resize(92, 20);
    await TS(cw, cmd, "type-card-title", INK);
    await TS(r, desc, "type-body", SEC, { fill: true, maxLines: 1 });
  }
  m.x = ib.x; m.y = ib.y - m.height - 6;
}
async function toast(frame, text, inputBox) {
  const ib = rel(inputBox, frame);
  const b = AL(frame, "提示 · " + text, "HORIZONTAL", { pad: [12, 18, 12, 18], fill: solid("#1F2024"), r: 14, cross: "CENTER" });
  b.layoutPositioning = "ABSOLUTE"; await TS(b, text, "type-body", "#FFFFFF");
  b.x = Math.round(ib.x + ib.w / 2 - b.width / 2); b.y = ib.y - b.height - 16;
}
// ---------- 屏幕 ----------
// [帧名, 当前会话 main|draft|trip|camp|forked|empty, 内容 main|empty|trip|camp|forked, 选项]
// 选项：drawer 抽屉打开（仅 Android）；working 回复中；text 输入框文字；quote 引用；slash 斜杠菜单过滤；toast 提示 key；focus 自动聚焦
const S = {
  drawer: ["旁聊列表（抽屉 / 侧栏：只列旁聊，标题 + 未读蓝点）", "main", "main", { drawer: true }],
  listEmpty: ["旁聊列表为空", "empty", "main", { drawer: true }],
  draft: ["新旁聊草稿页（未建会话，输入框自动聚焦）", "draft", "empty", { focus: true }],
  sent: ["新旁聊发出第一条（标题取首句，列表出现）", "trip", "trip", { working: true }],
  side: ["旁聊页（标题行 ‹ 回到主要聊天 + 标题，顶栏同主聊天）", "camp", "camp", {}],
  working: ["旁聊页 · 回复中（状态只在顶栏胶囊）", "camp", "campWorking", { working: true }],
  slash: ["旁聊页 · 斜杠菜单（含 /side、/fork）", "camp", "camp", { text: "/", slash: "/" }],
  forkQuote: ["从某条消息分叉：先回复引用，再输入 /fork", "camp", "camp", { quote: true, text: "/fork", slash: "/fork" }],
  forked: ["分叉出的旁聊（带来的消息 + 分隔行，标题取锚点那轮首句）", "forked", "forked", {}],
  draftCmd: ["草稿页里硬打斜杠命令（不发，提示）", "draft", "empty", { text: "/status", toast: "draftCmd" }],
  gone: ["旁聊不在了（回到主要聊天并提示）", "main", "main", { toast: "gone" }],
};
const ZH = ["drawer", "listEmpty", "draft", "sent", "side", "working", "slash", "forkQuote", "forked", "draftCmd", "gone"];
const EN = ["drawer", "draft", "side", "slash", "forked", "gone"];
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const barSet = await figma.getNodeByIdAsync("61:62");
const barOf = k => barSet && barSet.children.find(v => v.name === "选中=" + k);
const navComp = await figma.getNodeByIdAsync("121:274");
const drawComp = await figma.getNodeByIdAsync("121:332");
const avatarSrc = await figma.getNodeByIdAsync("78:223");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
async function msgs(parent, lang, kind, o) {
  const t = L[lang];
  const m = AL(parent, "消息列表", "VERTICAL", { gap: 6, pad: [12, o.padX, 12, o.padX] }); fillW(m); m.layoutSizingVertical = "FILL";
  if (kind === "empty") { // 空态与主聊天同一个组件：一个头像（S-09）
    m.primaryAxisAlignItems = "CENTER"; m.counterAxisAlignItems = "CENTER";
    if (avatarSrc) { const a = avatarSrc.clone(); m.appendChild(a); a.rescale(1.6); for (const x of a.findAll(n => n.type === "TEXT" || n.name === "标题胶囊")) x.remove(); }
    m.name = "空态（同主聊天）"; return m;
  }
  const B = (arr) => arr.reduce((p, [w, s]) => p.then(() => bubble(m, s, w, o.maxW)), Promise.resolve());
  if (kind === "main") await B(t.mainChat);
  else if (kind === "trip") { await B([["user", t.trip]]); typing(m); }
  else if (kind === "camp") await B(t.camp);
  else if (kind === "campWorking") { await B(t.camp.slice(0, 2)); await B([["user", t.camp[2][1]]]); typing(m); }
  else if (kind === "forked") { await B(t.camp); await sepRow(m, t.forkSep(CAMP[lang])); await B(t.forkNew); await B([["agent", t.forkReply]]); }
  return m;
}
const titleOf = (lang, cur) => cur === "draft" ? L[lang].newSide : cur === "trip" ? TRIP[lang] : cur === "camp" ? CAMP[lang] : cur === "forked" ? FORK[lang] : null;
async function screen(and, lang, key) {
  const [label, cur, kind, op] = S[key], t = L[lang];
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900, padX = and ? 12 : 0;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${label}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  const title = titleOf(lang, cur);
  const tabSel = cur === "main" || cur === "empty" ? "主要聊天" : null;
  let col = f;
  if (!and) {
    const nav = navComp.createInstance(); f.appendChild(nav); nav.layoutSizingVertical = "FILL";
    const list = await navSet(nav, lang, tabSel, rowsOf(lang, cur));
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [16, 32, 20, 32], gap: 8 }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
    await avatarPill(col, lang, !!op.working);
    const cc = AL(col, "内容栏 760", "VERTICAL"); cc.counterAxisSizingMode = "FIXED"; cc.resize(760, 10); cc.layoutSizingVertical = "FILL";
    if (title) await titleRow(cc, lang, title, 0);
    await msgs(cc, lang, kind, { padX: 0, maxW: 560 });
    f.setSharedPluginData("pam.proto", "ib", (await composer(cc, lang, 0, { ...op, quote: op.quote ? ["Puse", t.camp[3][1]] : null })).id);
    if (cur === "empty" && list) {
      const lb = rel(list, f);
      const e = AL(f, "列表为空", "HORIZONTAL", { pad: [8, 18, 8, 18] }); e.layoutPositioning = "ABSOLUTE";
      await TS(e, t.empty, "type-body", SEC); e.x = lb.x; e.y = lb.y;
    }
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "19:28", "type-caption", INK);
    const tb = AL(f, "顶部栏（同主聊天）", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER" }); fillW(tb);
    await circleBtn(tb, lang === "zh" ? "菜单（汉堡）" : "Menu", "menu"); spacer(tb);
    await avatarPill(tb, lang, !!op.working); spacer(tb);
    await circleBtn(tb, lang === "zh" ? "更多选项（⋯）" : "More options", "more");
    if (title) await titleRow(f, lang, title, 16);
    await msgs(f, lang, kind, { padX, maxW: 320 });
    f.setSharedPluginData("pam.proto", "ib", (await composer(f, lang, 12, { ...op, quote: op.quote ? ["Puse", t.camp[3][1]] : null })).id);
    const bar = barOf("聊天"); if (bar) { const b = bar.createInstance(); f.appendChild(b); fillW(b); }
  }
  const ib = await figma.getNodeByIdAsync(f.getSharedPluginData("pam.proto", "ib"));
  if (op.slash) await slashMenu(f, lang, ib, op.slash === "/" ? null : op.slash);
  if (op.toast) await toast(f, t.toast[op.toast], ib);
  if (and && op.drawer) {
    const s = figma.createRectangle(); s.name = "遮罩"; f.appendChild(s); s.layoutPositioning = "ABSOLUTE"; s.resize(W, H); s.x = 0; s.y = 0; s.fills = [solid("#000000", 0.32)];
    const d = drawComp.createInstance(); f.appendChild(d); d.layoutPositioning = "ABSOLUTE"; d.x = 0; d.y = 0; d.resize(d.width, H);
    const list = await navSet(d, lang, tabSel, rowsOf(lang, cur));
    if (cur === "empty" && list) {
      const lb = rel(list, f);
      const e = AL(f, "列表为空", "HORIZONTAL", { pad: [8, 18, 8, 18] }); e.layoutPositioning = "ABSOLUTE";
      await TS(e, t.empty, "type-body", SEC); e.x = lb.x; e.y = lb.y;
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
  label.characters = "旁聊页 · 各状态（规格 specs/sidechat.md §3、§4；F16 F39）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [lang, keys] of [["zh", ZH], ["en", EN]]) {
    let x = left;
    for (const k of keys) {
      if (!and && k === "drawer") continue; // 桌面侧栏常驻，每帧都能看到列表；空列表单独一帧
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP;
      out.push({ id: f.id, name: f.name.slice(PFX.length) });
    }
    y += (and ? 915 : 900) + 200;
  }
}
return { bar: !!barSet, nav: !!navComp, drawer: !!drawComp, avatar: !!avatarSrc, styles: Object.keys(ST).length, n: out.length, frames: out };
