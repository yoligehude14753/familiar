// 干什么：只读探针：底栏组件集 61:62 各变体结构、第 2 页 A 帧顶部 130px 内节点、第 0 页 shell/ 节点与底部位置、本地 text styles 名
// 怎么跑：sh shell-run.sh shell-probe（原样执行，不拼 lib.js，不改任何节点）
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const o = {};
const set = await figma.getNodeByIdAsync("61:62");
o.bar = set ? { name: set.name, w: Math.round(set.width), h: Math.round(set.height), vars: set.children.map(v => ({ id: v.id, name: v.name, w: Math.round(v.width), h: Math.round(v.height), layout: v.layoutMode, kids: v.findAll(() => true).slice(0, 40).map(n => `${n.type}|${n.name}|${Math.round(n.x)},${Math.round(n.y)},${Math.round(n.width)}x${Math.round(n.height)}${n.type === "TEXT" ? "|" + n.characters : ""}`) })).slice(0, 2), varNames: set.children.map(v => v.id + " " + v.name) } : null;
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
o.p2 = p2.children.filter(n => n.type === "FRAME" && /^A\d/.test(n.name)).map(n => `${n.id} ${n.name} @${Math.round(n.x)},${Math.round(n.y)} ${Math.round(n.width)}x${Math.round(n.height)}`);
const a1 = await figma.getNodeByIdAsync("45:2");
o.a1top = a1.children.filter(c => c.y < 130).map(c => `${c.type}|${c.name}|${Math.round(c.x)},${Math.round(c.y)},${Math.round(c.width)}x${Math.round(c.height)}`);
o.p2bottom = Math.round(Math.max(...p2.children.map(n => n.y + n.height)));
o.p2left = Math.round(Math.min(...p2.children.map(n => n.x)));
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
o.p1bottom = Math.round(Math.max(...p1.children.map(n => n.y + n.height)));
const p0 = await figma.getNodeByIdAsync("0:1"); await p0.loadAsync();
o.p0 = p0.children.map(n => `${n.id} ${n.name} @${Math.round(n.x)},${Math.round(n.y)} ${Math.round(n.width)}x${Math.round(n.height)}`);
o.shell = [];
for (const p of [p0, p1, p2]) for (const n of p.children) if (n.name.startsWith("shell/")) o.shell.push(p.name + " " + n.id + " " + n.name);
o.styles = (await figma.getLocalTextStylesAsync()).map(s => s.name).filter(s => s.startsWith("type-"));
o.nav = (await figma.getNodeByIdAsync("121:274"))?.name;
return o;
