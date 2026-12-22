// 干什么：chat-messages 原型共用部件（气泡几何与分组角帽、markdown 块、代码块、表格、图片、时间分隔、跳到最新、状态行），规格 specs/chat-messages.md §3
// 怎么跑：由 chat-messages-run.sh 拼在 lib.js 之后、画面脚本之前；不单独执行
// 需要：本地 text styles type-*（PR #22）；字体 Noto Sans SC、JetBrains Mono
const PFX = "chat-messages/";
const SEC = "#5B5E62", TER = "#8E9196", LINE = "#E3E4E6", RED = "#D9343A", ACC = "#0860F0";
const AGENT = "#E9EAEB", USER = "#CBE5FF", PAGE = "#FAFAFA";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s; }
const SB = av.find(f => f.fontName.family === FAM && f.fontName.style === "SemiBold") ? await font("SemiBold") : MD;
const monoF = av.find(f => f.fontName.family === "JetBrains Mono" && f.fontName.style === "Regular");
const MONO = monoF ? monoF.fontName : R; await figma.loadFontAsync(MONO);
// 文字：套 text style 后再覆写颜色；居左
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, { lh: 150, ...o });
  if (ST[st]) await t.setTextStyleIdAsync(ST[st].id);
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = o.align ?? "LEFT";
  return t;
}
// 行内标记：**粗** [[链接文字]] `代码`
async function rich(parent, s, st = "type-body", color = INK, o = {}) {
  const segs = []; let plain = "";
  const re = /\*\*(.+?)\*\*|\[\[(.+?)\]\]|`([^`]+)`/g; let m, last = 0;
  while ((m = re.exec(s))) {
    plain += s.slice(last, m.index);
    const txt = m[1] ?? m[2] ?? m[3], k = m[1] ? "b" : m[2] ? "a" : "c";
    segs.push([plain.length, plain.length + txt.length, k]); plain += txt; last = re.lastIndex;
  }
  plain += s.slice(last);
  const t = await TS(parent, plain, st, color, o);
  for (const [a, b, k] of segs) {
    if (k === "b") t.setRangeFontName(a, b, SB);
    if (k === "a") t.setRangeFills(a, b, [solid(ACC)]);
    if (k === "c") { t.setRangeFontName(a, b, MONO); t.setRangeFontSize(a, b, 13); }
  }
  return t;
}
const PATH = {
  down: "M12 5v14M6 13l6 6 6-6", copy: "M9 9h10v10H9zM5 15V5h10", back: "M15 18l-6-6 6-6", close: "M6 6l12 12M18 6L6 18",
  save: "M12 4v11M7 10l5 5 5-5M5 20h14", img: "M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4", file: "M7 3h7l5 5v13H7zM14 3v5h5",
};
function ic(parent, k, size = 20, color = INK, sw = 1.8) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"><path d="${PATH[k]}"/></svg>`, "图标/" + k);
}
// E06 角帽：只收小作者一侧（agent 左、用户右），内角 6，外角 22
function corners(n, who, pos, big = 22, small = 6) {
  const L = who === "agent";
  let tl = big, tr = big, bl = big, br = big;
  const top = pos === "中" || pos === "末", bot = pos === "首" || pos === "中";
  if (L) { if (top) tl = small; if (bot) bl = small; } else { if (top) tr = small; if (bot) br = small; }
  n.topLeftRadius = tl; n.topRightRadius = tr; n.bottomLeftRadius = bl; n.bottomRightRadius = br; n.cornerSmoothing = 0.6;
}
// ---------- markdown 块（E09–E16）----------
// 块：string（段落）| {h,lv} | {ul:[...]}（项可为 [文字, 子项[]]）| {ol:[...]} | {todo:[[文字, 勾]]} | {code, lang} | {table:[[表头...],[...]], al} | {quote} | {hr:1}
async function blocks(parent, list, W) {
  let first = true;
  for (const b of list) {
    const mt = first ? 0 : (b.h ? 12 : b.hr ? 12 : 8);
    first = false;
    const w = AL(parent, "块", "VERTICAL", { pad: [mt, 0, b.h ? 4 : 0, 0] }); w.counterAxisSizingMode = "FIXED"; w.resize(W, 10); w.primaryAxisSizingMode = "AUTO";
    if (typeof b === "string") { w.name = "段落"; await rich(w, b, "type-body", INK, { fill: true }); }
    else if (b.h) { w.name = "标题 h" + b.lv; const t = await rich(w, b.h, b.lv <= 2 ? "type-card-title" : "type-body", INK, { fill: true }); if (b.lv > 2) t.fontName = SB; }
    else if (b.ul || b.ol) { w.name = b.ul ? "无序列表" : "有序列表"; await listBlock(w, b.ul || b.ol, !!b.ol, W, 0); }
    else if (b.todo) {
      w.name = "待办"; w.itemSpacing = 4;
      for (const [s, on] of b.todo) { const r = AL(w, "待办项", "HORIZONTAL", { gap: 8 }); fillW(r); await TS(r, on ? "☑" : "☐", "type-body", SEC); await rich(r, s, "type-body", on ? TER : INK, { fill: true }); }
    }
    else if (b.code) { w.name = "代码块"; await codeBlock(w, b.code, b.lang, W); }
    else if (b.table) { w.name = "表格"; await tableBlock(w, b.table, b.al || [], W); }
    else if (b.quote) {
      w.name = "引用"; const q = AL(w, "引用", "HORIZONTAL", { gap: 0 }); fillW(q);
      const bar = figma.createRectangle(); bar.name = "竖线"; bar.resize(3, 10); bar.cornerRadius = 1.5; bar.fills = [solid("#000000", 0.18)]; q.appendChild(bar); bar.layoutSizingVertical = "FILL";
      const c = AL(q, "引用内容", "VERTICAL", { pad: [0, 0, 0, 9] }); c.layoutSizingHorizontal = "FILL"; await rich(c, b.quote, "type-body", SEC, { fill: true });
    }
    else if (b.hr) { w.name = "分隔线"; w.paddingBottom = 4; const d = figma.createRectangle(); d.name = "分隔线"; d.resize(W, 1); d.fills = [solid("#000000", 0.1)]; w.appendChild(d); }
  }
}
async function listBlock(parent, items, ordered, W, lv) {
  parent.itemSpacing = 4;
  const marks = ["•", "◦", "▪"];
  let i = 0;
  for (const it of items) {
    i++;
    const [s, kids] = Array.isArray(it) ? it : [it, null];
    const row = AL(parent, "列表项", "HORIZONTAL", { gap: 0, pad: [0, 0, 0, lv * 16] }); fillW(row);
    const mk = AL(row, "符号", "HORIZONTAL", { align: ordered ? "MAX" : "MIN" }); mk.primaryAxisSizingMode = "FIXED"; mk.resize(ordered ? 18 : 14, 10); mk.counterAxisSizingMode = "AUTO";
    const mt = await TS(mk, ordered ? `${i}.` : marks[lv % 3], "type-body", SEC); if (ordered) mt.fontName = MD;
    const c = AL(row, "条目", "VERTICAL", { gap: 4, pad: [0, 0, 0, ordered ? 6 : 4] }); c.layoutSizingHorizontal = "FILL";
    await rich(c, s, "type-body", INK, { fill: true });
    if (kids) { const sub = AL(c, "子列表", "VERTICAL"); fillW(sub); await listBlock(sub, kids, false, W, 1); sub.paddingLeft = 0; }
  }
}
// E12 代码块：语言标签 + 复制；轻量分词高亮（色值自定，参考 Gruvbox Light）
const HL = { kw: "#9D0006", str: "#79740E", com: "#928374", num: "#8F3F71", fn: "#076678" };
const KW = /^(import|from|as|def|return|for|in|if|else|elif|print|const|let|function|await|async|SELECT|FROM|WHERE|GROUP|BY|true|false|None)$/;
async function codeBlock(parent, src, lang, W, copied = false) {
  const c = AL(parent, "代码块 · " + lang, "VERTICAL", { fill: solid("#000000", 0.045), r: 12, pad: [8, 12, 10, 12], gap: 6 });
  c.counterAxisSizingMode = "FIXED"; c.resize(W, 10); c.primaryAxisSizingMode = "AUTO"; c.clipsContent = true;
  const h = AL(c, "代码头", "HORIZONTAL", { cross: "CENTER" }); fillW(h);
  await TS(h, lang, "type-caption", TER); spacer(h);
  if (copied) await TS(h, LBL.copied, "type-caption", SEC); else { const b = box(h, LBL.copyCode, 20, 20, null, 4); ic(b, "copy", 15, TER, 1.7); }
  const t = T(c, src, 13, INK, MONO, { lh: 146 });
  if (ST["type-code"]) await t.setTextStyleIdAsync(ST["type-code"].id);
  t.fills = [solid("#282828")]; t.textAutoResize = "WIDTH_AND_HEIGHT"; // 不折行，超出部分被裁切 = 横向滚动
  const re = /(#.*$|\/\/.*$)|("[^"]*"|'[^']*')|\b(\d+(?:\.\d+)?)\b|\b([A-Za-z_]+)\b(?=\()|\b([A-Za-z_]+)\b/gm; let m;
  while ((m = re.exec(src))) {
    const col = m[1] ? HL.com : m[2] ? HL.str : m[3] ? HL.num : m[4] ? HL.fn : (m[5] && KW.test(m[5]) ? HL.kw : null);
    if (col) t.setRangeFills(m.index, m.index + m[0].length, [solid(col)]);
  }
  return c;
}
// E13 表格：横向滚动容器，表头 600 + text-secondary，横线不画竖线，单元格 6/10
async function tableBlock(parent, rows, al, W) {
  const sc = AL(parent, "表格滚动区", "VERTICAL"); sc.clipsContent = true;
  const tmp = AL(figma.currentPage, "测宽", "VERTICAL");
  const cw = rows[0].map((_, j) => 0);
  for (const r of rows) for (let j = 0; j < r.length; j++) { const t = await rich(tmp, r[j], "type-body"); cw[j] = Math.max(cw[j], Math.ceil(t.width) + 20); }
  tmp.remove();
  let i = 0;
  for (const r of rows) {
    const row = AL(sc, i === 0 ? "表头" : "行", "HORIZONTAL");
    for (let j = 0; j < r.length; j++) {
      const a = al[j] === "r" ? "MAX" : al[j] === "c" ? "CENTER" : "MIN";
      const cell = AL(row, "单元格", "HORIZONTAL", { pad: [6, 10, 6, 10], align: a }); cell.primaryAxisSizingMode = "FIXED"; cell.resize(cw[j], 10); cell.counterAxisSizingMode = "AUTO";
      const t = await rich(cell, r[j], "type-body", i === 0 ? SEC : INK); if (i === 0) t.fontName = SB;
    }
    if (i < rows.length - 1) { const d = figma.createRectangle(); d.name = "横线"; d.resize(10, 1); d.fills = [solid("#000000", 0.1)]; sc.appendChild(d); d.layoutSizingHorizontal = "FILL"; }
    i++;
  }
  if (sc.width > W) { sc.primaryAxisSizingMode = "AUTO"; sc.counterAxisSizingMode = "FIXED"; sc.resize(W, sc.height); }
  return sc;
}
// ---------- 气泡（E03 E04 E07）----------
// who: agent | user；pos: 首 中 末 单；content: string 或 块数组；o.badge: 表情；o.stream: 末尾光标；o.maxW: 气泡最大宽
async function bubble(parent, who, pos, content, o) {
  const maxW = o.maxW, inner = maxW - 28;
  const b = AL(parent, `气泡 · ${who === "agent" ? "Puse" : "用户"} · ${pos}`, "VERTICAL", { fill: solid(who === "agent" ? AGENT : USER), pad: [10, 14, 10, 14] });
  corners(b, who, pos);
  if (typeof content === "string") {
    const t = await rich(b, content + (o.stream ? " ▍" : ""), "type-body", INK);
    if (o.stream) t.setRangeFills(t.characters.length - 1, t.characters.length, [solid(ACC)]);
    if (t.width > inner) { t.textAutoResize = "HEIGHT"; t.resize(inner, t.height); }
  } else {
    await blocks(b, content, inner);
    b.counterAxisSizingMode = "FIXED"; b.resize(maxW, b.height); b.primaryAxisSizingMode = "AUTO";
  }
  if (o.badge) {
    const g = figma.createEllipse(); g.name = "徽标 · " + LBL.reacted(o.badge); g.resize(24, 24); g.fills = [solid(AGENT)];
    g.strokes = [solid("#FFFFFF")]; g.strokeWeight = 2; g.strokeAlign = "OUTSIDE";
    const wrap = figma.createFrame(); wrap.name = "徽标"; wrap.fills = []; wrap.resize(24, 24); wrap.clipsContent = false;
    b.appendChild(wrap); wrap.layoutPositioning = "ABSOLUTE"; wrap.appendChild(g); g.x = 0; g.y = 0;
    const e = T(wrap, o.badge, 13, INK, R, { lh: 100 }); e.x = 12 - e.width / 2; e.y = 12 - e.height / 2;
    wrap.x = b.width - 18 - 12; wrap.y = b.height + 12 - 12;
  }
  return b;
}
// 卡片（E20）：文件卡外形照 #27 的文件卡，本区只管位置、宽度和角
async function fileCard(parent, pos, name, meta, maxW) {
  const c = AL(parent, "文件卡（样式归文件传输）", "HORIZONTAL", { fill: solid("#FFFFFF"), pad: [12, 14, 12, 12], gap: 12, cross: "CENTER", stroke: "#E3E5E8" });
  corners(c, "agent", pos); c.counterAxisSizingMode = "AUTO"; c.primaryAxisSizingMode = "FIXED"; c.resize(Math.min(maxW, 340), 10);
  const ib = box(c, "文件图标", 40, 40, solid("#EEF3FE"), 10); ic(ib, "file", 22, ACC, 1.6);
  const tx = AL(c, "文字", "VERTICAL", { gap: 2 }); tx.layoutSizingHorizontal = "FILL";
  await TS(tx, name, "type-card-title", INK, { fill: true, maxLines: 1 }); await TS(tx, meta, "type-caption", TER, { fill: true });
  return c;
}
// E21 图片：单张高 ≤320 圆角 16；2–4 张两列；>4 第 4 格 +N；骨架；失败
const IMGC = [["#F3C9A8", "#C97F5A"], ["#B9D3E8", "#5E86AB"], ["#D7E4C4", "#7E9A63"], ["#E8D3E6", "#9A6E96"], ["#EAD9B5", "#B08B47"]];
function imgRect(parent, w, h, k, r = 0) {
  const n = figma.createRectangle(); n.name = "图片"; n.resize(w, h); n.cornerRadius = r;
  n.fills = [{ type: "GRADIENT_LINEAR", gradientTransform: [[0.7, 0.7, 0], [-0.7, 0.7, 0.5]], gradientStops: [{ position: 0, color: { ...rgb(IMGC[k % 5][0]), a: 1 } }, { position: 1, color: { ...rgb(IMGC[k % 5][1]), a: 1 } }] }];
  parent.appendChild(n); return n;
}
async function images(parent, who, pos, n, state, maxW) {
  const W = Math.min(maxW, 300);
  const c = AL(parent, `图片 · ${n} 张${state ? " · " + state : ""}`, "VERTICAL"); c.clipsContent = true; corners(c, who, pos, 16, 6);
  if (state === "加载中") { const s = figma.createRectangle(); s.name = "骨架"; s.resize(W, Math.round(W * 0.75)); s.fills = [solid("#000000", 0.06)]; c.appendChild(s); return c; }
  if (state === "失败") {
    c.fills = [solid("#000000", 0.05)]; c.layoutMode = "VERTICAL"; c.paddingTop = c.paddingLeft = c.paddingRight = c.paddingBottom = 14; c.itemSpacing = 6;
    c.primaryAxisSizingMode = "FIXED"; c.counterAxisSizingMode = "FIXED"; c.resize(W, Math.round(W * 0.75));
    ic(c, "img", 22, TER, 1.6); const r = AL(c, "失败文案", "HORIZONTAL"); await rich(r, LBL.imgFail, "type-caption", SEC); return c;
  }
  if (n === 1) { imgRect(c, W, Math.min(320, Math.round(W * 1.25)), 0); return c; }
  c.itemSpacing = 3; const cell = Math.floor((W - 3) / 2);
  const shown = Math.min(n, 4);
  for (let i = 0; i < shown; i += 2) {
    const row = AL(c, "行", "HORIZONTAL", { gap: 3 });
    for (let j = i; j < Math.min(i + 2, shown); j++) {
      const f = figma.createFrame(); f.name = "格"; f.resize(cell, cell); f.fills = []; f.clipsContent = true; row.appendChild(f);
      imgRect(f, cell, cell, j);
      if (j === 3 && n > 4) { const s = figma.createRectangle(); s.name = "遮罩"; s.resize(cell, cell); s.fills = [solid("#000000", 0.45)]; f.appendChild(s); const t = await TS(f, "+" + (n - 4), "type-page-title", "#FFFFFF"); t.x = cell / 2 - t.width / 2; t.y = cell / 2 - t.height / 2; }
    }
  }
  return c;
}
// E22 时间分隔（居中，待确认 U-03）
async function timeSep(parent, s) {
  const r = AL(parent, "时间分隔", "HORIZONTAL", { pad: [14, 0, 6, 0], align: "CENTER" }); fillW(r);
  await TS(r, s, "type-caption", TER); return r;
}
// E24 跳到最新：直径 36，未读小标
async function jumpBtn(parent, unread) {
  const b = box(parent, unread ? LBL.jumpN(unread) : LBL.jump, 36, 36, solid("#FFFFFF"), 18);
  b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1;
  b.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.12 }, offset: { x: 0, y: 2 }, radius: 8, spread: 0, visible: true, blendMode: "NORMAL" }];
  ic(b, "down", 18, INK, 2);
  if (unread) {
    const p = AL(b, "未读", "HORIZONTAL", { pad: [1, 5, 1, 5], fill: solid(ACC), r: 9, cross: "CENTER", align: "CENTER" });
    p.layoutPositioning = "ABSOLUTE"; const t = await TS(p, unread > 99 ? "99+" : String(unread), "type-caption", "#FFFFFF"); t.fontName = SB;
    p.minWidth = 18; p.x = 24; p.y = -5;
  }
  return b;
}
function spinner(parent) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke-width="2.4" stroke-linecap="round"><circle cx="12" cy="12" r="9" stroke="#000" stroke-opacity="0.1"/><path d="M12 3a9 9 0 0 1 9 9" stroke="${TER}"/></svg>`, "转圈 · " + LBL.loadingOlder);
}
// ---------- 消息流（E05 E06 E20 E22 E26–E30）----------
// 条目：{t:"time",s} {t:"a",c} {t:"u",c,badge} {t:"card",name,meta} {t:"img",who,n,state} {t:"note",s,act,red}（挂在上一条下面）
//       {t:"skel"} {t:"spin"} {t:"loadfail"}；任意条目可带 hl:true（定位高亮）、stream:true（流式光标）
const author = it => it.t === "a" || it.t === "card" ? "agent" : it.t === "u" ? "user" : it.t === "img" ? it.who : null;
async function thread(col, items, maxW) {
  // 分组：同作者连续可见条目一组，时间分隔/转圈/失败行打断；note 不参与
  const vis = items.map((it, i) => [it, i]).filter(([it]) => it.t !== "note");
  for (let k = 0; k < vis.length; k++) {
    const [it] = vis[k], a = author(it);
    if (!a) continue;
    const pa = k > 0 ? author(vis[k - 1][0]) : null, na = k < vis.length - 1 ? author(vis[k + 1][0]) : null;
    it.pos = pa === a ? (na === a ? "中" : "末") : (na === a ? "首" : "单");
  }
  let prev = null, prevBadge = false;
  for (const it of items) {
    const a = author(it);
    let mt = 0;
    if (prev) mt = it.t === "note" ? 4 : prev.t === "time" ? 4 : (a && a === author(prev)) ? 4 : 12;
    if (prevBadge && it.t !== "note") mt += 12;
    if (it.t === "time") { await timeSep(col, it.s); prev = it; prevBadge = false; continue; }
    const row = AL(col, "行", "HORIZONTAL", { pad: [mt, 0, 0, 0], align: a === "user" || it.right ? "MAX" : "MIN" }); fillW(row);
    if (it.t === "a" || it.t === "u") { row.name = it.t === "a" ? "行 · Puse" : "行 · 用户"; await bubble(row, a, it.pos, it.c, { maxW, badge: it.badge, stream: it.stream }); }
    else if (it.t === "card") { row.name = "行 · 卡片"; await fileCard(row, it.pos, it.name, it.meta, maxW); }
    else if (it.t === "img") { row.name = "行 · 图片"; await images(row, it.who, it.pos, it.n, it.state, maxW); }
    else if (it.t === "note") {
      row.name = "行 · 状态"; row.primaryAxisAlignItems = author(prev) === "user" ? "MAX" : "MIN";
      const t = await TS(row, it.act ? `${it.s} · ${it.act}` : it.s, "type-caption", it.red ? RED : TER);
      if (it.act) { const i0 = t.characters.length - it.act.length; t.setRangeFontName(i0, t.characters.length, SB); if (!it.red) t.setRangeFills(i0, t.characters.length, [solid(ACC)]); }
    }
    else if (it.t === "skel") {
      row.name = "加载中骨架"; row.layoutMode = "VERTICAL"; row.itemSpacing = 12; row.primaryAxisAlignItems = "MIN";
      for (const [w, h, right] of [[0.62, 43, 0], [0.4, 43, 1], [0.78, 86, 0], [0.5, 43, 1], [0.7, 64, 0]]) {
        const r2 = AL(row, "骨架行", "HORIZONTAL", { align: right ? "MAX" : "MIN" }); fillW(r2);
        const s = figma.createRectangle(); s.name = "骨架气泡"; s.resize(Math.round(maxW * w), h); s.cornerRadius = 22; s.fills = [solid("#000000", 0.05)]; r2.appendChild(s);
      }
    }
    else if (it.t === "spin") { row.name = "向上翻页 · 转圈"; row.primaryAxisAlignItems = "CENTER"; row.paddingBottom = 4; spinner(row); }
    else if (it.t === "loadfail") { row.name = "加载失败"; await rich(row, `${LBL.loadFail} · [[${LBL.retry}]]`, "type-body", SEC); }
    if (it.hl) {
      const h = figma.createRectangle(); h.name = "定位高亮（整条闪 2 秒，滚到正中）"; row.insertChild(0, h); h.layoutPositioning = "ABSOLUTE";
      h.resize(row.width + 16, row.height - mt + 8); h.x = -8; h.y = mt - 4; h.cornerRadius = 12; h.fills = [solid(ACC, 0.1)];
    }
    prev = it; prevBadge = !!it.badge;
  }
}
