// 干什么：只读探测本轮小修涉及的节点结构（D 组件三格、M12 状态条、M4 讨论按钮、A1 输入框、A6 摘要）
// 怎么跑：整段作为 use_figma code 执行（不改任何节点），返回 JSON
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const hex = c => "#" + [c.r, c.g, c.b].map(v => Math.round(v * 255).toString(16).padStart(2, "0")).join("");
const fl = n => ("fills" in n && Array.isArray(n.fills)) ? n.fills.filter(f => f.visible !== false).map(f => f.type === "SOLID" ? hex(f.color) + (f.opacity < 1 ? "@" + f.opacity.toFixed(2) : "") : f.type) : [];
function d(n, depth, base) {
  const b = n.absoluteBoundingBox || { x: 0, y: 0, width: 0, height: 0 };
  const o = { id: n.id, n: n.name, t: n.type, x: Math.round(b.x - base.x), y: Math.round(b.y - base.y), w: Math.round(b.width), h: Math.round(b.height) };
  const f = fl(n); if (f.length) o.f = f;
  if (n.type === "TEXT") { o.s = n.characters.slice(0, 40); o.ar = n.textAutoResize; if (n.maxLines) o.ml = n.maxLines; o.fs = n.fontSize; }
  if (n.layoutMode && n.layoutMode !== "NONE") o.lm = n.layoutMode;
  if (n.clipsContent) o.clip = 1;
  if (n.cornerRadius && typeof n.cornerRadius === "number") o.r = n.cornerRadius;
  if (depth > 0 && "children" in n && n.children.length) o.c = n.children.slice(0, 30).map(k => d(k, depth - 1, base));
  return o;
}
const out = {};
const p0 = figma.root.children.find(p => p.name.startsWith("0 "));
await figma.setCurrentPageAsync(p0);
const D = p0.findOne(n => n.name === "D 组件");
out.D = d(D, 0, D.absoluteBoundingBox);
for (const nm of ["斜杠菜单", "审批 / 更多决策菜单", "连接状态条"]) {
  const cell = D.findOne(n => n.name === "格 · " + nm);
  out[nm] = cell ? d(cell, 3, cell.absoluteBoundingBox) : null;
  if (cell) { const row = cell.parent; out[nm].row = { id: row.id, w: Math.round(row.width), wrap: row.layoutWrap }; }
}
const p1 = await figma.getNodeByIdAsync("1:2"); await figma.setCurrentPageAsync(p1);
const M12 = await figma.getNodeByIdAsync("40:2");
const st = M12.findOne(n => n.type === "TEXT" && n.characters.includes("已切到本机"));
let a = st; const chain = []; while (a && a !== M12) { chain.push(d(a, 0, M12.absoluteBoundingBox)); a = a.parent; }
out.M12bar = chain;
const M4 = await figma.getNodeByIdAsync("28:2");
out.M4hits = M4.findAll(n => (n.type === "TEXT" && /讨|论|Discuss|为什么/i.test(n.characters)) || /讨论|discuss|button|按钮/i.test(n.name)).slice(0, 20).map(n => {
  const r = d(n, 1, M4.absoluteBoundingBox); r.p = n.parent.id + " " + n.parent.name + " " + Math.round(n.parent.width) + "x" + Math.round(n.parent.height); r.react = (n.reactions || []).length; return r;
});
// 第一张动态卡底部操作行：找"为什么推给我"所在行的父级
const why = M4.findOne(n => n.type === "TEXT" && n.characters.includes("为什么"));
if (why) { let r = why.parent; for (let i = 0; i < 2 && r.parent !== M4; i++) r = r.parent; out.M4row = d(r, 4, M4.absoluteBoundingBox); }
const p2 = await figma.getNodeByIdAsync("1:3"); await figma.setCurrentPageAsync(p2);
const A1 = await figma.getNodeByIdAsync("45:2");
out.A1low = A1.children.filter(c => c.y > 740).map(c => d(c, 4, A1.absoluteBoundingBox));
const A6 = await figma.getNodeByIdAsync("61:201");
const c2 = A6.findOne(n => n.name.startsWith("构件卡 · 每日"));
out.A6card = c2 ? d(c2, 2, A6.absoluteBoundingBox) : null;
return out;
