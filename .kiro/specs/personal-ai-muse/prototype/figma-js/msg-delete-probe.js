// 干什么：只读探测长按/右键消息菜单所在帧：找文字为「复制」「回复」「Copy」「Reply」的节点，报它们的父链与所在顶层帧
// 怎么跑：sh chat-messages-run.sh msg-delete-probe（不拼 lib.js，不改任何节点）
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const pages = figma.root.children;
for (const p of pages) await p.loadAsync();
const box = n => `${Math.round(n.x)},${Math.round(n.y)} ${Math.round(n.width)}x${Math.round(n.height)}`;
const want = new Set(["复制", "回复", "Copy", "Reply", "表情", "心情"]);
const hits = [];
for (const p of pages) {
  for (const t of p.findAll(n => n.type === "TEXT" && want.has(n.characters.trim()))) {
    const chain = []; let n = t.parent, topF = null;
    while (n && n.type !== "PAGE") { chain.push(`${n.id}:${n.name.slice(0, 30)}`); if (n.parent && n.parent.type === "PAGE") topF = n; n = n.parent; }
    hits.push({ page: p.name, text: t.characters, id: t.id, top: topF ? `${topF.id} ${topF.name.slice(0, 60)} @${box(topF)}` : null, chain: chain.slice(0, 4) });
  }
}
const named = pages.flatMap(p => p.findAll(n => /长按|右键|菜单|menu|msg-delete/i.test(n.name) && n.parent && n.parent.type === "PAGE").map(n => `${p.name.slice(0, 8)} ${n.id} ${n.name.slice(0, 60)} @${box(n)}`));
const bottoms = Object.fromEntries(pages.map(p => [p.name, Math.max(0, ...p.children.map(n => n.y + n.height))]));
return { hits: hits.slice(0, 60), named, bottoms };
