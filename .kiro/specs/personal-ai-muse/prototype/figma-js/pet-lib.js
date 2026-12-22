// 干什么：噗噗形象页（「7 噗噗形象」）的 use_figma 公共函数：建页、字体、文字、卡片、导入 SVG 并给毛边加质感
// 怎么跑：由 pet-build.py 拼到 pet-*.js 前面（同时注入 const SVG = {...}），整段作为 use_figma 的 code 执行
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag；配色沿用 Puse（INK #111112、GREY #6B6E73、卡片白、浅灰底）
let page = figma.root.children.find(p => p.name === "7 噗噗形象");
if (!page) { page = figma.createPage(); page.name = "7 噗噗形象"; }
await page.loadAsync();
await figma.setCurrentPageAsync(page);
const av = await figma.listAvailableFontsAsync();
const FAM = av.some(f => f.fontName.family === "Noto Sans SC") ? "Noto Sans SC" : "Inter";
async function font(style) {
  const f = av.find(x => x.fontName.family === FAM && x.fontName.style === style) || av.find(x => x.fontName.family === FAM);
  await figma.loadFontAsync(f.fontName); return f.fontName;
}
const R = await font("Regular"), MD = await font("Medium"), BD = await font("Bold");
const rgb = h => { const n = parseInt(h.slice(1), 16); return { r: ((n >> 16) & 255) / 255, g: ((n >> 8) & 255) / 255, b: (n & 255) / 255 }; };
const solid = (h, o = 1) => ({ type: "SOLID", color: rgb(h), opacity: o });
const INK = "#111112", GREY = "#6B6E73", BG = "#F4F2EF", ACC = "#F08A4B";

// 同名顶层帧先删再建，脚本可重跑
function section(name, x, y, w, h, fill = "#FFFFFF") {
  page.children.filter(n => n.name === name).forEach(n => n.remove());
  const f = figma.createFrame();
  f.name = name; f.x = x; f.y = y; f.resize(w, h);
  f.fills = [solid(fill)]; f.cornerRadius = 32; f.clipsContent = false;
  page.appendChild(f); return f;
}
function T(parent, s, size, x, y, o = {}) {
  const t = figma.createText();
  t.fontName = o.f || R; t.fontSize = size; t.characters = s;
  t.fills = [solid(o.c || INK)];
  t.lineHeight = { unit: "PERCENT", value: o.lh || 150 };
  t.textAlignHorizontal = o.align || "LEFT";
  parent.appendChild(t); t.x = x; t.y = y;
  if (o.w) { t.textAutoResize = "HEIGHT"; t.resize(o.w, t.height); } else t.textAutoResize = "WIDTH_AND_HEIGHT";
  return t;
}
function rect(parent, x, y, w, h, fill, r = 0, name = "块") {
  const n = figma.createRectangle(); n.name = name; n.x = x; n.y = y; n.resize(w, h);
  n.fills = [typeof fill === "string" ? solid(fill) : fill]; n.cornerRadius = r; parent.appendChild(n); return n;
}
function head(parent, title, sub) {
  T(parent, title, 32, 56, 48, { f: BD });
  if (sub) T(parent, sub, 16, 56, 100, { c: GREY, w: parent.width - 112 });
}
// 导入一张噗噗 SVG，缩放到 size 宽；毛边（id=fur）加噪点质感，光晕（id=halo）加模糊
let furFx = null;
function pet(parent, key, x, y, size, name) {
  const n = figma.createNodeFromSvg(SVG[key]);
  n.name = name || ("pet/" + key);
  const k = size / n.width; n.rescale(k);
  parent.appendChild(n); n.x = x; n.y = y;
  for (const h of n.findAll(c => c.name === "halo")) h.effects = [{ type: "LAYER_BLUR", radius: 14 * k, visible: true }];
  for (const c of n.findAll(c => c.name === "fur")) {
    if (furFx === null) {
      try { c.effects = [{ type: "TEXTURE", noiseSize: 1.2, radius: 2.4 * k, clipToShape: false, visible: true }]; furFx = c.effects; }
      catch (e) { furFx = [{ type: "INNER_SHADOW", color: { r: 1, g: 1, b: 1, a: 0.35 }, offset: { x: -2, y: -3 }, radius: 6, spread: 0, visible: true, blendMode: "NORMAL" }]; c.effects = furFx; }
    } else c.effects = furFx;
  }
  return n;
}
// 一张带图和说明的小卡：图在上，标题 + 说明在下
function card(parent, key, x, y, w, title, desc, size) {
  const g = figma.createFrame(); g.name = "卡 " + title; g.x = x; g.y = y; g.resize(w, 10);
  g.fills = [solid(BG)]; g.cornerRadius = 24; g.clipsContent = false; parent.appendChild(g);
  const s = size || w - 60;
  pet(g, key, (w - s) / 2, 18, s);
  const ty = 18 + s * 248 / 240 + 6;
  T(g, title, 18, 20, ty, { f: BD });
  const d = T(g, desc, 13.5, 20, ty + 30, { c: GREY, w: w - 40 });
  g.resize(w, d.y + d.height + 20);
  return g;
}
