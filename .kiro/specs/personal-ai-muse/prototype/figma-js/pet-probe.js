// 干什么：只读探测：页面列表、Android A1 聊天帧（45:2）的顶栏结构、可用字体、文件里已有的 pet/ 节点
// 怎么跑：sh pet-run.sh pet-probe（不改任何节点）
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const pages = figma.root.children;
const out = { pages: pages.map(p => p.id + " " + p.name) };
const box = n => `${Math.round(n.x)},${Math.round(n.y)} ${Math.round(n.width)}x${Math.round(n.height)}`;
function dump(n, d, max) {
  const o = { id: n.id, n: n.name.slice(0, 40), t: n.type.slice(0, 4), b: box(n) };
  if (n.type === "TEXT") o.s = n.characters.slice(0, 30);
  if (d < max && "children" in n) o.k = n.children.slice(0, 20).map(c => dump(c, d + 1, max));
  return o;
}
const a1 = await figma.getNodeByIdAsync("45:2");
out.a1 = a1 ? dump(a1, 0, 3) : null;
for (const p of pages) { await p.loadAsync(); }
out.petNodes = pages.flatMap(p => p.findAll(n => n.name.startsWith("pet/")).map(n => p.name + " " + n.id + " " + n.name)).slice(0, 30);
out.bottoms = Object.fromEntries(pages.map(p => [p.name, Math.round(Math.max(0, ...p.children.map(n => n.y + n.height)))]));
const fonts = await figma.listAvailableFontsAsync();
out.fonts = [...new Set(fonts.map(f => f.fontName.family))].filter(f => /Noto|PingFang|Inter|SF/.test(f)).slice(0, 20);
return out;
