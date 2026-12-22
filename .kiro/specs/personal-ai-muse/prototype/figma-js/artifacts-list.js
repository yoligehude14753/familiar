// 干什么：产物列表各状态 frame（规格 specs/artifacts-list.md §2 A–F、§3 文案，AL-40）：`2 Android` 412 宽、`1 macOS` 1440 宽各一排，名字前缀 "artifacts-list/"；
//        旧 M9（桌面）/ A6（Android）帧名后加「（已由 artifacts-list/ 取代）」，里面若有“排序”控件就隐藏（§C3：排序由 Core 定，界面不给排序）
// 怎么跑：python3 figma-proto.py artifacts-list@mac shots（或 @android）（幂等：先删本页所有 "artifacts-list/" 开头的顶层节点再建）
// 需要：lib.js；figma-proto.py 注入的 PI()；本地 text styles type-*（type-styles.js）；第 0 页组件「导航 / 侧边栏 · 桌面」（nav.js）；A1 45:2、M1 20:2 取底色
const PFX = "artifacts-list/";
const ACC = "#0860F0", SEC = "#5B5E62", TER = "#7A7C80", LINE = "#E3E5E8", RED = "#D93025", FILL = "#F1F2F4";
const AND = VARIANT === "android";
const styles = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); styles[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (styles[st]) await t.setTextStyleIdAsync(styles[st]);
  t.textAlignHorizontal = o.align ?? "LEFT";
  return t;
}
// 图标：统一图标集（design/icons/svg），PI() 由 figma-proto.py 注入；尺寸只用 16 / 20 / 24
const ic = (parent, k, size = 20, color = INK) => PI(parent, k, size, color);
// 8 类：图标 + 色块颜色（与 web pages/Artifacts.tsx、Android ui/Artifacts.kt 同表）
const TY = { doc: ["file", "#2B579A"], slides: ["slides", "#D24726"], sheet: ["table", "#217346"], web: ["globe", "#7A5AF8"], code: ["code", "#5F6368"], image: ["image", "#0F9D9A"], pdf: ["pdf", "#D93025"] };
// 中英文案（§3；自定，Muse 未取证）
const L = {
  zh: { title: "产物", search: "搜索产物", all: "全部", types: { doc: "文档", slides: "幻灯片", sheet: "表格", web: "网页", code: "代码", image: "图片", pdf: "PDF" },
    count: n => `${n} 个结果`, pin: "置顶", unpin: "取消置顶", copy: "复制链接", dl: AND ? "保存到“下载”" : "下载", del: "删除", cancel: "取消",
    delT: t => `删除“${t}”？`, delB: "删除后，产物页和聊天里的文件卡都打不开了，我生成的文件也会一起删掉。删除后不能撤销。",
    emptyT: "还没有产物", emptyB: "我替你做的文档、幻灯片、表格和网页会放在这里。", none: "没有找到相关的产物", clearS: "清除搜索", fail: "没加载出来", retry: "重试",
    yest: "昨天", deleted: "已删除", q: "露营" },
  en: { title: "Artifacts", search: "Search artifacts", all: "All", types: { doc: "Document", slides: "Slides", sheet: "Spreadsheet", web: "Web page", code: "Code", image: "Image", pdf: "PDF" },
    count: n => n === 1 ? "1 result" : `${n} results`, pin: "Pin", unpin: "Unpin", copy: "Copy link", dl: AND ? "Save to Downloads" : "Download", del: "Delete", cancel: "Cancel",
    delT: t => `Delete “${t}”?`, delB: "It won’t open from Artifacts or from the file card in chat, and the files I made for it will be deleted too. This can’t be undone.",
    emptyT: "No artifacts yet", emptyB: "Documents, slides, spreadsheets and web pages I make for you will show up here.", none: "No matching artifacts", clearS: "Clear search", fail: "Couldn’t load", retry: "Try again",
    yest: "Yesterday", deleted: "Deleted", q: "camp" },
};
// 示例产物（自定内容，不用 Meta 素材）；sub 用大写后缀的是 Office 文件（与聊天文件卡同一说法）
const ITEMS = {
  zh: [["doc", "周末露营装备清单", "文档", "10:24", true], ["slides", "露营路线介绍", "PPTX", "昨天 21:10"], ["sheet", "10 月账单", "XLSX", "昨天 18:02"],
    ["web", "家庭记账小工具", "网页", "10月28日"], ["pdf", "营地预订确认", "PDF", "10月27日"], ["code", "sort_photos.py", "代码", "10月25日"], ["image", "营地日落", "图片", "10月24日"]],
  en: [["doc", "Weekend camping checklist", "Document", "10:24", true], ["slides", "Camping route", "PPTX", "Yesterday 21:10"], ["sheet", "October bills", "XLSX", "Yesterday 18:02"],
    ["web", "Family budget tool", "Web page", "Oct 28"], ["pdf", "Campsite booking", "PDF", "Oct 27"], ["code", "sort_photos.py", "Code", "Oct 25"], ["image", "Campsite sunset", "Image", "Oct 24"]],
};
const W = AND ? 412 : 1440, H = AND ? 915 : 900, SIDE = 20, COL = AND ? 372 : 760;
const shadow = (a = 0.08, y = 2, r = 8) => [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a }, offset: { x: 0, y }, radius: r, spread: 0, visible: true, blendMode: "NORMAL" }];
function tyIcon(parent, k, size = 36) {
  const b = box(parent, "类型图标 · " + k, size, size, solid(TY[k][1]), Math.round(size * 0.28)); ic(b, TY[k][0], size >= 36 ? 20 : 16, "#FFFFFF"); return b;
}
// 标题行：页面标题（type-page-title）+ 右侧 40 填充圆钮（切换列表 / 网格）
async function head(col, lang, grid, any) {
  const r = AL(col, "标题行", "HORIZONTAL", { cross: "CENTER", pad: [16, 0, 8, 0] }); fillW(r);
  const t = await TS(r, L[lang].title, "type-page-title"); t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT";
  if (any) { const b = box(r, grid ? "切换为列表" : "切换为网格", 40, 40, solid(FILL), 20); ic(b, grid ? "rows" : "grid", 20); }
}
async function searchBox(col, lang, q) {
  const s = AL(col, "搜索框（整行）", "HORIZONTAL", { gap: 8, pad: [10, 14, 10, 14], fill: solid(FILL), r: 22, cross: "CENTER" }); fillW(s);
  ic(s, "search", 16, TER);
  const t = await TS(s, q || L[lang].search, "type-body", q ? INK : TER); t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT";
  if (q) { const c = box(s, "清除搜索", 28, 28, null, 14); ic(c, "close", 16, SEC); }
}
async function chips(col, lang, on = "all") {
  const r = AL(col, "类型筛选（单选，只列有的类型，横向滚动）", "HORIZONTAL", { gap: 8, pad: [6, 0, 6, 0] }); fillW(r); r.clipsContent = true;
  for (const k of ["all", "doc", "slides", "sheet", "web", "pdf", "code", "image"]) {
    const sel = k === on;
    const c = AL(r, "筛选 · " + k, "HORIZONTAL", { pad: [6, 14, 6, 14], fill: solid(sel ? INK : FILL), r: 16, cross: "CENTER" });
    await TS(c, k === "all" ? L[lang].all : L[lang].types[k], "type-caption", sel ? "#FFFFFF" : SEC);
  }
}
const pinMark = p => ic(p, "pin", 16, TER);
async function row(list, it, last) {
  const [k, title, sub, time, pinned] = it;
  const r = AL(list, "行 · " + title, "HORIZONTAL", { gap: 14, pad: [12, 0, 12, 0], cross: "CENTER" }); fillW(r); r.minHeight = 64;
  tyIcon(r, k);
  const c = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(c);
  const l1 = AL(c, "标题行", "HORIZONTAL", { gap: 6, cross: "CENTER" }); fillW(l1);
  await TS(l1, title, "type-card-title", INK, { maxLines: 1 }); if (pinned) pinMark(l1);
  await TS(c, `${sub} · ${time}`, "type-caption", TER, { maxLines: 1 });
  const m = box(r, "⋯ 更多（40）", 40, 40, null, 20); ic(m, "more", 20, SEC);
  if (!last) { const d = AL(list, "分隔线（从文字起点）", "HORIZONTAL", { pad: [0, 0, 0, 50] }); fillW(d); const ln = figma.createRectangle(); ln.name = "线"; ln.resize(10, 1); ln.fills = [solid("#000000", 0.08)]; d.appendChild(ln); fillW(ln); }
  return r;
}
async function tile(parent, it, w) {
  const [k, title, sub, time, pinned] = it;
  const c = AL(parent, "卡 · " + title, "VERTICAL", { fill: solid("#FFFFFF"), r: 16 }); c.counterAxisSizingMode = "FIXED"; c.resize(w, 10); c.primaryAxisSizingMode = "AUTO"; c.effects = shadow(0.06, 1, 6); c.clipsContent = true;
  const cv = box(c, k === "slides" || k === "doc" || k === "image" ? "画布 · 缩略图（pptx/docx 首页、图片原图）" : "画布 · 类型色块（图标居中）", w, 96, solid(TY[k][1], 0.14), 0);
  if (k === "slides") { cv.fills = [grad("#F2F6EE", "#DCE9DA")]; await TS(cv, title, "type-card-title", "#1F3A2B"); }
  else if (k === "image") cv.fills = [grad("#F6A35C", "#6B4BA8")];
  else if (k === "doc") { cv.fills = [solid("#FFFFFF")]; cv.strokes = [solid(LINE)]; cv.strokeWeight = 1; await TS(cv, title, "type-caption", INK); }
  else tyIcon(cv, k, 48);
  const tx = AL(c, "文字", "VERTICAL", { gap: 2, pad: [10, 12, 12, 12] }); fillW(tx);
  await TS(tx, title, "type-card-title", INK, { fill: true, maxLines: 2 });
  await TS(tx, `${sub} · ${time}`, "type-caption", TER, { fill: true, maxLines: 1 });
  if (pinned) { const p = box(c, "置顶图钉（左上）", 20, 20, solid("#FFFFFF"), 10); p.layoutPositioning = "ABSOLUTE"; p.x = 8; p.y = 8; pinMark(p); }
  const m = box(c, "⋯ 更多", 32, 32, solid("#FFFFFF", 0.9), 16); m.layoutPositioning = "ABSOLUTE"; m.x = w - 36; m.y = 4; ic(m, "more", 16, SEC);
}
async function stateLine(col, text, action) {
  const s = AL(col, "状态（居左）", "VERTICAL", { gap: 4, pad: [8, 0, 0, 0] }); fillW(s);
  await TS(s, text, "type-body", SEC, { fill: true });
  if (action) await TS(s, action, "type-body", ACC);
}
async function menu(f, lang, anchor) {
  const l = L[lang];
  const m = AL(f, "⋯ 菜单（展开；右键时从鼠标位置弹出）", "VERTICAL", { pad: [6, 6, 6, 6], fill: solid("#FFFFFF"), r: 16, stroke: LINE });
  m.layoutPositioning = "ABSOLUTE"; m.counterAxisSizingMode = "FIXED"; m.resize(AND ? 240 : 220, 10); m.primaryAxisSizingMode = "AUTO"; m.effects = shadow(0.12, 6, 20);
  for (const s of [l.unpin, l.copy, l.dl]) { const it = AL(m, "菜单项 · " + s, "HORIZONTAL", { pad: [10, 12, 10, 12], r: 10 }); fillW(it); await TS(it, s, "type-body"); }
  const dv = AL(m, "分隔线", "VERTICAL", { pad: [4, 6, 4, 6] }); fillW(dv);
  const ln = figma.createRectangle(); ln.name = "线"; ln.resize(10, 1); ln.fills = [solid("#000000", 0.08)]; dv.appendChild(ln); fillW(ln);
  const it = AL(m, "菜单项 · " + l.del + "（红）", "HORIZONTAL", { pad: [10, 12, 10, 12], r: 10 }); fillW(it); await TS(it, l.del, "type-body", RED);
  const fb = f.absoluteBoundingBox, ab = anchor.absoluteBoundingBox;
  m.x = ab.x - fb.x + ab.width - m.width; m.y = ab.y - fb.y + ab.height + 4;
}
async function confirmDlg(f, lang, title) {
  const l = L[lang];
  const sc = figma.createRectangle(); sc.name = "遮罩"; f.appendChild(sc); sc.layoutPositioning = "ABSOLUTE"; sc.resize(W, H); sc.x = 0; sc.y = 0; sc.fills = [solid("#000000", 0.32)];
  const d = AL(f, "删除确认框", "VERTICAL", { gap: 12, pad: [22, 22, 18, 22], fill: solid("#FFFFFF"), r: 22 });
  d.layoutPositioning = "ABSOLUTE"; d.counterAxisSizingMode = "FIXED"; d.resize(AND ? 340 : 420, 10); d.primaryAxisSizingMode = "AUTO"; d.effects = shadow(0.18, 10, 30);
  await TS(d, l.delT(title), "type-card-title", INK, { fill: true });
  await TS(d, l.delB, "type-body", SEC, { fill: true });
  const r = AL(d, "按钮", "HORIZONTAL", { gap: 16, pad: [8, 0, 0, 0], align: "MAX" }); fillW(r);
  await TS(r, l.cancel, "type-body", INK); await TS(r, l.del, "type-body", RED);
  d.x = Math.round((W - d.width) / 2); d.y = Math.round((H - d.height) / 2);
}
const NAME = { list: "列表（默认）", grid: "网格（缩略图 / 类型色块）", filter: "搜索 + 筛选 + 计数", menu: "⋯ 菜单展开", confirm: "删除确认", empty: "空态", none: "无结果", fail: "加载失败" };
const ZH = ["list", "grid", "filter", "menu", "confirm", "empty", "none", "fail"];
const EN = ["list", "grid", "filter", "menu", "confirm", "empty", "none", "fail"];
const pg = await figma.getNodeByIdAsync(AND ? "1:3" : "1:2");
await figma.setCurrentPageAsync(pg);
const bgSrc = await figma.getNodeByIdAsync(AND ? "45:2" : "20:2");
const BG = JSON.parse(JSON.stringify(bgSrc.fills));
let navComp = null;
if (!AND) { navComp = await figma.getNodeByIdAsync("121:274"); if (!navComp || navComp.type !== "COMPONENT") { const p0 = figma.root.children.find(p => p.name.startsWith("0 ")); await p0.loadAsync(); navComp = p0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面"); } }
for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
// 旧 M9（桌面）/ A6（Android）产物帧：以本组 artifacts-list/ 帧为准，名字后加取代标记；
// 里面只要有文字正好是「排序 / Sort …」的控件就隐藏那个控件（文字本身或只包着这段文字的父节点），不碰标题等其他文字
const OLD = "（已由 artifacts-list/ 取代）", sortRemoved = [], old = [];
for (const fr of pg.children.filter(n => n.type === "FRAME" && (AND ? /^A6\b/ : /^M9\b/).test(n.name))) {
  if (!fr.name.endsWith(OLD)) fr.name += OLD;
  old.push(`${fr.name} ${fr.id}`);
  for (const t of fr.findAll(n => n.type === "TEXT" && /^\s*(排序|Sort)\b/.test(n.characters))) {
    const p = t.parent, solo = p && p !== fr && p.findAll(n => n.type === "TEXT").length === 1;
    const host = solo ? p : t;
    sortRemoved.push(`${fr.name} / ${host.name} ${host.id}`); try { host.remove(); } catch (e) { host.visible = false; } // 实例内节点不能删，改为隐藏
  }
}

async function screen(lang, key) {
  const l = L[lang], items = ITEMS[lang];
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${AND ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${NAME[key]}`;
  f.fills = BG; f.clipsContent = true;
  f.layoutMode = AND ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let main = f;
  if (!AND) {
    const nav = navComp ? navComp.createInstance() : figma.createFrame(); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name === "选项卡 / 产物" ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL";
    main = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [24, 0, 0, 0] }); main.layoutSizingHorizontal = "FILL"; main.layoutSizingVertical = "FILL";
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "18:35", "type-caption", INK);
    const tb = AL(f, "顶部栏（壳层，归 shell）", "HORIZONTAL", { pad: [0, 0, 0, 0] }); fillW(tb); tb.minHeight = 56;
  }
  const col = AL(main, "内容栏（标题、搜索、条目同一左缘）", "VERTICAL", { gap: 4, pad: [0, AND ? SIDE : 0, 24, AND ? SIDE : 0] });
  if (AND) fillW(col); else { col.counterAxisSizingMode = "FIXED"; col.resize(COL, 10); col.primaryAxisSizingMode = "AUTO"; }
  const any = key !== "empty", grid = key === "grid";
  await head(col, lang, grid, any);
  if (key === "fail") { await stateLine(col, l.fail, l.retry); return f; }
  if (key === "empty") { const s = AL(col, "空态（两行居左，无按钮）", "VERTICAL", { gap: 4, pad: [8, 0, 0, 0] }); fillW(s); await TS(s, l.emptyT, "type-body", SEC, { fill: true }); await TS(s, l.emptyB, "type-caption", TER, { fill: true }); return f; }
  const q = key === "filter" ? l.q : key === "none" ? "kayak" : "";
  await searchBox(col, lang, q);
  await chips(col, lang, key === "filter" ? "doc" : "all");
  if (key === "filter" || key === "none") await TS(col, l.count(key === "none" ? 0 : 1), "type-caption", TER);
  if (key === "none") { await stateLine(col, l.none, l.clearS); return f; }
  const shown = key === "filter" ? items.filter(x => x[0] === "doc") : items;
  if (grid) {
    const gw = AND ? Math.floor((COL - 10) / 2) : Math.floor((COL - 20) / 3);
    const g = AL(col, "网格", "HORIZONTAL", { gap: 10, pad: [6, 0, 0, 0] }); fillW(g); g.layoutWrap = "WRAP"; g.counterAxisSpacing = 10;
    for (const it of shown) await tile(g, it, gw);
  } else {
    const list = AL(col, "列表", "VERTICAL"); fillW(list);
    for (const [i, it] of shown.entries()) await row(list, it, i === shown.length - 1);
  }
  if (key === "menu") await menu(f, lang, f.findOne(n => n.name === "⋯ 更多（40）"));
  if (key === "confirm") await confirmDlg(f, lang, items[1][1]);
  return f;
}
const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height));
const left = Math.min(...pg.children.map(n => n.x));
const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
label.characters = "产物列表 · 各状态（规格 specs/artifacts-list.md §2–§3，AL-40）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
const out = [];
let y = label.y + 120;
for (const [lang, keys] of [["zh", ZH], ["en", EN]]) {
  let x = left;
  for (const k of keys) {
    const f = await screen(lang, k); f.x = x; f.y = y; x += W + (AND ? 80 : 120);
    out.push({ id: f.id, name: f.name });
  }
  y += H + 200;
}
return { page: pg.name, nav: !!navComp, old, sortRemoved, frames: out };
