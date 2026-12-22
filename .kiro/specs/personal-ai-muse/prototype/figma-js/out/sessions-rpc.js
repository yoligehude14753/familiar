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
// 干什么：sessions-rpc 原型（规格 specs/sessions-rpc.md W-01..W-06、A-01..A-06、文案表）：旁聊行置顶/未读、行菜单、重命名、删除确认、归档撤销、已归档页各状态；`2 Android` 412 宽、`1 macOS` 1440 宽，名字前缀 "sessions-rpc/"
// 怎么跑：sh sessions-rpc-run.sh（拼 lib.js + 本文件后经 codex figma MCP 执行；幂等：先删两页上 "sessions-rpc/" 开头的顶层节点再建，不动其他帧）
// 需要：lib.js；本地 text styles type-*；底栏组件集 61:62；桌面侧边栏组件 121:274、Android 抽屉组件 121:332；头像 78:223；A1 45:2、M1 20:2 取底色
const PFX = "sessions-rpc/";
const SEC = "#5B5E62", TER = "#8E9196", LINE = "#EAEAEA", BLUE = "#0860F0", RED = "#D93025";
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
  send: "M12 19V5M5 12l7-7 7 7", mic: "M12 15a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3ZM6 11a6 6 0 0 0 12 0M12 17v3",
  pin: "M12 17v5M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z",
  unarchive: "M3 3h18v5H3zM5 8v11a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8M9.5 15.5 12 13l2.5 2.5M12 13v5",
  trash: "M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6M10 11v6M14 11v6",
};
function ic(parent, k, size = 24, color = TER, sw = 1.6) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"><path d="${PATH[k]}"/></svg>`, "图标/" + k);
}
// 文案：全部取自产品现有字符串（web i18n/en.ts、Android strings.xml）；示例会话标题为自定内容
const L = {
  zh: {
    tabs: null, main: "主要聊天", archived: "已归档的旁聊", input: "消息", back: "返回", untitled: "未命名",
    pin: "置顶", unpin: "取消置顶", rename: "重命名", unread: "标为未读", read: "标为已读", archive: "归档", del: "删除", restore: "恢复",
    more: t => `「${t}」的更多操作`, renameTitle: "重命名旁聊", nameHint: "旁聊名称", save: "保存", cancel: "取消",
    delQ: "删除这条旁聊？", delBody: t => `「${t}」和其中的消息会被永久删除，无法恢复。生成的产物会保留在产物页里。`,
    tArchived: "已归档", undo: "撤销", tRestored: "已恢复", tDeleted: "已删除", tDeletedHere: "这条旁聊已删除",
    empty: "还没有已归档的旁聊", errTitle: "没加载出来", errBody: "出了点问题，再试一次。", retry: "重试", banner: "这条旁聊已归档，发消息会把它恢复到旁聊列表",
    pinned: "已置顶", unreadA11y: "未读",
    sides: ["周末露营装备清单", "整理 10 月账单", "比较两款降噪耳机", "给妈妈挑生日礼物"],
    arch: ["九月出差报销", "租房合同要注意的条款", "读书会书单", "换手机前备份清单"],
    archChat: [["user", "九月去上海出差的票据怎么整理报销？"], ["agent", "按「交通、住宿、餐补」三类分开，发票抬头核对一遍，行程单和发票一一对应，最后汇总成一张表。要我按你上传的票据生成那张表吗？"]],
    mainChat: [["user", "明天早上 8 点提醒我带伞"], ["agent", "好，明天 8:00 提醒你带伞。"]],
  },
  en: {
    tabs: { "主要聊天": "Main chat", "动态": "Feed", "点子": "Ideas", "目标": "Goals", "产物": "Artifacts", "选项卡": "Tabs", "你可以长按来重新排序": "Long-press to reorder", "旁聊": "Side chats", "搜索": "Search" },
    main: "Main chat", archived: "Archived side chats", input: "Message", back: "Back", untitled: "Untitled",
    pin: "Pin", unpin: "Unpin", rename: "Rename", unread: "Mark as unread", read: "Mark as read", archive: "Archive", del: "Delete", restore: "Restore",
    more: t => `More actions for “${t}”`, renameTitle: "Rename side chat", nameHint: "Side chat name", save: "Save", cancel: "Cancel",
    delQ: "Delete this side chat?", delBody: t => `“${t}” and its messages will be permanently deleted. This can’t be undone. Files it made stay in Artifacts.`,
    tArchived: "Archived", undo: "Undo", tRestored: "Restored", tDeleted: "Deleted", tDeletedHere: "This side chat was deleted",
    empty: "No archived side chats yet", errTitle: "Couldn’t load", errBody: "Something went wrong. Try again.", retry: "Retry", banner: "This side chat is archived. Sending a message moves it back to your side chats.",
    pinned: "Pinned", unreadA11y: "Unread",
    sides: ["Weekend camping gear list", "Sort out October bills", "Compare two noise-cancelling headphones", "Pick a birthday gift for Mom"],
    arch: ["September trip expenses", "Things to check in a lease", "Book club reading list", "Backup checklist before a new phone"],
    archChat: [["user", "How do I sort the receipts from my Shanghai trip in September for reimbursement?"], ["agent", "Split them into transport, hotel and meals, check the invoice titles once, match each itinerary to its invoice, then put it all in one table. Want me to build that table from the receipts you uploaded?"]],
    mainChat: [["user", "Remind me to bring an umbrella at 8 tomorrow morning"], ["agent", "Sure, I'll remind you at 8:00 AM tomorrow."]],
  },
};
// ---------- 导航（侧边栏 / 抽屉）：实例 detach 后改行，便于在行里加图钉、⋯、行内输入框 ----------
const SELF = solid("#000000", 0.06);
async function setText(n, s) { await figma.loadFontAsync(n.fontName); n.characters = s; }
// rows: [{t, pin, unread, sel, hover, edit}]；tabSel: 选中的选项卡中文名或 null
async function navSet(inst, lang, tabSel, rows) {
  const t = L[lang];
  const fr = inst.detachInstance();
  if (t.tabs) for (const x of fr.findAll(n => n.type === "TEXT")) { const k = t.tabs[x.characters]; if (k) await setText(x, k); }
  for (const r of fr.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = tabSel && r.name === "选项卡 / " + tabSel ? [SELF] : [];
  const ab = fr.findOne(n => n.name === "归档按钮"); if (ab) ab.name = `归档按钮（读屏：${t.archived}）`;
  const sideRows = fr.findAll(n => n.name.startsWith("旁聊 / "));
  const dotSrc = fr.findOne(n => n.name === "未读蓝点");
  const dotFill = dotSrc ? JSON.parse(JSON.stringify(dotSrc.fills)) : [solid(BLUE)];
  const out = [];
  for (let i = 0; i < sideRows.length; i++) {
    const r = sideRows[i], d = rows[i];
    for (const k of r.children.filter(n => n.name === "未读蓝点")) k.remove();
    if (!d) { r.visible = false; continue; }
    r.visible = true; r.name = "旁聊 / " + d.t;
    const tx = r.findOne(n => n.type === "TEXT"); if (tx) await setText(tx, d.t);
    if (d.edit && tx) { // 桌面行内重命名：原标题全选
      tx.remove();
      const inp = AL(r, `重命名输入框（原标题全选，Enter 保存，Esc 取消）`, "HORIZONTAL", { pad: [3, 6, 3, 6], fill: solid("#FFFFFF"), r: 8, stroke: BLUE, cross: "CENTER" }); fillW(inp);
      const hl = AL(inp, "选中的文字", "HORIZONTAL", { fill: solid(BLUE, 0.18), r: 2 });
      await TS(hl, d.t, "type-body", INK, { maxLines: 1 });
    }
    if (d.pin) { const p = ic(r, "pin", 12, TER, 1.8); p.name = `图钉（读屏：${t.pinned}）`; }
    if (d.unread && !d.hover) { const e = dot(r, BLUE, 8); e.fills = dotFill; e.name = `未读蓝点（读屏：${t.unreadA11y}）`; }
    if (d.hover) { const b = box(r, `⋯ 更多（读屏：${t.more(d.t)}）`, 24, 24, null, 12); ic(b, "more", 18, SEC, 2.6); }
    r.fills = d.sel ? [SELF] : d.hover ? [solid("#000000", 0.04)] : [];
    out.push(r);
  }
  return { fr, rows: out, list: fr.findOne(n => n.name === "旁聊列表") };
}
const ROWS = lang => { const s = L[lang].sides; return [{ t: s[0], pin: true }, { t: s[1], unread: true }, { t: s[2] }, { t: s[3] }]; };
// ---------- 覆盖层 ----------
const SHADOW = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.14 }, offset: { x: 0, y: 8 }, radius: 28, spread: 0, visible: true, blendMode: "NORMAL" }];
const rel = (n, f) => { const a = n.absoluteBoundingBox, b = f.absoluteBoundingBox; return { x: a.x - b.x, y: a.y - b.y, w: a.width, h: a.height }; };
function abs(f, n) { f.appendChild(n); if (f.layoutMode !== "NONE") n.layoutPositioning = "ABSOLUTE"; return n; }
function scrim(f, op = 0.32) { const s = figma.createRectangle(); s.name = "遮罩"; abs(f, s); s.resize(f.width, f.height); s.x = 0; s.y = 0; s.fills = [solid("#000000", op)]; return s; }
// 行菜单：置顶/取消置顶、重命名、标为未读/已读、归档、删除（红，前有分隔线）
async function rowMenu(f, lang, d, x, y) {
  const t = L[lang];
  const m = AL(f, `行菜单 · ${d.t}`, "VERTICAL", { pad: [6, 6, 6, 6], fill: solid("#FFFFFF"), r: 14 });
  abs(f, m); m.effects = SHADOW; m.counterAxisSizingMode = "FIXED"; m.resize(200, 10); m.primaryAxisSizingMode = "AUTO";
  const items = [d.pin ? t.unpin : t.pin, t.rename, d.unread ? t.read : t.unread, t.archive];
  for (const s of items) { const r = AL(m, "菜单项 · " + s, "HORIZONTAL", { pad: [9, 12, 9, 12], r: 8, cross: "CENTER" }); fillW(r); await TS(r, s, "type-body", INK); }
  const sp = AL(m, "分隔线", "VERTICAL", { pad: [4, 6, 4, 6] }); fillW(sp);
  const ln = figma.createRectangle(); ln.name = "线"; ln.resize(10, 1); ln.fills = [solid("#000000", 0.08)]; sp.appendChild(ln); fillW(ln);
  const r = AL(m, "菜单项 · " + t.del, "HORIZONTAL", { pad: [9, 12, 9, 12], r: 8, cross: "CENTER" }); fillW(r); await TS(r, t.del, "type-body", RED);
  m.x = Math.min(x, f.width - 212); m.y = Math.min(y, f.height - m.height - 12);
  return m;
}
function btn(parent, s, kind, and) {
  const fill = kind === "danger" ? (and ? null : solid(RED)) : kind === "primary" ? (and ? null : solid(INK)) : (and ? null : solid("#000000", 0.06));
  const color = and ? (kind === "danger" ? RED : BLUE) : kind === "plain" ? INK : "#FFFFFF";
  const b = AL(parent, "按钮 · " + s, "HORIZONTAL", { pad: and ? [10, 12, 10, 12] : [8, 16, 8, 16], fill, r: 18, cross: "CENTER" });
  return { b, txt: TS(b, s, "type-card-title", color) };
}
// 对话框：标题 + 正文或输入框 + 右对齐按钮（文字居左）
async function dialog(f, lang, and, title, o) {
  const t = L[lang]; scrim(f, 0.4);
  const W = and ? 312 : 420;
  const c = AL(f, "对话框 · " + title, "VERTICAL", { gap: 16, pad: and ? [24, 24, 16, 24] : [22, 22, 18, 22], fill: solid("#FFFFFF"), r: and ? 28 : 16 });
  abs(f, c); c.effects = SHADOW; c.counterAxisSizingMode = "FIXED"; c.resize(W, 10); c.primaryAxisSizingMode = "AUTO";
  await TS(c, title, and ? "type-page-title" : "type-card-title", INK, { fill: true });
  if (o.body) await TS(c, o.body, "type-body", SEC, { fill: true });
  if (o.input) {
    const inp = AL(c, `输入框（占位：${t.nameHint}；打开即聚焦，原标题全选）`, "HORIZONTAL", { pad: [12, 12, 12, 12], fill: solid("#FFFFFF"), r: 8, stroke: BLUE, cross: "CENTER" }); fillW(inp);
    const hl = AL(inp, "选中的文字", "HORIZONTAL", { fill: solid(BLUE, 0.18), r: 2 });
    await TS(hl, o.input, "type-body", INK, { maxLines: 1 });
  }
  const bs = AL(c, "按钮行", "HORIZONTAL", { gap: 8, align: "MAX", cross: "CENTER" }); fillW(bs);
  for (const [s, k] of o.btns) await btn(bs, s, k, and).txt;
  c.x = Math.round((f.width - W) / 2); c.y = Math.round((f.height - c.height) / 2);
  return c;
}
// 提示条：Android Snackbar 贴底栏上方；桌面居主栏底部
async function toast(f, lang, text, action, x, y, w) {
  const b = AL(f, "提示 · " + text + (action ? " · " + action : ""), "HORIZONTAL", { gap: 16, pad: [12, 16, 12, 16], fill: solid("#1F2024"), r: 12, cross: "CENTER" });
  abs(f, b);
  const tx = await TS(b, text, "type-body", "#FFFFFF");
  if (w) { b.primaryAxisSizingMode = "FIXED"; b.resize(w, b.height); tx.layoutSizingHorizontal = "FILL"; }
  if (action) await TS(b, action, "type-card-title", "#8AB4FF");
  b.x = w ? x : Math.round(x - b.width / 2); b.y = y - b.height;
  return b;
}
// ---------- 内容部件 ----------
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const barSet = await figma.getNodeByIdAsync("61:62");
const barOf = k => barSet && barSet.children.find(v => v.name === "选中=" + k);
const navComp = await figma.getNodeByIdAsync("121:274");
const drawComp = await figma.getNodeByIdAsync("121:332");
const avatarSrc = await figma.getNodeByIdAsync("78:223");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
async function bubble(parent, text, who, maxW) {
  const row = AL(parent, "消息行 · " + (who === "user" ? "用户" : "agent"), "HORIZONTAL", { align: who === "user" ? "MAX" : "MIN" }); fillW(row);
  const b = AL(row, who === "user" ? "气泡 / 用户" : "气泡 / agent", "VERTICAL", { pad: [10, 14, 10, 14], fill: solid(who === "user" ? "#CBE5FF" : "#E9EAEB"), r: 18 });
  const tx = await TS(b, text, "type-body", INK);
  if (tx.width > maxW - 28) { tx.textAutoResize = "HEIGHT"; tx.resize(maxW - 28, tx.height); }
}
async function msgs(parent, arr, padX, maxW) {
  const m = AL(parent, "消息列表", "VERTICAL", { gap: 6, pad: [12, padX, 12, padX] }); fillW(m); m.layoutSizingVertical = "FILL";
  for (const [w, s] of arr) await bubble(m, s, w, maxW);
  return m;
}
async function avatarPill(parent) {
  const w = AL(parent, "头像胶囊（头像 + 名字）", "VERTICAL", { cross: "CENTER" });
  if (avatarSrc) { const a = avatarSrc.clone(); w.appendChild(a); for (const x of a.findAll(n => n.type === "TEXT" && /Muse/.test(n.characters))) await setText(x, x.characters.replace(/Muse/g, "Puse")); }
  else await TS(w, "Puse", "type-card-title", INK);
}
async function circleBtn(parent, name, k) { const b = box(parent, name, 44, 44, solid("#FFFFFF"), 22); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, k, 20, INK, k === "more" ? 2.8 : 1.8); }
async function composer(parent, lang, padX) {
  const t = L[lang];
  const w = AL(parent, "输入区", "VERTICAL", { gap: 6, pad: [8, padX, 12, padX] }); fillW(w);
  const c = AL(w, "输入框", "HORIZONTAL", { gap: 8, pad: [8, 8, 8, 8], fill: solid("#FFFFFF"), r: 24, stroke: "#E3E5E8", cross: "CENTER" }); fillW(c);
  const pl = box(c, lang === "zh" ? "添加附件（+）" : "Add attachment (+)", 32, 32, null, 16); ic(pl, "plus", 20, SEC, 1.8);
  const tx = AL(c, "文字", "HORIZONTAL", { cross: "CENTER" }); fillW(tx); await TS(tx, t.input, "type-body", TER);
  const mic = box(c, lang === "zh" ? "语音输入" : "Voice input", 32, 32, null, 16); ic(mic, "mic", 20, SEC, 1.7);
  const s = box(c, lang === "zh" ? "发送" : "Send", 32, 32, solid("#ECEDEF"), 16); ic(s, "send", 16, TER, 2);
  return w;
}
// 已归档会话聊天页输入框上方：一行次要色小字 + 「恢复」
async function banner(parent, lang, padX) {
  const t = L[lang];
  const b = AL(parent, "已归档提示行（sessions.get 的 archived 为真时显示）", "HORIZONTAL", { gap: 12, pad: [8, padX + 4, 0, padX + 4], cross: "CENTER" }); fillW(b);
  await TS(b, t.banner, "type-caption", SEC, { fill: true });
  const r = AL(b, "按钮 · " + t.restore, "HORIZONTAL", { pad: [4, 8, 4, 8], r: 12, cross: "CENTER" }); await TS(r, t.restore, "type-card-title", BLUE);
}
async function titleRow(parent, lang, title, padX, backName) {
  const r = AL(parent, "标题行 · ‹ 返回 + 标题", "HORIZONTAL", { gap: 4, pad: [6, padX, 6, Math.max(0, padX - 8)], cross: "CENTER" }); fillW(r);
  const b = box(r, `返回（读屏：${backName}）`, 40, 40, null, 20); ic(b, "back", 22, INK, 1.8);
  await TS(r, title, "type-card-title", INK, { fill: true, maxLines: 1 });
}
// 已归档页：返回 + 页面标题（居左）+ 列表 / 空态 / 骨架 / 出错
async function archivedPage(parent, lang, and, st, items) {
  const t = L[lang], padL = and ? 12 : 0;
  const head = AL(parent, "顶栏 · 返回 + 已归档的旁聊", "HORIZONTAL", { gap: 4, pad: and ? [6, 16, 6, 6] : [8, 0, 8, 0], cross: "CENTER" }); fillW(head);
  const b = box(head, `返回（读屏：${t.back}）`, 40, 40, null, 20); ic(b, "back", 22, INK, 1.8);
  await TS(head, t.archived, "type-page-title", INK, { fill: true, maxLines: 1 });
  const list = AL(parent, "已归档列表（sessions.list archived:true）", "VERTICAL", { gap: 2, pad: [8, padL, 8, padL] }); fillW(list);
  if (st === "empty") { const e = AL(list, "空态（一行，居左，与行标题同一条左线）", "HORIZONTAL", { pad: [8, 12, 8, 12] }); fillW(e); await TS(e, t.empty, "type-body", SEC, { fill: true }); }
  else if (st === "loading") for (const w of [0.62, 0.48, 0.7]) {
    const r = AL(list, "骨架行", "HORIZONTAL", { pad: [0, 12, 0, 12], cross: "CENTER" }); fillW(r); r.layoutSizingVertical = "FIXED"; r.resize(r.width, 48);
    const k = figma.createRectangle(); k.name = "骨架"; k.resize(Math.round((and ? 364 : 736) * w), 14); k.cornerRadius = 7; k.fills = [solid("#000000", 0.07)]; r.appendChild(k);
  } else if (st === "error") {
    const e = AL(list, "出错（标题 + 默认说明 + 重试）", "VERTICAL", { gap: 6, pad: [8, 12, 8, 12] }); fillW(e);
    await TS(e, t.errTitle, "type-card-title", INK); await TS(e, t.errBody, "type-body", SEC, { fill: true });
    const rb = AL(e, "按钮 · " + t.retry, "HORIZONTAL", { pad: [7, 16, 7, 16], r: 18, stroke: "#D5D7DA", cross: "CENTER" }); await TS(rb, t.retry, "type-card-title", INK);
  } else for (const s of items) {
    const r = AL(list, "行 · " + s, "HORIZONTAL", { gap: 0, pad: [0, 4, 0, 12], r: 12, cross: "CENTER" }); fillW(r); r.layoutSizingVertical = "FIXED"; r.resize(r.width, 48);
    await TS(r, s, "type-body", INK, { fill: true, maxLines: 1 });
    const a = box(r, `恢复（读屏：${t.restore}）`, 40, 40, null, 20); ic(a, "unarchive", 20, SEC, 1.7);
    const d = box(r, `删除（读屏：${t.del}）`, 40, 40, null, 20); ic(d, "trash", 20, SEC, 1.7);
  }
  return list;
}
// ---------- 屏幕 ----------
// [帧名, 视图 chat|archChat|archived, 选项]；选项：drawer 抽屉打开（Android）；rows 改行函数；menu 打开菜单的行号；edit 行内重命名行号（桌面）；
// dlg rename|delete|delArch；toast [文案 key, 动作 key]；st 已归档页状态 list|empty|loading|error；arch 归档列表函数
const DEL = (lang) => ROWS(lang).filter((_, i) => i !== 2);
const S = {
  nav: ["旁聊分区（归档入口、置顶图钉、未读蓝点）", "chat", { drawer: true }],
  menu: ["旁聊行菜单（置顶、重命名、标为未读、归档、删除）", "chat", { drawer: true, menu: 2 }],
  menuB: ["行菜单随状态变（已置顶→取消置顶；有未读→标为已读）", "chat", { drawer: true, menu: 0, rows: l => { const r = ROWS(l); r[0].unread = true; return r; } }],
  rename: ["重命名旁聊", "chat", { drawer: true, dlg: "rename", edit: 2 }],
  del: ["删除确认", "chat", { drawer: true, dlg: "delete" }],
  archivedToast: ["归档后提示（可撤销）", "chat", { toast: ["tArchived", "undo"], rows: l => DEL(l) }],
  archived: ["已归档页（从旁聊分区的归档图标进入）", "archived", { st: "list" }],
  archEmpty: ["已归档页 · 空", "archived", { st: "empty" }],
  archLoading: ["已归档页 · 加载中", "archived", { st: "loading" }],
  archError: ["已归档页 · 没加载出来", "archived", { st: "error" }],
  restored: ["已归档页 · 恢复后提示", "archived", { st: "list", arch: l => L[l].arch.filter((_, i) => i !== 1), toast: ["tRestored"] }],
  archDel: ["已归档页 · 删除确认", "archived", { st: "list", dlg: "delArch" }],
  archChat: ["打开已归档的旁聊（只读看，发消息即恢复）", "archChat", {}],
  deletedHere: ["删除当前旁聊后回到主要聊天", "chat", { toast: ["tDeletedHere"], rows: l => DEL(l) }],
};
const ZH_AND = ["nav", "menu", "menuB", "rename", "del", "archivedToast", "archived", "archEmpty", "archLoading", "archError", "restored", "archDel", "archChat", "deletedHere"];
const ZH_MAC = ["nav", "menu", "menuB", "rename", "del", "archivedToast", "archived", "archEmpty", "archLoading", "archError", "restored", "archDel", "archChat", "deletedHere"];
const EN_AND = ["nav", "menu", "rename", "del", "archived", "archEmpty", "archChat"];
const EN_MAC = ["nav", "menu", "rename", "del", "archived", "archEmpty", "archChat"];
async function screen(and, lang, key) {
  const [label, view, op] = S[key], t = L[lang];
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${label}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  const rows = (op.rows ? op.rows(lang) : ROWS(lang)).map(r => ({ ...r }));
  if (op.menu != null) rows[op.menu].hover = !and; // 桌面悬停出 ⋯；Android 长按，行只加底色
  if (op.menu != null && and) rows[op.menu].sel = true;
  if (op.edit != null && !and) rows[op.edit].edit = true;
  const tabSel = view === "chat" ? "主要聊天" : null;
  const arch = op.arch ? op.arch(lang) : t.arch;
  const archTitle = view === "archChat" ? arch[0] : null;
  if (view === "archChat") rows.forEach(r => r.sel = false);
  let nav = null, col = f, anchorTop = 0;
  if (!and) {
    const inst = navComp.createInstance(); f.appendChild(inst); inst.layoutSizingVertical = "FILL";
    nav = await navSet(inst, lang, tabSel, rows); nav.fr.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [16, 32, 20, 32], gap: 8 }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
    if (view !== "archived") await avatarPill(col);
    const cc = AL(col, "内容栏 760", "VERTICAL"); cc.counterAxisSizingMode = "FIXED"; cc.resize(760, 10); cc.layoutSizingVertical = "FILL";
    if (view === "archived") { await archivedPage(cc, lang, false, op.st, arch); spacer(cc, "V"); }
    else {
      if (archTitle) await titleRow(cc, lang, archTitle, 0, t.archived);
      await msgs(cc, view === "archChat" ? t.archChat : t.mainChat, 0, 560);
      if (view === "archChat") await banner(cc, lang, 0);
      await composer(cc, lang, 0);
    }
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "19:28", "type-caption", INK);
    if (view === "archived") { await archivedPage(f, lang, true, op.st, arch); spacer(f, "V"); }
    else {
      const tb = AL(f, "顶部栏（同主聊天）", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER" }); fillW(tb);
      await circleBtn(tb, lang === "zh" ? "菜单（汉堡）" : "Menu", "menu"); spacer(tb); await avatarPill(tb); spacer(tb);
      await circleBtn(tb, lang === "zh" ? "更多选项（⋯）" : "More options", "more");
      if (archTitle) await titleRow(f, lang, archTitle, 16, t.archived);
      await msgs(f, view === "archChat" ? t.archChat : t.mainChat, 12, 320);
      if (view === "archChat") await banner(f, lang, 12);
      await composer(f, lang, 12);
    }
    const bar = barOf("聊天"); if (bar) { const b = bar.createInstance(); f.appendChild(b); fillW(b); anchorTop = 1; }
  }
  // 覆盖层：抽屉 → 菜单 → 对话框 → 提示
  if (and && op.drawer) {
    scrim(f);
    const inst = drawComp.createInstance(); abs(f, inst); inst.x = 0; inst.y = 0;
    nav = await navSet(inst, lang, tabSel, rows); nav.fr.resize(nav.fr.width, H);
  }
  if (op.menu != null && nav) {
    const rb = rel(nav.rows[op.menu], f);
    await rowMenu(f, lang, rows[op.menu], and ? rb.x + rb.w - 200 : rb.x + rb.w - 24, rb.y + rb.h + 4);
  }
  if (op.dlg === "rename" && and) await dialog(f, lang, true, t.renameTitle, { input: rows[2].t, btns: [[t.cancel, "plain"], [t.save, "primary"]] });
  if (op.dlg === "delete") await dialog(f, lang, and, t.delQ, { body: t.delBody(rows[2].t), btns: [[t.cancel, "plain"], [t.del, "danger"]] });
  if (op.dlg === "delArch") await dialog(f, lang, and, t.delQ, { body: t.delBody(arch[2]), btns: [[t.cancel, "plain"], [t.del, "danger"]] });
  if (op.toast) {
    const [k, a] = op.toast;
    if (and) { const bar = f.children.find(n => n.type === "INSTANCE"); const by = bar ? rel(bar, f).y : H; await toast(f, lang, t[k], a && t[a], 12, by - 12, W - 24); }
    else { const c = rel(col, f); await toast(f, lang, t[k], a && t[a], c.x + c.w / 2, H - 120); }
  }
  return f;
}
// 幂等：删两页上本项的顶层节点
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "会话管理与已归档页（规格 specs/sessions-rpc.md；F16 F43）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [lang, keys] of [["zh", and ? ZH_AND : ZH_MAC], ["en", and ? EN_AND : EN_MAC]]) {
    let x = left;
    for (const k of keys) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP;
      out.push({ id: f.id, name: f.name.slice(PFX.length) });
    }
    y += H + 200;
  }
}
return { bar: !!barSet, nav: !!navComp, drawer: !!drawComp, avatar: !!avatarSrc, styles: Object.keys(ST).length, n: out.length, frames: out };
