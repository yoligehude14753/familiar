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
// 干什么：OTA“新版本已就绪”小标记：第 0 页 D 组件加两个组件格（侧边 / 顶栏），1 macOS 加 M13（M1 克隆，侧边栏底部挂标记），2 Android 加 A10（A1 克隆，顶栏设置钮左侧挂标记）
// 怎么跑：sh build.sh ota-badge 后把 out/ota-badge.js 整段作为 use_figma code 执行（幂等：先删同名旧节点再建）
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag；M1 20:2（导航 20:6、设置钮 20:54）、A1 45:2（顶部栏 45:5、设置按钮 45:13）、组件格样例 103:249
const ACC = "#0860F0", ACC_SOFT = "#E6F0FF";
const out = {};
const rmByName = (parent, names) => { for (const n of parent.findAll(x => names.includes(x.name))) if (!n.removed) n.remove(); };

// ---------- 0 页：两个组件 ----------
const p0 = figma.root.children.find(p => p.name.startsWith("0 "));
await figma.setCurrentPageAsync(p0);
const sampleCell = await figma.getNodeByIdAsync("103:249");
const cellParent = sampleCell.parent;
rmByName(p0, ["格 · OTA 小标记 / 侧边", "格 · OTA 小标记 / 顶栏", "OTA 小标记 / 侧边", "OTA 小标记 / 顶栏"]);

function makeCell(name, src) {
  const cell = figma.createFrame(); cellParent.appendChild(cell);
  cell.name = "格 · " + name; cell.layoutMode = "VERTICAL"; cell.itemSpacing = 10;
  cell.paddingTop = 24; cell.paddingRight = 24; cell.paddingBottom = 20; cell.paddingLeft = 24;
  cell.fills = JSON.parse(JSON.stringify(sampleCell.fills)); cell.cornerRadius = sampleCell.cornerRadius;
  cell.primaryAxisSizingMode = "AUTO"; cell.counterAxisSizingMode = "AUTO";
  return { cell, label() { T(cell, name, 14, INK, MD); T(cell, src, 12, GREY, R); } };
}
// 侧边：60 宽，点 + 两行短字，整块可点（= 安装）
const side = makeCell("OTA 小标记 / 侧边", "来源：M13 · 新版下载并校验好后常驻，点了直接安装");
const cSide = figma.createComponent(); side.cell.appendChild(cSide);
cSide.name = "OTA 小标记 / 侧边"; cSide.layoutMode = "VERTICAL"; cSide.itemSpacing = 3;
cSide.paddingTop = 7; cSide.paddingBottom = 6; cSide.paddingLeft = 0; cSide.paddingRight = 0;
cSide.primaryAxisAlignItems = "CENTER"; cSide.counterAxisAlignItems = "CENTER";
cSide.fills = [solid(ACC, 0.08)]; cSide.cornerRadius = 12; cSide.cornerSmoothing = 0.6;
cSide.counterAxisSizingMode = "FIXED"; cSide.primaryAxisSizingMode = "AUTO"; cSide.resize(60, 40);
dot(cSide, ACC, 7);
T(cSide, "新版本\n已就绪", 10.5, ACC, MD, { align: "CENTER", lh: 130 });
side.label();
// 顶栏：胶囊，点 + 一行短字
const top = makeCell("OTA 小标记 / 顶栏", "来源：A10 · 设置圆钮左侧，点了调起系统安装确认");
const cTop = figma.createComponent(); top.cell.appendChild(cTop);
cTop.name = "OTA 小标记 / 顶栏"; cTop.layoutMode = "HORIZONTAL"; cTop.itemSpacing = 6;
cTop.paddingTop = 5; cTop.paddingBottom = 5; cTop.paddingLeft = 10; cTop.paddingRight = 10;
cTop.counterAxisAlignItems = "CENTER"; cTop.fills = [solid(ACC_SOFT)]; cTop.cornerRadius = 999;
cTop.primaryAxisSizingMode = "AUTO"; cTop.counterAxisSizingMode = "AUTO";
dot(cTop, ACC, 7);
T(cTop, "新版本已就绪", 11, ACC, MD);
top.label();
out.components = { side: cSide.id, top: cTop.id, sideSize: [cSide.width, cSide.height], topSize: [cTop.width, cTop.height] };

// ---------- 1 macOS：M13 ----------
const p1 = await figma.getNodeByIdAsync("1:2"); await figma.setCurrentPageAsync(p1);
const M13N = "M13 新版本已就绪（侧边栏底部小标记）";
for (const n of p1.children.filter(x => x.name === M13N || x.name === "标签 · " + M13N)) n.remove();
const M1 = await figma.getNodeByIdAsync("20:2");
const rowRight = Math.max(...p1.children.filter(x => x.type === "FRAME" && x.y === 0).map(x => x.x + x.width));
const m13 = M1.clone(); p1.appendChild(m13); m13.name = M13N; m13.x = rowRight + 200; m13.y = 0;
const lab1 = (await figma.getNodeByIdAsync("25:2")).clone(); p1.appendChild(lab1);
for (const f of lab1.getRangeAllFontNames(0, lab1.characters.length)) await figma.loadFontAsync(f); lab1.name = "标签 · " + M13N; lab1.characters = M13N; lab1.x = m13.x; lab1.y = -60;
const nav = m13.findOne(n => n.name === "Navigation - 主导航");
const kBtn = nav.children.find(n => n.name.startsWith("Button - 快速切换"));
const gap = nav.children.find(n => n.name === "Container" && n.layoutMode === "NONE");
const iSide = cSide.createInstance(); nav.insertChild(nav.children.indexOf(kBtn), iSide);
iSide.layoutAlign = "CENTER";
if (gap && gap.layoutGrow !== 1) gap.resize(gap.width, Math.max(1, gap.height - iSide.height - nav.itemSpacing));
out.m13 = { id: m13.id, inst: iSide.id, navH: nav.height, instY: iSide.y };

// ---------- 2 Android：A10 ----------
const p2 = await figma.getNodeByIdAsync("1:3"); await figma.setCurrentPageAsync(p2);
const A10N = "A10 新版本已就绪（顶栏设置钮旁小标记）";
for (const n of p2.children.filter(x => x.name === A10N || x.name === A10N + " 标题")) n.remove();
const A1 = await figma.getNodeByIdAsync("45:2");
const aRight = Math.max(...p2.children.filter(x => x.type === "FRAME" && x.y === 60).map(x => x.x + x.width));
const a10 = A1.clone(); p2.appendChild(a10); a10.name = A10N; a10.x = aRight + 452; a10.y = 60;
const lab2 = (await figma.getNodeByIdAsync("45:172")).clone(); p2.appendChild(lab2);
for (const f of lab2.getRangeAllFontNames(0, lab2.characters.length)) await figma.loadFontAsync(f); lab2.name = A10N + " 标题"; lab2.characters = A10N; lab2.x = a10.x; lab2.y = 0;
const bar10 = a10.findOne(n => n.name === "顶部栏");
const gear = bar10.findOne(n => n.name === "设置按钮");
const iTop = cTop.createInstance(); gear.parent.appendChild(iTop);
iTop.x = gear.x - iTop.width - 8; iTop.y = gear.y + (gear.height - iTop.height) / 2;
out.a10 = { id: a10.id, inst: iTop.id, x: iTop.x, y: iTop.y, gearX: gear.x };
return out;
