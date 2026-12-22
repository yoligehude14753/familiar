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
// 干什么：第 3 页 `3 流程` 画 5 行流程（缩小克隆的 macOS 画面 + 箭头 + 触发标注）
// 怎么跑：sh build.sh flow 生成 out/flow.js，作为 use_figma code 执行（幂等：先删掉第 3 页里名为"流程 …"的行）
// 需要：`1 macOS` 页 M Frame 节点 ID（见 M 表）；lib.js 的字体/颜色辅助
const p3 = figma.root.children.find(p => p.name.startsWith("3 "));
await figma.setCurrentPageAsync(p3);
for (const c of [...p3.children]) if (c.name.startsWith("流程")) c.remove();
const M = { M1: "20:2", M1b: "21:2", M2: "23:2", M3: "22:2", M3b: "27:2", M4: "28:2", M5: "29:2", M6: "30:2", M7: "32:2", M7b: "33:2", M8: "34:2", M9: "35:2", M10: "37:2", M11: "39:2", M12: "40:2" };
const CW = 480, CH = 300, STEP = 640, ROWH = 560;
const ROWS = [
  ["流程 1 · 动态 Discuss → 聊天", [["M4", "动态：单元卡"], ["M1", "新开讨论会话，带该单元上下文"]], ["点“Discuss”"]],
  ["流程 2 · 点子 → 执行 → 产物", [["M6", "点子卡"], ["M3", "聊天里执行，浏览器任务卡"], ["M9", "产物出现新构件"]], ["点“做”", "任务完成"]],
  ["流程 3 · 定时任务", [["M1", "在聊天里让 agent 建定时任务"], ["M7", "目标页追踪区出现该任务"], ["M1", "到点后结果消息出现在主聊天"], ["M7b", "该任务的运行记录"]], ["agent 创建任务", "到点运行", "点“查看运行记录”"]],
  ["流程 4 · 审批", [["M1", "agent 拟好要发出的消息"], ["M2", "审批卡：允许一次 / 更多决策"], ["M1", "发送完成"]], ["对外发送前弹出", "点“允许一次”"]],
  ["流程 5 · 登录与本地模式", [["M11", "口令登录"], ["M1", "主聊天"], ["M12", "主 Core 不可用：已切到本机"]], ["登录成功", "主 Core 断开（恢复后自动切回）"]],
];
const out = [];
for (let r = 0; r < ROWS.length; r++) {
  const [title, steps, triggers] = ROWS[r];
  const row = figma.createFrame(); row.name = title; row.fills = [solid("#FFFFFF")]; row.cornerRadius = 24; row.clipsContent = false;
  row.resize(80 + steps.length * STEP - (STEP - CW) + 80, ROWH - 60);
  p3.appendChild(row); row.x = 0; row.y = r * ROWH;
  const tt = T(row, title, 28, INK, MD, { lh: 120 }); tt.x = 40; tt.y = 28;
  for (let i = 0; i < steps.length; i++) {
    const [key, cap] = steps[i];
    const src = await figma.getNodeByIdAsync(M[key]);
    const k = src.clone(); row.appendChild(k); k.rescale(CW / src.width);
    k.x = 40 + i * STEP; k.y = 100; k.name = key + " · " + cap;
    k.strokes = [solid("#E3E5E8")]; k.strokeWeight = 1;
    const c = T(row, key + "  " + cap, 15, INK, R, { w: CW }); c.x = k.x; c.y = 100 + CH + 14;
    if (i < steps.length - 1) {
      const x0 = k.x + CW + 16, x1 = 40 + (i + 1) * STEP - 16, y = 100 + CH / 2;
      const v = figma.createVector(); v.name = "箭头";
      row.appendChild(v);
      await v.setVectorNetworkAsync({
        vertices: [{ x: 0, y: 0, strokeCap: "NONE" }, { x: x1 - x0, y: 0, strokeCap: "ARROW_EQUILATERAL" }],
        segments: [{ start: 0, end: 1 }], regions: [],
      });
      v.strokes = [solid("#0064D4")]; v.strokeWeight = 2.5; v.x = x0; v.y = y;
      const lab = T(row, triggers[i], 13, "#0064D4", MD, { w: x1 - x0, align: "CENTER" }); lab.x = x0; lab.y = y - 44;
    }
  }
  out.push(row.id);
}
return { page: p3.id, rows: out };
