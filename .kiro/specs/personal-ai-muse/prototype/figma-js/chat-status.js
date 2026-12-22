// 干什么：chat-status 聊天状态与推送消息原型（规格 ~/Documents/pam-muse-ref/specs/chat-status.md S01–S12、§12–§13；F36）：`2 Android` 412×915、`1 macOS` 1440×900 各一组聊天画面；名字前缀 "chat-status/"
// 怎么跑：sh chat-status-run.sh chat-status（拼 lib.js + chat-messages-lib.js + chat-messages-content.js + 本文件；幂等：先删两页上 "chat-status/" 开头的顶层节点再建，不动别人的帧）
// 需要：本地 text styles type-*；底栏组件集 61:62；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取底色
const CSP = "chat-status/";
Object.assign(PATH, {
  menu: "M4 7h16M4 12h16M4 17h16", more: "M5 12h.01M12 12h.01M19 12h.01", plus: "M12 5v14M5 12h14", up: "M12 19V5M6 11l6-6 6 6",
});
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const barSet = await figma.getNodeByIdAsync("61:62");
const barOf = k => barSet && barSet.children && barSet.children.find(v => v.name === "选中=" + k);
const navComp = await figma.getNodeByIdAsync("121:274");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));

// 文案（规格 S01、S03、S06、S07、S10/§12、S12）
const CS = {
  zh: {
    name: "Puse", working: "努力工作中", waiting: "等你确认", ph: "发消息", stop: "停止",
    a11yDots: "Puse 正在努力工作", search: "正在搜索…", stopped: "已停止", stopFail: "没停下来，再试一次",
    maxSteps: "这件事步骤太多，先做到这里", cont: "继续", bg: n => `正在后台处理 ${n} 件事…`,
    reconnecting: "正在重新连接…", unreachable: "暂时连不上 Puse，正在重试。", retryNow: "立即重试",
    offline: "你现在没有联网，联网后会自动重新连接。", allow: "允许", deny: "不用了",
    approveTitle: "发一封邮件给 Lisa", approveSub: "主题：周六长跑改到早上 7 点",
    feedTitle: "动态",
  },
  en: {
    name: "Puse", working: "Working hard", waiting: "Waiting for you", ph: "Message", stop: "Stop",
    a11yDots: "Puse is working hard", search: "Searching…", stopped: "Stopped", stopFail: "Couldn't stop. Try again",
    maxSteps: "That took too many steps, so I paused here", cont: "Continue", bg: n => `Working on ${n} ${n === 1 ? "thing" : "things"} in the background…`,
    reconnecting: "Reconnecting…", unreachable: "Can't reach Puse right now. Retrying.", retryNow: "Retry now",
    offline: "You're offline. Puse will reconnect once you're back online.", allow: "Allow", deny: "No thanks",
    approveTitle: "Send an email to Lisa", approveSub: "Subject: Saturday long run moved to 7 AM",
    feedTitle: "Feed",
  },
};
// 场景：label、pill（idle|working|waiting）、busy（输入栏显示停止键）、banner、items（thread 条目 + 本项扩展 dots/act/approve/csnote）、bar（输入栏上方说明）
const SC = {
  zh: {
    idle: { label: "空闲 · 第二行不显示", pill: "idle", items: [
      { t: "time", s: "今天 07:40" }, { t: "u", c: "这周跑量多少了" }, { t: "a", c: "这周跑了 22 公里，离 30 公里还差 8 公里。" }] },
    working: { label: "回复中 · 努力工作中 · 三点", pill: "working", busy: true, items: [
      { t: "time", s: "今天 07:41" }, { t: "u", c: "帮我查下周六上午的天气，看适不适合长跑" }, { t: "dots" }] },
    tool: { label: "工具运行中 · 活动提示行", pill: "working", busy: true, items: [
      { t: "time", s: "今天 07:41" }, { t: "u", c: "帮我查下周六上午的天气，看适不适合长跑" }, { t: "act", s: "search" }] },
    approve: { label: "等你确认 · 审批卡", pill: "waiting", busy: true, items: [
      { t: "time", s: "今天 07:43" }, { t: "u", c: "跟 Lisa 说周六长跑改到早上 7 点" }, { t: "a", c: "我写好了，你看一下再发。" }, { t: "approve" }] },
    stopped: { label: "停止 · 还没写出文字", pill: "idle", items: [
      { t: "time", s: "今天 07:44" }, { t: "u", c: "把这个月的跑步记录整理成一张表" }, { t: "csnote", k: "stopped", right: true }] },
    stopFail: { label: "停止失败 · 恢复努力工作中", pill: "working", busy: true, bar: "stopFail", items: [
      { t: "time", s: "今天 07:44" }, { t: "u", c: "把这个月的跑步记录整理成一张表" }, { t: "a", c: "好，先把前两周的记录拉出来。", stream: true }] },
    maxSteps: { label: "步数上限 · 继续", pill: "idle", items: [
      { t: "time", s: "今天 07:46" }, { t: "u", c: "把这个月的跑步记录整理成一张表" }, { t: "a", c: "前两周的记录整理好了：一共 9 次，48 公里。后两周的数据还没拉完。" }, { t: "csnote", k: "maxSteps" }] },
    bg: { label: "后台子任务 · 正在后台处理 3 件事", pill: "working", busy: true, items: [
      { t: "time", s: "今天 08:02" }, { t: "u", c: "附近三家跑鞋店有没有 Pegasus 42 码" }, { t: "a", c: "我同时去问三家店，问到了告诉你。" }, { t: "act", s: "bg", n: 3 }] },
    push: { label: "主动推送 · 普通气泡", pill: "idle", items: [
      { t: "time", s: "昨天 21:10" }, { t: "u", c: "这周帮我盯一下跑量" }, { t: "a", c: "好，我每天晚上看一眼。" },
      { t: "time", s: "今天 07:30" }, { t: "a", c: "周六早上 7 点有小雨，9 点以后转晴。长跑要不要改到 9 点半？" }] },
    reconnecting: { label: "断线 · 正在重新连接", pill: "idle", banner: "reconnecting", items: [
      { t: "time", s: "今天 07:40" }, { t: "u", c: "这周跑量多少了" }, { t: "a", c: "这周跑了 22 公里，离 30 公里还差 8 公里。" }] },
    unreachable: { label: "断线 · 久连不上 · 立即重试", pill: "idle", banner: "unreachable", items: [
      { t: "time", s: "今天 07:40" }, { t: "u", c: "这周跑量多少了" }, { t: "a", c: "这周跑了 22 公里，离 30 公里还差 8 公里。" }] },
    offline: { label: "断线 · 没联网", pill: "idle", banner: "offline", items: [
      { t: "time", s: "今天 07:40" }, { t: "u", c: "这周跑量多少了" }, { t: "a", c: "这周跑了 22 公里，离 30 公里还差 8 公里。" }] },
  },
  en: {
    working: { label: "Replying · Working hard · dots", pill: "working", busy: true, items: [
      { t: "time", s: "Today 7:41 AM" }, { t: "u", c: "Check Saturday morning's weather. Is it good for a long run?" }, { t: "dots" }] },
    tool: { label: "Tool running · activity line", pill: "working", busy: true, items: [
      { t: "time", s: "Today 7:41 AM" }, { t: "u", c: "Check Saturday morning's weather. Is it good for a long run?" }, { t: "act", s: "search" }] },
    approve: { label: "Waiting for you · approval", pill: "waiting", busy: true, items: [
      { t: "time", s: "Today 7:43 AM" }, { t: "u", c: "Tell Lisa Saturday's long run is moved to 7 AM" }, { t: "a", c: "Here's the draft. Take a look before I send it." }, { t: "approve" }] },
    stopped: { label: "Stopped · no text yet", pill: "idle", items: [
      { t: "time", s: "Today 7:44 AM" }, { t: "u", c: "Put this month's runs into a table" }, { t: "csnote", k: "stopped", right: true }] },
    maxSteps: { label: "Step limit · Continue", pill: "idle", items: [
      { t: "time", s: "Today 7:46 AM" }, { t: "u", c: "Put this month's runs into a table" }, { t: "a", c: "The first two weeks are done: 9 runs, 48 km. I haven't pulled the last two weeks yet." }, { t: "csnote", k: "maxSteps" }] },
    bg: { label: "Background · 3 things", pill: "working", busy: true, items: [
      { t: "time", s: "Today 8:02 AM" }, { t: "u", c: "Do the three running shops nearby have Pegasus in size 42?" }, { t: "a", c: "I'm asking all three at once. I'll tell you what they say." }, { t: "act", s: "bg", n: 3 }] },
    unreachable: { label: "Offline · can't reach · Retry now", pill: "idle", banner: "unreachable", items: [
      { t: "time", s: "Today 7:40 AM" }, { t: "u", c: "How far have I run this week?" }, { t: "a", c: "22 km so far, 8 km short of your 30 km goal." }] },
  },
};
const ZH_KEYS = ["idle", "working", "tool", "approve", "stopped", "stopFail", "maxSteps", "bg", "push", "reconnecting", "unreachable", "offline"];
const EN_KEYS = ["working", "tool", "approve", "stopped", "maxSteps", "bg", "unreachable"];
let C = CS.zh;
function circleBtn(parent, name, k, d = 44) { const b = box(parent, name, d, d, solid("#FFFFFF"), d / 2); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, k, 20, INK, k === "more" ? 2.8 : 1.8); return b; }
// S01 头像胶囊：第一行名字，第二行工作状态（空闲不显示）；胶囊内容居中（Muse 居中元素）
async function pill(parent, st, compact) {
  const p = AL(parent, "头像胶囊 · " + (st === "idle" ? "空闲" : st === "working" ? C.working : C.waiting), "HORIZONTAL", { pad: [5, 14, 5, 6], gap: 8, fill: solid("#FFFFFF"), r: 24, cross: "CENTER" });
  p.strokes = [solid("#000000", 0.06)]; p.strokeWeight = 1;
  const a = figma.createEllipse(); a.name = "形象（归 soul-avatar）"; a.resize(30, 30); a.fills = [grad("#F2A65A", "#E46B7A")]; p.appendChild(a);
  const col = AL(p, "名字与状态", "VERTICAL", { cross: "CENTER" });
  await TS(col, C.name, "type-card-title", INK, { align: "CENTER" });
  if (st !== "idle") await TS(col, st === "working" ? C.working : C.waiting, "type-caption", SEC, { align: "CENTER" });
  return p;
}
// S03 三点气泡：agent 气泡底色、三个 text-secondary 点，无文字
function dots(parent) {
  const b = AL(parent, "三点气泡 · 读屏：" + C.a11yDots, "HORIZONTAL", { pad: [10, 14, 10, 14], gap: 5, fill: solid(AGENT), r: 22, cross: "CENTER" });
  b.counterAxisSizingMode = "FIXED"; b.resize(b.width, 43);
  for (const o of [1, 0.7, 0.4]) { const e = figma.createEllipse(); e.name = "点"; e.resize(6, 6); e.fills = [solid(SEC, o)]; b.appendChild(e); }
  return b;
}
// S05 活动提示行：type-caption、text-tertiary、左缩进 6 与气泡文字对齐；结束即消失
async function actLine(parent, s) {
  const r = AL(parent, "活动提示行（微光扫过，减弱动效时静态）", "HORIZONTAL", { pad: [4, 0, 0, 6] });
  await TS(r, s, "type-caption", TER); return r;
}
// 审批卡（样式归 permissions，这里只示意它挂着时胶囊第二行是「等你确认」）
async function approveCard(parent, W) {
  const c = AL(parent, "审批卡（样式归 permissions）", "VERTICAL", { gap: 10, pad: [14, 16, 14, 16], fill: solid("#FFFFFF"), r: 22, stroke: "#E3E5E8" });
  c.counterAxisSizingMode = "FIXED"; c.resize(Math.min(W, 340), 10); c.primaryAxisSizingMode = "AUTO";
  await TS(c, C.approveTitle, "type-card-title", INK, { fill: true }); await TS(c, C.approveSub, "type-caption", SEC, { fill: true });
  const r = AL(c, "按钮", "HORIZONTAL", { gap: 8 }); fillW(r);
  for (const [s, bg, fg] of [[C.allow, INK, "#FFFFFF"], [C.deny, "#F1F2F3", INK]]) {
    const b = AL(r, "按钮 / " + s, "HORIZONTAL", { pad: [8, 16, 8, 16], fill: solid(bg), r: 18, align: "CENTER", cross: "CENTER" }); b.layoutSizingHorizontal = "FILL";
    await TS(b, s, "type-body", fg, { align: "CENTER" });
  }
  return c;
}
// S07 说明行：说明 text-secondary，可点处 text-link；居左
async function csNote(parent, k) {
  const r = AL(parent, "说明行 · " + (k === "stopped" ? C.stopped : C.maxSteps), "HORIZONTAL", { pad: [4, 0, 0, 6] }); fillW(r);
  if (k === "stopped") await TS(r, C.stopped, "type-caption", SEC);
  else { const t = await TS(r, `${C.maxSteps} · ${C.cont}`, "type-caption", SEC); const i0 = t.characters.length - C.cont.length; t.setRangeFills(i0, t.characters.length, [solid(ACC)]); }
  return r;
}
// S10/§12 连接横幅：居左，久连不上才有「立即重试」，不出秒数、次数、地址
async function banner(parent, k) {
  const b = AL(parent, "连接横幅 · " + C[k], "HORIZONTAL", { pad: [9, 14, 9, 14], gap: 8, fill: solid("#000000", 0.05), r: 14, cross: "CENTER" }); fillW(b);
  const t = await TS(b, C[k], "type-caption", SEC); t.layoutSizingHorizontal = "FILL";
  if (k === "unreachable") await TS(b, C.retryNow, "type-caption", ACC);
  return b;
}
async function composer(parent, padX, busy, barKey) {
  const w = AL(parent, "输入栏（归 chat-composer）", "VERTICAL", { pad: [8, padX, 8, padX], gap: 6 }); fillW(w);
  if (barKey) { const r = AL(w, "输入栏上方说明 · " + C[barKey], "HORIZONTAL", { pad: [0, 6, 0, 6] }); fillW(r); await TS(r, C[barKey], "type-caption", SEC); }
  const c = AL(w, "输入框", "HORIZONTAL", { pad: [6, 6, 6, 6], gap: 8, fill: solid("#FFFFFF"), r: 24, stroke: "#E3E5E8", cross: "CENTER" }); fillW(c);
  const p = box(c, "添加", 36, 36, null, 18); ic(p, "plus", 20, SEC);
  const t = await TS(c, C.ph, "type-body", TER); t.layoutSizingHorizontal = "FILL";
  if (busy) { const s = box(c, C.stop, 36, 36, solid(INK), 18); const q = figma.createRectangle(); q.name = "方块"; q.resize(11, 11); q.cornerRadius = 2.5; q.fills = [solid("#FFFFFF")]; s.appendChild(q); }
  else { const s = box(c, "发送", 36, 36, solid("#000000", 0.08), 18); ic(s, "up", 18, TER, 2); }
}
async function screen(and, lang, key) {
  C = CS[lang]; LBL = TXT[lang];
  const scn = SC[lang][key];
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${CSP}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${scn.label}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f;
  if (!and) {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); if (navComp) f.appendChild(nav);
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [16, 32, 20, 32], gap: 8 }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
    const top = AL(col, "顶部", "HORIZONTAL", { cross: "CENTER" }); await pill(top, scn.pill);
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "07:42", "type-caption", INK);
    const t = AL(f, "顶部栏", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER", gap: 10 }); fillW(t);
    circleBtn(t, "菜单", "menu"); spacer(t); await pill(t, scn.pill); spacer(t); circleBtn(t, "更多", "more");
  }
  if (scn.banner) {
    const bw = AL(and ? f : col, "横幅位", "HORIZONTAL", { pad: [4, and ? 12 : 0, 4, and ? 12 : 0] });
    if (and) fillW(bw); else { bw.counterAxisSizingMode = "AUTO"; bw.primaryAxisSizingMode = "FIXED"; bw.resize(760, 10); }
    await banner(bw, scn.banner);
  }
  const sc = AL(col, "消息列表", "VERTICAL", { pad: [8, and ? 16 : 0, 12, and ? 16 : 0], align: "MAX" });
  sc.clipsContent = true;
  if (and) fillW(sc); else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); }
  sc.layoutSizingVertical = "FILL";
  const list = AL(sc, "消息", "VERTICAL"); fillW(list);
  const maxW = and ? 334 : 600;
  const native = scn.items.filter(it => ["time", "u", "a"].includes(it.t)), extra = scn.items.filter(it => !["time", "u", "a"].includes(it.t));
  await thread(list, native, maxW);
  for (const it of extra) {
    const row = AL(list, "行 · " + it.t, "HORIZONTAL", { pad: [it.t === "dots" || it.t === "approve" ? 12 : 0, 0, 0, 0] }); fillW(row);
    if (it.t === "dots") dots(row);
    else if (it.t === "act") await actLine(row, it.s === "bg" ? C.bg(it.n) : C[it.s]);
    else if (it.t === "approve") await approveCard(row, maxW);
    else if (it.t === "csnote") await csNote(row, it.k);
  }
  if (and) await composer(f, 12, scn.busy, scn.bar);
  else { const w = AL(col, "输入栏 760", "VERTICAL"); w.counterAxisSizingMode = "FIXED"; w.resize(760, 10); w.primaryAxisSizingMode = "AUTO"; await composer(w, 0, scn.busy, scn.bar); }
  const bar = and && barOf("聊天");
  if (bar) { const b = bar.createInstance(); f.appendChild(b); fillW(b); }
  return f;
}
// 其他顶层页（S01 第 7 条）：桌面在动态页时顶栏胶囊仍显示主聊天的「努力工作中」
async function otherPage(and, lang) {
  C = CS[lang];
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${CSP}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · 其他页 · 顶栏显示主聊天在忙`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f;
  if (!and) {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); if (navComp) f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name.includes("动态") ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [16, 32, 20, 32], gap: 16 }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
    const top = AL(col, "顶部", "HORIZONTAL", { cross: "CENTER" }); await pill(top, "working");
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "07:42", "type-caption", INK);
    const t = AL(f, "顶部栏", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER", gap: 10 }); fillW(t);
    circleBtn(t, "菜单", "menu"); spacer(t); await pill(t, "working"); spacer(t); circleBtn(t, "更多", "more");
  }
  const body = AL(col, "页面内容（归对应页面，此处只占位）", "VERTICAL", { gap: 12, pad: [8, and ? 16 : 0, 0, and ? 16 : 0] });
  if (and) fillW(body); else { body.counterAxisSizingMode = "FIXED"; body.resize(760, 10); }
  await TS(body, C.feedTitle, "type-page-title", INK);
  for (const h of [180, 120, 160]) { const r = figma.createRectangle(); r.name = "占位卡"; r.resize(10, h); r.cornerRadius = 22; r.fills = [solid("#000000", 0.04)]; body.appendChild(r); r.layoutSizingHorizontal = "FILL"; }
  return f;
}
// 幂等：删两页上本项的顶层节点
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(CSP)) n.remove();
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "聊天状态与推送消息 · 各状态（规格 specs/chat-status.md S01–S12、§12–§13；F36）"; label.name = CSP + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [lang, keys] of [["zh", ZH_KEYS], ["en", EN_KEYS]]) {
    let x = left, rowH = 0;
    for (const k of keys) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push({ id: f.id, name: f.name });
    }
    const o = await otherPage(and, lang); o.x = x; o.y = y; out.push({ id: o.id, name: o.name });
    y += rowH + 200;
  }
}
// 自检：本项帧里不该出现的字样
const bad = [];
for (const pg of [p1, p2]) for (const n of pg.children) if (n.name.startsWith(CSP) && "findAll" in n)
  for (const t of n.findAll(x => x.type === "TEXT")) if (/思考中|Thinking|Core|core_id|秒后/.test(t.characters)) bad.push(n.name + " :: " + t.characters);
return { count: out.length, frames: out, bad };
