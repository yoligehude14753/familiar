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
// 干什么：重建 `A5 目标 + 定时任务`（61:159），照 android/screenshots/v2/23-goals-tree.png
// 怎么跑：sh build.sh a5 生成 out/a5.js，作为 use_figma code 执行
// 需要：lib.js
const { root, barInst, a1 } = await resetScreen("61:159");
const headerCount = cloneHeader(root, a1);
pageTitle(root, "目标");
const list = content(root, 170);
const G = "#138A45", O = "#B05E00", RD = "#C01F37";
const chev = d => `<svg width="16" height="16" viewBox="0 0 16 16" xmlns="http://www.w3.org/2000/svg"><path d="${d}" stroke="#6B6E73" stroke-width="1.6" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const UP = "M4 10 L8 6 L12 10", DOWN = "M4 6 L8 10 L12 6";

function head(parent, color, title, chips, open, size = 17) {
  const h = AL(parent, "标题行", "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(h);
  dot(h, color);
  const t = T(h, title, size, INK, MD); t.layoutGrow = 1;
  for (const [s, bg, fg] of chips) chip(h, s, bg, fg);
  svg(h, chev(open ? UP : DOWN), "展开");
  return h;
}
function indented(parent, w, pct, color) {
  const r = AL(parent, "进度", "HORIZONTAL", { pad: [0, 0, 0, 20] }); fillW(r);
  bar(r, w, pct, solid(color), 6);
  return r;
}

// 卡 1
const c1 = card(list, "目标卡 · 做出个人 AI 助理", { gap: 8 });
head(c1, G, "做出个人 AI 助理", [["进展顺利", "#DDF5E5", G]], true);
indented(c1, 336, 0.62, G);
const body = AL(c1, "详情", "VERTICAL", { gap: 6, pad: [4, 0, 0, 20] }); fillW(body);
T(body, "复刻 Muse 的单用户版本", 15, GREY, R, { fill: true });
T(body, "最新进展", 13, GREY, MD);
for (const [s, d] of [["· Core 冒烟通过", "10月27日 14:53"], ["· Android 登录与聊天可用", "10月26日 14:53"]]) {
  const row = AL(body, s, "HORIZONTAL", { gap: 8, cross: "CENTER" }); fillW(row);
  const t = T(row, s, 13.5, INK, R); t.layoutGrow = 1;
  T(row, d, 12, GREY, MD);
}
const sug = AL(body, "建议", "VERTICAL", { gap: 2, pad: [10, 12, 10, 12], fill: solid("#E5F0FF"), r: 16 }); fillW(sug);
T(sug, "建议", 13.5, "#0064D4", MD);
T(sug, "先跑通 Android 交互细节", 13.5, INK, R, { fill: true });
T(body, "追踪中的任务", 13, GREY, MD);
T(body, "⏱ 每日 AI agent 简报 · 下次 10月29日 09:30", 13.5, INK, R, { fill: true });
// 子目标：左侧竖线
const sub = AL(body, "子目标", "VERTICAL", { gap: 12, pad: [4, 0, 4, 12] }); fillW(sub);
sub.strokes = [solid("#E3E5E8")]; sub.strokeLeftWeight = 2; sub.strokeTopWeight = 0; sub.strokeRightWeight = 0; sub.strokeBottomWeight = 0; sub.strokeAlign = "INSIDE";
for (const [color, title, chips, pct] of [
  [O, "Android 端交互打磨", [["有风险", "#FFF1DA", O]], 0.4],
  [G, "macOS 菜单栏端", [["已暂停", "#F1F2F4", GREY], ["进展顺利", "#DDF5E5", G]], 0.8],
]) {
  const g = AL(sub, "子目标 · " + title, "VERTICAL", { gap: 8 }); fillW(g);
  head(g, color, title, chips, false, 15);
  indented(g, 278, pct, color);
}
// 卡 2
const c2 = card(list, "目标卡 · 每周运动 3 次", { gap: 8 });
head(c2, RD, "每周运动 3 次", [["落后", "#FDE5E7", RD]], true);
indented(c2, 336, 0.3, RD);
// 定时任务
const sec = AL(list, "定时任务标题", "HORIZONTAL", { pad: [14, 0, 2, 6] }); fillW(sec);
T(sec, "定时任务", 22, INK, MD);
const tk = card(list, "定时任务卡 · 每日 AI agent 简报", { gap: 4 });
T(tk, "每日 AI agent 简报", 16, INK, R, { fill: true });
T(tk, "daily@09:00 · 下次 10月29日 09:30", 13.5, GREY, R, { fill: true });
const st = AL(tk, "最近运行", "HORIZONTAL", { gap: 8, cross: "CENTER", pad: [4, 0, 0, 0] });
chip(st, "成功", "#DDF5E5", G);
T(st, "10月25日 15:53", 13, GREY, R);
finish(root, barInst);
return { frame: root.id, headerCount, children: root.children.map(c => c.name + "@" + Math.round(c.y)) };
