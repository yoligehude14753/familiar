// 干什么：建/更新 5 个本地 text styles（type-page-title / type-section / type-card-title / type-body / type-caption），并在第 0 页放一块「D 字号层级」样张
// 怎么跑：整段作为 use_figma code 执行（不拼 lib.js）；幂等：同名 style 原地更新，同名样张帧先删再建
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag；字体优先 PingFang SC，没有则 Noto Sans SC / Inter
const av = await figma.listAvailableFontsAsync();
const FAM = ["PingFang SC", "Noto Sans SC", "Inter"].find(f => av.some(x => x.fontName.family === f));
async function font(styles) {
  for (const s of styles) { const f = av.find(x => x.fontName.family === FAM && x.fontName.style === s); if (f) { await figma.loadFontAsync(f.fontName); return f.fontName; } }
  const f = av.find(x => x.fontName.family === FAM); await figma.loadFontAsync(f.fontName); return f.fontName;
}
const REG = await font(["Regular"]), SEMI = await font(["Semibold", "SemiBold", "Medium", "Bold"]);
const TYPES = [
  ["type-page-title", 22, 28, SEMI, "页面标题：目标、动态、点子、产物、设置 · text-primary", "目标"],
  ["type-section", 13, 18, SEMI, "分区标题：定时任务、追踪、本设备… · text-secondary，下方间距 8", "定时任务"],
  ["type-card-title", 15, 20, SEMI, "卡片/列表项标题、空状态标题 · text-primary", "每周整理一次读书笔记"],
  ["type-body", 14, 21, REG, "正文、消息 · text-primary", "帮我查一下 agent 记忆压缩的新论文"],
  ["type-caption", 12, 16, REG, "说明、时间、辅助文字 · text-tertiary", "官方博客 · 18:35"],
];
const local = await figma.getLocalTextStylesAsync();
const ids = {};
for (const [name, size, lh, fn, desc] of TYPES) {
  const st = local.find(s => s.name === name) || figma.createTextStyle();
  st.name = name; st.fontName = fn; st.fontSize = size;
  st.lineHeight = { unit: "PIXELS", value: lh }; st.letterSpacing = { unit: "PERCENT", value: -1 };
  st.description = desc; ids[name] = st.id;
}
// 样张：第 0 页，放在已有内容下方
const p0 = figma.root.children.find(p => p.name.startsWith("0 "));
await figma.setCurrentPageAsync(p0);
for (const n of p0.children.filter(n => n.name === "D 字号层级")) n.remove();
const bottom = Math.max(0, ...p0.children.map(n => n.y + n.height));
const COLOR = { "type-page-title": [0x11, 0x11, 0x12, 1], "type-section": [0, 4, 9, 0.59], "type-card-title": [0x11, 0x11, 0x12, 1], "type-body": [0x11, 0x11, 0x12, 1], "type-caption": [0, 7, 0x11, 0.55] };
const D = figma.createFrame(); D.name = "D 字号层级"; D.resize(1600, 520); D.x = 80; D.y = bottom + 160;
D.fills = [{ type: "SOLID", color: { r: 1, g: 1, b: 1 } }]; D.cornerRadius = 24; D.cornerSmoothing = 0.6; p0.appendChild(D);
const txt = (s, st, x, y, fill) => { const t = figma.createText(); D.appendChild(t); t.fontName = REG; t.characters = s; if (st) t.textStyleId = st; else { t.fontSize = 13; } t.fills = [fill]; t.x = x; t.y = y; return t; };
const sol = ([r, g, b, a]) => ({ type: "SOLID", color: { r: r / 255, g: g / 255, b: b / 255 }, opacity: a });
const head = txt("D 字号层级（排版统一）", null, 40, 32, sol([0x11, 0x11, 0x12, 1])); head.fontName = SEMI; head.fontSize = 32;
let y = 120;
for (const [name, size, lh, fn, desc, ex] of TYPES) {
  txt(name, null, 40, y + 4, sol([0x6B, 0x6E, 0x73, 1]));
  txt(ex, ids[name], 300, y, sol(COLOR[name]));
  txt(`${size}/${lh} · ${fn.style} — ${desc}`, null, 760, y + 4, sol([0x6B, 0x6E, 0x73, 1]));
  y += 72;
}
return { family: FAM, styles: ids, frame: D.id };
