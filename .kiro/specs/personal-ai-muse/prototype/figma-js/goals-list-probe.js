// 干什么：只读探测 goals-list 相关节点：三页顶层帧、目标页（Android/桌面）结构、底栏变体、桌面侧边栏组件、text styles、已有 goals-list/ 节点
// 怎么跑：sh goals-list-run.sh goals-list-probe（不拼 lib.js，不改任何节点）
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const pages = figma.root.children;
for (const p of pages) await p.loadAsync();
const P = k => pages.find(p => p.name.startsWith(k + " "));
const p0 = P("0"), p1 = P("1"), p2 = P("2");
const box = n => `${Math.round(n.x)},${Math.round(n.y)} ${Math.round(n.width)}x${Math.round(n.height)}`;
function dump(n, d, max) {
  const o = { id: n.id, n: n.name.slice(0, 40), t: n.type.slice(0, 4), b: box(n) };
  if (n.type === "TEXT") o.s = n.characters.slice(0, 30);
  if (d < max && "children" in n && n.type !== "INSTANCE") o.k = n.children.slice(0, 30).map(c => dump(c, d + 1, max));
  else if ("children" in n && n.children.length) o.nk = n.children.length;
  return o;
}
const top = p => p.children.filter(f => !/^(ideas-|app-lock|feed-)/.test(f.name)).map(f => `${f.id} ${f.type[0]} ${f.name.slice(0, 40)} @${box(f)}`);
const goalsFrames = [p1, p2].flatMap(p => p.children.filter(n => /目标|Goals|goals/i.test(n.name)).map(n => ({ page: p.name, ...dump(n, 0, 2) })));
const bars = p2.findOne(n => n.type === "COMPONENT_SET" && n.name.startsWith("底栏"));
const nav = p0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面");
const glNamed = [p0, p1, p2].flatMap(p => p.findAll(n => n.name.startsWith("goals-list/")).map(n => `${p.name.slice(0, 8)} ${n.id} ${n.type} ${n.name}`));
const styles = (await figma.getLocalTextStylesAsync()).map(s => `${s.id} ${s.name} ${s.fontName.family}/${s.fontName.style} ${s.fontSize}`);
const bottoms = Object.fromEntries([p1, p2].map(p => [p.name, Math.max(0, ...p.children.map(n => n.y + n.height))]));
return {
  pages: pages.map(p => p.id + " " + p.name), p1: top(p1), p2: top(p2),
  goalsFrames, bars: bars && { id: bars.id, variants: bars.children.map(v => v.id + " " + v.name) },
  nav: nav && { id: nav.id, tabs: nav.findAll(n => n.name.startsWith("选项卡 / ")).map(n => n.name) },
  glNamed, styles, bottoms,
};
