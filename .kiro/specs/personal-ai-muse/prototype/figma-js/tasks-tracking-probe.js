// 干什么：只读探测 tasks-tracking 原型要复用的东西：各页顶层帧位置、导航/顶栏/底栏/输入框组件结构、text styles、M1/A1 结构
// 怎么跑：整段作为 use_figma code 执行（不拼 lib.js，不改任何节点），返回 JSON
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const bb = n => { const b = n.absoluteBoundingBox || { x: n.x || 0, y: n.y || 0, width: n.width || 0, height: n.height || 0 }; return [Math.round(b.x), Math.round(b.y), Math.round(b.width), Math.round(b.height)]; };
const hex = c => "#" + [c.r, c.g, c.b].map(v => Math.round(v * 255).toString(16).padStart(2, "0")).join("");
const fl = n => ("fills" in n && Array.isArray(n.fills)) ? n.fills.filter(f => f.visible !== false).map(f => f.type === "SOLID" ? hex(f.color) + (f.opacity < 1 ? "@" + f.opacity.toFixed(2) : "") : f.type).join(",") : "";
const brief = n => `${n.id}|${n.type}|${n.name}|${bb(n).join(",")}`;
const out = { pages: [], comps: {}, styles: [] };
for (const p of figma.root.children) {
  await p.loadAsync();
  const top = p.children.map(n => `${n.id}|${n.name.slice(0, 28)}|${[Math.round(n.x), Math.round(n.y), Math.round(n.width), Math.round(n.height)].join(",")}`);
  const big = /^[12] /.test(p.name);
  out.pages.push({ id: p.id, name: p.name, n: p.children.length, top: big ? top.slice(0, 70) : top.slice(0, 12) });
}
const p0 = figma.root.children.find(p => p.name.startsWith("0 "));
const p1 = figma.root.children.find(p => p.name.startsWith("1 "));
const p2 = figma.root.children.find(p => p.name.startsWith("2 "));
const WANT = ["导航 / 侧边栏 · 桌面", "导航 / 抽屉 · Android", "Android / 顶部栏", "Android / 输入框", "底栏 / 5 tab", "输入框", "聊天 / 顶部标题", "气泡 / 用户", "气泡 / agent", "目标行", "定时任务表行", "运行记录弹窗"];
for (const p of [p0, p1, p2]) {
  for (const c of p.findAllWithCriteria({ types: ["COMPONENT", "COMPONENT_SET"] })) {
    if (!WANT.includes(c.name) || out.comps[c.name]) continue;
    const o = { id: c.id, type: c.type, page: p.name.slice(0, 12), box: bb(c), fill: fl(c) };
    if (c.type === "COMPONENT_SET") o.variants = c.children.map(v => v.id + "|" + v.name);
    const base = c.type === "COMPONENT_SET" ? c.defaultVariant : c;
    o.kids = base.children.slice(0, 8).map(k => brief(k) + "|" + fl(k));
    o.texts = base.findAll(n => n.type === "TEXT").slice(0, 12).map(t => `${t.id}|${t.characters.slice(0, 24)}|${t.fontName && t.fontName.family}|${t.fontSize}`);
    out.comps[c.name] = o;
  }
}
for (const s of await figma.getLocalTextStylesAsync()) out.styles.push(`${s.id}|${s.name}|${s.fontName.family} ${s.fontName.style}|${s.fontSize}`);
const M1 = p1.children.find(n => /^M1\s/.test(n.name));
if (M1) out.M1 = { id: M1.id, name: M1.name, box: bb(M1), fill: fl(M1), kids: M1.children.slice(0, 6).map(k => brief(k) + "|" + fl(k) + "|" + ("children" in k ? k.children.slice(0, 5).map(g => brief(g) + "|" + fl(g)).join(" ; ") : "")) };
const A1 = p2.children.find(n => /^A1\s/.test(n.name));
if (A1) out.A1 = { id: A1.id, name: A1.name, box: bb(A1), fill: fl(A1), kids: A1.children.slice(0, 20).map(k => brief(k) + "|" + fl(k)) };
const hits = [];
for (const p of [p1, p2]) for (const n of p.findAll(n => /tasks-tracking|goals-list|定时任务/.test(n.name)).slice(0, 20)) hits.push(p.name.slice(0, 8) + "|" + brief(n));
out.hits = hits;
return out;
