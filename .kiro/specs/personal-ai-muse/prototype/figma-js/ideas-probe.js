// 干什么：只读探测 ideas-cards 相关节点：三页顶层帧、A1/A4/M1/M6 结构、D 组件里「动态与点子」组与可复用组件、text styles、已有 ideas-cards/ 节点
// 怎么跑：整段作为 use_figma code 执行（不拼 lib.js，不改任何节点）
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag
const pages = figma.root.children;
const P = k => pages.find(p => p.name.startsWith(k + " "));
const p0 = P("0"), p1 = P("1"), p2 = P("2");
for (const p of [p0, p1, p2]) await p.loadAsync();
const box = n => `${Math.round(n.x)},${Math.round(n.y)} ${Math.round(n.width)}x${Math.round(n.height)}`;
function dump(n, d, max) {
  const o = { id: n.id, n: n.name.slice(0, 40), t: n.type[0] + n.type.slice(1, 4).toLowerCase(), b: box(n) };
  if (n.type === "TEXT") o.s = n.characters.slice(0, 30);
  if (n.layoutMode && n.layoutMode !== "NONE") o.al = n.layoutMode[0] + (n.itemSpacing || 0) + (n.layoutGrids ? "" : "");
  if (n.layoutMode === "GRID") o.grid = true;
  if (d < max && "children" in n && n.type !== "INSTANCE") o.k = n.children.slice(0, 24).map(c => dump(c, d + 1, max));
  else if ("children" in n && n.children.length) o.nk = n.children.length;
  return o;
}
const top = p => p.children.map(f => `${f.id} ${f.type[0]} ${f.name.slice(0, 36)} @${box(f)}`);
const frameOf = (p, re) => p.children.find(n => n.type === "FRAME" && re.test(n.name));
const a1 = await figma.getNodeByIdAsync("45:2");
const a4 = frameOf(p2, /^A4\s/), m6 = frameOf(p1, /^M6\s/), m1 = frameOf(p1, /^M1\s/);
const D = p0.children.find(n => n.name === "D 组件");
const grp = D && D.findOne(n => n.type === "FRAME" && n.name === "组 · 动态与点子");
const want = ["点子卡", "聊天 / 顶部标题", "输入框", "气泡 / agent", "气泡 / 用户", "导航 / 侧边栏 · 桌面", "Android / 顶部栏", "Android / 输入框", "链接卡"];
const comps = {};
for (const n of p0.findAll(n => (n.type === "COMPONENT" || n.type === "COMPONENT_SET") && want.some(w => n.name.startsWith(w)))) {
  const info = { id: n.id, t: n.type, b: box(n), parent: n.parent.name.slice(0, 30) };
  if (n.type === "COMPONENT") {
    const ins = await n.getInstancesAsync();
    info.inst = ins.slice(0, 12).map(i => { let f = i; while (f.parent && f.parent.type !== "PAGE") f = f.parent; return f.name.slice(0, 24) + "#" + f.id; });
    info.nInst = ins.length;
  }
  if (n.name.startsWith("点子卡")) info.tree = dump(n, 0, 2);
  comps[n.name] = info;
}
const bars = p2.findOne(n => n.type === "COMPONENT_SET" && n.name === "底栏 / 5 tab");
const ideaNamed = [p0, p1, p2].flatMap(p => p.findAll(n => n.name.startsWith("ideas-cards/")).map(n => `${p.name.slice(0, 8)} ${n.id} ${n.type} ${n.name}`));
const styles = (await figma.getLocalTextStylesAsync()).map(s => `${s.id} ${s.name} ${s.fontName.family}/${s.fontName.style} ${s.fontSize}`);
const fonts = (await figma.listAvailableFontsAsync()).filter(f => /PingFang|Noto Sans SC|Inter|Emoji/.test(f.fontName.family)).map(f => f.fontName.family + "/" + f.fontName.style);
const typ = p0.children.find(n => n.name === "D 字号层级");
return {
  pages: pages.map(p => p.id + " " + p.name),
  p1: top(p1), p2: top(p2), p0: top(p0),
  a1: dump(a1, 0, 1), a4: a4 && dump(a4, 0, 2), m1: m1 && dump(m1, 0, 3), m6: m6 && dump(m6, 0, 3),
  grp: grp && dump(grp, 0, 3), D: D && box(D), typ: typ && box(typ),
  comps, bars: bars && { id: bars.id, variants: bars.children.map(v => v.id + " " + v.name) },
  ideaNamed, styles, fonts: [...new Set(fonts)],
  shots: Object.fromEntries([[a4 && a4.id, "probe-a4.png"], [m6 && m6.id, "probe-m6.png"], [m1 && m1.id, "probe-m1.png"], [grp && grp.id, "probe-grp.png"]].filter(x => x[0])),
};
