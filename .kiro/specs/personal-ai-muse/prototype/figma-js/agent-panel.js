// 干什么：状态面板原型（F54，Muse HatchAgentProfile；点顶栏头像打开）：`2 Android` 底部弹层、`1 macOS` 右侧弹层，中英各一帧，名字前缀 "agent-panel/"
// 怎么跑：sh agent-panel-run.sh agent-panel（拼 lib.js + 本文件后经 codex figma MCP 执行；幂等：先删两页上 "agent-panel/" 开头的顶层节点再建）
// 需要：lib.js；本地 text styles type-*；A1 45:2、M1 20:2 取底色。内容同 web components/AgentPanel.tsx、android ui/AgentPanel.kt
const PFX = "agent-panel/";
const SEC = "#5B5E62", TER = "#8E9196";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  t.fills = [solid(color)]; t.textAlignHorizontal = "LEFT";
  return t;
}
const PATH = { chev: "m9 18 6-6-6-6", close: "M18 6 6 18M6 6l12 12", clock: "M2 12a10 10 0 1 0 20 0a10 10 0 1 0 -20 0ZM12 6v6l4 2",
  memory: "M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H19a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H6.5a1 1 0 0 1 0-5H20" };
const ic = (p, k, size = 20, color = SEC) => svg(p, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${PATH[k]}"/></svg>`, "图标/" + k);
const L = {
  zh: { name: "Puse", tag: "温暖、爱开玩笑的老朋友", now: "现在", working: "努力工作中", bg: "正在后台处理 2 件事…", mp: "记忆与性格",
    rows: [["memory", "记忆", "我记得的关于你的事"], [null, "说话方式", "谨慎修改"], [null, "身份", "名字、性格和签名"], [null, "关于你", "怎么称呼你、你在意的事"]],
    next: "接下来", tasks: [["每天早上的天气提醒", "每天 07:30 · 下次 明天 07:30"], ["周报整理", "每周五 18:00 · 下次 周五 18:00"]], all: "全部定时任务" },
  en: { name: "Puse", tag: "A warm, playful old friend", now: "Now", working: "Working hard", bg: "Working on 2 things in the background…", mp: "Memory and personality",
    rows: [["memory", "Memory", "What I remember about you"], [null, "How I talk", "Access with care"], [null, "Identity", "Name, personality and signature"], [null, "About you", "What to call you and what you care about"]],
    next: "Coming up", tasks: [["Morning weather reminder", "Daily 7:30 AM · Next tomorrow 7:30 AM"], ["Weekly report", "Fridays 6:00 PM · Next Fri 6:00 PM"]], all: "All scheduled tasks" },
};
function avatar(p, d) {
  const a = box(p, "形象（静态）", d, d, solid("#EFE6D8"), d / 2);
  const face = AL(a, "眼睛", "HORIZONTAL", { gap: d * 0.22 }); for (const i of [0, 1]) box(face, "眼", d * 0.07, d * 0.07, solid(INK), d);
  return a;
}
async function group(p, title, rows) {
  await TS(AL(p, "分区 · " + title, "HORIZONTAL", { pad: [16, 0, 8, 0] }), title, "type-section", SEC);
  const c = AL(p, "卡片 · " + title, "VERTICAL", { fill: solid("#FFFFFF"), r: 24 }); fillW(c);
  for (let i = 0; i < rows.length; i++) {
    const [icon, t1, t2, chev = true] = rows[i];
    if (i > 0) { const d = AL(c, "分隔线", "HORIZONTAL", { pad: [0, 0, 0, 16] }); fillW(d); const l = box(d, "线", 10, 1, solid("#000000", 0.08)); fillW(l); }
    const r = AL(c, "行 · " + t1, "HORIZONTAL", { gap: 12, pad: [8, 16, 8, 16], cross: "CENTER" }); fillW(r); r.minHeight = 52;
    if (icon) ic(r, icon, 20, SEC);
    const tx = AL(r, "文字", "VERTICAL"); tx.layoutGrow = 1;
    await TS(tx, t1, "type-body", INK); if (t2) await TS(tx, t2, "type-caption", TER);
    if (chev) ic(r, "chev", 18, TER);
  }
}
async function panel(p, t, and) {
  const s = AL(p, and ? "底部弹层" : "右侧弹层", "VERTICAL", { fill: solid("#F7F7F8"), pad: and ? [12, 16, 32, 16] : [24, 24, 24, 24], r: and ? 28 : 0 });
  if (and) { const h = AL(s, "拖动条", "HORIZONTAL", { align: "CENTER", pad: [0, 0, 12, 0] }); fillW(h); box(h, "把手", 32, 4, solid("#000000", 0.2), 2); }
  else { const h = AL(s, "标题行", "HORIZONTAL", { cross: "CENTER", pad: [0, 0, 12, 0] }); fillW(h); const n = await TS(h, t.name, "type-group-title", INK); n.layoutGrow = 1; ic(h, "close", 20, SEC); }
  avatar(s, 100);
  if (and) await TS(AL(s, "名字", "HORIZONTAL", { pad: [8, 0, 0, 0] }), t.name, "type-group-title", INK);
  await TS(AL(s, "签名句", "HORIZONTAL", { pad: [4, 0, 0, 0] }), t.tag, "type-body", SEC);
  await group(s, t.now, [[null, t.working, t.bg, false]]);
  await group(s, t.mp, t.rows);
  await group(s, t.next, [...t.tasks.map(([a, b]) => ["clock", a, b]), [null, t.all, null]]);
  return s;
}
async function screen(and, lang) {
  const t = L[lang], pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · 状态面板`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true; f.resize(W, H);
  const dim = figma.createRectangle(); f.appendChild(dim); dim.name = "遮罩"; dim.resize(W, H); dim.fills = [solid("#000000", 0.32)];
  const s = await panel(f, t, and);
  if (and) { s.counterAxisSizingMode = "FIXED"; s.resize(W, s.height); s.x = 0; s.y = H - s.height; s.bottomLeftRadius = 0; s.bottomRightRadius = 0; }
  else { s.counterAxisSizingMode = "FIXED"; s.primaryAxisSizingMode = "FIXED"; s.resize(480, H); s.x = W - 480; s.y = 0; }
  return f;
}
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "状态面板 · 点顶栏头像打开（F54，Muse HatchAgentProfile）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let x = left;
  for (const lang of ["zh", "en"]) { const f = await screen(and, lang); f.x = x; f.y = label.y + 120; x += W + GAP; out.push({ id: f.id, name: f.name }); }
}
return { n: out.length, frames: out };
