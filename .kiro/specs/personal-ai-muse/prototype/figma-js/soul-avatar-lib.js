// 干什么：soul-avatar use_figma 共用辅助：在已有页面里按名字取 / 建 "soul-avatar/" 开头的顶层 frame（幂等，只清自己的子节点）、放 SVG 形象、写字（套 text styles type-*）
// 怎么跑：由 soul-avatar-run.sh 拼在 out/soul-avatar-geom-<批>.js 之后、各批脚本之前，整段作为 use_figma code 执行
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag 的 `0 令牌与组件`（设计稿）、`1 macOS`（桌面挂载）、`2 Android`（手机挂载）三页；不碰别的节点
const PFX = "soul-avatar/";
const PG = {};
for (const k of ["0", "1", "2"]) { PG[k] = figma.root.children.find(p => p.name.startsWith(k + " ")); await PG[k].loadAsync(); }
// 区域原点：本页 "soul-avatar/标题" 的位置；还没有就建在本页其他内容下方 240（各批共用同一原点）
const ORG = {};
async function origin(k) {
  if (ORG[k]) return ORG[k];
  const pg = PG[k];
  let t = pg.children.find(n => n.name === PFX + "标题");
  if (!t) {
    const rest = pg.children.filter(n => !n.name.startsWith(PFX));
    t = figma.createText(); pg.appendChild(t); t.name = PFX + "标题";
    await figma.loadFontAsync({ family: FAM, style: "Bold" }); t.fontName = { family: FAM, style: "Bold" }; t.fontSize = 40; t.fills = [solid(INK)];
    t.characters = "soul 形象与动作（规格 specs/agent-soul-avatar.md；F29）";
    t.x = Math.min(0, ...rest.map(n => n.x)); t.y = Math.max(0, ...rest.map(n => n.y + n.height)) + 240;
  }
  return (ORG[k] = { x: t.x, y: t.y + 120 });
}
const av = await figma.listAvailableFontsAsync();
const FAM = av.some(f => f.fontName.family === "Noto Sans SC") ? "Noto Sans SC" : "Inter";
async function font(style) {
  const f = av.find(x => x.fontName.family === FAM && x.fontName.style === style) || av.find(x => x.fontName.family === FAM);
  await figma.loadFontAsync(f.fontName);
  return f.fontName;
}
const R = await font("Regular"), MD = await font("Medium"), BD = await font("Bold");
const rgb = h => { const n = parseInt(h.slice(1), 16); return { r: ((n >> 16) & 255) / 255, g: ((n >> 8) & 255) / 255, b: (n & 255) / 255 }; };
const solid = (h, o = 1) => ({ type: "SOLID", color: rgb(h), opacity: o });
const INK = "#111112", GREY = "#6B6E73", LINE = "#E3E5EA", BG = "#FFFFFF", DARK = "#16181D";
const shots = [];
// 结果里逐帧列名字、子节点数、文字数，便于核对 bubble / tiers / tap 等有没有画全
const shotList = () => shots.map(f => ({ id: f.id, name: f.name, children: f.children.length, texts: f.findAll(n => n.type === "TEXT").length }));

// text styles：按字号选最近的 type-*，同步写入它的字体、字号、行高，最后 styled() 统一挂上样式（异步）
const STY = {}; for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); STY[s.name] = s; }
const pend = [];
function pickStyle(size, fnt) { return size >= 20 ? "type-page-title" : size >= 15 ? "type-card-title" : size >= 13 ? (fnt === R ? "type-body" : "type-section") : fnt === R ? "type-caption" : "type-section"; }
async function styled() { for (const [t, s] of pend) { const c = t.fills; await t.setTextStyleIdAsync(s.id); t.fills = c; } pend.length = 0; }
// 顶层 frame：页 k 上按名字（加前缀）找，没有就建；有就清空子节点（幂等）。x / y 相对本页区域原点。返回 frame
async function top(name, x, y, w, h, fill = BG, k = "0") {
  const pg = PG[k], o = await origin(k);
  let f = pg.children.find(n => n.type === "FRAME" && n.name === PFX + name);
  if (!f) { f = figma.createFrame(); f.name = PFX + name; pg.appendChild(f); }
  for (const c of [...f.children]) c.remove();
  f.x = o.x + x; f.y = o.y + y; f.resize(w, h); f.fills = [solid(fill)]; f.clipsContent = true;
  shots.push(f);
  return f;
}
// 文字（绝对定位）
function T(parent, s, x, y, size = 13, color = INK, fnt = R, o = {}) {
  const t = figma.createText();
  const st = o.raw ? null : STY[pickStyle(size, fnt)];
  if (st) { t.fontName = st.fontName; t.fontSize = st.fontSize; t.lineHeight = st.lineHeight; pend.push([t, st]); }
  else { t.fontName = fnt; t.fontSize = size; t.lineHeight = { unit: "PERCENT", value: o.lh ?? 140 }; }
  t.characters = s; t.fills = [solid(color)];
  t.textAlignHorizontal = o.align ?? "LEFT";
  parent.appendChild(t);
  if (o.w) { t.textAutoResize = "HEIGHT"; t.resize(o.w, t.height); } else t.textAutoResize = "WIDTH_AND_HEIGHT";
  t.x = x; t.y = y;
  return t;
}
// 形象：SVG（viewBox 100）缩放到 size，命名便于检索
function A(parent, svg, x, y, size, name, opacity = 1) {
  const n = figma.createNodeFromSvg(svg);
  n.name = name; n.rescale(size / 100); n.x = x; n.y = y; n.opacity = opacity;
  parent.appendChild(n);
  return n;
}
// 一格：形象 + 下方说明（居左）
function cell(parent, svg, x, y, size, label, sub) {
  A(parent, svg, x, y, size, label);
  T(parent, label, x, y + size + 8, 12, INK, MD);
  if (sub) T(parent, sub, x, y + size + 26, 11, GREY, R, { w: Math.max(size, 120) });
}
function rect(parent, x, y, w, h, fill, r = 0, name = "底") {
  const n = figma.createRectangle(); n.name = name; n.x = x; n.y = y; n.resize(w, h); n.fills = [solid(fill)]; n.cornerRadius = r; parent.appendChild(n); return n;
}
// emoji 气泡（和产品同参数：直径 = max(min_px, size × size_ratio)，中心在 center%，左下尖角）
function bubble(parent, x0, y0, size, emoji, opacity = 1, scale = 1, dark = false) {
  const B = SOUL.bubble, d = Math.max(B.min_px, size * B.size_ratio) * scale;
  const cx = x0 + size * B.center[0] / 100, cy = y0 + size * B.center[1] / 100;
  const g = [];
  const tip = figma.createRectangle(); tip.resize(d * 0.28, d * 0.28); tip.cornerRadius = 2; tip.rotation = 45;
  tip.x = cx - d / 2 + d * 0.12; tip.y = cy + d / 2 - d * 0.18; tip.fills = [solid(dark ? B.bg_dark : B.bg_light)]; tip.opacity = opacity; parent.appendChild(tip); g.push(tip);
  const c = figma.createEllipse(); c.name = "气泡"; c.resize(d, d); c.x = cx - d / 2; c.y = cy - d / 2; c.fills = [solid(dark ? B.bg_dark : B.bg_light)];
  c.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.18 }, offset: { x: 0, y: 2 }, radius: 6, spread: 0, visible: true, blendMode: "NORMAL" }];
  c.opacity = opacity; parent.appendChild(c); g.push(c);
  const fs = Math.max(B.min_font, d * B.font_ratio);
  const t = T(parent, emoji, 0, 0, fs, INK, R, { lh: 100, raw: true }); t.x = cx - t.width / 2; t.y = cy - t.height / 2; t.opacity = opacity; g.push(t);
  return g;
}
const MOOD_ZH = { idle: "平静", listening: "倾听", thinking: "思考", working: "工作", happy: "开心", excited: "兴奋", surprised: "惊讶", concerned: "担心", sad: "难过", sleepy: "困", proud: "得意", playful: "调皮" };
const ACT_ZH = { nod: "点头", wave: "挥动", bounce: "弹跳", tilt: "歪头", look_away: "看向别处", sparkle: "冒星星", type: "打字（循环）", sleep: "睡觉（循环）", hop: "小跳", wink: "眨单眼", startle: "吓一跳", shake: "摇晃", sigh: "叹气", yawn: "哈欠", puff: "挺胸", glance: "看一眼", hearts: "冒爱心", dizzy: "晕", glint: "闪一下" };
