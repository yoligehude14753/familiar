// 干什么：只读细看 A1b 侧边抽屉、A1 顶栏、C1 设置首页、C26 权限页、M13、桌面侧边栏组件的结构（给设置页脚本定位用）
// 怎么跑：sh settings-run.sh settings-probe2-probe
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const box = n => `${Math.round(n.x)},${Math.round(n.y)} ${Math.round(n.width)}x${Math.round(n.height)}`;
function dump(n, d, max) {
  const o = { id: n.id, n: n.name.slice(0, 26), t: n.type.slice(0, 4), b: box(n) };
  if (n.type === "TEXT") { o.s = n.characters.slice(0, 24); o.fs = n.fontSize; }
  if (n.type === "INSTANCE") o.c = n.mainComponent && n.mainComponent.name.slice(0, 30);
  if ("fills" in n && Array.isArray(n.fills) && n.fills[0] && n.fills[0].color) { const c = n.fills[0].color; o.f = "#" + [c.r, c.g, c.b].map(v => Math.round(v * 255).toString(16).padStart(2, "0")).join(""); }
  if ("cornerRadius" in n && n.cornerRadius) o.r = n.cornerRadius;
  if (d < max && "children" in n && n.type !== "INSTANCE") o.k = n.children.slice(0, 24).map(c => dump(c, d + 1, max));
  else if ("children" in n && n.children.length) o.nk = n.children.length;
  return o;
}
const out = {};
for (const [k, id, depth] of [["A1b", "121:1265", 3], ["A1top", "45:5", 3], ["C1", "159:30", 3], ["C26", "163:1441", 2], ["M13", "118:257", 2]]) {
  const n = await figma.getNodeByIdAsync(id); out[k] = n ? dump(n, 0, depth) : null;
}
const p0 = figma.root.children[0]; await p0.loadAsync();
const nav = p0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面");
out.nav = nav && dump(nav, 0, 2);
const j = JSON.stringify(out);
return j.length > 44000 ? { cut: j.length, A1b: out.A1b, A1top: out.A1top, nav: out.nav } : out;
