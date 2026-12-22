// 干什么：app-search 应用内搜索原型（规格 pam-muse-ref/specs/app-search.md S01–S14）：`1 macOS` 1440 宽、`2 Android` 412 宽各一组状态帧，名字前缀 "app-search/"
// 怎么跑：sh app-search-run.sh app-search（拼 lib.js + 本文件后经 codex figma MCP 执行；幂等：先删两页上 "app-search/" 开头的顶层节点再建）
// 需要：lib.js；本地 text styles type-*；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取底色
const PFX = "app-search/";
const SEC = "#5B5E62", TER = "#8E9196", ACC = "#0064D4", MARK = solid("#0064D4", 0.14), FIELD = solid("#000000", 0.05), HOVER = solid("#000000", 0.05);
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
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14Zm9 2-4-4", close: "M7 7l10 10M17 7L7 17", back: "M15 18l-6-6 6-6",
  history: "M4 12a8 8 0 1 0 2.4-5.7M4 4v4h4M12 8v4l3 2",
  chat: "M5 5h14v10H9l-4 4z", side: "M4 6h16v12H4zM14 6v12", feed: "M5 5h14v14H5zM8 9h8M8 13h8M8 16h5",
  idea: "M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9V16h7v-2.1A6 6 0 0 0 12 3Z", goal: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8Z",
  memory: "M5 4h10a4 4 0 0 1 4 4v12H9a4 4 0 0 1-4-4zM5 16a4 4 0 0 1 4-4h10",
};
function ic(parent, k, size = 20, color = SEC, sw = 1.7) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"><path d="${PATH[k]}"/></svg>`, "图标/" + k);
}
function spin(parent) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16" fill="none"><circle cx="8" cy="8" r="6" stroke="#000" stroke-opacity=".12" stroke-width="2"/><path d="M8 2a6 6 0 0 1 6 6" stroke="${ACC}" stroke-width="2" stroke-linecap="round"/></svg>`, "加载中（小转圈）");
}
async function badge(parent, label, color) {
  const b = box(parent, "类型色块 · " + label, 20, 20, solid(color), 5);
  const t = T(b, label, 6.5, "#FFFFFF", BD, { lh: 100 }); return b;
}
// 一行带高亮：s 里用 [词] 标命中；整行横排，命中段放进浅蓝底小帧（对应 <mark>）
async function hl(parent, s, st, color) {
  const line = AL(parent, "行文字", "HORIZONTAL", { cross: "CENTER" }); fillW(line); line.clipsContent = true;
  for (const part of s.split(/(\[[^\]]+\])/)) {
    if (!part) continue;
    if (part.startsWith("[")) { const m = AL(line, "高亮", "HORIZONTAL", { pad: [0, 1, 0, 1], fill: MARK, r: 3 }); await TS(m, part.slice(1, -1), st, color); }
    else await TS(line, part, st, color);
  }
  return line;
}
// 文案（S14）与示例数据（自定）
const L = {
  zh: {
    search: "搜索", cancel: "取消", clear: "清除", recent: "最近搜索", hint: "搜索聊天、旁聊、动态、点子、目标、产物和记忆。",
    more: n => `显示更多（还有 ${n} 条）`, none: q => `没有找到「${q}」`, noneSub: "换个说法试试，或者少输几个字。",
    offline: "连上之后才能搜索。", err: "没搜出来", retry: "重试", q: "东京", qNone: "札幌拉面店", qPrev: "东",
    recents: ["东京", "机票", "小林", "半马配速", "简报"], tip: "搜索（⌘K）",
    groups: [
      ["chat", "主要聊天", 3, [["下个月想去[东京]玩五天，帮我看看", "11 月初的天气和要带的衣服", "你 · 今天 14:03"],
        ["[东京] 11 月平均气温 10–17 度，早晚凉，", "带一件薄外套就够", "Puse · 今天 14:03"],
        ["羽田到[东京]市区坐电车大约 30 分钟", null, "Puse · 昨天 21:40"],
        ["小林说他 16 号在[东京]，可以一起吃饭", null, "你 · 10月28日 09:12"],
        ["住新宿还是银座？去[东京]主要是逛街和吃", null, "你 · 10月27日 22:05"]]],
      ["side", "旁聊", 1, [["[东京]五日行程", null, "旁聊 · 昨天 20:31"],
        ["第三天去镰仓，回[东京]住浅草附近", null, "[东京]五日行程 · Puse · 昨天 20:45"],
        ["[东京]迪士尼门票提前一个月开售", null, "已归档 · 迪士尼攻略 · Puse · 9月14日 10:20"]]],
      ["feed", "动态", 0, [["羽田机场第三航站楼新开 24 小时免税区", null, "飞往[东京]的晚班机也能逛，营业到凌晨…"]]],
      ["idea", "点子", 0, [["追踪[东京]往返机票降价", null, "现在最低 3,280 元，比上周低 400 元"]]],
      ["goal", "目标", 0, [["11 月去[东京]旅行", null, "行程已定，还差订酒店和换日元"], ["订好酒店", null, "11 月去[东京]旅行 · 预算每晚 800 元内，靠近新宿"]]],
      ["artifact", "产物", 0, [["[东京]五日行程表", null, "PDF · 昨天 20:52"]]],
      ["memory", "记忆", 0, [["朋友小林住在[东京]目黑区，在游戏公司上班", null, "人物 · 小林"],
        ["去[东京]、大阪这类大城市，酒店要离地铁站", "步行 5 分钟以内", "长期记忆"]]],
    ],
  },
  en: {
    search: "Search", cancel: "Cancel", clear: "Clear", recent: "Recent", hint: "Search chats, side chats, feed, ideas, goals, artifacts and memory.",
    more: n => `Show more (${n})`, none: q => `No results for “${q}”`, noneSub: "Try different words, or fewer of them.",
    offline: "Search works once you're connected.", err: "Search didn't go through", retry: "Retry", q: "Tokyo", qNone: "Sapporo ramen shop", qPrev: "Tok",
    recents: ["Tokyo", "flights", "Kobayashi", "half marathon pace", "briefing"], tip: "Search (⌘K)",
    groups: [
      ["chat", "Main chat", 3, [["Thinking of five days in [Tokyo] next month,", "what's the weather like in early November", "You · Today 14:03"],
        ["[Tokyo] averages 10–17°C in November.", "Cool mornings, so pack a light jacket", "Puse · Today 14:03"],
        ["From Haneda to central [Tokyo] is about 30", null, "Puse · Yesterday 21:40"],
        ["Kobayashi is in [Tokyo] on the 16th, we could", null, "You · Oct 28, 09:12"],
        ["Shinjuku or Ginza? In [Tokyo] I mostly want", null, "You · Oct 27, 22:05"]]],
      ["side", "Side chats", 1, [["Five days in [Tokyo]", null, "Side chat · Yesterday 20:31"],
        ["Day 3 is Kamakura, then back to [Tokyo] to stay", null, "Five days in [Tokyo] · Puse · Yesterday 20:45"],
        ["[Tokyo] Disney tickets go on sale a month ahead", null, "Archived · Disney tips · Puse · Sep 14, 10:20"]]],
      ["feed", "Feed", 0, [["Haneda Terminal 3 opens a 24-hour duty-free area", null, "Late flights to [Tokyo] can shop too, open until…"]]],
      ["idea", "Ideas", 0, [["Track round-trip fares to [Tokyo]", null, "Lowest is $452 now, $55 less than last week"]]],
      ["goal", "Goals", 0, [["Trip to [Tokyo] in November", null, "Itinerary set, still need a hotel and yen"], ["Book a hotel", null, "Trip to [Tokyo] in November · Under $110 a night, near Shinjuku"]]],
      ["artifact", "Artifacts", 0, [["Five-day [Tokyo] itinerary", null, "PDF · Yesterday 20:52"]]],
      ["memory", "Memory", 0, [["My friend Kobayashi lives in Meguro, [Tokyo],", "works at a game studio", "People · Kobayashi"],
        ["In big cities like [Tokyo] or Osaka, hotels should", "be within a 5-minute walk of the subway", "Long-term memory"]]],
    ],
  },
};
const NAME = { tip: "入口 · 侧栏胶囊悬停（⌘K）", hint: "输入为空 · 无最近搜索", recent: "输入为空 · 最近搜索", skel: "首次查询 · 骨架", results: "结果 · 分组与高亮",
  scrolled: "结果 · 下滑到后几组", keyboard: "结果 · ↓ 键选中第二条", refresh: "改词查询中 · 保留旧结果", none: "无结果", offline: "未连接", error: "请求失败" };
// ---------- 部件 ----------
async function field(parent, lang, q, o = {}) {
  const t = L[lang];
  const f = AL(parent, "输入框（胶囊）", "HORIZONTAL", { gap: 8, pad: [0, 8, 0, 12], fill: FIELD, r: 20, cross: "CENTER" }); fillW(f);
  f.counterAxisSizingMode = "FIXED"; f.resize(f.width, 40); fillW(f);
  ic(f, "search", 18, SEC);
  const tx = AL(f, "文字", "HORIZONTAL", { gap: 1, cross: "CENTER" }); fillW(tx);
  if (q) await TS(tx, q, "type-body", INK); else await TS(tx, t.search, "type-body", TER);
  const cur = figma.createRectangle(); cur.name = "光标"; cur.resize(1.5, 18); cur.fills = [solid(ACC)]; tx.insertChild(q ? tx.children.length : 0, cur);
  if (o.spin) spin(f);
  if (q) { const c = box(f, "清除（×）", 22, 22, solid("#000000", 0.08), 11); ic(c, "close", 14, SEC, 2); }
  return f;
}
async function sectionHead(parent, text, o = {}) {
  const h = AL(parent, "组标题 · " + text, "HORIZONTAL", { pad: [0, 8, 8, 8], cross: "CENTER" }); fillW(h);
  await TS(h, text, "type-section", SEC);
  if (o.right) { spacer(h); await TS(h, o.right, "type-caption", ACC); }
  return h;
}
async function resultRow(parent, type, [a1, a2, b], o = {}) {
  const r = AL(parent, "结果行 · " + a1.replace(/[\[\]]/g, ""), "HORIZONTAL", { gap: 12, pad: [8, 8, 8, 8], r: 12, fill: o.sel ? HOVER : null }); fillW(r);
  r.minHeight = 56;
  const lead = AL(r, "图标", "HORIZONTAL", { pad: [1, 0, 0, 0] });
  if (type === "artifact") await badge(lead, "PDF", "#D93025"); else ic(lead, type, 20, SEC);
  const col = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(col);
  await hl(col, a1, "type-body", INK); if (a2) await hl(col, a2, "type-body", INK);
  const metaHl = ["feed", "idea", "goal"].includes(type);
  if (b) { if (metaHl) await hl(col, b, "type-caption", SEC); else await TS(col, b.replace(/[\[\]]/g, ""), "type-caption", SEC, { fill: true, maxLines: 1 }); }
  return r;
}
function skel(parent) {
  const w = AL(parent, "骨架", "VERTICAL", { gap: 14, pad: [8, 8, 8, 8] }); fillW(w);
  for (const pct of [0.9, 0.7, 0.5]) { const b = box(w, "灰条", 10, 14, solid("#ECEDEF"), 7); b.resize(Math.round(pct * 600), 14); b.layoutSizingHorizontal = "FIXED"; }
  return w;
}
// ---------- 页面内容 ----------
async function body(sc, lang, k, and) {
  const t = L[lang];
  if (k === "hint") { const p = AL(sc, "说明", "HORIZONTAL", { pad: [4, 8, 0, 8] }); fillW(p); await TS(p, t.hint, "type-caption", SEC, { fill: true }); return; }
  if (k === "recent" || k === "offline0") {
    const g = AL(sc, "组 · 最近搜索", "VERTICAL"); fillW(g);
    await sectionHead(g, t.recent, { right: t.clear });
    for (const s of t.recents) {
      const r = AL(g, "最近搜索 · " + s, "HORIZONTAL", { gap: 12, pad: [0, 4, 0, 8], cross: "CENTER", r: 12 }); fillW(r);
      r.counterAxisSizingMode = "FIXED"; r.resize(r.width, 44); fillW(r);
      ic(r, "history", 18, SEC); const q = await TS(r, s, "type-body", SEC); q.layoutGrow = 1;
      const x = box(r, "删除这条（×）", 32, 32, null, 16); ic(x, "close", 14, TER, 2);
    }
    return;
  }
  if (k === "skel") { skel(sc); return; }
  if (k === "none") {
    const p = AL(sc, "无结果", "VERTICAL", { gap: 4, pad: [8, 8, 0, 8] }); fillW(p);
    await TS(p, t.none(t.qNone), "type-card-title", INK, { fill: true }); await TS(p, t.noneSub, "type-caption", SEC, { fill: true }); return;
  }
  if (k === "offline") { const p = AL(sc, "未连接", "HORIZONTAL", { pad: [8, 8, 0, 8] }); fillW(p); await TS(p, t.offline, "type-body", SEC); return; }
  if (k === "error") {
    const p = AL(sc, "出错", "HORIZONTAL", { pad: [8, 8, 0, 8], cross: "CENTER" }); fillW(p);
    await TS(p, t.err + " · ", "type-body", SEC); await TS(p, t.retry, "type-body", ACC); return;
  }
  const groups = k === "scrolled" ? t.groups.slice(2) : t.groups;
  for (const [type, label, n, items] of groups) {
    const g = AL(sc, "组 · " + label, "VERTICAL", { pad: [0, 0, 24, 0] }); fillW(g);
    await sectionHead(g, label);
    for (let i = 0; i < items.length; i++) await resultRow(g, type, items[i], { sel: k === "keyboard" && type === "chat" && i === 1 });
    if (n && type === "chat") { const m = AL(g, "显示更多", "HORIZONTAL", { pad: [4, 4, 0, 40] }); await TS(m, t.more(n), "type-caption", ACC); }
  }
}
// ---------- 屏幕 ----------
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const navComp = await figma.getNodeByIdAsync("121:274");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
const QOF = (lang, k) => ({ hint: "", recent: "", tip: "", none: L[lang].qNone }[k] ?? L[lang].q);
async function screen(and, lang, k) {
  const t = L[lang], pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${NAME[k]}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  const q = QOF(lang, k);
  if (and) {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "19:28", "type-caption", INK);
    const top = AL(f, "顶部栏", "HORIZONTAL", { gap: 10, pad: [6, 14, 10, 14], cross: "CENTER" }); fillW(top);
    const b = box(top, "返回", 44, 44, solid("#FFFFFF"), 22); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, "back", 20, INK, 1.8);
    await field(top, lang, q, { spin: k === "refresh" });
    const sc = AL(f, "滚动区", "VERTICAL", { pad: [4, 8, 24, 8] }); fillW(sc); sc.layoutSizingVertical = "FILL"; sc.clipsContent = true;
    await body(sc, lang, k, true);
    return f;
  }
  const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
  if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = []; // 搜索页不是 tab，侧栏无选中项
  nav.layoutSizingVertical = "FILL";
  const col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [16, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL"; col.clipsContent = true;
  if (k === "tip") {
    const pill = navComp && nav.findOne(n => n.name === "搜索胶囊");
    if (pill) pill.fills = [solid("#000000", 0.09)];
    const tip = AL(f, "提示（title）", "HORIZONTAL", { pad: [6, 10, 6, 10], fill: solid("#1F2024"), r: 8 }); tip.layoutPositioning = "ABSOLUTE";
    await TS(tip, t.tip, "type-caption", "#FFFFFF");
    if (pill) { const fb = f.absoluteBoundingBox, pb = pill.absoluteBoundingBox; tip.x = pb.x - fb.x + 8; tip.y = pb.y - fb.y - tip.height - 8; } else { tip.x = 20; tip.y = 820; }
    return f;
  }
  const w = AL(col, "内容栏 760", "VERTICAL"); w.counterAxisSizingMode = "FIXED"; w.resize(760, 10); w.primaryAxisSizingMode = "AUTO";
  const bar = AL(w, "搜索栏", "HORIZONTAL", { gap: 12, pad: [4, 0, 20, 0], cross: "CENTER" }); fillW(bar);
  await field(bar, lang, q, { spin: k === "refresh" }); await TS(bar, t.cancel, "type-body", ACC);
  await body(w, lang, k, false);
  return f;
}
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const ZH_MAC = ["tip", "hint", "recent", "skel", "results", "keyboard", "scrolled", "refresh", "none", "offline", "error"];
const ZH_AND = ["hint", "recent", "skel", "results", "scrolled", "refresh", "none", "offline", "error"];
const EN = ["recent", "results", "scrolled", "none", "error"];
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "应用内搜索 · 各状态（规格 specs/app-search.md S01–S14；F16 F26）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [lang, keys] of [["zh", and ? ZH_AND : ZH_MAC], ["en", EN]]) {
    let x = left;
    for (const k of keys) { const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; out.push({ id: f.id, name: f.name }); }
    y += (and ? 915 : 900) + 200;
  }
}
return { nav: !!navComp, n: out.length, frames: out };
