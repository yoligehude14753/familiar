// 干什么：导航照 Muse 改：桌面「导航 / 侧边栏」组件替换 M 帧左侧 76 图标栏；Android「导航 / 抽屉」组件 + A1b 抽屉画面（底栏 5 tab 保留，归 shell）
// 怎么跑：sh build.sh nav 生成 out/nav.js，作为 use_figma code 执行（幂等：组件按名字原地重建，A1b 先删再建，已替换的帧只重设选中态；底栏实例缺了会补回）
// 需要：lib.js；本地 text styles type-*（type-styles.js）；第 0 页 `D 组件` 里的导航格；M13 / A10（OTA 页）不动
const SIDEW = 256, DRW = 320;
const styles = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); styles[s.name] = s.id; }
async function ts(t, name) { if (styles[name]) await t.setTextStyleIdAsync(styles[name]); return t; }
const PATH = {
  chat: "M4 12a8 8 0 1 1 3.4 6.5L4 20l1.1-3.6A8 8 0 0 1 4 12Z", feed: "M4 5h16M4 12h16M4 19h10",
  idea: "M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.4 1 1.1 1 1.9V16h5v-.2c0-.8.4-1.5 1-1.9A6 6 0 0 0 12 3Z",
  goal: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Zm0-4a5 5 0 1 0 0-10 5 5 0 0 0 0 10Zm0-4a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z",
  artifact: "M7 3h10l4 4v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7l4-4Zm-4 4h18M9 11h6",
  settings: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Zm7.4-3a7.4 7.4 0 0 0-.1-1.3l2-1.6-2-3.4-2.4 1a7.5 7.5 0 0 0-2.2-1.3L14.3 3h-4l-.4 2.4a7.5 7.5 0 0 0-2.2 1.3l-2.4-1-2 3.4 2 1.6a7.4 7.4 0 0 0 0 2.6l-2 1.6 2 3.4 2.4-1c.7.6 1.4 1 2.2 1.3l.4 2.4h4l.4-2.4c.8-.3 1.5-.7 2.2-1.3l2.4 1 2-3.4-2-1.6c.1-.4.1-.9.1-1.3Z",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14Zm9 2-4-4", archive: "M4 5h16v4H4zM5 9v10h14V9M10 13h4",
  compose: "M12 20h8M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5Z",
};
function icon(parent, k, size, color = INK) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${PATH[k]}"/></svg>`, "图标/" + k);
}
const TABS = [["主要聊天", "chat"], ["动态", "feed"], ["点子", "idea"], ["目标", "goal"], ["产物", "artifact"]];
const SIDES = [["周末露营装备清单", true], ["整理 10 月账单", true], ["比较两款降噪耳机", false], ["给妈妈挑生日礼物", false]];
const SEL = solid("#000000", 0.06);
// 组件：按名字找到就清空重建（实例保持绑定）
function comp(p, name) {
  const c = p.findOne(n => n.type === "COMPONENT" && n.name === name) || figma.createComponent();
  for (const k of [...c.children]) k.remove();
  c.name = name; return c;
}
function rowH(r, h) { r.layoutSizingVertical = "FIXED"; r.resize(r.width, h); r.layoutSizingHorizontal = "FILL"; return r; }
function setup(f, w, h, fill, pad) {
  f.layoutMode = "VERTICAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(w, h);
  [f.paddingTop, f.paddingRight, f.paddingBottom, f.paddingLeft] = pad; f.itemSpacing = 0; f.fills = [fill]; f.clipsContent = true;
}
// 侧边栏 / 抽屉的共同结构；m = 尺寸参数（桌面 / Android）
async function build(root, m) {
  const brand = AL(root, "产品名", "HORIZONTAL", { pad: [m.top, 8, 12, 8] }); fillW(brand);
  await ts(T(brand, "Puse", 22), "type-page-title");
  const tabsHead = AL(root, "选项卡标题", "VERTICAL", { gap: 2, pad: [8, 8, 8, 8] }); fillW(tabsHead);
  await ts(T(tabsHead, "选项卡", 13, "#5B5E62"), "type-section");
  await ts(T(tabsHead, "你可以长按来重新排序", 12, "#7A7C80"), "type-caption");
  const list = AL(root, "选项卡列表", "VERTICAL", { gap: 2 }); fillW(list);
  for (const [label, k] of TABS) {
    const r = AL(list, "选项卡 / " + label, "HORIZONTAL", { gap: 12, pad: [0, 10, 0, 10], cross: "CENTER", r: 12, fill: label === "主要聊天" ? SEL : null });
    fillW(r); rowH(r, m.row);
    icon(r, k, m.icon); await ts(T(r, label, 14), "type-body");
  }
  const dw = AL(root, "分隔线", "VERTICAL", { pad: [12, 8, 8, 8] }); fillW(dw);
  const div = figma.createRectangle(); div.name = "线"; div.resize(10, 1); div.fills = [solid("#000000", 0.1)]; dw.appendChild(div); fillW(div);
  const sh = AL(root, "旁聊标题", "HORIZONTAL", { pad: [4, 4, 4, 8], cross: "CENTER" }); fillW(sh);
  await ts(T(sh, "旁聊", 13, "#5B5E62"), "type-section"); spacer(sh);
  const ab = box(sh, "归档按钮", 32, 32, null, 16); icon(ab, "archive", 18, "#5B5E62");
  const sl = AL(root, "旁聊列表", "VERTICAL", { gap: 2 }); fillW(sl);
  for (const [title, unread] of SIDES) {
    const r = AL(sl, "旁聊 / " + title, "HORIZONTAL", { gap: 8, pad: [0, 10, 0, 10], cross: "CENTER", r: 12 }); fillW(r);
    rowH(r, m.side);
    const t = T(r, title, 14, INK, R, { fill: true, maxLines: 1 }); await ts(t, "type-body");
    if (unread) { const d = dot(r, m.accent, 8); d.name = "未读蓝点"; }
  }
  spacer(root, "V");
  const bottom = AL(root, "底部操作", "HORIZONTAL", { gap: 8, pad: [8, 0, m.bottom, 0], cross: "CENTER" }); fillW(bottom);
  const set = box(bottom, "设置按钮", m.btn, m.btn, m.btnFill, m.btn / 2); if (m.btnStroke) { set.strokes = [solid(m.btnStroke)]; set.strokeWeight = 1; }
  icon(set, "settings", m.icon, INK);
  const pill = AL(bottom, "搜索胶囊", "HORIZONTAL", { gap: 8, pad: [0, 14, 0, 12], cross: "CENTER", r: m.btn / 2, fill: solid("#000000", 0.05) }); fillW(pill);
  rowH(pill, m.btn);
  icon(pill, "search", 18, "#5B5E62"); await ts(T(pill, "搜索", 14, "#5B5E62"), "type-body");
  const nb = box(bottom, "新建旁聊按钮", m.btn, m.btn, m.btnFill, m.btn / 2); if (m.btnStroke) { nb.strokes = [solid(m.btnStroke)]; nb.strokeWeight = 1; }
  icon(nb, "compose", m.icon, INK);
}
function select(inst, label) {
  for (const n of inst.findAll(n => n.name.startsWith("选项卡 / ") || n.name === "设置按钮")) {
    if (n.name === "设置按钮") { if (inst.name.includes("侧边栏")) n.fills = label === "设置" ? [SEL] : []; continue; }
    n.fills = n.name === "选项卡 / " + label ? [SEL] : [];
  }
}
// 第 0 页：建组件；桌面侧栏放进原「导航栏 / 侧边」格，Android 抽屉放进 Android 组的新格（底栏格保持原样）
const p0 = figma.root.children.find(p => p.name.startsWith("0 "));
await figma.setCurrentPageAsync(p0);
const D = p0.children.find(n => n.name === "D 组件");
const cellOf = (...names) => D && D.findOne(n => n.type === "FRAME" && names.some(x => n.name === "格 · " + x));
const SIDE = comp(p0, "导航 / 侧边栏 · 桌面");
setup(SIDE, SIDEW, 900, solid("#F2F2F2"), [0, 12, 0, 12]);
SIDE.strokes = [solid("#000000", 0.1)]; SIDE.strokeAlign = "INSIDE";
SIDE.strokeTopWeight = 0; SIDE.strokeBottomWeight = 0; SIDE.strokeLeftWeight = 0; SIDE.strokeRightWeight = 1;
await build(SIDE, { top: 20, row: 36, icon: 20, side: 32, accent: "#0064D4", btn: 36, btnFill: null, btnStroke: null, bottom: 12 });
const DRAW = comp(p0, "导航 / 抽屉 · Android");
setup(DRAW, DRW, 915, solid("#FFFFFF"), [0, 12, 0, 12]); DRAW.topRightRadius = 24; DRAW.bottomRightRadius = 24;
await build(DRAW, { top: 52, row: 48, icon: 24, side: 44, accent: "#0860F0", btn: 46, btnFill: solid("#FFFFFF"), btnStroke: "#E6E7EA", bottom: 28 });
async function label(cell, name, src) {
  const texts = cell.children.filter(k => k.type === "TEXT");
  if (texts.length < 2) { for (const k of texts) k.remove(); T(cell, name, 13, INK, MD); T(cell, "来源：" + src, 12, GREY, R); return; }
  for (const [i, v] of [[0, name], [1, "来源：" + src]]) { await figma.loadFontAsync(texts[i].fontName); texts[i].characters = v; }
}
function put(cell, c) { for (const k of [...cell.children]) if (k !== c && (k.type === "COMPONENT" || k.type === "INSTANCE")) k.remove(); cell.insertChild(0, c); }
const sideCell = cellOf("导航栏 / 侧边", "导航 / 侧边栏 · 桌面");
if (sideCell) { put(sideCell, SIDE); sideCell.name = "格 · 导航 / 侧边栏 · 桌面"; await label(sideCell, "导航 / 侧边栏 · 桌面", "M1–M12 左侧常驻侧栏（替换 76 图标栏）"); }
else if (D) D.appendChild(SIDE);
const p2 = figma.root.children.find(p => p.name.startsWith("2 "));
await p2.loadAsync();
const bars = p2.findOne(n => n.type === "COMPONENT_SET" && n.name === "底栏 / 5 tab");
const barCell = cellOf("底栏 / 5 tab", "导航 / 抽屉 · Android");   // 旧版脚本曾把抽屉塞进底栏格：改回底栏实例
if (barCell && bars && !barCell.children.some(k => k.type === "INSTANCE" && k.name.startsWith("底栏"))) {
  put(barCell, bars.defaultVariant.createInstance()); barCell.name = "格 · 底栏 / 5 tab"; await label(barCell, "底栏 / 5 tab", "2 Android · 主组件在该页");
}
let drawCell = D && D.findOne(n => n.type === "FRAME" && n.name === "格 · 导航 / 抽屉 · Android" && n !== barCell);
const topCell = cellOf("Android / 顶部栏");
if (!drawCell && topCell) {
  drawCell = AL(topCell.parent, "格 · 导航 / 抽屉 · Android", "VERTICAL", { gap: 12, pad: [24, 24, 20, 24], fill: solid("#F3F4F5"), r: 20 });
}
if (drawCell) { put(drawCell, DRAW); await label(drawCell, "导航 / 抽屉 · Android", "A1b · 左上菜单打开"); } else if (D) D.appendChild(DRAW);
const typ = p0.children.find(n => n.name === "D 字号层级");
if (typ && D) typ.y = Math.max(typ.y, D.y + D.height + 160);

// 第 1 页：M 帧左列换成侧边栏实例（M11 登录无导航，M13 归 OTA 不动）；桌面不再需要聊天顶栏右侧「会话列表与旁聊」按钮
const p1 = figma.root.children.find(p => p.name.startsWith("1 "));
await figma.setCurrentPageAsync(p1);
const TAB_OF = { M3b: "设置", M4: "动态", M5: "动态", M6: "点子", M7: "目标", M7b: "目标", M8: "目标", M9: "产物", M10: "设置", M10b: "设置" };
const mres = [];
for (const f of p1.children.filter(n => n.type === "FRAME" && /^M\d+[a-z]?\s/.test(n.name) && !/^M1[13]\s/.test(n.name))) {
  const key = f.name.split(" ")[0];
  let nav = f.findOne(n => n.name === "Navigation - 主导航" || (n.type === "INSTANCE" && n.name === SIDE.name));
  if (!nav) continue;
  const grid = nav.parent;
  if (nav.type !== "INSTANCE") { const idx = grid.children.indexOf(nav); nav.remove(); nav = SIDE.createInstance(); grid.insertChild(idx, nav); }
  let mode = "grid";
  try { grid.gridColumnSizes = [{ type: "FIXED", value: SIDEW }, { type: "FIXED", value: 1440 - SIDEW }]; try { nav.gridColumnAnchorIndex = 0; nav.gridRowAnchorIndex = 0; } catch (e) {} nav.layoutSizingHorizontal = "FILL"; nav.layoutSizingVertical = "FILL"; }
  catch (e) {
    mode = "row"; grid.layoutMode = "HORIZONTAL"; grid.primaryAxisSizingMode = "FIXED"; grid.counterAxisSizingMode = "FIXED"; grid.resize(1440, 900);
    nav.resize(SIDEW, 900); const c = grid.children.find(k => k !== nav); c.layoutSizingHorizontal = "FILL"; c.layoutSizingVertical = "FILL";
  }
  select(nav, TAB_OF[key] || "主要聊天");
  for (const b of f.findAll(n => n.name === "Button - 会话列表与旁聊")) b.remove();
  const content = grid.children.find(c => c !== nav);
  mres.push(`${key} ${mode} nav=${Math.round(nav.x)}+${Math.round(nav.width)} content=${Math.round(content.x)}+${Math.round(content.width)}`);
}

// 第 2 页：底栏 5 tab 保留（Muse 有 icon 底栏，归 shell）；旧版脚本删掉的实例按画面补回、输入框回到底栏上方；新建 A1b 抽屉画面
await figma.setCurrentPageAsync(p2);
const VAR = { A3: "动态", A4: "点子", A5: "目标", A6: "产物" };
const restored = [];
if (bars) for (const f of p2.children.filter(n => n.type === "FRAME" && /^A\d/.test(n.name) && !/^(A10|A8|A1b)\s/.test(n.name))) {
  if (f.children.some(c => c.type === "INSTANCE" && c.name.startsWith("底栏"))) continue;
  const v = bars.children.find(c => c.name === "选中=" + (VAR[f.name.split(" ")[0]] || "聊天")) || bars.defaultVariant;
  const inst = v.createInstance(); f.appendChild(inst); inst.x = 0; inst.y = 827; restored.push(f.name.split(" ")[0]);
  const inp = f.children.find(c => c.name === "聊天输入框"); if (inp && inp.y + inp.height > 827) inp.y = 770;
}
for (const n of p2.children.filter(n => /^A1b\s/.test(n.name))) n.remove();
const a1 = await figma.getNodeByIdAsync("45:2");
const fr = a1.clone(); p2.appendChild(fr); fr.name = "A1b 侧边抽屉（选项卡 / 旁聊）";
const below = Math.max(...p2.children.filter(n => n !== fr && n.x < a1.x + a1.width && n.x + n.width > a1.x).map(n => n.y + n.height));
fr.x = a1.x; fr.y = below + 160;
const scrim = figma.createRectangle(); scrim.name = "遮罩"; scrim.resize(412, 915); scrim.fills = [solid("#000000", 0.32)]; fr.appendChild(scrim); scrim.x = 0; scrim.y = 0;
const di = DRAW.createInstance(); fr.appendChild(di); di.x = 0; di.y = 0; select(di, "主要聊天");
const tt = T(p2, "A1b 侧边抽屉：左上菜单打开；选项卡长按拖动排序（本机保存，底栏同序）；旁聊未读带蓝点；归档入口等会话接口就绪后显示", 24, INK, MD);
tt.name = "A1b 标题"; tt.x = fr.x; tt.y = fr.y - 52;
return { side: SIDE.id, drawer: DRAW.id, cells: [sideCell && sideCell.id, barCell && barCell.id, drawCell && drawCell.id], typeY: typ && typ.y, m: mres, restored, a1b: fr.id };
