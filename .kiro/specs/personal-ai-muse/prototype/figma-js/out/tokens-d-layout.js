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
// 干什么：第 0 页 `D 组件` 重排：每个组件放进灰底卡格（组件 + 来源标签），按分组成行，不重叠
// 怎么跑：sh build.sh tokens-d-layout 生成 out/tokens-d-layout.js，作为 use_figma code 执行（幂等：每次把组件取出后重建分组与卡格）
// 需要：第 0 页已有 `D 组件` Frame 与其中的组件；lib.js 的字体/颜色/AL 辅助
const p0 = figma.root.children.find(p => p.name.startsWith("0 "));
await figma.setCurrentPageAsync(p0);
const D = p0.children.find(n => n.name === "D 组件");
const GROUPS = [
  ["导航与输入", [["导航栏 / 侧边", "M1"], ["聊天 / 顶部标题", "M1"], ["输入框", "M1"], ["斜杠菜单", "M1b"]]],
  ["聊天消息", [["气泡 / 用户", "M1"], ["气泡 / agent", "M1"], ["工具卡", "M1"], ["链接卡", "M1"]]],
  ["审批与任务", [["审批卡", "M2"], ["审批 / 更多决策菜单", "M2"], ["浏览器任务卡", "M3"]]],
  ["动态与点子", [["动态单元卡", "M4"], ["动态指令弹窗", "M5"], ["点子卡", "M6"]]],
  ["目标与定时任务", [["目标行", "M7 / M8 · 状态=正常推进|有风险|落后"], ["定时任务表行", "M7"], ["运行记录弹窗", "M7b"]]],
  ["产物与状态", [["构件卡", "M9"], ["连接状态条", "M12"], ["登录卡", "M11"]]],
  ["Android", [["Android / 顶部栏", "A1 聊天"], ["Android / 输入框", "A1 聊天"], ["底栏 / 5 tab", "2 Android · 主组件在该页"]]],
];
// 收集组件（不进入组件内部）
const items = {};
(function walk(n) {
  for (const c of n.children || []) {
    if (c.type === "COMPONENT" || c.type === "COMPONENT_SET" || c.type === "INSTANCE") { if (!items[c.name]) items[c.name] = c; }
    else walk(c);
  }
})(D);
const found = Object.keys(items);
// 先把组件挪到页面上暂存，再清空 D
for (const n of Object.values(items)) { p0.appendChild(n); }
for (const c of [...D.children]) c.remove();
D.layoutMode = "VERTICAL"; D.itemSpacing = 40;
D.paddingTop = 40; D.paddingBottom = 60; D.paddingLeft = 40; D.paddingRight = 40;
D.primaryAxisSizingMode = "AUTO"; D.counterAxisSizingMode = "FIXED"; D.resize(1600, D.height);
D.fills = [solid("#FFFFFF")]; D.cornerRadius = 24; D.clipsContent = false;
T(D, "D 组件", 32, INK, MD, { lh: 120 });
// 把组件尺寸撑到其子孙的实际渲染范围（克隆来的节点常有越界子节点）
function fitNode(c) {
  if (c.type === "COMPONENT_SET") { for (const v of c.children) fitNode(v); }
  if (c.type === "INSTANCE" || !("children" in c) || !c.children.length) return;
  if (c.clipsContent) return; // 已手工定好尺寸并裁切的组件不再自动撑开/收缩
  if (c.layoutMode && c.layoutMode !== "NONE") { c.primaryAxisSizingMode = "AUTO"; c.counterAxisSizingMode = "AUTO"; return; }
  const ob = c.absoluteBoundingBox; let x0 = 0, y0 = 0, x1 = c.width, y1 = c.height;
  for (const d of c.findAll(() => true)) {
    const b = d.absoluteRenderBounds || d.absoluteBoundingBox; if (!b || !d.visible) continue;
    x0 = Math.min(x0, b.x - ob.x); y0 = Math.min(y0, b.y - ob.y);
    x1 = Math.max(x1, b.x - ob.x + b.width); y1 = Math.max(y1, b.y - ob.y + b.height);
  }
  if (x0 < 0 || y0 < 0) for (const k of c.children) { k.x -= x0; k.y -= y0; }
  c.resize(Math.ceil(x1 - x0), Math.ceil(y1 - y0));
}
const missing = [];
const fitted = [];
for (const [g, list] of GROUPS) {
  const sec = AL(D, "组 · " + g, "VERTICAL", { gap: 16 }); fillW(sec);
  T(sec, g, 18, GREY, MD);
  const row = AL(sec, "组件行", "HORIZONTAL", { gap: 32 }); fillW(row);
  row.layoutWrap = "WRAP"; row.counterAxisSpacing = 32;
  for (const [name, src] of list) {
    const n = items[name] || Object.values(items).find(x => x.name.startsWith(name));
    if (!n) { missing.push(name); continue; }
    const cell = AL(row, "格 · " + name, "VERTICAL", { gap: 12, pad: [24, 24, 20, 24], fill: solid("#F3F4F5"), r: 20 });
    const w0 = Math.round(n.width), h0 = Math.round(n.height);
    fitNode(n);
    if (Math.round(n.width) !== w0 || Math.round(n.height) !== h0) fitted.push(`${n.name} ${w0}x${h0}→${Math.round(n.width)}x${Math.round(n.height)}`);
    cell.appendChild(n);
    if (n.layoutPositioning === "ABSOLUTE") n.layoutPositioning = "AUTO"; // 组件参与格内布局，不压标签
    n.x = 24; n.y = 24;
    T(cell, name, 13, INK, MD);
    T(cell, "来源：" + src, 12, GREY, R);
    delete items[n.name];
  }
}
const leftover = Object.keys(items);
for (const n of Object.values(items)) { D.appendChild(n); }
D.x = 80; D.y = 2500;
return { found: found.length, missing, leftover, fitted, height: D.height };
