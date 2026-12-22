// 干什么：本轮小修：D 组件格内组件改回参与布局（不压标签/不越界）、连接状态条浅蓝、M4 讨论→M1、A1 黑圆白方停止钮、A6 摘要 2 行
// 怎么跑：整段作为 use_figma code 执行（幂等：重复跑结果相同）
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag；节点 ID 来自 out/probe-fixes.json
const rgb = h => { const n = parseInt(h.slice(1), 16); return { r: ((n >> 16) & 255) / 255, g: ((n >> 8) & 255) / 255, b: (n & 255) / 255 }; };
const solid = h => ({ type: "SOLID", color: rgb(h) });
const out = {};

// 1. 第 0 页 D 组件
const p0 = figma.root.children.find(p => p.name.startsWith("0 "));
await figma.setCurrentPageAsync(p0);
const D = await figma.getNodeByIdAsync("85:2");
const fixedCells = [];
for (const cell of D.findAll(n => n.type === "FRAME" && n.name.startsWith("格 · "))) {
  for (const k of cell.children) if (k.layoutPositioning === "ABSOLUTE") { k.layoutPositioning = "AUTO"; fixedCells.push(cell.name.slice(4)); }
  cell.primaryAxisSizingMode = "AUTO"; cell.counterAxisSizingMode = "AUTO";
}
out.cellsFixed = fixedCells;
// 连接状态条：组件底改为 M12 容器底色 #FCFCFC，内层 Status 保留 #0064D4 6%
const bar = await figma.getNodeByIdAsync("88:236");
bar.fills = [solid("#FCFCFC")];
out.bar = bar.fills.map(f => f.type);
// 检查：各格内组件是否越过 D 右边界、是否与本格标签重叠
const Db = D.absoluteBoundingBox; const issues = [];
for (const cell of D.findAll(n => n.type === "FRAME" && n.name.startsWith("格 · "))) {
  const [comp, ...labels] = cell.children; const cb = comp.absoluteBoundingBox;
  if (cb.x + cb.width > Db.x + Db.width) issues.push(cell.name + " 越界");
  for (const l of labels) if (l.absoluteBoundingBox.y < cb.y + cb.height) issues.push(cell.name + " 压标签");
}
out.issues = issues; out.Dsize = [Math.round(D.width), Math.round(D.height)];

// 2. M4 讨论按钮 → M1
const p1 = await figma.getNodeByIdAsync("1:2"); await figma.setCurrentPageAsync(p1);
const discuss = await figma.getNodeByIdAsync("28:156");
await discuss.setReactionsAsync([{ trigger: { type: "ON_CLICK" }, actions: [{ type: "NODE", destinationId: "20:2", navigation: "NAVIGATE", transition: { type: "DISSOLVE", easing: { type: "EASE_OUT" }, duration: 0.2 }, preserveScrollPosition: false }] }]);
out.discuss = discuss.reactions.map(r => r.actions[0].destinationId);

// 3. A1 停止钮：46px 黑圆 + 居中白方块（实现：Icons.Filled.Stop，tint=Muse.bg）
const p2 = await figma.getNodeByIdAsync("1:3"); await figma.setCurrentPageAsync(p2);
const comp = await figma.getNodeByIdAsync("45:42");
let btn = comp.findOne(n => n.name === "停止生成按钮");
if (btn && btn.type !== "FRAME") {
  const old = btn; const idx = comp.children.indexOf(old);
  btn = figma.createFrame(); btn.name = "停止生成按钮";
  comp.insertChild(idx, btn);
  btn.layoutPositioning = old.layoutPositioning;
  btn.resize(old.width, old.height);
  if (old.layoutPositioning === "ABSOLUTE") { btn.x = old.x; btn.y = old.y; }
  old.remove();
}
btn.fills = [solid("#111112")]; btn.cornerRadius = btn.width / 2; btn.clipsContent = false;
btn.layoutMode = "HORIZONTAL"; btn.primaryAxisSizingMode = "FIXED"; btn.counterAxisSizingMode = "FIXED";
btn.primaryAxisAlignItems = "CENTER"; btn.counterAxisAlignItems = "CENTER";
for (const k of [...btn.children]) k.remove();
const sq = figma.createRectangle(); sq.name = "停止图标"; sq.resize(12, 12); sq.cornerRadius = 2; sq.fills = [solid("#FFFFFF")]; btn.appendChild(sq);
const oldIcon = comp.findOne(n => n.name === "停止生成图标"); if (oldIcon) oldIcon.remove();
const bb = btn.absoluteBoundingBox, sb = sq.absoluteBoundingBox, cb2 = comp.absoluteBoundingBox;
out.stop = { btn: [Math.round(bb.x - cb2.x), Math.round(bb.y - cb2.y), Math.round(bb.width)], sqCenterOff: [Math.round(sb.x + 6 - bb.x - bb.width / 2), Math.round(sb.y + 6 - bb.y - bb.height / 2)], inside: bb.x + bb.width <= cb2.x + cb2.width };

// 4. A6 各卡摘要最多 2 行（实现截图右上卡摘要为 2 行）
const A6 = await figma.getNodeByIdAsync("61:201");
const sums = [];
for (const c of A6.children.filter(n => n.name.startsWith("构件卡 · "))) {
  const t = c.children.filter(n => n.type === "TEXT")[1]; // [标题, 摘要, 日期]
  await figma.loadFontAsync(t.fontName);
  t.textAutoResize = "HEIGHT"; t.maxLines = 2; t.textTruncation = "ENDING";
  sums.push(t.characters.slice(0, 12) + " h=" + Math.round(t.height) + " ml=" + t.maxLines);
}
out.a6 = sums;
return out;
