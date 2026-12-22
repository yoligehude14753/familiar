// 跨会话通信（docs/design/collab.md §2.6）：新建页「7 跨会话通信」，画来源条气泡、折叠组收起/展开、信息面板「关联会话」、模块关闭退化、跳转失败。
// 跑：node ~/Documents/channel-hub/prototype/figma/figma-mcp.mjs use_figma draw.json；重跑先删掉同名页再画（幂等）。
// 需要：Familiar 文件 UmuhRkGShhFgNfXJaKD1ag 的颜色变量（83:219…）和 icon/* 组件。
const PAGE = "7 跨会话通信";
for (const p of figma.root.children.filter(p => p.name === PAGE)) { if (figma.currentPage === p) await figma.setCurrentPageAsync(figma.root.children[0]); p.remove(); }
const page = figma.createPage(); page.name = PAGE;
await figma.setCurrentPageAsync(page);
const V = { bg: "VariableID:83:219", bg2: "VariableID:83:220", fill: "VariableID:83:221", fill3: "VariableID:83:222", text: "VariableID:83:224", text2: "VariableID:83:225",
  accent: "VariableID:83:226", user: "VariableID:83:227", agent: "VariableID:83:228", danger: "VariableID:83:229" };
const withTimeout = (p, ms) => Promise.race([p, new Promise(r => setTimeout(r, ms))]);
const F = { r: { family: "Noto Sans SC", style: "Regular" }, m: { family: "Noto Sans SC", style: "Medium" }, b: { family: "Noto Sans SC", style: "Bold" } };
for (const f of Object.values(F)) await withTimeout(figma.loadFontAsync(f), 3000);
const paint = async (vid) => figma.variables.setBoundVariableForPaint({ type: "SOLID", color: { r: 0, g: 0, b: 0 } }, "color", await figma.variables.getVariableByIdAsync(vid));
async function text(parent, s, { size = 14, font = F.r, color = V.text, x = 0, y = 0, w = null, lh = null } = {}) {
  const t = figma.createText(); t.fontName = font; t.fontSize = size; t.characters = s; t.fills = [await paint(color)];
  if (lh) t.lineHeight = { value: lh, unit: "PIXELS" };
  if (w) { t.textAutoResize = "HEIGHT"; t.resize(w, t.height); }
  parent.appendChild(t); t.x = x; t.y = y; return t;
}
async function box(parent, name, { x, y, w, h, fill = V.fill3, r = 16 }) {
  const f = figma.createFrame(); f.name = name; f.resize(w, h); f.cornerRadius = r; f.fills = fill ? [await paint(fill)] : []; parent.appendChild(f); f.x = x; f.y = y; return f;
}
const ICON = { back: "179:176", info: "181:222", chev: "179:182", down: "179:195", expand: "179:188", side: "179:82", goal: "179:56", idea: "179:49", chat: "179:32", warn: "181:41", check: "179:170" };
async function icon(parent, k, x, y, size = 24) {
  const c = await figma.getNodeByIdAsync(ICON[k]); const i = c.createInstance(); i.resize(size, size); parent.appendChild(i); i.x = x; i.y = y; return i;
}
async function bubble(parent, s, { x = 16, y, w = 300, kind = "agent", name } = {}) {
  const b = await box(parent, name || `气泡 / ${kind}`, { x, y, w, h: 40, fill: kind === "user" ? V.user : kind === "comm" ? V.fill3 : V.agent });
  const t = await text(b, s, { size: 14, x: 14, y: 10, w: w - 28, lh: 21 }); b.resize(w, t.height + 20); return b;
}
async function phone(name, x, y, title, sub) {
  const f = figma.createFrame(); f.name = name; f.resize(412, 915); f.fills = [await paint(V.bg)]; f.clipsContent = true; page.appendChild(f); f.x = x; f.y = y;
  await text(f, "19:28", { size: 12, x: 24, y: 10 });
  const bar = await box(f, "标题行", { x: 0, y: 30, w: 412, h: 56, fill: null, r: 0 });
  await icon(bar, "back", 12, 16); await text(bar, title, { size: 15, font: F.m, x: 52, y: sub ? 8 : 17 });
  if (sub) await text(bar, sub, { size: 12, color: V.text2, x: 52, y: 30 });
  await icon(bar, "info", 376, 16);
  const input = await box(f, "输入栏", { x: 12, y: 857, w: 388, h: 50, fill: V.bg, r: 25 });
  input.strokes = [await paint(V.fill3)]; input.strokeWeight = 1;
  await text(input, "发消息", { size: 14, color: V.text2, x: 50, y: 14 });
  const lab = await text(page, name, { size: 20, font: F.b, x, y: y - 44 });
  return f;
}
async function note(f, s) { await text(f, s, { size: 12, color: V.text2, x: 0, y: 930, w: 412, lh: 16 }); }
// 来源条：「来自 <标题>」+ 箭头，点了跳到发送方会话
async function origin(parent, from, y, x = 16) {
  const row = await box(parent, `来源条 · ${from}`, { x, y, w: 300, h: 20, fill: null, r: 0 });
  await icon(row, "side", 0, 2, 16); const t = await text(row, `来自 ${from}`, { size: 12, color: V.text2, x: 20, y: 1 });
  await icon(row, "chev", 24 + t.width, 2, 16); return row;
}
const frames = {};
let cy = 0; // 纵向游标：每个元素放在上一个下面，文字换行也不重叠
const at = (gap = 8) => cy + gap;
const after = (n, gap = 0) => { cy = n.y + n.height + gap; return n; };
const W = 480;

// F1 收到一条跨会话消息
cy = 102; let f = frames.f1 = await phone("F1 收到跨会话消息 · 来源条", 0, 0, "主要聊天");
after(await bubble(f, "帮我盯一下周报，写完提醒我", { x: 140, y: at(), w: 256, kind: "user" }));
after(await bubble(f, "好，交给「写周报」那边去做，写完它会告诉我。", { y: at() }));
after(await origin(f, "写周报", at(16)));
after(await bubble(f, "周报写好了，放在产物「第 44 周周报」。风险那段按你说的加上了。", { y: at(), kind: "comm", name: "气泡 / 跨会话" }));
after(await bubble(f, "周报好了，在产物里，风险那段已经补上。", { y: at() }));
await note(f, "别的会话发来的消息：气泡上方一行来源条「来自 <标题>」，点了跳到发送方会话（照 Claude「From X」+ 回链）。不是用户自己发的，所以左对齐、fill-tertiary 底，不用用户气泡色。");

// F2 折叠组 · 收起
cy = 102; f = frames.f2 = await phone("F2 会话间消息组 · 收起", W, 0, "主要聊天");
after(await bubble(f, "让写周报和查资料那边一起把周报补完", { x: 140, y: at(), w: 256, kind: "user" }));
after(await bubble(f, "好，我分别跟它们说了。", { y: at() }));
const g = await box(f, "折叠组 · 收起", { x: 16, y: at(16), w: 300, h: 40, fill: V.fill3, r: 20 }); after(g);
await icon(g, "side", 12, 10, 20); await text(g, "3 条会话间消息", { size: 14, x: 40, y: 9 }); await icon(g, "down", 268, 10, 20);
after(await bubble(f, "三处都齐了：数据、风险、下周计划。周报在产物里。", { y: at() }));
await note(f, "连续多条会话间消息（含「已完成」通知）折叠成一组「N 条会话间消息」，照 Grok Bot agent-comm-group；点一下展开。只有一条时不折叠，按 F1 画。");

// F3 折叠组 · 展开
cy = 102; f = frames.f3 = await phone("F3 会话间消息组 · 展开", W * 2, 0, "主要聊天");
after(await bubble(f, "让写周报和查资料那边一起把周报补完", { x: 140, y: at(), w: 256, kind: "user" }));
after(await bubble(f, "好，我分别跟它们说了。", { y: at() }));
const g2 = await box(f, "折叠组 · 展开头", { x: 16, y: at(16), w: 300, h: 40, fill: V.fill3, r: 20 }); after(g2);
await icon(g2, "side", 12, 10, 20); await text(g2, "3 条会话间消息", { size: 14, x: 40, y: 9 }); { const up = await icon(g2, "down", 268, 10, 20); up.rotation = 180; up.x = 288; up.y = 30; };
after(await origin(f, "查资料", at(16), 28));
after(await bubble(f, "第 44 周的数据查完了：活跃用户 +6%，留存持平。", { x: 28, y: at(), w: 288, kind: "comm" }));
after(await origin(f, "写周报", at(16), 28));
after(await bubble(f, "数据和风险都写进去了，下周计划还空着。", { x: 28, y: at(), w: 288, kind: "comm" }));
const idle = await box(f, "已完成一行", { x: 28, y: at(8), w: 288, h: 24, fill: null, r: 0 }); after(idle);
await icon(idle, "check", 0, 4, 16); await text(idle, "写周报 已完成", { size: 12, color: V.text2, x: 22, y: 3 });
after(await bubble(f, "三处都齐了：数据、风险、下周计划。周报在产物里。", { y: at() }));
await note(f, "展开后逐条显示，每条有自己的来源条，左缩进 12。notify_when_idle 的空闲通知在组里只占一行「<标题> 已完成」，不画气泡。");

// F4 信息面板 · 关联会话
cy = 102; f = frames.f4 = await phone("F4 会话信息 · 关联会话", W * 3, 0, "会话信息");
f.findOne(n => n.name === "输入栏").remove();
await text(f, "主要聊天", { size: 22, font: F.b, x: 16, y: 104 });
await text(f, "关联会话", { size: 13, font: F.m, color: V.text2, x: 16, y: 156 });
const rows = [["side", "写周报", "旁聊 · 2 分钟前 · 4 条"], ["side", "查资料", "旁聊 · 10 分钟前 · 2 条"], ["goal", "学日语", "目标 · 昨天 · 1 条"]];
for (const [i, [ic, t, s]] of rows.entries()) {
  const r = await box(f, `行 · ${t}`, { x: 0, y: 182 + i * 60, w: 412, h: 60, fill: null, r: 0 });
  await icon(r, ic, 16, 18); await text(r, t, { size: 15, font: F.m, x: 56, y: 10 }); await text(r, s, { size: 12, color: V.text2, x: 56, y: 33 }); await icon(r, "chev", 372, 18);
}
await note(f, "聊天页右上 ⓘ 打开。「关联会话」列最近和本会话互发过消息的会话（comm.linked），按最后一次时间倒序；副行写类型、时间、条数；点进对应会话。没有就整个分区不显示。");

// F5 模块关闭时
cy = 102; f = frames.f5 = await phone("F5 模块关闭 · 退化成文字前缀", W * 4, 0, "主要聊天");
after(await bubble(f, "帮我盯一下周报，写完提醒我", { x: 140, y: at(), w: 256, kind: "user" }));
after(await bubble(f, "来自 写周报：周报写好了，放在产物「第 44 周周报」。风险那段按你说的加上了。", { y: at(), kind: "comm", name: "气泡 / 跨会话（关）" }));
after(await bubble(f, "周报好了，在产物里，风险那段已经补上。", { y: at() }));
await note(f, "设置 › 开发者选项 › 功能模块 关掉「跨会话通信」后：历史消息照常可读，来源条退化成正文前的文字前缀「来自 X：」，不能点、不折叠；信息面板不显示「关联会话」。");

// F6 跳转失败
cy = 102; f = frames.f6 = await phone("F6 点来源条 · 对方会话已删除", W * 5, 0, "主要聊天");
after(await origin(f, "写周报", at(16)));
after(await bubble(f, "周报写好了，放在产物「第 44 周周报」。", { y: at(), kind: "comm" }));

const toast = await box(f, "提示条", { x: 16, y: 780, w: 380, h: 48, fill: V.text, r: 12 });
await icon(toast, "warn", 14, 12); await text(toast, "这个会话已经删除了", { size: 14, color: V.bg, x: 48, y: 13 });
await note(f, "点来源条时对方会话已删除（not_found）：底部提示「这个会话已经删除了」，留在当前页。已归档的照常打开（进去后顶部有已归档提示，归旁聊页负责）。");

// 连线：F1 来源条 → F4（示意跳转），F2 组 → F3
frames.f1.findOne(n => n.name.startsWith("来源条")).reactions = [{ trigger: { type: "ON_CLICK" }, actions: [{ type: "NODE", destinationId: frames.f4.id, navigation: "NAVIGATE", transition: null, resetVideoPosition: false, resetScrollPosition: true }] }];
frames.f2.findOne(n => n.name === "折叠组 · 收起").reactions = [{ trigger: { type: "ON_CLICK" }, actions: [{ type: "NODE", destinationId: frames.f3.id, navigation: "NAVIGATE", transition: null, resetVideoPosition: false, resetScrollPosition: false }] }];
frames.f3.findOne(n => n.name === "折叠组 · 展开头").reactions = [{ trigger: { type: "ON_CLICK" }, actions: [{ type: "NODE", destinationId: frames.f2.id, navigation: "NAVIGATE", transition: null, resetVideoPosition: false, resetScrollPosition: false }] }];
return { page: page.id, frames: Object.fromEntries(Object.entries(frames).map(([k, v]) => [k, v.id])) };
