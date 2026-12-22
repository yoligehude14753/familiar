// 干什么：只读列出各页顶层 goals-list/ frame（id、名字、位置尺寸），用来核对原型是否还在；返回体小，避开 48KB 上限
// 怎么跑：sh goals-list-run.sh goals-list-frames-probe（不拼 lib.js，不改任何节点）
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const out = [];
for (const p of figma.root.children) {
  await p.loadAsync();
  for (const n of p.children) if (n.name.startsWith("goals-list/")) out.push(`${p.name.slice(0, 10)} ${n.id} ${n.name} ${Math.round(n.width)}x${Math.round(n.height)}`);
}
return { count: out.length, frames: out };
