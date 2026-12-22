// 干什么：第 0 页 `0 令牌与组件` 清空并重建 A 颜色 / B 字号 / C 圆角与间距（按 web 与 Android 实现的令牌）
// 怎么跑：sh build.sh tokens-abc 生成 out/tokens-abc.js，作为 use_figma code 执行（幂等：每次先清空第 0 页、重建 muse 变量集合）
// 需要：独立运行，不依赖 lib.js（build.sh 会拼上 lib.js，但这里只用到其中的字体/颜色辅助）
const p0 = figma.root.children.find(p => p.name.startsWith("0 "));
await figma.setCurrentPageAsync(p0);
for (const c of [...p0.children]) c.remove();
for (const col of await figma.variables.getLocalVariableCollectionsAsync()) if (col.name === "muse") col.remove();

const LIGHT = [
  ["bg-primary", "#FCFCFC"], ["bg-secondary", "#F3F4F5"], ["fill-primary", "#FFFFFF"], ["fill-tertiary", "#E9EAEB"],
  ["sidebar", "#F2F2F2"], ["text-primary", "#111112"], ["text-secondary", "#000409", 0.59], ["link-accent", "#0064D4"],
  ["user-bubble", "#CBE5FF"], ["agent-bubble", "#E9EAEB"], ["destructive", "#C01F37"], ["success", "#008200"],
  ["warning", "#C65323"], ["fill-success", "#22C55E", 0.15], ["fill-warning", "#EAB308", 0.15],
];
const DARK = {
  "bg-primary": ["#181819"], "fill-primary": ["#28292B"], "text-primary": ["#FFFFFF"], "text-secondary": ["#F2F7FF", 0.53],
  "link-accent": ["#4B93FF"], "user-bubble": ["#0074E8"], "agent-bubble": ["#252628"], "destructive": ["#FA4758"],
  "success": ["#07B123"], "warning": ["#F1916E"],
};
const col = figma.variables.createVariableCollection("muse");
col.renameMode(col.modes[0].modeId, "浅色");
const darkMode = col.addMode("深色"), lightMode = col.modes[0].modeId;
const rgba = (h, a = 1) => ({ ...rgb(h), a });
for (const [n, h, a] of LIGHT) {
  const v = figma.variables.createVariable(n, col, "COLOR");
  v.setValueForMode(lightMode, rgba(h, a ?? 1));
  const d = DARK[n] || [h, a];
  v.setValueForMode(darkMode, rgba(d[0], d[1] ?? 1));
}

const SB = await font("SemiBold").catch(() => BD);
function section(name, y, h) {
  const f = figma.createFrame(); f.name = name; f.resize(1600, h); f.x = 80; f.y = y;
  f.fills = [solid("#FFFFFF")]; f.cornerRadius = 24; f.cornerSmoothing = 0.6; f.clipsContent = false;
  p0.appendChild(f);
  const t = T(f, name, 32, INK, MD, { lh: 120 }); t.x = 40; t.y = 32;
  return f;
}
function at(n, x, y) { n.x = x; n.y = y; return n; }

// A 颜色
const A = section("A 颜色", 80, 760);
at(T(A, "浅色", 18, GREY, MD), 40, 100);
LIGHT.forEach(([n, h, a], i) => {
  const x = 40 + (i % 8) * 190, y = 136 + Math.floor(i / 8) * 170;
  const r = figma.createRectangle(); r.resize(120, 80); r.cornerRadius = 16; r.cornerSmoothing = 0.6;
  r.fills = [solid(h, a ?? 1)]; r.strokes = [solid("#E3E5E8")]; r.strokeWeight = 1; A.appendChild(r); at(r, x, y);
  at(T(A, n, 13, INK, R), x, y + 88);
  at(T(A, h + (a ? " · " + Math.round(a * 100) + "%" : ""), 13, GREY, R), x, y + 108);
});
const board = figma.createFrame(); board.name = "深色底板"; board.resize(1520, 220); board.cornerRadius = 20; board.fills = [solid("#181819")];
A.appendChild(board); at(board, 40, 500);
at(T(board, "深色", 18, "#F2F7FF", MD, { op: 0.53 }), 24, 18);
Object.entries(DARK).forEach(([n, [h, a]], i) => {
  const x = 24 + i * 148, y = 56;
  const r = figma.createRectangle(); r.resize(120, 80); r.cornerRadius = 16; r.cornerSmoothing = 0.6;
  r.fills = [solid(h, a ?? 1)]; r.strokes = [solid("#3A3B3E")]; r.strokeWeight = 1; board.appendChild(r); at(r, x, y);
  at(T(board, n, 13, "#FFFFFF", R), x, y + 88);
  at(T(board, h + (a ? " · " + Math.round(a * 100) + "%" : ""), 13, "#F2F7FF", R, { op: 0.53 }), x, y + 108);
});

// B 字号
const B = section("B 字号", 1000, 560);
const TYPE = [
  ["页标题", 22, SB, "聊天 / 动态 / 点子", "22 / SemiBold"], ["Android 页标题", 34, R, "点子", "34 / Regular"],
  ["卡片标题", 15, SB, "Claude Duet 开放候补名单", "15 / SemiBold"], ["正文 · 气泡", 15, R, "帮我查一下 agent 记忆压缩的新论文", "15 / Regular"],
  ["次要", 13, R, "官方博客 · 18:35", "13 / Regular · 59%"], ["说明", 12, R, "Enter 发送 · Shift+Enter 换行", "12 / Regular"],
];
let ty = 110;
for (const [k, s, f, ex, spec] of TYPE) {
  at(T(B, k, 13, GREY, R), 40, ty + 6);
  const t = T(B, ex, s, INK, f, { lh: 130 }); t.letterSpacing = { unit: "PERCENT", value: -1 }; at(t, 260, ty);
  at(T(B, spec, 13, GREY, R), 1200, ty + 6);
  ty += Math.max(56, s * 1.3 + 24);
}
const mono = av.find(x => /Mono|Menlo|Courier/.test(x.fontName.family));
if (mono) {
  await figma.loadFontAsync(mono.fontName);
  at(T(B, "等宽", 13, GREY, R), 40, ty + 4);
  const t = T(B, "delta.text_append  /stop  /side  /fork", 12, INK, mono.fontName); at(t, 260, ty + 4);
  at(T(B, "12 / " + mono.fontName.family, 13, GREY, R), 1200, ty + 4);
}

// C 圆角与间距
const C = section("C 圆角与间距", 1720, 620);
[8, 12, 16, 22, 24, 32].forEach((r, i) => {
  const s = figma.createRectangle(); s.resize(140, 140); s.cornerRadius = r; s.cornerSmoothing = 0.6; s.fills = [solid("#E9EAEB")];
  C.appendChild(s); at(s, 40 + i * 190, 110);
  at(T(C, "圆角 " + r, 13, INK, R), 40 + i * 190, 262);
});
at(T(C, "cornerSmoothing 0.6（超椭圆）· 圆角密度 ×1", 13, GREY, R), 1200, 262);
at(T(C, "间距：单位 4px × spacing-density（桌面 1，窄屏 0.875）", 15, INK, R), 40, 320);
[4, 8, 12, 16, 24, 32].forEach((v, i) => {
  const s = figma.createRectangle(); s.resize(v, 40); s.fills = [solid("#0064D4", 0.25)]; C.appendChild(s); at(s, 40 + i * 120, 360);
  at(T(C, v + "px", 13, GREY, R), 40 + i * 120, 408);
});
const sh = figma.createFrame(); sh.name = "卡片阴影示例"; sh.resize(320, 120); sh.cornerRadius = 22; sh.cornerSmoothing = 0.6; sh.fills = [solid("#FFFFFF")];
sh.effects = [
  { type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.04 }, offset: { x: 0, y: 1 }, radius: 2, spread: 0, visible: true, blendMode: "NORMAL" },
  { type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.05 }, offset: { x: 0, y: 4 }, radius: 16, spread: 0, visible: true, blendMode: "NORMAL" },
];
C.appendChild(sh); at(sh, 1000, 340);
at(T(sh, "卡片阴影\n0 1 2 #0000000A + 0 4 16 #0000000D", 13, GREY, R), 20, 36);
return { page: p0.id, sections: [A.id, B.id, C.id], vars: LIGHT.length, nextY: 2500 };
