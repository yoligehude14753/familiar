const VARIANT = "android";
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
// 干什么：memory-ui 记忆页的子页面与状态 frame（specs/memory-ui.md §2、E20–E21、E27）：搜索结果 / 无结果、记忆库条目页 / 空、全文编辑页（关于你、说话方式）、离开确认、冲突、断线只读、人物与圈子分区 / 空、人物详情、圈子详情、忘掉确认、技能页，名字前缀 "memory-ui/"。记忆页首页由 memory-page.js（"memory-page/"）负责，这里不重画
// 怎么跑：sh memory-ui-run.sh android|mac（拼 VARIANT + lib.js + 本文件后经 codex figma MCP 执行；幂等：先删本页 "memory-ui/" 开头的顶层节点再建）
// 需要：lib.js；本地 text styles type-*（type-styles.js）；第 0 页组件「导航 / 侧边栏 · 桌面」（nav.js）；A1 45:2、M1 20:2 取底色
const PFX = "memory-ui/";
const ACC = "#0860F0", SEC = "#5B5E62", TER = "#7A7C80", LINE = "#E3E5E8", RED = "#C4352B";
const styles = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); styles[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (styles[st]) await t.setTextStyleIdAsync(styles[st]);
  t.fills = [solid(color)];
  t.textAlignHorizontal = o.align ?? "LEFT";
  return t;
}
const P = { chev: "M9 18l6-6-6-6", back: "M15 18l-6-6 6-6", more: "M5 12h.01M12 12h.01M19 12h.01", search: "M21 21l-4.3-4.3M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16Z", close: "M6 6l12 12M18 6L6 18" };
function ic(parent, k, size = 20, color = INK) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${P[k]}"/></svg>`, "图标/" + k);
}
// 文案：与 web/src/pages/Memory.tsx、People.tsx、Skills.tsx + i18n/en.ts，Android strings_memory.xml、strings_people.xml 一致
const L = {
  zh: { top: "记忆", search: "搜索记忆", clear: "清除", noHit: "没有找到相关的记忆", long: "长期记忆", bankT: "记忆库", bankEmpty: "这里还没有内容",
    exp: "经历", about: "关于你", soul: "说话方式", save: "保存", careful: "谨慎修改：改动从下一条消息起生效，会改变它说话的方式和它是谁。",
    offline: "连接断了，恢复后才能修改", changed: "刚刚被改过了", latest: "载入最新",
    leaveT: "放弃修改？", leaveB: "你改的内容还没保存。", keep: "继续编辑", discard: "放弃",
    confT: "刚刚被改过了", confB: "你编辑的时候，我也改了这里。用最新的内容，还是用你的修改覆盖？", useLatest: "用最新的", overwrite: "用我的覆盖",
    people: "人物", groups: "圈子", peopleEmpty: "还没有记下谁。聊天里提到身边的人，我会慢慢整理。", updated: "更新于 ",
    pSec: { facts: "基本情况", history: "往事", relationship: "关系", in_common: "共同点", open_threads: "未了的事", strengthening: "可以做的事" },
    gSec: { purpose: "是什么", members: "成员", dynamics: "怎么相处", themes: "常聊的" },
    forgetP: "忘掉这个人", forgetG: "忘掉这个圈子", forgetPQ: "忘掉这个人？", forgetPB: "忘掉后，记忆和日记里关于 TA 的内容会一起删掉，以后整理时也不会再记回来。聊天记录不受影响。",
    cancel: "取消", forget: "忘掉", skills: "技能", skillsIntro: "我做事时会用到的方法。用得多了、做成了，我会自己学会新的。", builtin: "自带", learned: "学到的" },
  en: { top: "Memory", search: "Search memories", clear: "Clear", noHit: "No memories match", long: "Long-term memory", bankT: "Memory bank", bankEmpty: "Nothing here yet",
    exp: "Experiences", about: "About you", soul: "How I talk", save: "Save", careful: "Access with care: changes take effect from the next message and change how it talks and who it is.",
    offline: "Disconnected. You can edit once it's back.", changed: "This just changed", latest: "Load latest",
    leaveT: "Discard changes?", leaveB: "Your changes haven't been saved.", keep: "Keep editing", discard: "Discard",
    confT: "This just changed", confB: "I changed this while you were editing. Use the latest version, or overwrite it with yours?", useLatest: "Use latest", overwrite: "Overwrite with mine",
    people: "People", groups: "Groups", peopleEmpty: "No one here yet. As you mention people in chat, I'll keep notes on them.", updated: "Updated ",
    pSec: { facts: "Facts", history: "History", relationship: "Relationship", in_common: "In common", open_threads: "Open threads", strengthening: "Ideas to stay close" },
    gSec: { purpose: "About", members: "Members", dynamics: "Dynamics", themes: "Themes" },
    forgetP: "Forget this person", forgetG: "Forget this group", forgetPQ: "Forget this person?", forgetPB: "I'll delete what I've noted about them in my memory and diary, and won't pick it up again later. Your chats stay as they are.",
    cancel: "Cancel", forget: "Forget", skills: "Skills", skillsIntro: "Ways of doing things I use when I work. As I get things done, I learn new ones.", builtin: "Built-in", learned: "Learned" },
};
// 示例（自定内容）
const C = {
  zh: { q: "猫", noQ: "护照",
    hits: [["养了一只叫团子的橘猫", "团子今天又把杯子推下去了", "10月5日"], ["团子每年 3 月打疫苗", "提醒我3月带团子打疫苗", "9月12日"]],
    bankHit: "10月5日 团子把杯子推下桌，你笑了半天",
    bank: ["10月26日 和老同学在外滩吃饭，聊到换工作", "10月20日 第一次跑进半马 6 分配速", "10月5日 团子把杯子推下桌，你笑了半天", "9月28日 搬到徐汇的新家"],
    user: "称呼：小林\n时区：Asia/Shanghai\n在上海做产品经理，11 月 14 日下午有面试\n只喝美式，不吃香菜\n回复要短一点",
    soulBody: "说话简短直接，先给结论。\n用朋友的口气，不用客服腔。\n不确定就直说不知道。",
    roster: [["周杰", "阿杰", "大学室友，在杭州做设计"], ["林晓梅", "妈妈", "住在宁波，每周日晚上视频"]], groupsR: [["周末跑团", "", "每周六早上江边 10 公里"]],
    pHit: ["林晓梅", "妈妈", "住在宁波，每周日晚上视频"],
    person: { name: "周杰", nick: "阿杰", sum: "大学室友，在杭州做设计", upd: "10月28日",
      facts: "在杭州一家设计公司做品牌设计\n生日 4 月 9 日\n养了一只柯基", history: "大学四年同一间宿舍\n2023 年一起去了趟大理", in_common: "都喜欢跑步，都在追同一部剧",
      open: [["说好 11 月来上海找你吃饭", false], ["还他上次垫的演唱会门票钱", true]] },
    group: { name: "周末跑团", sum: "每周六早上江边 10 公里", upd: "10月26日", purpose: "几个朋友组的跑步群，每周六早上 7 点在徐汇滨江集合",
      members: [["周杰", "大学室友，在杭州做设计", true], ["小王", "团里配速最快的", false]], themes: "报名马拉松\n跑完去哪吃早饭" },
    skills: [["自带", [["目标", "帮你把目标定清楚，按你定的界限一步步推进。"], ["学会新做法", "一件事做成了、以后还会再做，我会把做法记下来，下次照着做。"], ["邮件和日程晨报", "把最近一天的重要邮件和今明两天的日程整理成一份简短晨报。"]]],
      ["学到的", [["周报整理", "每周五把这周做完的事整理成一段，按你习惯的格式。"]]]] },
  en: { q: "cat", noQ: "passport",
    hits: [["Has an orange cat named Tuanzi", "Tuanzi knocked my cup off the table again", "Oct 5"], ["Tuanzi gets vaccinated every March", "Remind me to take Tuanzi for shots in March", "Sep 12"]],
    bankHit: "Oct 5 Tuanzi knocked a cup off the table and you laughed for ages",
    bank: ["Oct 26 Dinner on the Bund with an old classmate, talked about changing jobs", "Oct 20 First half-marathon pace under 6:00", "Oct 5 Tuanzi knocked a cup off the table and you laughed for ages", "Sep 28 Moved into the new place in Xuhui"],
    user: "What to call them: Lin\nTimezone: Asia/Shanghai\nProduct manager in Shanghai, interview on the afternoon of Nov 14\nOnly drinks americanos, skips cilantro\nWants short replies",
    soulBody: "Keep it short and direct. Lead with the answer.\nTalk like a friend, not customer support.\nIf unsure, say so.",
    roster: [["Zhou Jie", "AJ", "College roommate, designer in Hangzhou"], ["Lin Xiaomei", "Mom", "Lives in Ningbo, video call every Sunday night"]], groupsR: [["Weekend running club", "", "10K by the river every Saturday morning"]],
    pHit: ["Lin Xiaomei", "Mom", "Lives in Ningbo, video call every Sunday night"],
    person: { name: "Zhou Jie", nick: "AJ", sum: "College roommate, designer in Hangzhou", upd: "Oct 28",
      facts: "Brand designer at a studio in Hangzhou\nBirthday April 9\nHas a corgi", history: "Shared a dorm room for all four years of college\nWent to Dali together in 2023", in_common: "Both run, both watching the same show",
      open: [["Said he'd come to Shanghai for dinner in November", false], ["Pay him back for the concert ticket", true]] },
    group: { name: "Weekend running club", sum: "10K by the river every Saturday morning", upd: "Oct 26", purpose: "A few friends who run together, meeting at the Xuhui riverside at 7 every Saturday",
      members: [["Zhou Jie", "College roommate, designer in Hangzhou", true], ["Xiao Wang", "Fastest pace in the club", false]], themes: "Signing up for a marathon\nWhere to get breakfast after" },
    skills: [["Built-in", [["Goals", "I help you pin down a goal and work toward it step by step, within the limits you set."], ["Learning new ways to help", "When something works and is likely to come up again, I write down how I did it and follow that next time."], ["Mail and calendar briefing", "I sum up the important mail from the past day and your calendar for today and tomorrow in a short briefing."]]],
      ["Learned", [["Weekly report", "Every Friday I sum up what got done this week, in the format you like."]]]] },
};
function circle(parent, name, k, show = true) {
  const b = box(parent, name, 40, 40, show ? solid("#000000", 0.05) : null, 20);
  if (show) ic(b, k, 20); return b;
}
// 页头：圆形返回钮 + 居中标题 + 右侧（保存 / 占位）
async function topBar(parent, title, padX, right) {
  const t = AL(parent, "顶栏", "HORIZONTAL", { pad: [8, padX, 8, padX], cross: "CENTER" }); fillW(t);
  circle(t, "返回", "back"); spacer(t);
  await TS(t, title, "type-card-title"); spacer(t);
  if (right) { const r = box(t, "保存" + (right.on ? "" : "（不可用）"), 56, 40, null, 20); await TS(r, right.s, "type-body", right.on ? ACC : TER); }
  else circle(t, "占位", "more", false);
}
function whiteCard(parent, name, gap = 0, pad = [4, 16, 4, 16]) {
  const c = AL(parent, name, "VERTICAL", { gap, pad, fill: solid("#FFFFFF"), r: 18, stroke: LINE }); fillW(c); return c;
}
function underline(r) { r.strokes = [solid(LINE)]; r.strokeTopWeight = 0; r.strokeLeftWeight = 0; r.strokeRightWeight = 0; r.strokeBottomWeight = 1; }
async function row(parent, text, last, o = {}) {
  const r = AL(parent, "条目 · " + text, "HORIZONTAL", { gap: 8, pad: [12, 0, 12, 0] }); fillW(r);
  if (!last) underline(r);
  const col = AL(r, "文字", "VERTICAL", { gap: 6 }); fillW(col);
  await TS(col, text, "type-body", INK, { fill: true });
  if (o.quote) {
    const q = AL(col, "原话", "HORIZONTAL", { pad: [0, 0, 0, 10] }); fillW(q);
    q.strokes = [solid("#D5D7DB")]; q.strokeLeftWeight = 2; q.strokeTopWeight = 0; q.strokeRightWeight = 0; q.strokeBottomWeight = 0;
    await TS(q, "“" + o.quote + "”", "type-caption", SEC, { fill: true });
  }
  if (o.sub) await TS(col, o.sub, "type-caption", TER, { fill: true });
  const b = box(r, "更多", 32, 32, null, 16); ic(b, "more", 18, TER);
}
async function searchBox(parent, lang, q) {
  const b = AL(parent, "搜索框（有输入）", "HORIZONTAL", { gap: 8, pad: [10, 14, 10, 14], fill: solid("#000000", 0.05), r: 22, cross: "CENTER" }); fillW(b);
  ic(b, "search", 18, TER); const t = await TS(b, q, "type-body", INK); t.layoutGrow = 1;
  const c = box(b, "清除（" + L[lang].clear + "）", 20, 20, solid("#000000", 0.08), 10); ic(c, "close", 12, SEC);
}
async function section(parent, title) {
  const w = AL(parent, "分区 · " + title, "VERTICAL", { gap: 8 }); fillW(w);
  await TS(w, title, "type-section", SEC); return w;
}
async function searchHits(sc, lang) {
  const l = L[lang], c = C[lang];
  await searchBox(sc, lang, c.q);
  const a = whiteCard(await section(sc, l.long), "白卡");
  for (const [i, h] of c.hits.entries()) await row(a, h[0], i === c.hits.length - 1, { quote: h[1], sub: h[2] });
  const b = whiteCard(await section(sc, l.bankT), "白卡");
  await row(b, c.bankHit, true, { sub: l.exp });
}
async function searchNone(sc, lang) {
  await searchBox(sc, lang, C[lang].noQ);
  await TS(sc, L[lang].noHit, "type-body", SEC, { fill: true });
}
async function bankPage(sc, lang, emptyState) {
  if (emptyState) { await TS(sc, L[lang].bankEmpty, "type-body", SEC, { fill: true }); return; }
  const c = whiteCard(sc, "白卡"); const it = C[lang].bank;
  for (const [i, s] of it.entries()) await row(c, s, i === it.length - 1);
}
async function note(sc, s, action) {
  const n = AL(sc, "提示条", "HORIZONTAL", { gap: 8, pad: [10, 14, 10, 14], fill: solid("#000000", 0.04), r: 12, cross: "CENTER" }); fillW(n);
  const t = await TS(n, s, "type-caption", SEC); t.layoutGrow = 1;
  if (action) await TS(n, action, "type-caption", ACC);
}
async function editor(sc, body, focus, ro) {
  const a = AL(sc, "多行输入框" + (ro ? "（只读）" : ""), "VERTICAL", { pad: [14, 16, 14, 16], fill: solid(ro ? "#F4F5F6" : "#FFFFFF"), r: 14, stroke: focus ? ACC : LINE }); fillW(a);
  a.minHeight = 420;
  await TS(a, body, "type-body", ro ? SEC : INK, { fill: true });
}
function shadow(n) { n.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.14 }, offset: { x: 0, y: 8 }, radius: 24, spread: 0, visible: true, blendMode: "NORMAL" }]; }
function scrim(frame) {
  const s = figma.createRectangle(); s.name = "压暗"; frame.appendChild(s); s.layoutPositioning = "ABSOLUTE";
  s.resize(frame.width, frame.height); s.x = 0; s.y = 0; s.fills = [solid("#000000", 0.32)];
}
function pill(parent, name, bg) { return AL(parent, name, "HORIZONTAL", { pad: [10, 20, 10, 20], fill: solid(bg.c, bg.o ?? 1), r: 20, cross: "CENTER" }); }
async function dialog(frame, title, body, btns, AND) {
  scrim(frame);
  const w = AND ? 340 : 420;
  const d = AL(frame, "对话框 · " + title, "VERTICAL", { gap: 10, pad: [22, 22, 18, 22], fill: solid("#FFFFFF"), r: 22 });
  d.layoutPositioning = "ABSOLUTE"; d.counterAxisSizingMode = "FIXED"; d.resize(w, 10); shadow(d);
  await TS(d, title, "type-card-title", INK, { fill: true });
  await TS(d, body, "type-body", SEC, { fill: true });
  const b = AL(d, "按钮", "HORIZONTAL", { gap: 8, pad: [6, 0, 0, 0] }); fillW(b); spacer(b);
  for (const [s, kind] of btns) {
    const bg = kind === "danger" ? { c: RED } : kind === "primary" ? { c: ACC } : { c: "#000000", o: 0.06 };
    await TS(pill(b, s, bg), s, "type-body", kind ? "#FFFFFF" : INK);
  }
  d.x = (frame.width - w) / 2 + (AND ? 0 : 106); d.y = AND ? 300 : 260;
}
// 人物行：名字 + 灰字昵称、一行摘要、右侧 ›（web NavRow / Android PeopleScreen 同一结构）
async function navRow(parent, name, nick, sub, last) {
  const r = AL(parent, "行 · " + name, "HORIZONTAL", { gap: 8, pad: [12, 0, 12, 0], cross: "CENTER" }); fillW(r);
  if (!last) underline(r);
  const col = AL(r, "文字", "VERTICAL", { gap: 4 }); fillW(col);
  const h = AL(col, "名字", "HORIZONTAL", { gap: 6, cross: "CENTER" });
  await TS(h, name, "type-body", INK); if (nick && nick !== name) await TS(h, nick, "type-body", TER);
  if (sub) await TS(col, sub, "type-caption", SEC, { fill: true });
  ic(r, "chev", 18, TER);
}
async function rosterPart(sc, lang, emptyState) {
  const l = L[lang], c = C[lang];
  const a = await section(sc, l.people);
  if (emptyState) { await TS(a, l.peopleEmpty, "type-body", SEC, { fill: true }); return; }
  const ca = whiteCard(a, "白卡"); for (const [i, r] of c.roster.entries()) await navRow(ca, r[0], r[1], r[2], i === c.roster.length - 1);
  const cb = whiteCard(await section(sc, l.groups), "白卡"); for (const [i, r] of c.groupsR.entries()) await navRow(cb, r[0], r[1], r[2], i === c.groupsR.length - 1);
}
async function textCard(parent, body) { const k = whiteCard(parent, "白卡", 0, [14, 16, 14, 16]); await TS(k, body, "type-body", INK, { fill: true }); return k; }
// 「未了的事」里的 - [ ] / - [x]：只读勾选
async function checks(parent, items) {
  const k = whiteCard(parent, "白卡", 8, [14, 16, 14, 16]);
  for (const [s, done] of items) {
    const r = AL(k, "勾选 · " + s, "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(r);
    const b = box(r, done ? "已勾" : "未勾", 16, 16, done ? solid(TER) : null, 4); if (!done) b.strokes = [solid(TER)]; b.strokeWeight = 1.5;
    await TS(r, s, "type-body", done ? TER : INK, { fill: true });
  }
}
async function headCard(sc, lang, m) {
  const k = whiteCard(sc, "名片", 6, [16, 16, 16, 16]);
  const h = AL(k, "名字", "HORIZONTAL", { gap: 8, cross: "CENTER" });
  await TS(h, m.name, "type-card-title", INK); if (m.nick) await TS(h, m.nick, "type-body", TER);
  await TS(k, m.sum, "type-body", SEC, { fill: true });
  await TS(k, L[lang].updated + m.upd, "type-caption", TER);
}
async function dangerRow(sc, s) { const k = whiteCard(sc, "白卡", 0, [14, 16, 14, 16]); await TS(k, s, "type-body", RED, { fill: true }); }
async function personPage(sc, lang) {
  const l = L[lang], m = C[lang].person;
  await headCard(sc, lang, m);
  await textCard(await section(sc, l.pSec.facts), m.facts);
  await textCard(await section(sc, l.pSec.history), m.history);
  await textCard(await section(sc, l.pSec.in_common), m.in_common);
  await checks(await section(sc, l.pSec.open_threads), m.open);
  await dangerRow(sc, l.forgetP);
}
async function groupPage(sc, lang) {
  const l = L[lang], g = C[lang].group;
  await headCard(sc, lang, g);
  await textCard(await section(sc, l.gSec.purpose), g.purpose);
  const k = whiteCard(await section(sc, l.gSec.members), "白卡");
  for (const [i, [n, sub, link]] of g.members.entries()) {
    if (link) await navRow(k, n, "", sub, i === g.members.length - 1);
    else { const r = AL(k, "成员 · " + n, "VERTICAL", { gap: 4, pad: [12, 0, 12, 0] }); fillW(r); if (i < g.members.length - 1) underline(r);
      await TS(r, n, "type-body", INK); await TS(r, sub, "type-caption", SEC, { fill: true }); }
  }
  await textCard(await section(sc, l.gSec.themes), g.themes);
  await dangerRow(sc, l.forgetG);
}
async function skillsPage(sc, lang) {
  const l = L[lang];
  await TS(sc, l.skillsIntro, "type-body", SEC, { fill: true });
  for (const [g, xs] of C[lang].skills) {
    const k = whiteCard(await section(sc, g), "白卡");
    for (const [i, [t, sub]] of xs.entries()) {
      const r = AL(k, "技能 · " + t, "VERTICAL", { gap: 4, pad: [12, 0, 12, 0] }); fillW(r); if (i < xs.length - 1) underline(r);
      await TS(r, t, "type-body", INK); await TS(r, sub, "type-caption", SEC, { fill: true });
    }
  }
}
// 画面表：标题、右侧保存、内容、浮层
const NAME = { roster: "记忆页 · 人物与圈子", rosterEmpty: "记忆页 · 人物空", person: "人物详情", forgetP: "忘掉这个人确认", group: "圈子详情", skills: "技能", hits: "搜索结果", none: "搜索无结果", bank: "记忆库 · 经历", bankEmpty: "记忆库 · 空", user: "编辑关于你", leave: "离开确认", conflict: "保存冲突", offline: "断线只读", soul: "编辑说话方式（谨慎修改）" };
async function build(f, wrap, lang, key, AND) {
  const l = L[lang], c = C[lang];
  const title = key === "hits" || key === "none" || key.startsWith("roster") ? l.top : key === "person" || key === "forgetP" ? c.person.name : key === "group" ? c.group.name : key === "skills" ? l.skills : key.startsWith("bank") ? l.exp : key === "soul" ? l.soul : l.about;
  const right = ["user", "leave", "conflict", "offline", "soul"].includes(key) ? { s: l.save, on: key !== "offline" && key !== "soul" } : null;
  await topBar(wrap, title, AND ? 12 : 0, right);
  const sc = AL(wrap, "滚动区", "VERTICAL", { gap: 20, pad: [8, AND ? 16 : 0, 28, AND ? 16 : 0] }); fillW(sc);
  if (key.startsWith("roster")) await rosterPart(sc, lang, key === "rosterEmpty");
  else if (key === "person" || key === "forgetP") await personPage(sc, lang);
  else if (key === "group") await groupPage(sc, lang);
  else if (key === "skills") await skillsPage(sc, lang);
  else if (key === "hits") await searchHits(sc, lang);
  else if (key === "none") await searchNone(sc, lang);
  else if (key === "bank" || key === "bankEmpty") await bankPage(sc, lang, key === "bankEmpty");
  else {
    sc.itemSpacing = 12;
    if (key === "offline") await note(sc, l.offline);
    if (key === "conflict") await note(sc, l.changed, l.latest);
    if (key === "soul") await note(sc, l.careful);
    const edited = key === "soul" ? c.soulBody : c.user + (key === "offline" ? "" : lang === "zh" ? "\n周末常去江边跑步" : "\nRuns by the river on weekends");
    await editor(sc, edited, key === "user" || key === "leave" || key === "conflict", key === "offline");
  }
}
const AND = VARIANT === "android";
const SETS = AND
  ? [["zh", ["hits", "none", "bank", "bankEmpty", "user", "leave", "conflict", "offline", "soul"]], ["zh", ["roster", "rosterEmpty", "person", "forgetP", "group", "skills"]],
     ["en", ["hits", "user", "conflict", "roster", "person", "skills"]]]
  : [["zh", ["hits", "bank", "user", "conflict", "offline"]], ["zh", ["roster", "person", "forgetP", "group", "skills"]], ["en", ["hits", "conflict", "person", "skills"]]];
const pg = await figma.getNodeByIdAsync(AND ? "1:3" : "1:2");
await figma.setCurrentPageAsync(pg);
const bgSrc = await figma.getNodeByIdAsync(AND ? "45:2" : "20:2");
const BG = JSON.parse(JSON.stringify(bgSrc.fills));
let navComp = null;
if (!AND) { navComp = await figma.getNodeByIdAsync("121:274"); if (!navComp || navComp.type !== "COMPONENT") { const p0 = figma.root.children.find(p => p.name.startsWith("0 ")); await p0.loadAsync(); navComp = p0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面"); } }
for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const W = AND ? 412 : 1440, MINH = AND ? 915 : 900;
async function screen(lang, key) {
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${AND ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${NAME[key]}`;
  f.fills = BG; f.clipsContent = true;
  f.layoutMode = AND ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = AND ? "AUTO" : "FIXED"; f.counterAxisSizingMode = AND ? "FIXED" : "AUTO"; f.resize(W, 100);
  let nav = null, col = f;
  if (!AND) {
    nav = navComp ? navComp.createInstance() : figma.createFrame(); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = [];
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER" }); col.layoutSizingHorizontal = "FILL";
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "18:35", "type-caption", INK);
  }
  const wrap = AND ? col : AL(col, "内容栏 760", "VERTICAL");
  if (!AND) { wrap.counterAxisSizingMode = "FIXED"; wrap.resize(760, 10); }
  await build(f, wrap, lang, key, AND);
  const h = Math.max(MINH, AND ? f.height : col.height);
  if (AND) f.primaryAxisSizingMode = "FIXED"; else f.counterAxisSizingMode = "FIXED";
  f.resize(W, h);
  if (!AND) { if (navComp) nav.layoutSizingVertical = "FILL"; col.layoutSizingVertical = "FILL"; }
  const l = L[lang];
  if (key === "leave") await dialog(f, l.leaveT, l.leaveB, [[l.keep, ""], [l.discard, "danger"]], AND);
  if (key === "conflict") await dialog(f, l.confT, l.confB, [[l.useLatest, ""], [l.overwrite, "primary"]], AND);
  if (key === "forgetP") await dialog(f, l.forgetPQ, l.forgetPB, [[l.cancel, ""], [l.forget, "danger"]], AND);
  return f;
}
const others = pg.children.filter(n => !n.name.startsWith(PFX));
const bottom = Math.max(0, ...others.map(n => n.y + n.height));
const left = Math.min(...others.map(n => n.x));
const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
label.characters = "记忆页 · 搜索 / 记忆库 / 全文编辑 / 人物 / 技能（memory-ui）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
const out = [];
let y = label.y + 120;
for (const [lang, keys] of SETS) {
  let x = left, rowH = 0;
  for (const k of keys) {
    const f = await screen(lang, k); f.x = x; f.y = y; x += W + (AND ? 80 : 120); rowH = Math.max(rowH, f.height);
    out.push({ id: f.id, name: f.name, w: Math.round(f.width), h: Math.round(f.height) });
  }
  y += rowH + 200;
}
return { page: pg.name, nav: !!navComp, frames: out };
