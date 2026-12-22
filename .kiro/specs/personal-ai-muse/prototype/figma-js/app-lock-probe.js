// 干什么：app-lock 写入前只读探查：各页顶层节点范围、A1/M1 结构、本地 text styles、可用字体、已有 app-lock 节点
// 怎么跑：整段作为 use_figma code 执行（不拼 lib.js）；只读，不改任何节点
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const out = { pages: [], styles: [], fonts: {}, a1: null, m1: null, appLock: [] };
const box = n => [Math.round(n.x), Math.round(n.y), Math.round(n.width), Math.round(n.height)];
for (const p of figma.root.children) {
  await p.loadAsync();
  const kids = p.children;
  const xs = kids.map(n => n.x + n.width), ys = kids.map(n => n.y + n.height);
  out.pages.push({
    id: p.id, name: p.name, n: kids.length,
    maxX: Math.round(Math.max(0, ...xs)), maxY: Math.round(Math.max(0, ...ys)),
    tops: kids.filter(n => n.type !== "TEXT").slice(0, 90).map(n => `${n.id}|${n.type}|${n.name.slice(0, 40)}|${box(n).join(",")}`),
  });
  for (const n of p.findAll(n => /app-lock|应用锁/.test(n.name))) out.appLock.push(`${p.name}|${n.id}|${n.type}|${n.name.slice(0, 60)}|${n.parent && n.parent.name.slice(0, 30)}`);
}
function tree(n, d) {
  const o = { id: n.id, t: n.type, n: n.name.slice(0, 40), b: box(n) };
  if (n.type === "TEXT") o.s = n.characters.slice(0, 30);
  if (n.layoutMode && n.layoutMode !== "NONE") o.al = n.layoutMode;
  if (d > 0 && "children" in n && n.type !== "INSTANCE") o.c = n.children.slice(0, 14).map(k => tree(k, d - 1));
  return o;
}
const a1 = await figma.getNodeByIdAsync("45:2");
if (a1) out.a1 = { tree: tree(a1, 3), fills: a1.fills.map(f => f.type + (f.color ? JSON.stringify(f.color) : "")) };
const m1 = await figma.getNodeByIdAsync("20:2");
if (m1) out.m1 = { tree: tree(m1, 3), fills: m1.fills.map(f => f.type + (f.color ? JSON.stringify(f.color) : "")) };
for (const s of await figma.getLocalTextStylesAsync()) out.styles.push(`${s.name}|${s.id}|${s.fontName.family}/${s.fontName.style}|${s.fontSize}`);
const av = await figma.listAvailableFontsAsync();
for (const fam of ["PingFang SC", "Noto Sans SC", "Inter"]) out.fonts[fam] = av.filter(f => f.fontName.family === fam).map(f => f.fontName.style).slice(0, 12);
const p0 = figma.root.children.find(p => p.name.startsWith("0 "));
const D = p0 && p0.children.find(n => n.name === "D 组件");
out.cells = D ? D.findAll(n => n.type === "FRAME" && n.name.startsWith("格 · ")).map(n => n.name.slice(4, 40)) : [];
out.comps = [];
for (const p of figma.root.children) for (const c of p.findAll(n => n.type === "COMPONENT" || n.type === "COMPONENT_SET")) if (c.parent.type !== "COMPONENT_SET") out.comps.push(`${p.name.slice(0, 2)}|${c.id}|${c.type}|${c.name.slice(0, 40)}`);
return out;
