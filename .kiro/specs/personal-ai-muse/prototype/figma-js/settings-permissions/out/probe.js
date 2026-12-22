// 干什么：只读探查 settings-permissions 原型要复用的节点（页面顶层边界、M10 外壳、A1 顶部、A2 审批按钮、A7 旧画面、text styles、字体）
// 怎么跑：sh run.sh probe（整段作为 use_figma code 执行，不拼 lib.js，不改文件）
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const hex = c => "#" + [c.r, c.g, c.b].map(v => Math.round(v * 255).toString(16).padStart(2, "0")).join("");
const paints = ps => Array.isArray(ps) ? ps.filter(p => p.visible !== false).map(p => p.type === "SOLID" ? hex(p.color) + (p.opacity !== undefined && p.opacity < 1 ? "@" + p.opacity.toFixed(2) : "") : p.type) : "mixed";
function brief(n) {
  const o = { id: n.id, name: n.name, type: n.type, x: Math.round(n.x), y: Math.round(n.y), w: Math.round(n.width), h: Math.round(n.height) };
  if ("layoutMode" in n && n.layoutMode !== "NONE") { o.layout = n.layoutMode; o.gap = n.itemSpacing; o.pad = [n.paddingTop, n.paddingRight, n.paddingBottom, n.paddingLeft]; }
  if ("fills" in n) o.fills = paints(n.fills);
  if ("cornerRadius" in n && typeof n.cornerRadius === "number" && n.cornerRadius) o.r = n.cornerRadius;
  if (n.type === "TEXT") {
    o.text = n.characters.slice(0, 60);
    o.size = typeof n.fontSize === "number" ? n.fontSize : "mixed";
    o.font = typeof n.fontName === "object" && n.fontName.family ? n.fontName.family + "/" + n.fontName.style : "mixed";
    o.style = typeof n.textStyleId === "string" ? n.textStyleId : "mixed";
  }
  if (n.type === "INSTANCE") o.main = n.mainComponent ? n.mainComponent.name + "#" + n.mainComponent.id : null;
  return o;
}
function tree(n, depth) {
  const o = brief(n);
  if (depth > 0 && "children" in n) o.kids = n.children.slice(0, 40).map(k => tree(k, depth - 1));
  return o;
}
const out = { pages: [] };
for (const p of figma.root.children) {
  await p.loadAsync();
  const kids = p.children;
  out.pages.push({
    id: p.id, name: p.name, n: kids.length,
    maxX: Math.round(Math.max(0, ...kids.map(k => k.x + k.width))),
    maxY: Math.round(Math.max(0, ...kids.map(k => k.y + k.height))),
    top: kids.map(k => [k.id, k.type, k.name.slice(0, 50), Math.round(k.x), Math.round(k.y), Math.round(k.width), Math.round(k.height)]),
  });
}
const [p0, p1, p2] = ["0 ", "1 ", "2 "].map(s => figma.root.children.find(p => p.name.startsWith(s)));
const m10 = p1 && p1.children.find(n => /^M10\s/.test(n.name));
out.m10 = m10 ? tree(m10, 3) : null;
out.m1 = tree(await figma.getNodeByIdAsync("20:2"), 1);
out.labelSample = brief(await figma.getNodeByIdAsync("25:2"));
out.a1 = tree(await figma.getNodeByIdAsync("45:2"), 2);
const a2 = await figma.getNodeByIdAsync("45:47");
out.a2 = tree(a2, 1);
out.a2btns = a2.findAll(n => n.type === "TEXT" && /允许|拒绝/.test(n.characters)).slice(0, 6).map(t => {
  const chain = []; let q = t.parent;
  while (q && q !== a2 && chain.length < 3) { chain.push(brief(q)); q = q.parent; }
  return { text: brief(t), chain };
});
const a7 = await figma.getNodeByIdAsync("58:7");
out.a7 = a7 ? tree(a7, 2) : null;
out.a7title = brief(await figma.getNodeByIdAsync("58:114"));
const D = p0 && p0.children.find(n => n.name === "D 组件");
out.dCells = D ? D.findAll(n => n.type === "FRAME" && n.name.startsWith("格 · ")).map(c => c.id + " " + c.name) : [];
out.dKids = D ? D.children.map(c => brief(c)) : [];
out.textStyles = (await figma.getLocalTextStylesAsync()).map(s => ({ id: s.id, name: s.name, font: s.fontName.family + "/" + s.fontName.style, size: s.fontSize, lh: s.lineHeight }));
out.paintStyles = (await figma.getLocalPaintStylesAsync()).map(s => s.name).slice(0, 60);
out.varCollections = (await figma.variables.getLocalVariableCollectionsAsync()).map(c => ({ name: c.name, n: c.variableIds.length, modes: c.modes.map(m => m.name) }));
const av = await figma.listAvailableFontsAsync();
const fams = ["PingFang SC", "Noto Sans SC", "Inter", "SF Pro", "SF Pro Text", "SF Mono", "Roboto", "Roboto Mono", "JetBrains Mono", "Source Code Pro", "IBM Plex Mono", "Noto Sans Mono", "Menlo", "DM Mono", "Fira Code"];
out.fonts = {};
for (const f of fams) { const st = av.filter(x => x.fontName.family === f).map(x => x.fontName.style); if (st.length) out.fonts[f] = st; }
out.settingsNodes = [];
for (const p of [p0, p1, p2]) for (const k of p.children) if (/settings|权限|SECTION/i.test(k.name) || k.type === "SECTION") out.settingsNodes.push(p.name + " | " + k.id + " " + k.type + " " + k.name + " @" + Math.round(k.x) + "," + Math.round(k.y));
return out;
