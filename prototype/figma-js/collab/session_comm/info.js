// 给「7 跨会话通信」页补 F7（web ⓘ 会话信息弹出面板），并在 F1/F2/F5 上注明按实际界面对照后的差异。
// 跑：node ~/Documents/channel-hub/prototype/figma/figma-mcp.mjs use_figma info.json；重跑先删掉同名帧和注记（幂等）。draw.js 重画整页后要再跑一次本脚本。
// 需要：页「7 跨会话通信」已由 draw.js 画好。
const page = figma.root.children.find(p => p.name === "7 跨会话通信");
await figma.setCurrentPageAsync(page);
const V = { bg: "VariableID:83:219", fill3: "VariableID:83:222", text: "VariableID:83:224", text2: "VariableID:83:225", user: "VariableID:83:227", agent: "VariableID:83:228", accent: "VariableID:83:226" };
const F = { r: { family: "Noto Sans SC", style: "Regular" }, m: { family: "Noto Sans SC", style: "Medium" }, b: { family: "Noto Sans SC", style: "Bold" } };
for (const f of Object.values(F)) await Promise.race([figma.loadFontAsync(f), new Promise(r => setTimeout(r, 3000))]);
const paint = async (vid) => figma.variables.setBoundVariableForPaint({ type: "SOLID", color: { r: 0, g: 0, b: 0 } }, "color", await figma.variables.getVariableByIdAsync(vid));
const ICON = { info: "181:222", side: "179:82", chev: "179:182", menu: "179:89" };
async function icon(parent, k, x, y, size = 24) { const i = (await figma.getNodeByIdAsync(ICON[k])).createInstance(); i.resize(size, size); parent.appendChild(i); i.x = x; i.y = y; return i; }
async function text(parent, s, { size = 14, font = F.r, color = V.text, x = 0, y = 0, w = null } = {}) {
  const t = figma.createText(); t.fontName = font; t.fontSize = size; t.characters = s; t.fills = [await paint(color)];
  if (w) { t.textAutoResize = "HEIGHT"; t.resize(w, t.height); } parent.appendChild(t); t.x = x; t.y = y; return t;
}
async function box(parent, name, { x, y, w, h, fill = V.fill3, r = 16 }) {
  const f = figma.createFrame(); f.name = name; f.resize(w, h); f.cornerRadius = r; f.fills = fill ? [await paint(fill)] : []; parent.appendChild(f); f.x = x; f.y = y; return f;
}
for (const n of page.children.filter(n => n.name.startsWith("F7 ") || n.name.startsWith("对照注记"))) n.remove();
const f1 = page.children.find(n => n.name.startsWith("F1 ")), f2 = page.children.find(n => n.name.startsWith("F2 ")), f5 = page.children.find(n => n.name.startsWith("F5 "));
const X = 480 * 6;

// F7：web 主聊天右上 ⓘ → 弹出「关联会话」
const f = figma.createFrame(); f.name = "F7 web · ⓘ 会话信息（弹出面板）"; f.resize(412, 915); f.fills = [await paint(V.bg)]; f.clipsContent = true; page.appendChild(f); f.x = X; f.y = 0;
await text(page, f.name, { size: 20, font: F.b, x: X, y: -44 });
const top = await box(f, "顶部栏", { x: 0, y: 0, w: 412, h: 86, fill: null, r: 0 });
const menu = await box(top, "菜单按钮", { x: 16, y: 12, w: 46, h: 46, fill: V.bg, r: 23 }); menu.strokes = [await paint(V.fill3)]; await icon(menu, "menu", 11, 11);
await text(top, "Familiar", { size: 15, font: F.m, x: 186, y: 58 });
const row = await box(f, "ⓘ 行（模块开着才有）", { x: 0, y: 92, w: 412, h: 44, fill: null, r: 0 }); await icon(row, "info", 372, 10);
await box(f, "气泡 / 用户", { x: 110, y: 200, w: 286, h: 40, fill: V.user, r: 20 });
await box(f, "气泡 / agent", { x: 16, y: 252, w: 200, h: 40, fill: V.agent, r: 20 });
const panel = await box(f, "弹出面板", { x: 50, y: 136, w: 346, h: 186, fill: V.bg, r: 16 });
panel.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.16 }, offset: { x: 0, y: 8 }, radius: 28, spread: 0, visible: true, blendMode: "NORMAL" }];
await text(panel, "关联会话", { size: 13, font: F.m, color: V.text2, x: 16, y: 16 });
for (const [i, [t, s]] of [["写周报", "旁聊 · 4 条"], ["查资料", "旁聊 · 2 条"]].entries()) {
  const r = await box(panel, `行 · ${t}`, { x: 0, y: 46 + i * 60, w: 346, h: 60, fill: null, r: 0 });
  await icon(r, "side", 16, 18); await text(r, t, { size: 15, font: F.m, x: 56, y: 10 }); await text(r, s, { size: 12, color: V.text2, x: 56, y: 33 }); await icon(r, "chev", 306, 18);
}
await text(f, "web 没有单独的会话信息页：主聊天在顶部栏下面多一行右对齐的 ⓘ，旁聊放在标题行右侧；点了弹出面板，列「关联会话」（comm.linked），点一行进那个会话。没有记录时一行「还没有和别的会话互发过消息」。模块关着时 ⓘ 不出现。Android 同一位置，面板直接展开在标题行下面。",
  { size: 12, color: V.text2, x: 0, y: 930, w: 412 });

// 对照注记：实现和原帧不同、但实现更合理的地方，注在原帧下方
async function note(frame, s) {
  const t = await text(page, s, { size: 12, color: V.accent, x: frame.x, y: frame.y + 1000, w: 412 }); t.name = "对照注记 · " + frame.name; return t;
}
await note(f1, "对照实现（web、Android 截图 11-01）：web 的跨会话气泡下面和别的气泡一样有操作栏（复制、回复），没有心情入口——它不是助理说的话；Android 没有常驻操作栏（同其他气泡）。气泡底色两端都是 fill-tertiary，和助手气泡同色，靠来源条区分。以实现为准。");
await note(f2, "对照实现：组头的箭头用 icon/down，展开后转 180°（同 F3）。组只在连续 2 条以上时出现，单条按 F1。");
await note(f5, "对照实现：模块关着时空闲通知（「写周报已完成，现在空闲。」）也按普通气泡显示，不加「来自 X：」前缀，因为正文已经写了是谁。");
const f6 = page.children.find(n => n.name.startsWith("F6 "));
await note(f6, "对照实现（web、Android 截图 11-01）：提示走各端现成的提示组件，不另做——web 是 ui.toast 错误样式（红底、warn 图标、底部居中），Android 是 LocalSnack 的 Snackbar（深色条、居左，同这一帧）。以实现为准。");
return { f7: f.id };
