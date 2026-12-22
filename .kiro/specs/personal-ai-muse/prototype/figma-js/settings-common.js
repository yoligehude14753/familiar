// 干什么：设置页原型共用：颜色/尺寸 token、type-* 文字、图标、页头、分组卡、行（图标+名称+值+箭头/开关/单选）、按钮、输入框、弹窗、底部弹层、区块与标注
// 怎么跑：不单独执行；settings-run.sh 按 lib.js → settings-icons.js → settings-common.js → settings-<画面>.js 拼接
// 需要：本地 text styles type-*；规格 ~/Documents/pam-muse-ref/specs/settings-re/figma-brief.md
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
const FS = { "type-page-title": 22, "type-section": 13, "type-card-title": 15, "type-body": 14, "type-caption": 12 };
// 颜色：Android 取 ui/Theme.kt Muse 浅色（与 settings-connectors 同一套），macOS 取 web/src/styles.css
const TK = {
  android: { page: "#FAFAFA", card: "#FFFFFF", text: "#111418", text2: "#5F646C", text3: "#80868F", line: "#E6E7EA", fill2: "#F1F2F4", fill3: "#E9EAED",
    accent: "#0860F0", danger: "#C4262E", green: "#14833B", amber: "#A25E00", btn: 44, row: 52, back: 46, W: 412, H: 915, PADX: 14 },
  mac: { page: "#FCFCFC", card: "#FFFFFF", text: "#111112", text2: "#5B5E62", text3: "#7A7C80", line: "#E6E6E6", fill2: "#F3F4F5", fill3: "#E9EAEB",
    accent: "#0064D4", danger: "#C01F37", green: "#07B123", amber: "#E2A20A", btn: 36, row: 48, back: 36, W: 1440, H: 900, PADX: 0 },
};
let P = TK.android; // 当前平台，画 mac 时改成 TK.mac
const NAMES = {}; // frame 名 → id，脚本返回
async function tx(parent, s, style, color, o = {}) {
  const t = figma.createText(); t.fontName = R; t.characters = s; t.fontSize = FS[style] || 14;
  if (ST[style]) await t.setTextStyleIdAsync(ST[style]);
  t.fills = [solid(color || P.text)]; t.textAlignHorizontal = o.align || "LEFT"; t.name = o.name || s.slice(0, 20);
  parent.appendChild(t);
  if (o.fill) { t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT"; }
  else if (o.w) { t.textAutoResize = "HEIGHT"; t.resize(o.w, t.height); }
  else t.textAutoResize = "WIDTH_AND_HEIGHT";
  if (o.lines) { t.textTruncation = "ENDING"; t.maxLines = o.lines; }
  return t;
}
// Lucide 图标，描边 1.5（brief：Lucide 1.5 描边）
function ico(parent, k, size = 22, color) {
  const n = figma.createNodeFromSvg(`<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color || P.text}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">${ICON_SVG[k]}</svg>`);
  n.name = "图标/" + k; parent.appendChild(n); return n;
}
function strokeIt(n, c) { n.strokes = [solid(c || P.line)]; n.strokeWeight = 1; n.strokeAlign = "INSIDE"; return n; }
function gap(parent, h) { const g = figma.createFrame(); g.name = "间距"; g.fills = []; g.resize(1, h); parent.appendChild(g); return g; }
function hr(parent, inset = 0) {
  const w = AL(parent, "分隔线", "HORIZONTAL", { pad: [0, 0, 0, inset] }); fillW(w);
  const d = figma.createRectangle(); d.name = "线"; d.resize(10, 1); d.fills = [solid(P.line)]; w.appendChild(d); d.layoutSizingHorizontal = "FILL"; return w;
}
// 圆形返回钮（Android 白底描边 46，mac 灰底 36）
function backBtn(parent) {
  const b = box(parent, "返回", P.back, P.back, solid(P === TK.android ? P.card : P.fill2), P.back / 2);
  if (P === TK.android) strokeIt(b);
  ico(b, "back", P.back > 40 ? 22 : 20); return b;
}
// 页头：返回钮一行 + 页面标题居左（type-page-title）+ 可选说明
async function head(col, title, o = {}) {
  if (o.back !== false) { const r = AL(col, "返回行", "HORIZONTAL", { cross: "CENTER" }); fillW(r); backBtn(r); if (o.right) { spacer(r); await o.right(r); } }
  const w = AL(col, "页面标题", "VERTICAL", { gap: 4, pad: [o.back === false ? 8 : 4, 16, 6, 16] }); fillW(w);
  await tx(w, title, "type-page-title", P.text, { fill: true, name: "标题" });
  if (o.cap) await tx(w, o.cap, "type-caption", P.text3, { fill: true, name: "说明" });
  return w;
}
async function sec(col, s) { const w = AL(col, "分区 / " + s, "HORIZONTAL", { pad: [10, 16, 0, 16] }); fillW(w); await tx(w, s, "type-section", P.text2, { fill: true }); return w; }
async function note(col, s) { const w = AL(col, "脚注", "HORIZONTAL", { pad: [0, 16, 0, 16] }); fillW(w); await tx(w, s, "type-caption", P.text3, { fill: true }); return w; }
function cardBox(parent, name, pad) {
  const c = AL(parent, "卡片 / " + name, "VERTICAL", { pad: pad || [0, 16, 0, 16], fill: solid(P.card), r: P === TK.android ? 24 : 16 }); fillW(c);
  if (P === TK.android) strokeIt(c); else c.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.05 }, offset: { x: 0, y: 2 }, radius: 10, spread: 0, visible: true, blendMode: "NORMAL" }];
  return c;
}
function toggle(parent, on) {
  const t = AL(parent, on ? "开关（开）" : "开关（关）", "HORIZONTAL", { pad: [3, 3, 3, 3], fill: solid(on ? P.accent : P.fill3), r: 13, align: on ? "MAX" : "MIN", cross: "CENTER" });
  t.primaryAxisSizingMode = "FIXED"; t.counterAxisSizingMode = "FIXED"; t.resize(44, 26);
  const k = box(t, "圆点", 20, 20, solid("#FFFFFF"), 10); k.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.15 }, offset: { x: 0, y: 1 }, radius: 2, spread: 0, visible: true, blendMode: "NORMAL" }];
  return t;
}
function radio(parent, on) {
  const r = box(parent, on ? "单选（选中）" : "单选", 22, 22, null, 11); strokeIt(r, on ? P.accent : P.text3); r.strokeWeight = on ? 2 : 1.5;
  if (on) box(r, "点", 10, 10, solid(P.accent), 5);
  return r;
}
function check(parent, on) {
  const c = box(parent, on ? "勾选（选中）" : "勾选", 20, 20, on ? solid(P.accent) : null, 5); if (!on) strokeIt(c, P.text3); else ico(c, "check", 14, "#FFFFFF");
  return c;
}
// 行：{ i 图标, t 名称, s 副标题, v 值, end: chev|toggle|on|off|radio|radio-on|ext|edit|none|<文字按钮>, tone: danger|accent, dot 状态点色 }
async function row(parent, o) {
  const r = AL(parent, "行 / " + o.t, "HORIZONTAL", { gap: 14, cross: "CENTER", pad: o.s ? [12, 0, 12, 0] : [0, 0, 0, 0] }); fillW(r);
  if (!o.s) { r.layoutSizingVertical = "FIXED"; r.resize(r.width, o.h || P.row); }
  const tc = o.tone === "danger" ? P.danger : o.tone === "accent" ? P.accent : P.text;
  if (o.i) ico(r, o.i, 22, o.tone === "danger" ? P.danger : P.text);
  if (o.lead) await o.lead(r);
  const v = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(v);
  await tx(v, o.t, "type-body", tc, { fill: true, lines: 1, name: "名称" });
  if (o.s) await tx(v, o.s, "type-caption", P.text3, { fill: true, name: "副标题" });
  if (o.dot || o.v) {
    const vr = AL(r, "值", "HORIZONTAL", { gap: 6, cross: "CENTER" });
    if (o.dot) dot(vr, o.dot, 8);
    if (o.v) await tx(vr, o.v, "type-body", o.vc || P.text3, { name: "值" });
  }
  if (o.trail) await o.trail(r);
  const e = o.end ?? "chev";
  if (e === "chev") ico(r, "chev", 18, P.text3);
  else if (e === "on" || e === "off") toggle(r, e === "on");
  else if (e === "radio" || e === "radio-on") radio(r, e === "radio-on");
  else if (e === "check" || e === "check-on") check(r, e === "check-on");
  else if (e === "ext") ico(r, "ext", 18, P.text3);
  else if (e === "edit") ico(r, "edit", 18, P.text3);
  else if (e !== "none") await tx(r, e, "type-body", P.accent, { name: "文字按钮" });
  return r;
}
// 分组卡：一张圆角卡里多行，行间分隔线
async function group(col, name, rows, o = {}) {
  const c = cardBox(col, name, o.pad);
  for (let i = 0; i < rows.length; i++) { if (i && o.lines !== false) hr(c, rows[i].i ? 36 : 0); await row(c, rows[i]); }
  return c;
}
// 按钮：kind = primary | secondary | danger | dangerSoft | text
async function btn(parent, s, kind = "primary", o = {}) {
  const fill = { primary: solid(P.text), secondary: solid(P.card), danger: solid(P.danger), dangerSoft: solid(P.danger, 0.08), text: null, disabled: solid(P.fill3) }[kind];
  const fg = { primary: "#FFFFFF", secondary: P.text, danger: "#FFFFFF", dangerSoft: P.danger, text: P.accent, disabled: P.text3 }[kind];
  const b = AL(parent, "按钮 / " + s, "HORIZONTAL", { pad: [0, 18, 0, 18], fill, r: P.btn / 2, align: "CENTER", cross: "CENTER", gap: 6 });
  if (kind === "secondary") strokeIt(b);
  b.counterAxisSizingMode = "FIXED"; b.resize(b.width, o.h || P.btn);
  if (o.i) ico(b, o.i, 18, fg);
  await tx(b, s, "type-body", fg, { name: "文字" });
  if (o.fill) fillW(b);
  return b;
}
// 输入框：标签在上，框内占位或值；o.right 右侧附加文字，o.multi 多行高度
async function input(col, label, val, o = {}) {
  const w = AL(col, "输入 / " + (label || val).slice(0, 12), "VERTICAL", { gap: 6 }); fillW(w);
  if (label) await tx(w, label, "type-caption", P.text2, { name: "标签" });
  const f = AL(w, "框", "HORIZONTAL", { gap: 8, pad: [o.multi ? 12 : 0, 14, 0, 14], fill: solid(o.bg || P.fill2), r: o.multi ? 14 : 12, cross: o.multi ? "MIN" : "CENTER" }); fillW(f);
  f.layoutSizingVertical = "FIXED"; f.resize(f.width, o.multi || (P === TK.android ? 48 : 38));
  if (o.focus) strokeIt(f, P.accent);
  await tx(f, val, "type-body", o.ph ? P.text3 : P.text, { fill: true, lines: o.multi ? 4 : 1, name: o.ph ? "占位" : "值" });
  if (o.right) await tx(f, o.right, "type-caption", o.rc || P.text3, { name: "右侧" });
  if (o.ri) ico(f, o.ri, 18, P.text3);
  return w;
}
function avatar(parent, d, letter) {
  const a = box(parent, "头像", d, d, solid("#EFE5D5"), d / 2);
  return tx(a, letter || "Y", d > 50 ? "type-page-title" : "type-card-title", "#6B4E2E", { align: "CENTER", name: "首字" }).then(() => a);
}
async function chipT(parent, s, on) {
  const c = AL(parent, "类别 / " + s, "HORIZONTAL", { pad: [6, 12, 6, 12], fill: solid(on ? P.text : P.card), r: 16, cross: "CENTER" }); if (!on) strokeIt(c);
  await tx(c, s, "type-body", on ? "#FFFFFF" : P.text); return c;
}
// 区块：同名 Section 原地清空重画（位置不动）；第一次建时放到页面现有内容下方
async function section(page, name) {
  let s = page.children.find(n => n.name === name && (n.type === "SECTION" || n.type === "FRAME"));
  const fresh = !s;
  if (s) for (const k of [...s.children]) k.remove();
  else {
    try { s = figma.createSection(); } catch (e) { s = figma.createFrame(); s.fills = []; s.clipsContent = false; }
    page.appendChild(s); s.name = name;
    s.x = 0; s.y = Math.round(Math.max(0, ...page.children.filter(n => n !== s).map(n => n.y + n.height)) + 400);
  }
  return { s, fresh };
}
function fitSection(s, page) {
  const w = Math.max(...s.children.map(n => n.x + n.width)) + 80, h = Math.max(...s.children.map(n => n.y + n.height)) + 80;
  if (s.type === "SECTION") s.resizeWithoutConstraints(w, h); else s.resize(w, h);
  for (let i = 0; i < 20; i++) {
    const hit = page.children.filter(n => n !== s && n.x < s.x + s.width && n.x + n.width > s.x && n.y < s.y + s.height && n.y + n.height > s.y);
    if (!hit.length) break; s.y = Math.round(Math.max(...hit.map(n => n.y + n.height)) + 400);
  }
  return { id: s.id, x: s.x, y: s.y, w: Math.round(s.width), h: Math.round(s.height) };
}
// 帧上方标注（不是界面文字）：标题 + 抄自哪里
function label(sec, title, note, x, y, w) {
  const g = AL(sec, "settings/标注 · " + title.slice(0, 30), "VERTICAL", { gap: 4 });
  g.counterAxisSizingMode = "FIXED"; g.resize(w, 10); g.primaryAxisSizingMode = "AUTO";
  T(g, title, 22, INK, MD, { fill: true }); if (note) T(g, note, 14, GREY, R, { fill: true, lh: 135 });
  g.x = x; g.y = y - g.height - 14; return g;
}
// Android 全屏设置页：系统状态栏 + 内容栏（自动高度）+ 手势条；build(col, f) 画内容，o.overlay(f) 画弹窗/弹层
async function aScreen(sec, name, x, y, build, o = {}) {
  P = TK.android;
  const f = figma.createFrame(); f.name = name; f.resize(P.W, P.H); f.fills = [solid(P.page)]; f.clipsContent = true; sec.appendChild(f); f.x = x; f.y = y;
  const sb = figma.createFrame(); sb.name = "系统状态栏"; sb.resize(P.W, 36); sb.fills = []; f.appendChild(sb);
  const tm = await tx(sb, "9:41", "type-caption", P.text, { name: "时间" }); tm.x = 24; tm.y = 10;
  const st = svg(sb, `<svg xmlns="http://www.w3.org/2000/svg" width="52" height="14" viewBox="0 0 52 14" fill="${P.text}"><rect x="0" y="9" width="3" height="5" rx="1"/><rect x="5" y="6" width="3" height="8" rx="1"/><rect x="10" y="3" width="3" height="11" rx="1"/><rect x="15" y="0" width="3" height="14" rx="1"/><rect x="26" y="2" width="22" height="10" rx="2.5" fill="none" stroke="${P.text}" stroke-width="1.4"/><rect x="28.5" y="4.5" width="15" height="5" rx="1"/><rect x="49" y="5" width="2" height="4" rx="1"/></svg>`, "信号与电量");
  st.x = P.W - 76; st.y = 11;
  const col = AL(f, "内容栏", "VERTICAL", { gap: 8 }); col.counterAxisSizingMode = "FIXED"; col.resize(P.W - 2 * P.PADX, 10); col.primaryAxisSizingMode = "AUTO"; col.x = P.PADX; col.y = 44;
  await build(col, f);
  if (!o.fixed) f.resize(P.W, Math.max(P.H, Math.ceil(col.y + col.height + 40)));
  if (o.overlay) { P = TK.android; await o.overlay(f); }
  const hb = figma.createRectangle(); hb.name = "手势条"; hb.resize(120, 4); hb.cornerRadius = 2; hb.fills = [solid(o.overlay ? "#FFFFFF" : P.text, o.overlay ? 0.9 : 0.85)]; f.appendChild(hb);
  hb.x = (P.W - 120) / 2; hb.y = f.height - 12;
  NAMES[name] = f.id; return f;
}
function scrim(f) { const s = figma.createRectangle(); s.name = "遮罩"; s.resize(f.width, f.height); s.fills = [solid("#000000", 0.4)]; f.appendChild(s); s.x = 0; s.y = 0; return s; }
// 居中确认框：标题、正文、右对齐文字按钮（[文字, tone]），destructive 用 danger 色
async function dialog(f, title, body, buttons, o = {}) {
  scrim(f);
  const w = o.w || (f.width > 1000 ? 420 : f.width - 48);
  const d = AL(f, "确认框", "VERTICAL", { gap: 12, pad: [24, 24, 16, 24], fill: solid(P.card), r: 28 }); d.counterAxisSizingMode = "FIXED"; d.resize(w, 10); d.primaryAxisSizingMode = "AUTO";
  await tx(d, title, "type-card-title", P.text, { fill: true, name: "标题" });
  for (const b of [].concat(body)) await tx(d, b, "type-body", P.text2, { fill: true, name: "正文" });
  if (o.extra) await o.extra(d);
  const br = AL(d, "按钮行", "HORIZONTAL", { gap: 8, align: "MAX", cross: "CENTER", pad: [8, 0, 0, 0] }); fillW(br);
  for (const [s, tone] of buttons) { const b = AL(br, "按钮 / " + s, "HORIZONTAL", { pad: [10, 12, 10, 12], r: 20 }); await tx(b, s, "type-body", tone === "danger" ? P.danger : P.accent, { name: "文字" }); }
  d.x = Math.round((f.width - w) / 2); d.y = Math.round((Math.min(f.height, o.h || P.H) - d.height) / 2);
  return d;
}
// 底部弹层：顶部抓手 + build(sheet)
async function sheet(f, build) {
  scrim(f);
  const s = AL(f, "底部弹层", "VERTICAL", { gap: 12, pad: [10, 20, 32, 20], fill: solid(P.card), cross: "MIN" }); s.counterAxisSizingMode = "FIXED"; s.resize(f.width, 10); s.primaryAxisSizingMode = "AUTO";
  s.topLeftRadius = s.topRightRadius = 28;
  const gw = AL(s, "抓手行", "HORIZONTAL", { align: "CENTER" }); fillW(gw); box(gw, "抓手", 36, 4, solid(P.fill3), 2);
  await build(s);
  s.x = 0; s.y = f.height - s.height; return s;
}
// 云主机面板（Android 与 macOS 共用）：o.updateArmed = 立即更新钮处于「再点一次确认」（照 Grok Bot：更新二次点击，重置走确认弹窗）
async function cloudPanel(col, o = {}) {
  const c = cardBox(col, "当前主机", [16, 16, 16, 16]); c.itemSpacing = 6;
  const t = AL(c, "名字与状态", "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(t);
  ico(t, "server", 24); await tx(t, "heyi", "type-card-title", P.text, { fill: true, name: "主机名" });
  const s = AL(t, "状态", "HORIZONTAL", { gap: 6, cross: "CENTER" }); dot(s, P.green, 8); await tx(s, "在线", "type-caption", P.text2);
  await tx(c, "Ubuntu 24.04 · 8 核 32 GB · 无 GPU", "type-caption", P.text3, { fill: true, name: "规格" });
  await tx(c, "47.243.12.8 · 当前主机", "type-caption", P.text3, { fill: true, name: "地址" });
  await sec(col, "更新");
  const u = cardBox(col, "更新", [16, 16, 16, 16]); u.itemSpacing = 10;
  await tx(u, "当前版本 0.9.3，0.9.4 可以更新。", "type-body", P.text, { fill: true });
  await tx(u, "更新时云主机会重启。聊天记录、文件、登录状态和已安装的应用都会保留。", "type-caption", P.text3, { fill: true });
  const br = AL(u, "按钮行", "HORIZONTAL", { gap: 10 }); fillW(br);
  await btn(br, o.updateArmed ? "再点一次确认" : "立即更新", o.updateArmed ? "danger" : "primary"); await btn(br, "定时更新", "secondary", { i: "clock" });
  if (o.updateArmed) await tx(u, "3 秒内再点一次才会更新", "type-caption", P.danger, { fill: true });
  await sec(col, "重置");
  const z = cardBox(col, "重置", [16, 16, 16, 16]); z.itemSpacing = 10;
  await tx(z, "云主机卡住时可以从头来过。会按最近一次保存的快照重建，还没同步到快照的工作会丢失，已安装的应用和软件包会被移除。", "type-caption", P.text3, { fill: true });
  await btn(z, "重置", "dangerSoft");
  await sec(col, "其他云主机");
  await group(col, "其他云主机", [{ i: "swap", t: "换主机并迁移数据" }, { i: "plus", t: "添加云主机", tone: "accent" }]);
}
// 模型面板（Android 与 macOS 共用）：来源三选一 + 已添加的 key；o.empty = 云主机上没有可用模型（PRD 补D6-07）
async function modelPanel(col, o = {}) {
  await sec(col, "模型来源");
  await group(col, "模型来源", [
    { t: "平台模型", s: "Qwen3.8-Flash · 今日剩余 63%", end: "radio-on" },
    o.empty ? { t: "云主机上部署的模型", s: "heyi 上的 Ollama · 还没有下载模型", end: "none", trail: r => tx(r, "不可选", "type-caption", P.text3) }
      : { t: "云主机上部署的模型", s: "heyi 上的 Ollama · 发现 2 个模型", end: "radio" },
    { t: "自己的 API key", s: "DeepSeek · sk-••••3fa2", end: "radio" },
  ]);
  if (o.empty) {
    const e = cardBox(col, "没有可用模型", [20, 16, 20, 16]); e.itemSpacing = 10; e.counterAxisAlignItems = "CENTER";
    ico(e, "cpu", 28, P.text3);
    await tx(e, "heyi 上还没有可用的模型", "type-card-title", P.text, { fill: true, align: "CENTER" });
    await tx(e, "在 heyi 上用 Ollama 下载一个模型，Puse 会自动发现。在这之前先用平台模型或自己的 API key。", "type-caption", P.text3, { fill: true, align: "CENTER" });
    await btn(e, "重新扫描", "secondary", { i: "refresh" });
  }
  await sec(col, "已添加的 API key");
  await group(col, "已添加的 key", [{ t: "DeepSeek", s: "sk-••••3fa2 · 保存在 heyi", v: "可用", dot: P.green }, { i: "plus", t: "添加 API key", tone: "accent", end: "none" }]);
}
// 自带 key 表单（PRD S4-K）；o.fail = 测试失败态（key 框红框 + 行内红字 + 重试）
async function keyForm(col, o = {}) {
  const c = cardBox(col, "添加 API key", [16, 16, 16, 16]); c.itemSpacing = 14;
  await input(c, "服务商", "DeepSeek", { ri: "expand" });
  const k = await input(c, "API key", "sk-••••••••••••", { right: "获取 key", rc: P.accent });
  if (o.fail) { strokeIt(k.children[1], P.danger); await tx(k, "测试失败：DeepSeek 返回 401，key 不对或已失效。", "type-caption", P.danger, { fill: true, name: "错误" }); }
  await input(c, "接口地址（可选）", "https://api.deepseek.com/v1");
  await tx(c, "实际请求：https://api.deepseek.com/v1/chat/completions", "type-caption", P.text3, { fill: true });
  await input(c, "模型", "deepseek-v4.1", { right: "刷新", rc: P.accent });
  await tx(c, "key 会保存在 heyi 上，不会上传到平台。", "type-caption", P.text3, { fill: true });
  await btn(c, o.fail ? "重试" : "测试并保存", "primary", { fill: true, i: o.fail ? "refresh" : undefined });
}
