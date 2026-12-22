// 干什么：soul-avatar 写入前只读探查：各页范围与顶层节点、已有 soul-avatar/* 节点、A1/M1 头像所在位置、text styles、字体、组件格
// 怎么跑：sh soul-avatar-run.sh soul-avatar-probe（整段作为 use_figma code 原样执行，不拼 lib）；只读，不改任何节点
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const out = { pages: [], soul: [], avatars: [], styles: [], fonts: {}, cells: [], comps: [] };
const box = n => [Math.round(n.x), Math.round(n.y), Math.round(n.width), Math.round(n.height)];
const rel = (n, f) => { const a = n.absoluteBoundingBox, b = f.absoluteBoundingBox; return a && b ? [Math.round(a.x - b.x), Math.round(a.y - b.y), Math.round(a.width), Math.round(a.height)] : null; };
for (const p of figma.root.children) {
  await p.loadAsync();
  const kids = p.children;
  out.pages.push({
    id: p.id, name: p.name, n: kids.length,
    minY: Math.round(Math.min(0, ...kids.map(n => n.y))),
    maxX: Math.round(Math.max(0, ...kids.map(n => n.x + n.width))),
    maxY: Math.round(Math.max(0, ...kids.map(n => n.y + n.height))),
    tops: kids.filter(n => n.type !== "TEXT").map(n => `${n.id}|${n.type}|${n.name.slice(0, 36)}|${box(n).join(",")}`),
  });
  for (const n of p.findAll(n => /^soul-avatar|soul|形象/i.test(n.name))) out.soul.push(`${p.name.slice(0, 4)}|${n.id}|${n.type}|${n.name.slice(0, 50)}|parent=${n.parent && n.parent.name.slice(0, 30)}|${box(n).join(",")}`);
  // 现有头像：名字里带 头像 / Avatar / 表情 / 标识 的节点，记录所在顶层 frame 和相对位置
  if (/^[12] /.test(p.name)) for (const f of kids.filter(n => n.type === "FRAME" && /^[AM]\d/.test(n.name))) {
    for (const n of f.findAll(n => /头像|avatar|Avatar|表情|标识|名字|who|chat-head|顶部栏|Header|header/.test(n.name)).slice(0, 8))
      out.avatars.push(`${p.name.slice(0, 1)}|${f.name.slice(0, 14)}|${n.id}|${n.type}|${n.name.slice(0, 30)}|${(rel(n, f) || []).join(",")}`);
  }
}
for (const s of await figma.getLocalTextStylesAsync()) out.styles.push(`${s.name}|${s.id}|${s.fontName.family}/${s.fontName.style}|${s.fontSize}`);
const av = await figma.listAvailableFontsAsync();
for (const fam of ["PingFang SC", "Noto Sans SC", "Inter", "Apple Color Emoji", "Noto Color Emoji"]) out.fonts[fam] = av.filter(f => f.fontName.family === fam).map(f => f.fontName.style).slice(0, 10);
const p0 = figma.root.children.find(p => p.name.startsWith("0 "));
const D = p0 && p0.children.find(n => n.name === "D 组件");
if (D) out.cells = D.findAll(n => n.type === "FRAME" && n.name.startsWith("格 · ")).map(n => `${n.id}|${n.name.slice(4, 40)}|${box(n).join(",")}|parent=${n.parent.name.slice(0, 20)}`);
for (const p of figma.root.children) for (const c of p.findAll(n => n.type === "COMPONENT" || n.type === "COMPONENT_SET")) if (c.parent.type !== "COMPONENT_SET") out.comps.push(`${p.name.slice(0, 2)}|${c.id}|${c.type}|${c.name.slice(0, 40)}`);
// A1 顶部栏与 M1 聊天头的结构（深 3 层）
function tree(n, d) {
  const o = { id: n.id, t: n.type, n: n.name.slice(0, 30), b: box(n) };
  if (n.type === "TEXT") o.s = n.characters.slice(0, 24);
  if (n.layoutMode && n.layoutMode !== "NONE") o.al = n.layoutMode;
  if (d > 0 && "children" in n && n.type !== "INSTANCE") o.c = n.children.slice(0, 12).map(k => tree(k, d - 1));
  return o;
}
const a1top = await figma.getNodeByIdAsync("45:5");
if (a1top) out.a1top = tree(a1top, 3);
const m1 = await figma.getNodeByIdAsync("20:2");
if (m1) { const h = m1.findAll(n => /头|head|Header|who/.test(n.name)).slice(0, 3); out.m1head = h.map(n => ({ rel: rel(n, m1), t: tree(n, 3) })); }
return out;
