// 干什么：OTA“新版本已就绪”小标记：第 0 页 D 组件加两个组件格（侧边 / 顶栏），1 macOS 加 M13（M1 克隆，侧边栏底部挂标记），2 Android 加 A10（A1 克隆，顶栏设置钮左侧挂标记）
// 怎么跑：sh build.sh ota-badge 后把 out/ota-badge.js 整段作为 use_figma code 执行（幂等：先删同名旧节点再建）
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag；M1 20:2（导航 20:6、设置钮 20:54）、A1 45:2（顶部栏 45:5、设置按钮 45:13）、组件格样例 103:249
const ACC = "#0860F0", ACC_SOFT = "#E6F0FF";
const out = {};
const rmByName = (parent, names) => { for (const n of parent.findAll(x => names.includes(x.name))) if (!n.removed) n.remove(); };

// ---------- 0 页：两个组件 ----------
const p0 = figma.root.children.find(p => p.name.startsWith("0 "));
await figma.setCurrentPageAsync(p0);
const sampleCell = await figma.getNodeByIdAsync("103:249");
const cellParent = sampleCell.parent;
rmByName(p0, ["格 · OTA 小标记 / 侧边", "格 · OTA 小标记 / 顶栏", "OTA 小标记 / 侧边", "OTA 小标记 / 顶栏"]);

function makeCell(name, src) {
  const cell = figma.createFrame(); cellParent.appendChild(cell);
  cell.name = "格 · " + name; cell.layoutMode = "VERTICAL"; cell.itemSpacing = 10;
  cell.paddingTop = 24; cell.paddingRight = 24; cell.paddingBottom = 20; cell.paddingLeft = 24;
  cell.fills = JSON.parse(JSON.stringify(sampleCell.fills)); cell.cornerRadius = sampleCell.cornerRadius;
  cell.primaryAxisSizingMode = "AUTO"; cell.counterAxisSizingMode = "AUTO";
  return { cell, label() { T(cell, name, 14, INK, MD); T(cell, src, 12, GREY, R); } };
}
// 侧边：60 宽，点 + 两行短字，整块可点（= 安装）
const side = makeCell("OTA 小标记 / 侧边", "来源：M13 · 新版下载并校验好后常驻，点了直接安装");
const cSide = figma.createComponent(); side.cell.appendChild(cSide);
cSide.name = "OTA 小标记 / 侧边"; cSide.layoutMode = "VERTICAL"; cSide.itemSpacing = 3;
cSide.paddingTop = 7; cSide.paddingBottom = 6; cSide.paddingLeft = 0; cSide.paddingRight = 0;
cSide.primaryAxisAlignItems = "CENTER"; cSide.counterAxisAlignItems = "CENTER";
cSide.fills = [solid(ACC, 0.08)]; cSide.cornerRadius = 12; cSide.cornerSmoothing = 0.6;
cSide.counterAxisSizingMode = "FIXED"; cSide.primaryAxisSizingMode = "AUTO"; cSide.resize(60, 40);
dot(cSide, ACC, 7);
T(cSide, "新版本\n已就绪", 10.5, ACC, MD, { align: "CENTER", lh: 130 });
side.label();
// 顶栏：胶囊，点 + 一行短字
const top = makeCell("OTA 小标记 / 顶栏", "来源：A10 · 设置圆钮左侧，点了调起系统安装确认");
const cTop = figma.createComponent(); top.cell.appendChild(cTop);
cTop.name = "OTA 小标记 / 顶栏"; cTop.layoutMode = "HORIZONTAL"; cTop.itemSpacing = 6;
cTop.paddingTop = 5; cTop.paddingBottom = 5; cTop.paddingLeft = 10; cTop.paddingRight = 10;
cTop.counterAxisAlignItems = "CENTER"; cTop.fills = [solid(ACC_SOFT)]; cTop.cornerRadius = 999;
cTop.primaryAxisSizingMode = "AUTO"; cTop.counterAxisSizingMode = "AUTO";
dot(cTop, ACC, 7);
T(cTop, "新版本已就绪", 11, ACC, MD);
top.label();
out.components = { side: cSide.id, top: cTop.id, sideSize: [cSide.width, cSide.height], topSize: [cTop.width, cTop.height] };

// ---------- 1 macOS：M13 ----------
const p1 = await figma.getNodeByIdAsync("1:2"); await figma.setCurrentPageAsync(p1);
const M13N = "M13 新版本已就绪（侧边栏底部小标记）";
for (const n of p1.children.filter(x => x.name === M13N || x.name === "标签 · " + M13N)) n.remove();
const M1 = await figma.getNodeByIdAsync("20:2");
const rowRight = Math.max(...p1.children.filter(x => x.type === "FRAME" && x.y === 0).map(x => x.x + x.width));
const m13 = M1.clone(); p1.appendChild(m13); m13.name = M13N; m13.x = rowRight + 200; m13.y = 0;
const lab1 = (await figma.getNodeByIdAsync("25:2")).clone(); p1.appendChild(lab1);
for (const f of lab1.getRangeAllFontNames(0, lab1.characters.length)) await figma.loadFontAsync(f); lab1.name = "标签 · " + M13N; lab1.characters = M13N; lab1.x = m13.x; lab1.y = -60;
const nav = m13.findOne(n => n.name === "Navigation - 主导航");
const kBtn = nav.children.find(n => n.name.startsWith("Button - 快速切换"));
const gap = nav.children.find(n => n.name === "Container" && n.layoutMode === "NONE");
const iSide = cSide.createInstance(); nav.insertChild(nav.children.indexOf(kBtn), iSide);
iSide.layoutAlign = "CENTER";
if (gap && gap.layoutGrow !== 1) gap.resize(gap.width, Math.max(1, gap.height - iSide.height - nav.itemSpacing));
out.m13 = { id: m13.id, inst: iSide.id, navH: nav.height, instY: iSide.y };

// ---------- 2 Android：A10 ----------
const p2 = await figma.getNodeByIdAsync("1:3"); await figma.setCurrentPageAsync(p2);
const A10N = "A10 新版本已就绪（顶栏设置钮旁小标记）";
for (const n of p2.children.filter(x => x.name === A10N || x.name === A10N + " 标题")) n.remove();
const A1 = await figma.getNodeByIdAsync("45:2");
const aRight = Math.max(...p2.children.filter(x => x.type === "FRAME" && x.y === 60).map(x => x.x + x.width));
const a10 = A1.clone(); p2.appendChild(a10); a10.name = A10N; a10.x = aRight + 452; a10.y = 60;
const lab2 = (await figma.getNodeByIdAsync("45:172")).clone(); p2.appendChild(lab2);
for (const f of lab2.getRangeAllFontNames(0, lab2.characters.length)) await figma.loadFontAsync(f); lab2.name = A10N + " 标题"; lab2.characters = A10N; lab2.x = a10.x; lab2.y = 0;
const bar10 = a10.findOne(n => n.name === "顶部栏");
const gear = bar10.findOne(n => n.name === "设置按钮");
const iTop = cTop.createInstance(); gear.parent.appendChild(iTop);
iTop.x = gear.x - iTop.width - 8; iTop.y = gear.y + (gear.height - iTop.height) / 2;
out.a10 = { id: a10.id, inst: iTop.id, x: iTop.x, y: iTop.y, gearX: gear.x };
return out;
