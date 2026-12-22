// 干什么：cards-widgets 选项卡与富卡片原型（规格 ~/Documents/pam-muse-ref/specs/cards-widgets.md §3–§13，F25 F49）：`2 Android` 412 宽、`1 macOS` 1440 宽各一组聊天画面，`0 令牌与组件` 一张组件表；名字前缀 "cards-widgets/"
// 怎么跑：sh cards-widgets-run.sh cards-widgets（拼 lib.js + chat-messages-lib.js + chat-messages-content.js + 本文件；幂等：先删三页上 "cards-widgets/" 开头的顶层节点再建，不动其他帧）
// 需要：本地 text styles type-*；底栏组件集 61:62；桌面侧边栏组件 121:274；头像胶囊 78:223；A1 45:2、M1 20:2 取底色
const CW = "cards-widgets/";
const WHITE = "#FFFFFF", ACC_BG = "#0064D4"; // accent-bg = ACC_BG 6%，accent-btn-bg = ACC_BG 10%
Object.assign(PATH, {
  menu: "M4 7h16M4 12h16M4 17h16", more: "M5 12h.01M12 12h.01M19 12h.01", plus: "M12 5v14M5 12h14", up: "M12 19V5M6 11l6-6 6 6",
  globe: "M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18M3 12h18M12 3c3 3.2 3 14.8 0 18M12 3c-3 3.2-3 14.8 0 18",
  ext: "M14 4h6v6M20 4l-9 9M18 14v6H4V6h6", chev: "M9 6l6 6-6 6", check: "M5 12l5 5 9-10",
  pin: "M12 21s-7-6.2-7-11.5a7 7 0 0 1 14 0C19 14.8 12 21 12 21zM12 7.5a2 2 0 1 0 0 4a2 2 0 1 0 0-4", letter: "M3 6h18v12H3zM3 7l9 6 9-6",
  list: "M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01",
});
const p0 = await figma.getNodeByIdAsync("0:1"); await p0.loadAsync();
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const barSet = await figma.getNodeByIdAsync("61:62");
const barOf = k => barSet && barSet.children && barSet.children.find(v => v.name === "选中=" + k);
const navComp = await figma.getNodeByIdAsync("121:274");
const avatarSrc = await figma.getNodeByIdAsync("78:223");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));

// 中英文案（规格 §13；Muse 原文只有 Open briefing / Let's do it，其余自定）
const CT = {
  zh: { busy: "等我说完再选", gone: "这张卡已经失效了", retry: "没选上，再试一次", sending: "正在发送", sources: "来源", open: "打开简报",
    deleted: "这封简报已经删除了", mapOpen: "在地图中打开", mapFail: "没法打开地图", linkFail: "没法打开这个链接", places: n => `${n} 个地点`,
    ideaDo: "就这么办", ideaRun: "正在做…", ideaDetails: "查看详情", ideaGone: "这个点子已经过期了", close: "关闭", loadFail: "没加载出来，稍后再试" },
  en: { busy: "Wait until I finish replying", gone: "This card is no longer available", retry: "Couldn't send that. Try again", sending: "Sending", sources: "Sources", open: "Open briefing",
    deleted: "This briefing was deleted", mapOpen: "Open in Maps", mapFail: "Couldn't open Maps", linkFail: "Couldn't open this link", places: n => `${n} places`,
    ideaDo: "Let's do it", ideaRun: "Working on it…", ideaDetails: "View details", ideaGone: "This idea has expired", close: "Close", loadFail: "Couldn't load this. Try again later" },
};
// 示例内容（自定，不用 Meta 素材）
const D = {
  zh: {
    shoes: ["运动鞋", "皮鞋", "凉鞋", "拖鞋"],
    list: { title: "周末亲子去处", items: [["北京动物园", "西城 · 熊猫馆上午人少", "send"], ["中国科学技术馆", "朝阳 · 要提前一天预约", "send"], ["奥林匹克森林公园", "朝阳 · 南园有大草坪", "send"]] },
    link: { title: "中国科学技术馆 · 参观预约", desc: "选日期和场次，需要实名", domain: "cstm.org.cn" },
    letter: { emoji: "🏃", title: "11 月半马备赛要点", byline: "Puse · 10月30日",
      points: ["最后两周把周跑量降到平时的六成", "赛前三天多吃主食，少吃高纤维", "前 5 公里按 5:45 配速，别冲", "每 5 公里补一次水，15 公里吃能量胶"],
      sources: ["跑者世界 · 赛前减量", "你的 Keep 记录"], preview: "按你最近六周的跑量排的，最后两周以恢复为主。" },
    idea: { emoji: "🏅", title: "把半马备赛要点整理成一张卡", summary: "你下个月 17 号跑半马，最近三次长距离后半程都掉速。", date: "今天" },
    map: { title: "两家本帮菜", places: [["老吉士酒家", "徐汇区天平路 41 号", "人均 200 左右"], ["鹭鹭酒家", "黄浦区瑞金一路", "包间要提前订"]] },
    map1: { places: [["上海图书馆东馆", "浦东新区合欢路 300 号", "周一闭馆"]] },
    reader: [{ h: "11 月半马备赛要点", lv: 2 }, "按你最近六周的跑量排的。最后两周以恢复为主，比赛当天别追配速。", { h: "减量", lv: 3 },
      { ul: ["倒数第二周：周跑量 30 公里，保留一次 8 公里节奏跑", "最后一周：只跑三次轻松跑，每次不超过 6 公里"] }, { h: "比赛日", lv: 3 },
      { ul: ["前 5 公里按 5:45 配速", "每 5 公里补一次水，15 公里吃能量胶", "最后 3 公里状态好再提速"] }],
  },
  en: {
    shoes: ["Running shoes", "Dress shoes", "Sandals", "Slippers"],
    list: { title: "Weekend outings with the kids", items: [["Beijing Zoo", "Xicheng · Pandas are quieter in the morning", "send"], ["China Science and Technology Museum", "Chaoyang · Book a day ahead", "send"], ["Olympic Forest Park", "Chaoyang · Big lawn in the south park", "send"]] },
    link: { title: "Science and Technology Museum · Book a visit", desc: "Pick a date and time slot. ID required.", domain: "cstm.org.cn" },
    letter: { emoji: "🏃", title: "Half marathon prep for November", byline: "Puse · Oct 30",
      points: ["Cut weekly mileage to 60% for the last two weeks", "Eat more carbs and less fiber three days out", "Hold 5:45/km for the first 5 km. Don't rush it.", "Drink every 5 km and take a gel at 15 km"],
      sources: ["Runner's World · Tapering", "Your Keep runs"], preview: "Based on your last six weeks. The final two weeks are mostly recovery." },
    idea: { emoji: "🏅", title: "Turn your race prep into one card", summary: "Your half marathon is on the 17th, and you slowed down late in your last three long runs.", date: "Today" },
    map: { title: "Two Shanghainese restaurants", places: [["Lao Jishi", "41 Tianping Rd, Xuhui", "About ¥200 per person"], ["Lulu Restaurant", "Ruijin 1st Rd, Huangpu", "Book private rooms ahead"]] },
    map1: { places: [["Shanghai Library East", "300 Hehuan Rd, Pudong", "Closed Mondays"]] },
    reader: [{ h: "Half marathon prep for November", lv: 2 }, "Based on your last six weeks. The final two weeks are mostly recovery, so don't chase pace on race day.", { h: "Taper", lv: 3 },
      { ul: ["Second-to-last week: 30 km total, keep one 8 km tempo run", "Last week: three easy runs, 6 km max each"] }, { h: "Race day", lv: 3 },
      { ul: ["Hold 5:45/km for the first 5 km", "Drink every 5 km and take a gel at 15 km", "Speed up for the last 3 km only if you feel good"] }],
  },
};
let lang = "zh"; const ct = () => CT[lang], dd = () => D[lang];

// ---------- 卡片部件（§3 外壳：agent 气泡同色、圆角 24、无阴影、靠左、文字居左）----------
function shell(parent, name, W, pos = "单") {
  const c = AL(parent, name, "VERTICAL", { fill: solid(AGENT), pad: [14, 16, 14, 16] });
  corners(c, "agent", pos, 24, 6);
  c.counterAxisSizingMode = "FIXED"; c.resize(W, 10); c.primaryAxisSizingMode = "AUTO";
  return c;
}
// 头部：40×40 图标块（线性图标浅蓝底 + 主色；emoji 白底）+ 标题 type-card-title / 副标题 type-body 次要色 / 补充 type-caption
async function head(c, o) {
  const h = AL(c, "头部", "HORIZONTAL", { gap: 12 }); fillW(h);
  const ib = box(h, o.emoji ? "图标块 · emoji" : "图标块 · " + o.icon, 40, 40, o.emoji ? solid(WHITE) : solid(ACC_BG, 0.06), 12);
  if (o.emoji) T(ib, o.emoji, 22, INK, R, { lh: 100 }); else ic(ib, o.icon, 20, ACC, 1.8);
  const tx = AL(h, "文字", "VERTICAL", { gap: 2 }); tx.layoutSizingHorizontal = "FILL";
  if (o.title) await TS(tx, o.title, "type-card-title", INK, { fill: true });
  if (o.sub) await TS(tx, o.sub, "type-body", SEC, { fill: true });
  if (o.extra) await TS(tx, o.extra, "type-caption", TER, { fill: true });
  if (o.trail) { const w = AL(h, "行尾", "VERTICAL", { pad: [2, 0, 0, 0] }); ic(w, o.trail, 16, TER, 1.8); }
  return h;
}
// 主操作：全宽浅色胶囊（o.ghost=次按钮描边胶囊，o.gap 上方留白），高 44，文字居中（Muse 自己居中，居左规则的例外）
async function action(c, s, o = {}) {
  const w = AL(c, o.ghost ? "次操作留白" : "主操作留白", "VERTICAL", { pad: [o.gap ?? 12, 0, 0, 0] }); fillW(w);
  const p = AL(w, (o.ghost ? "次操作 · " : "主操作 · ") + s + (o.off ? "（不可点）" : ""), "HORIZONTAL", { fill: o.ghost ? null : o.primary ? solid(ACC) : solid(WHITE), r: 22, align: "CENTER", cross: "CENTER" });
  if (o.ghost) { p.fills = []; p.strokes = [solid("#000000", 0.08)]; p.strokeWeight = 1; } // D21 次按钮：透明底 + 分隔线色描边（web .pc-action.ghost）
  fillW(p); p.layoutSizingVertical = "FIXED"; p.resize(p.width, 44);
  const t = await TS(p, s, "type-body", o.primary ? WHITE : INK, { align: "CENTER" }); t.fontName = MD;
  if (o.off) p.opacity = 0.5;
  return p;
}
function divider(c) { const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid("#000000", 0.08)]; c.appendChild(d); d.layoutSizingHorizontal = "FILL"; return d; }
function smallSpin(parent) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke-width="2.6" stroke-linecap="round"><circle cx="12" cy="12" r="9" stroke="${ACC}" stroke-opacity="0.2"/><path d="M12 3a9 9 0 0 1 9 9" stroke="${ACC}"/></svg>`, "小转圈 · " + ct().sending);
}
// §4 选项卡：不另起卡、不显示 prompt；竖排浅灰胶囊（宽 = 气泡最大宽，最小高 44，文字居左）；st: idle | busy | sending | done；sel: 选中序号
async function options(parent, opts, W, st = "idle", sel = 0) {
  const g = AL(parent, `选项卡 · ${{ idle: "可选", busy: "回复中置灰", sending: "发送中", done: "已选" }[st]}`, "VERTICAL", { gap: 6 });
  g.counterAxisSizingMode = "FIXED"; g.resize(W, 10); g.primaryAxisSizingMode = "AUTO";
  for (const [i, s] of opts.entries()) {
    const on = (st === "sending" || st === "done") && i === sel;
    const p = AL(g, "选项 · " + s + (on ? "（选中）" : ""), "HORIZONTAL", { pad: [10, 16, 10, 16], gap: 8, fill: on ? solid(ACC_BG, 0.1) : solid(AGENT), r: 22, cross: "CENTER" });
    fillW(p); p.minHeight = 44;
    const t = await TS(p, s, "type-body", on ? ACC : INK); t.layoutSizingHorizontal = "FILL";
    if (on) { if (st === "sending") smallSpin(p); else ic(p, "check", 16, ACC, 2.2); }
    if (st === "busy" || ((st === "sending" || st === "done") && !on)) p.opacity = 0.4;
  }
  return g;
}
// §5 清单卡：有 title 才显示标题行；每项 标题 type-body + 副标题 type-caption，行间分隔线，不加“•”；send 项行尾箭头、url 项外链；st: idle | busy | done
async function listCard(parent, L, W, pos, st = "idle", sel = 0) {
  const c = shell(parent, `清单卡 · ${{ idle: "可点", busy: "回复中置灰", done: "已点", ro: "只读" }[st]}`, W, pos);
  if (L.title) { const tw = AL(c, "标题行", "VERTICAL", { pad: [0, 0, 4, 0] }); fillW(tw); await TS(tw, L.title, "type-card-title", INK, { fill: true }); }
  for (const [i, [t, s, kind]] of L.items.entries()) {
    if (i) divider(c);
    const on = st === "done" && kind === "send" && i === sel;
    const r = AL(c, "项 · " + t + (on ? "（已点）" : ""), "HORIZONTAL", { pad: [10, 0, 10, 0], gap: 8, cross: "CENTER" }); fillW(r);
    const tx = AL(r, "文字", "VERTICAL", { gap: 2 }); tx.layoutSizingHorizontal = "FILL";
    await TS(tx, t, "type-body", INK, { fill: true }); if (s) await TS(tx, s, "type-caption", TER, { fill: true });
    if (st !== "ro") { if (on) ic(r, "check", 16, ACC, 2.2); else ic(r, kind === "url" ? "ext" : "chev", 16, TER, 1.8); }
    if (kind === "send" && (st === "busy" || (st === "done" && !on))) r.opacity = 0.4;
  }
  return c;
}
// §6 链接卡：浅蓝底地球图标；标题 / 描述 / 只显示域名；整卡可点、行尾外链图标，不另放按钮
async function linkCard(parent, k, W, pos) {
  const c = shell(parent, "链接卡（整卡可点）", W, pos);
  await head(c, { icon: "globe", title: k.title, sub: k.desc, extra: k.domain, trail: "ext" });
  return c;
}
// §7 简报卡：emoji 图标块；标题 + byline；要点（F49）或预览（最多 3 行）；来源；底部“打开简报”
async function letterCard(parent, k, W, pos, o = {}) {
  const c = shell(parent, o.preview ? "简报卡 · 只有预览" : "简报卡 · 要点与来源", W, pos);
  await head(c, { emoji: k.emoji, title: k.title, extra: k.byline });
  if (o.preview) { const w = AL(c, "预览", "VERTICAL", { pad: [10, 0, 0, 0] }); fillW(w); await TS(w, k.preview, "type-body", SEC, { fill: true, maxLines: 3 }); }
  else {
    const w = AL(c, "要点", "VERTICAL", { gap: 4, pad: [10, 0, 0, 0] }); fillW(w);
    for (const p of k.points) { const r = AL(w, "要点项", "HORIZONTAL", { gap: 6 }); fillW(r); await TS(r, "•", "type-body", INK); await TS(r, p, "type-body", INK, { fill: true }); }
    const s = AL(c, "来源", "HORIZONTAL", { gap: 10, pad: [10, 0, 0, 0] }); fillW(s); s.layoutWrap = "WRAP"; s.counterAxisSpacing = 4;
    await TS(s, ct().sources, "type-caption", TER);
    for (const [i, x] of k.sources.entries()) await TS(s, x, "type-caption", i === 0 ? ACC : SEC); // 有网址的蓝字可点，没网址的灰字
  }
  await action(c, ct().open);
  return c;
}
// 聊天里的点子卡（样式归 A1:ideas-cards，这里照 main 现状）：emoji + 标题 + 依据（2 行）+ 日期；st: new 就这么办 | run 正在做…（不可点）| done 无主按钮；三态都有次按钮“查看详情”（F52 / D21）
async function ideaCard(parent, k, W, pos, st = "new") {
  const c = shell(parent, `聊天点子卡 · ${{ new: "未开始", run: "进行中", done: "已完成" }[st]}`, W, pos);
  const h = await head(c, { emoji: k.emoji, title: k.title, extra: k.date });
  const tx = h.findOne(n => n.name === "文字"); const sm = await TS(tx, k.summary, "type-body", SEC, { fill: true, maxLines: 2 }); tx.insertChild(1, sm);
  if (st === "new") await action(c, ct().ideaDo, { primary: true });
  if (st === "run") await action(c, ct().ideaRun, { primary: true, off: true });
  await action(c, ct().ideaDetails, { ghost: true, gap: st === "done" ? 12 : 8 }); // F52 / D21：主按钮下次按钮「查看详情」，已完成没有主按钮时也在
  return c;
}
// §9 地点卡：地图线性图标 + 标题；每个地点一行（名字 + 地址 · 备注），点一行用系统地图打开；只有一个地点时底部“在地图中打开”
async function mapCard(parent, k, W, pos) {
  const one = k.places.length === 1;
  const c = shell(parent, one ? "地点卡 · 单个地点" : "地点卡 · 多个地点", W, pos);
  await head(c, { icon: "pin", title: k.title || (one ? k.places[0][0] : ct().places(k.places.length)) });
  const w = AL(c, "地点列表", "VERTICAL", { pad: [4, 0, 0, 0] }); fillW(w);
  for (const [i, [n, a, note]] of k.places.entries()) {
    if (i) divider(w);
    const r = AL(w, "地点 · " + n, "HORIZONTAL", { pad: [10, 0, 10, 0], gap: 8, cross: "CENTER" }); fillW(r);
    const tx = AL(r, "文字", "VERTICAL", { gap: 2 }); tx.layoutSizingHorizontal = "FILL";
    await TS(tx, n, "type-body", INK, { fill: true }); await TS(tx, [a, note].filter(Boolean).join(" · "), "type-caption", TER, { fill: true });
    ic(r, "ext", 16, TER, 1.8);
  }
  if (one) await action(c, ct().mapOpen);
  return c;
}
// 提示条（§4.4 错误码文案；只在失败时出现，回复中置灰不弹提示）
async function toast(parent, s, bad) {
  const t = AL(parent, "提示条 · " + s, "HORIZONTAL", { pad: [8, 16, 8, 16], fill: solid(bad ? RED : INK, bad ? 1 : 0.92), r: 18, cross: "CENTER" });
  await TS(t, s, "type-body", WHITE); return t;
}

// ---------- 消息流：气泡 + 卡片按作者分组（角帽沿用 chat-messages E06）----------
// 条目：{t:"time",s} {t:"a",c,stream} {t:"u",c} {t:"opt",o,st,sel} {t:"list",st,sel} {t:"link"} {t:"letter"} {t:"idea",st} {t:"map",k}
const who = it => it.t === "u" ? "user" : it.t === "time" ? null : "agent";
async function cwThread(col, items, maxW) {
  for (let k = 0; k < items.length; k++) {
    const a = who(items[k]); if (!a) continue;
    const pa = k > 0 ? who(items[k - 1]) : null, na = k < items.length - 1 ? who(items[k + 1]) : null;
    items[k].pos = pa === a ? (na === a ? "中" : "末") : (na === a ? "首" : "单");
  }
  let prev = null;
  for (const it of items) {
    if (it.t === "time") { await timeSep(col, it.s); prev = it; continue; }
    const a = who(it), mt = !prev ? 0 : prev.t === "time" ? 4 : a === who(prev) ? (it.t === "opt" ? 8 : 4) : 12;
    const row = AL(col, "行", "HORIZONTAL", { pad: [mt, 0, 0, 0], align: a === "user" ? "MAX" : "MIN" }); fillW(row);
    const d = dd();
    if (it.t === "a" || it.t === "u") { row.name = a === "agent" ? "行 · Puse" : "行 · 用户"; await bubble(row, a, it.pos, it.c, { maxW, stream: it.stream }); }
    else if (it.t === "opt") { row.name = "行 · 选项卡"; await options(row, it.o || d.shoes, maxW, it.st, it.sel); }
    else if (it.t === "list") { row.name = "行 · 清单卡"; await listCard(row, d.list, maxW, it.pos, it.st, it.sel); }
    else if (it.t === "link") { row.name = "行 · 链接卡"; await linkCard(row, d.link, maxW, it.pos); }
    else if (it.t === "letter") { row.name = "行 · 简报卡"; await letterCard(row, d.letter, maxW, it.pos); }
    else if (it.t === "idea") { row.name = "行 · 点子卡"; await ideaCard(row, d.idea, maxW, it.pos, it.st); }
    else if (it.t === "map") { row.name = "行 · 地点卡"; await mapCard(row, d[it.k || "map"], maxW, it.pos); }
    prev = it;
  }
}
const SC = {
  zh: {
    opt: { label: "选项卡 · 可选（追问的答案是几个短选项）", items: [
      { t: "time", s: "14:05" }, { t: "u", c: "帮我买双鞋" },
      { t: "a", c: "好。先定个类型，想要哪种？" }, { t: "opt", st: "idle" }] },
    optDone: { label: "选项卡 · 已选、下一组发送中、回复中置灰", items: [
      { t: "time", s: "14:05" }, { t: "u", c: "帮我买双鞋" },
      { t: "a", c: "好。先定个类型，想要哪种？" }, { t: "opt", st: "done", sel: 0 },
      { t: "u", c: "运动鞋" },
      { t: "a", c: "主要用来跑步还是日常穿？" }, { t: "opt", o: ["跑步", "日常通勤", "都要兼顾"], st: "sending", sel: 0 },
      { t: "u", c: "跑步" },
      { t: "a", c: "预算大概多少？", stream: true }, { t: "opt", o: ["500 以内", "500–1000", "1000 以上"], st: "busy" }] },
    list: { label: "清单卡（点一项代发）+ 链接卡（只显示域名）", items: [
      { t: "time", s: "周五 20:12" }, { t: "u", c: "周末带孩子去哪儿玩？北京市里" },
      { t: "a", c: "挑了三个市里的，天气预报周六晴。" }, { t: "list", st: "done", sel: 1 },
      { t: "u", c: "中国科学技术馆" },
      { t: "a", c: "科技馆要提前一天实名预约，周六上午的场次还有。" }, { t: "link" },
      { t: "a", c: "约好了告诉我，我把路线和闭馆时间发你。" }] },
    letter: { label: "简报卡 · 要点结果直接出卡（F49）", items: [
      { t: "time", s: "今天 09:30" },
      { t: "idea", st: "done" },
      { t: "u", c: "就这么办" },
      { t: "a", c: "整理好了，按你最近六周的跑量排的。" }, { t: "letter" },
      { t: "a", c: "要不要比赛前一天晚上再提醒你一遍？" }] },
    idea: { label: "聊天点子卡 · 未开始 / 进行中", items: [
      { t: "time", s: "今天 08:10" },
      { t: "a", c: "看了你这几周的跑步记录，有个想法：" }, { t: "idea", st: "new" },
      { t: "time", s: "09:30" },
      { t: "idea", st: "run" }] },
    map: { label: "地点卡 · 多个地点", items: [
      { t: "time", s: "周二 18:40" }, { t: "u", c: "周三晚上找个安静点的本帮菜" },
      { t: "a", c: "这两家都安静，周三晚上还有位。" }, { t: "map" },
      { t: "a", c: "订哪家？" }, { t: "opt", o: ["老吉士酒家", "鹭鹭酒家"], st: "idle" }] },
  },
  en: {
    opt: { label: "Options card · ready", items: [
      { t: "time", s: "2:05 PM" }, { t: "u", c: "Help me buy a pair of shoes" },
      { t: "a", c: "Sure. What kind are you after?" }, { t: "opt", st: "idle" }] },
    optDone: { label: "Options card · picked, sending, greyed while replying", items: [
      { t: "time", s: "2:05 PM" }, { t: "u", c: "Help me buy a pair of shoes" },
      { t: "a", c: "Sure. What kind are you after?" }, { t: "opt", st: "done", sel: 0 },
      { t: "u", c: "Running shoes" },
      { t: "a", c: "Mostly for running, or everyday wear too?" }, { t: "opt", o: ["Running", "Commuting", "Both"], st: "sending", sel: 0 },
      { t: "u", c: "Running" },
      { t: "a", c: "Roughly what's your budget?", stream: true }, { t: "opt", o: ["Under ¥500", "¥500–1,000", "Over ¥1,000"], st: "busy" }] },
    letter: { label: "Briefing card · points shown in chat (F49)", items: [
      { t: "time", s: "Today 9:30 AM" },
      { t: "idea", st: "done" },
      { t: "u", c: "Let's do it" },
      { t: "a", c: "Done. It's based on your last six weeks of running." }, { t: "letter" },
      { t: "a", c: "Want a reminder the night before the race?" }] },
    map: { label: "Places card · several places", items: [
      { t: "time", s: "Tue 6:40 PM" }, { t: "u", c: "Find a quiet Shanghainese place for Wednesday night" },
      { t: "a", c: "Both are quiet and still have tables on Wednesday." }, { t: "map" },
      { t: "a", c: "Which one should I book?" }, { t: "opt", o: ["Lao Jishi", "Lulu Restaurant"], st: "idle" }] },
  },
};

// ---------- 画面 ----------
function circleBtn(parent, name, k, d = 44) { const b = box(parent, name, d, d, solid(WHITE), d / 2); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, k, 20, INK, k === "more" ? 2.8 : 1.8); return b; }
async function avatar(parent) {
  if (!avatarSrc) { await TS(parent, "Puse", "type-card-title"); return; }
  const a = avatarSrc.clone(); parent.appendChild(a);
  for (const x of a.findAll(n => n.type === "TEXT" && /Muse/.test(n.characters))) { await figma.loadFontAsync(x.fontName); x.characters = x.characters.replace(/Muse/g, "Puse"); for (const p of a.findAll(n => n.name === "标题胶囊")) p.fills = []; }
}
async function composer(parent, padX) {
  const w = AL(parent, "输入栏（归 chat-composer）", "HORIZONTAL", { pad: [8, padX, 8, padX] }); fillW(w);
  const c = AL(w, "输入框", "HORIZONTAL", { pad: [6, 6, 6, 6], gap: 8, fill: solid(WHITE), r: 24, stroke: "#E3E5E8", cross: "CENTER" }); c.layoutSizingHorizontal = "FILL";
  const p = box(c, "添加", 36, 36, null, 18); ic(p, "plus", 20, SEC);
  const t = await TS(c, LBL.ph, "type-body", TER); t.layoutSizingHorizontal = "FILL";
  const s = box(c, "发送", 36, 36, solid("#000000", 0.08), 18); ic(s, "up", 18, TER, 2);
}
// §7.4 简报阅读层：Android 全屏 sheet，桌面居中对话框；关掉回到原滚动位置；正文复用产物预览的 markdown 阅读器
async function reader(f, and) {
  const sc = figma.createRectangle(); sc.name = "遮罩"; f.appendChild(sc); sc.layoutPositioning = "ABSOLUTE"; sc.resize(f.width, f.height); sc.x = 0; sc.y = 0; sc.fills = [solid("#000000", 0.32)];
  const W = and ? f.width : 680;
  const d = AL(f, "简报阅读层（" + (and ? "全屏 sheet" : "对话框") + "）", "VERTICAL", { gap: 12, pad: and ? [12, 20, 32, 20] : [20, 28, 32, 28], fill: solid(WHITE) });
  d.layoutPositioning = "ABSOLUTE"; d.counterAxisSizingMode = "FIXED"; d.resize(W, 10); d.primaryAxisSizingMode = "AUTO";
  if (and) { d.topLeftRadius = d.topRightRadius = 24; } else { d.cornerRadius = 24; d.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.18 }, offset: { x: 0, y: 10 }, radius: 30, spread: 0, visible: true, blendMode: "NORMAL" }]; }
  if (and) { const gw = AL(d, "拖动条", "HORIZONTAL", { align: "CENTER" }); fillW(gw); const g = figma.createRectangle(); g.name = "把手"; g.resize(36, 4); g.cornerRadius = 2; g.fills = [solid("#000000", 0.15)]; gw.appendChild(g); }
  const h = AL(d, "顶栏", "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(h);
  const t = await TS(h, dd().letter.title, "type-card-title", INK, { maxLines: 1 }); t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT";
  circleBtn(h, ct().close, "close", 36);
  const body = AL(d, "正文（markdown）", "VERTICAL"); fillW(body);
  await blocks(body, dd().reader, W - (and ? 40 : 56));
  if (and) { d.primaryAxisSizingMode = "FIXED"; d.resize(W, f.height - 44); d.x = 0; d.y = 44; } else { d.x = Math.round((f.width - W) / 2); d.y = Math.round((f.height - d.height) / 2); }
}
async function screen(and, L, key, o = {}) {
  lang = L; LBL = TXT[L];
  const scn = SC[L][key];
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${CW}${and ? "Android" : "桌面"} · ${L === "zh" ? "中文" : "English"} · ${o.reader ? (L === "zh" ? "简报阅读层" : "Briefing reader") : scn.label}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f;
  if (!and) {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); if (navComp) f.appendChild(nav);
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [16, 32, 20, 32], gap: 8 }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
    const top = AL(col, "顶部", "HORIZONTAL", { cross: "CENTER", gap: 10 }); await avatar(top);
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "19:28", "type-caption", INK);
    const t = AL(f, "顶部栏", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER", gap: 10 }); fillW(t);
    circleBtn(t, "菜单", "menu"); spacer(t); await avatar(t); spacer(t); circleBtn(t, "更多", "more");
  }
  const sc = AL(col, "消息列表", "VERTICAL", { pad: [8, and ? 16 : 0, 12, and ? 16 : 0], align: "MAX" });
  sc.clipsContent = true;
  if (and) fillW(sc); else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); }
  sc.layoutSizingVertical = "FILL";
  const list = AL(sc, "消息", "VERTICAL"); fillW(list);
  await cwThread(list, scn.items.map(x => ({ ...x })), and ? 334 : 600);
  if (and) await composer(f, 12);
  else { const w = AL(col, "输入栏 760", "VERTICAL"); w.counterAxisSizingMode = "FIXED"; w.resize(760, 10); w.primaryAxisSizingMode = "AUTO"; await composer(w, 0); }
  const bar = and && barOf("聊天");
  if (bar) { const b = bar.createInstance(); f.appendChild(b); fillW(b); }
  if (o.reader) await reader(f, and);
  return f;
}

// ---------- 第 0 页组件表 ----------
async function components(y0) {
  lang = "zh"; LBL = TXT.zh;
  const sheet = AL(p0, CW + "组件", "VERTICAL", { gap: 40, pad: [40, 40, 40, 40], fill: solid(WHITE), r: 24 });
  sheet.x = 80; sheet.y = y0;
  await TS(sheet, "选项卡与富卡片 · 组件（规格 specs/cards-widgets.md §3–§13）", "type-page-title");
  const sec = async (title) => { const s = AL(sheet, title, "VERTICAL", { gap: 16 }); await TS(s, title, "type-section", SEC); return AL(s, "内容", "HORIZONTAL", { gap: 24, cross: "MIN" }); };
  const out = [];
  const comp = (node, name) => { const c = figma.createComponentFromNode(node); c.name = name; out.push(c); return c; };
  const Wc = 334, d = D.zh;
  const r1 = await sec("卡片外壳 · agent 气泡同色、圆角 24、无阴影；头部 40×40 图标块 + 标题 / 副标题 / 补充；主操作全宽胶囊高 44、文字居中");
  const sh = shell(r1, "卡片外壳", Wc); await head(sh, { icon: "file", title: "标题 type-card-title", sub: "副标题 type-body 次要色", extra: "补充 type-caption" }); await action(sh, "主操作"); comp(sh, "卡片 / 外壳");
  const r2 = await sec("选项卡 · 不显示 prompt；竖排浅灰胶囊、最小高 44、文字居左；选中主色浅底 + 行尾 ✓，其余 40%");
  for (const [st, n] of [["idle", "可选"], ["busy", "回复中置灰"], ["sending", "发送中"], ["done", "已选"]]) comp(await options(r2, d.shoes, Wc, st, 0), "选项卡 / " + n);
  const r3 = await sec("清单卡 · 有标题才显示；send 项行尾箭头、url 项外链；每张只能点一项");
  const ro = { title: "", items: d.list.items.map(([a, b]) => [a, b, "none"]) };
  comp(await listCard(r3, ro, Wc, "单", "ro"), "清单卡 / 只读（无标题）");
  comp(await listCard(r3, { ...d.list, items: [...d.list.items.slice(0, 2), ["科技馆官网", "cstm.org.cn", "url"]] }, Wc, "单", "idle"), "清单卡 / 可点（send + url）");
  comp(await listCard(r3, d.list, Wc, "单", "done", 1), "清单卡 / 已点");
  const r4 = await sec("链接卡 · 只显示域名、整卡可点（替换 M1 的白底阴影版）；简报卡 · 要点与来源 / 只有预览");
  comp(await linkCard(r4, d.link, Wc), "链接卡");
  comp(await linkCard(r4, { title: "cstm.org.cn", domain: "cstm.org.cn" }, Wc), "链接卡 / 没有标题和描述");
  comp(await letterCard(r4, d.letter, Wc), "简报卡 / 要点与来源");
  comp(await letterCard(r4, d.letter, Wc, "单", { preview: true }), "简报卡 / 只有预览");
  const r5 = await sec("聊天点子卡（样式归 ideas-cards）· 地点卡 · 单个 / 多个");
  for (const [st, n] of [["new", "未开始"], ["run", "进行中"], ["done", "已完成"]]) comp(await ideaCard(r5, d.idea, Wc, "单", st), "聊天点子卡 / " + n);
  comp(await mapCard(r5, d.map1, Wc), "地点卡 / 单个地点");
  comp(await mapCard(r5, d.map, Wc), "地点卡 / 多个地点");
  const r6 = await sec("失败提示（按错误码；already_selected 不提示，按服务端状态刷新）· 中文 / English");
  const tz = AL(r6, "中文", "VERTICAL", { gap: 10 }), te = AL(r6, "English", "VERTICAL", { gap: 10 });
  for (const k of ["busy", "gone", "retry", "linkFail", "mapFail", "ideaGone"]) { comp(await toast(tz, CT.zh[k], k !== "busy"), "提示 / " + k); lang = "en"; await toast(te, CT.en[k], k !== "busy"); lang = "zh"; }
  return out.length;
}
// 幂等：删三页上本项的顶层节点
for (const pg of [p0, p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(CW)) n.remove();
const ZH = [["opt"], ["optDone"], ["list"], ["letter"], ["letter", { reader: true }], ["idea"], ["map"]];
const EN = [["opt"], ["optDone"], ["letter"], ["letter", { reader: true }], ["map"]];
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "选项卡与富卡片（规格 specs/cards-widgets.md §3–§13；F25 F49）"; label.name = CW + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [L, keys] of [["zh", ZH], ["en", EN]]) {
    let x = left, rowH = 0;
    for (const [k, o] of keys) {
      const f = await screen(and, L, k, o || {}); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push({ id: f.id, name: f.name });
    }
    y += rowH + 200;
  }
}
const bottom0 = Math.max(0, ...p0.children.map(n => n.y + n.height));
const nComp = await components(bottom0 + 200);
return { bar: !!barSet, nav: !!navComp, avatar: !!avatarSrc, styles: Object.keys(ST).length, n: out.length, comps: nComp, frames: out };
