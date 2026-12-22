// 「9 工作流」页公共函数（改自 collab/bots-groups/lib.js）：找或建页、颜色变量、type token、图标实例、Android 帧外壳（克隆 chat-messages 帧的状态栏/顶部栏/输入栏/底栏）。
// 用法：run.sh 把本文件和某个 fN.js 拼起来交给 figma-mcp.mjs use_figma；每个 fN.js 末尾 return 结果。
// 需要：Familiar 文件 UmuhRkGShhFgNfXJaKD1ag 的变量集合 muse、文字样式 type-*、图标页 icon/*、2 Android 页的 281:4169 聊天帧。
const PAGE_NAME = "9 工作流";
let page = figma.root.children.find(p => p.name === PAGE_NAME);
if (!page) { page = figma.createPage(); page.name = PAGE_NAME; }
await figma.setCurrentPageAsync(page);
const V = { bg: "VariableID:83:219", bg2: "VariableID:83:220", fill: "VariableID:83:221", fill3: "VariableID:83:222", sidebar: "VariableID:83:223",
  text: "VariableID:83:224", text2: "VariableID:83:225", accent: "VariableID:83:226", ububble: "VariableID:83:227", abubble: "VariableID:83:228",
  danger: "VariableID:83:229", success: "VariableID:83:230", warning: "VariableID:83:231", fillWarn: "VariableID:83:233" };
const TS = { page: "S:98a706e6ac67ba99867737cc488c2860da6c55d6,", section: "S:dc743e6815db7aeae242e6457280f349fb1d773b,", card: "S:3952c133be100179a14336ec4048aa2dd7040eb8,",
  body: "S:46abb424531fa6c60976aefce4de7adeb38ce9fc,", caption: "S:a2f9aac1665e1d7f03ff19e3afef9a54550b44a0,", group: "S:6a8c61f9a43922078a7f53cba40ac9d8663929a7," };
const withTimeout = (p, ms) => Promise.race([p, new Promise(r => setTimeout(r, ms))]);
for (const st of ["Regular", "Medium", "Bold"]) await withTimeout(figma.loadFontAsync({ family: "Noto Sans SC", style: st }), 3000);
const _vars = {};
async function paint(vid, opacity = 1) {
  const v = _vars[vid] || (_vars[vid] = await figma.variables.getVariableByIdAsync(vid));
  const p = figma.variables.setBoundVariableForPaint({ type: "SOLID", color: { r: 0, g: 0, b: 0 } }, "color", v);
  return opacity === 1 ? p : { ...p, opacity };
}
async function text(parent, s, { style = "body", color = V.text, x = 0, y = 0, w = null, name = null } = {}) {
  const t = figma.createText(); t.fontName = { family: "Noto Sans SC", style: "Regular" };
  await t.setTextStyleIdAsync(TS[style]); t.characters = s; t.fills = [await paint(color)]; t.textAlignHorizontal = "LEFT";
  if (w) { t.textAutoResize = "HEIGHT"; t.resize(w, t.height); }
  if (name) t.name = name;
  parent.appendChild(t); t.x = x; t.y = y; return t;
}
async function rect(parent, { x = 0, y = 0, w, h, r = 0, color = V.fill3, name = "块", opacity = 1, stroke = null }) {
  const n = figma.createFrame(); n.name = name; n.resize(w, h); n.cornerRadius = r; n.fills = [await paint(color)]; n.opacity = opacity;
  if (stroke) { n.strokes = [await paint(stroke)]; n.strokeWeight = 1; }
  n.clipsContent = false; parent.appendChild(n); n.x = x; n.y = y; return n;
}
const _icons = {};
async function icon(parent, name, { x, y, size = 24, color = V.text } = {}) {
  if (!_icons.loaded) {
    const ip = figma.root.children.find(p => p.id === "178:29"); await ip.loadAsync();
    for (const c of ip.findAll(n => n.type === "COMPONENT" && n.name.startsWith("icon/"))) _icons[c.name.slice(5)] = c;
    _icons.loaded = true;
  }
  const c = _icons[name]; if (!c) throw new Error("没有图标 " + name);
  const i = c.createInstance(); i.name = "icon/" + name; parent.appendChild(i); i.x = x; i.y = y;
  if (size !== i.width) i.rescale(size / i.width);
  const p = await paint(color);
  for (const v of i.findAll(n => "strokes" in n)) { if (v.strokes && v.strokes.length) v.strokes = [p]; if (v.fills && v.fills.length && v.type !== "FRAME") v.fills = [p]; }
  return i;
}
// 头像：圆形底 + 首字
async function avatar(parent, ch, { x, y, size = 32, color = V.fill3 } = {}) {
  const a = await rect(parent, { x, y, w: size, h: size, r: size / 2, color, name: "头像 " + ch });
  const t = await text(a, ch, { style: size >= 40 ? "card" : "caption", color: V.text });
  t.x = (size - t.width) / 2; t.y = (size - t.height) / 2; return a;
}
let _src = null;
async function src() {
  if (!_src) { const p2 = figma.root.children.find(p => p.id === "1:3"); await p2.loadAsync(); _src = await figma.getNodeByIdAsync("281:4169"); }
  return _src;
}
async function cloneFrom(parent, childName, y = null) {
  const s = await src(); const n = s.children.find(c => c.name.startsWith(childName)).clone(); parent.appendChild(n);
  if (y != null) n.y = y; return n;
}
// 建帧（同名先删）：idx 决定横向位置，row 决定行；上方 24px 标题
async function screen(name, idx, row = 0, h = 915) {
  for (const n of page.children.filter(n => n.name === name || n.name === name + " · 标题")) n.remove();
  const X = idx * 532, Y = row * 1160 + 60;
  const lab = await text(page, name, { style: "page", x: X, y: Y - 48, name: name + " · 标题" });
  const f = figma.createFrame(); f.name = name; f.resize(412, h); f.fills = [await paint(V.bg)]; f.clipsContent = true;
  page.appendChild(f); f.x = X; f.y = Y; return f;
}
async function statusBar(f) { return cloneFrom(f, "状态栏", 0); }
// 主壳顶部栏（汉堡 + Familiar 标识 + ⋯）与底栏
async function shellTop(f) { return cloneFrom(f, "顶部栏", 30); }
async function bottomTabs(f) { return cloneFrom(f, "底栏", 827); }
// 输入栏：克隆后改占位
async function composer(f, placeholder, y = 761) {
  const n = await cloneFrom(f, "输入栏", y);
  for (const t of n.findAll(x => x.type === "TEXT")) { if (/发消息|消息|Message/.test(t.characters)) { await figma.loadFontAsync(t.fontName); t.characters = placeholder; } }
  return n;
}
// 二级页标题行：返回 + 标题（居左）+ 右侧图标
async function titleRow(f, title, { y = 30, right = null, sub = null, avatars = null } = {}) {
  const r = await rect(f, { x: 0, y, w: 412, h: 56, color: V.bg, name: "标题行" });
  await icon(r, "back", { x: 12, y: 16 });
  let tx = 52;
  if (avatars) { for (const [i, ch] of avatars.entries()) await avatar(r, ch, { x: 52 + i * 18, y: 14, size: 28, color: i % 2 ? V.ububble : V.fill3 }); tx = 52 + avatars.length * 18 + 18; }
  await text(r, title, { style: "card", x: tx, y: sub ? 8 : 17 });
  if (sub) await text(r, sub, { style: "caption", color: V.text2, x: tx, y: 30 });
  if (right) await icon(r, right, { x: 376, y: 16 });
  return r;
}
async function divider(f, y, x = 16, w = 380) { return rect(f, { x, y, w, h: 1, color: V.fill3, name: "分隔线" }); }
// 列表行：图标/头像 + 主文字 + 副文字 + 右侧
async function row(f, y, { ic = null, av = null, title, sub = null, right = null, rightText = null, rightColor = V.text2, h = 56, x = 0, w = 412, titleColor = V.text } = {}) {
  const r = await rect(f, { x, y, w, h, color: V.bg, name: "行 · " + title });
  let tx = 16;
  if (ic) { await icon(r, ic, { x: 16, y: (h - 24) / 2, color: V.text }); tx = 56; }
  if (av) { await avatar(r, av, { x: 16, y: (h - 32) / 2 }); tx = 60; }
  await text(r, title, { style: "body", color: titleColor, x: tx, y: sub ? h / 2 - 20 : (h - 21) / 2 });
  if (sub) await text(r, sub, { style: "caption", color: V.text2, x: tx, y: h / 2 + 2, w: w - tx - 80 });
  if (right) await icon(r, right, { x: w - 40, y: (h - 20) / 2, size: 20, color: V.text2 });
  if (rightText) { const t = await text(r, rightText, { style: "body", color: rightColor, y: (h - 21) / 2 }); t.x = w - 16 - t.width - (right ? 28 : 0); }
  return r;
}
async function button(parent, label, { x, y, w, h = 44, kind = "secondary", disabled = false } = {}) {
  const b = await rect(parent, { x, y, w, h, r: 12, color: kind === "primary" ? V.accent : V.fill3, name: "按钮 · " + label, opacity: disabled ? 0.4 : 1 });
  const t = await text(b, label, { style: "card", color: kind === "primary" ? V.bg : kind === "danger" ? V.danger : V.text });
  t.x = (w - t.width) / 2; t.y = (h - t.height) / 2; return b;
}
async function chip(parent, label, { x, y } = {}) {
  const c = await rect(parent, { x, y, w: 10, h: 32, r: 16, color: V.ububble, name: "chip · " + label });
  const t = await text(c, label, { style: "body", x: 12, y: 5 });
  await icon(c, "close", { x: 12 + t.width + 6, y: 8, size: 16, color: V.text2 });
  c.resize(12 + t.width + 6 + 16 + 10, 32); return c;
}
// 气泡：作者行（Bot 头像 + 名字）可选
async function bubble(f, s, { y, user = false, author = null, authorCh = null, w = 280 } = {}) {
  let top = y;
  if (author) { await avatar(f, authorCh || author[0], { x: 16, y, size: 20, color: V.fill3 }); await text(f, author, { style: "caption", color: V.text2, x: 42, y: y + 2, name: "作者行" }); top = y + 26; }
  const b = await rect(f, { x: 0, y: top, w, h: 10, r: 18, color: user ? V.ububble : V.abubble, name: user ? "气泡 / 用户" : "气泡 / Bot" });
  const t = await text(b, s, { style: "body", x: 14, y: 10, w: w - 28 });
  const bw = Math.min(w, Math.ceil(t.width) + 28); b.resize(bw, t.height + 20);
  b.x = user ? 412 - 16 - bw : 16;
  return top + b.height;
}
async function typing(f, name, ch, y) {
  await avatar(f, ch, { x: 16, y, size: 20 });
  const d = await rect(f, { x: 42, y: y - 2, w: 44, h: 24, r: 12, color: V.abubble, name: "输入中点" });
  for (let i = 0; i < 3; i++) await rect(d, { x: 10 + i * 9, y: 9, w: 6, h: 6, r: 3, color: V.text2, name: "点" });
  await text(f, name + " 正在输入…", { style: "caption", color: V.text2, x: 94, y: y + 2 });
}
// 底部弹层外壳
async function sheet(f, y, h) {
  await rect(f, { x: 0, y: 0, w: 412, h: 915, color: V.text, opacity: 0.32, name: "遮罩" });
  const s = await rect(f, { x: 0, y, w: 412, h, r: 24, color: V.bg, name: "弹层" });
  await rect(s, { x: 186, y: 8, w: 40, h: 4, r: 2, color: V.fill3, name: "把手" });
  return s;
}
async function toggle(parent, on, { x, y }) {
  const t = await rect(parent, { x, y, w: 44, h: 26, r: 13, color: on ? V.accent : V.fill3, name: on ? "开关 · 开" : "开关 · 关" });
  await rect(t, { x: on ? 20 : 2, y: 2, w: 22, h: 22, r: 11, color: V.bg, name: "钮" }); return t;
}
// ---- 工作流页专用 ----
const STATUS = { running: ["运行中", V.accent], done: ["已完成", V.success], failed: ["失败", V.danger], stopped: ["已停止", V.text2], pending: ["等待中", V.text2], cached: ["沿用上次", V.text2] };
async function dot(parent, st, { x, y, size = 8 } = {}) {
  return rect(parent, { x, y, w: size, h: size, r: size / 2, color: STATUS[st][1], name: "状态点 · " + STATUS[st][0] });
}
async function progress(parent, done, total, { x, y, w }) {
  const tr = await rect(parent, { x, y, w, h: 4, r: 2, color: V.fill3, name: "进度条" });
  if (total) await rect(tr, { x: 0, y: 0, w: Math.max(4, Math.round(w * done / total)), h: 4, r: 2, color: V.accent, name: "已完成" });
  return tr;
}
async function note(f, s, y = 930) { return text(f, s, { style: "caption", color: V.text2, x: 0, y, w: 412, name: "说明" }); }
// 卡片外壳（同审批卡：fill + 细边）
async function card(parent, { x = 16, y, w = 380, h = 100, name = "卡片" }) {
  return rect(parent, { x, y, w, h, r: 16, color: V.fill, stroke: V.fill3, name });
}
