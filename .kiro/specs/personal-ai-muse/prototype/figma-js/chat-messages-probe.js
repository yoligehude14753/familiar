// 干什么：只读探测 chat-messages 相关节点：三页顶层帧、M1（macOS 聊天）与 A1（Android 聊天）结构、第 0 页组件、text styles、已有 chat-messages/ 节点
// 怎么跑：sh chat-messages-run.sh chat-messages-probe（不拼 lib.js，不改任何节点）
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const pages = figma.root.children;
for (const p of pages) await p.loadAsync();
const P = k => pages.find(p => p.name.startsWith(k + " "));
const p0 = P("0"), p1 = P("1"), p2 = P("2");
const box = n => `${Math.round(n.x)},${Math.round(n.y)} ${Math.round(n.width)}x${Math.round(n.height)}`;
function dump(n, d, max) {
  const o = { id: n.id, n: n.name.slice(0, 40), t: n.type.slice(0, 4), b: box(n) };
  if (n.type === "TEXT") o.s = n.characters.slice(0, 30);
  if (d < max && "children" in n && n.type !== "INSTANCE") o.k = n.children.slice(0, 40).map(c => dump(c, d + 1, max));
  else if ("children" in n && n.children.length) o.nk = n.children.length;
  return o;
}
const top = p => p.children.map(f => `${f.id} ${f.type[0]} ${f.name.slice(0, 40)} @${box(f)}`);
const m1 = await figma.getNodeByIdAsync("20:2"), a1 = await figma.getNodeByIdAsync("45:2");
const named = [p0, p1, p2].flatMap(p => p.findAll(n => n.name.startsWith("chat-messages/")).map(n => `${p.name.slice(0, 8)} ${n.id} ${n.type} ${n.name}`));
const comps = p0.findAll(n => n.type === "COMPONENT" || n.type === "COMPONENT_SET").filter(n => n.parent.type !== "COMPONENT_SET").map(n => `${n.id} ${n.type[10] || "C"} ${n.name.slice(0, 50)} @${box(n)}`);
const styles = (await figma.getLocalTextStylesAsync()).map(s => `${s.id} ${s.name} ${s.fontName.family}/${s.fontName.style} ${s.fontSize}`);
const bottoms = Object.fromEntries([p0, p1, p2].map(p => [p.name, Math.max(0, ...p.children.map(n => n.y + n.height))]));
return {
  pages: pages.map(p => p.id + " " + p.name), p0: top(p0), p1: top(p1).slice(0, 80), p2: top(p2).slice(0, 80),
  m1: m1 && dump(m1, 0, 3), a1: a1 && dump(a1, 0, 3), named, comps, styles, bottoms,
};
