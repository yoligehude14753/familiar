// 干什么：只读探测设置相关节点：各页顶层节点、名字含 设置/settings/抽屉/侧边栏/连接器/设备/权限/通知/外观/应用锁 的帧与区块、text styles、A1 顶栏右上节点
// 怎么跑：sh settings-run.sh settings-probe（不拼 lib.js，不改任何节点）
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const pages = figma.root.children;
for (const p of pages) await p.loadAsync();
const box = n => `${Math.round(n.x)},${Math.round(n.y)} ${Math.round(n.width)}x${Math.round(n.height)}`;
const RE = /设置|settings|抽屉|侧边|drawer|sidebar|连接器|设备|权限|通知|外观|应用锁|默认助手|关于|账号|云主机|模型|app-lock|default-assistant|proactive|notify|permission|device|connector/i;
function dump(n, d, max) {
  const o = { id: n.id, n: n.name.slice(0, 50), t: n.type.slice(0, 4), b: box(n) };
  if (n.type === "TEXT") o.s = n.characters.slice(0, 30);
  if (d < max && "children" in n && n.type !== "INSTANCE") o.k = n.children.slice(0, 40).map(c => dump(c, d + 1, max));
  else if ("children" in n && n.children.length) o.nk = n.children.length;
  return o;
}
const out = { pages: pages.map(p => p.id + " " + p.name) };
for (const p of pages) {
  out["top:" + p.name] = p.children.map(f => `${f.id} ${f.type[0]} ${f.name.slice(0, 28)} @${box(f)}`).slice(0, 150);
  // 顶层或区块内一层里命中的帧
  const hits = [];
  for (const f of p.children) {
    if (RE.test(f.name)) hits.push(dump(f, 0, 0));
    else if ((f.type === "SECTION" || f.type === "FRAME") && "children" in f) for (const c of f.children) if (RE.test(c.name)) hits.push({ parent: f.name.slice(0, 30), ...dump(c, 0, 0) });
  }
  out["hits:" + p.name] = hits.slice(0, 90);
  out["bottom:" + p.name] = Math.max(0, ...p.children.map(n => n.y + n.height));
}
const a1 = await figma.getNodeByIdAsync("45:2");
out.a1 = a1 && { ...dump(a1, 0, 0), top: a1.children.filter(c => c.y < 110).map(c => dump(c, 0, 1)) };
out.styles = (await figma.getLocalTextStylesAsync()).map(s => `${s.id} ${s.name} ${s.fontName.family}/${s.fontName.style} ${s.fontSize}`);
const j = JSON.stringify(out); return j.length > 45000 ? { cut: true, ...JSON.parse(JSON.stringify(out, (k, v) => Array.isArray(v) ? v.slice(0, 60) : v)) } : out;
