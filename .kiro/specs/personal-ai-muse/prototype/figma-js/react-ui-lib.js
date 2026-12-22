// 干什么：react-ui（消息操作菜单、心情、引用回复）原型共用部件：气泡、心情徽标、悬停栏、心情胶囊、完整选择器、菜单卡、引用块、预览卡、遮罩挖空
// 怎么跑：由 react-ui-run.sh 拼在 react-ui.js 前面执行；不单独执行。规格 ~/Documents/pam-muse-ref/specs/agent-react-ui.md
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag；本地 text styles type-*（PR #22）；字体 Noto Sans SC，emoji 同正文字体（自动回退）
const PFX = "react-ui/";
const INK = "#111112", SEC = "#5B5E62", TER = "#8E9196", LINE = "#E3E4E6", RED = "#C01F37", ACC = "#0064D4";
const AGENT = "#E9EAEB", USER = "#CBE5FF", PAGE = "#FAFAFA", WHITE = "#FFFFFF", HOVER = "#E9EAEB";
const av = await figma.listAvailableFontsAsync();
const FAM = av.some(f => f.fontName.family === "Noto Sans SC") ? "Noto Sans SC" : "Inter";
const pick = (fam, st) => av.find(x => x.fontName.family === fam && x.fontName.style === st) || av.find(x => x.fontName.family === fam);
const R = pick(FAM, "Regular").fontName, MD = pick(FAM, "Medium").fontName;
await figma.loadFontAsync(R); await figma.loadFontAsync(MD);
// emoji 用正文字体（同 cards-widgets），由 Figma 自动回退彩色 emoji；显式设 Noto Color Emoji 时截图里是空白
const EMF = R;
await figma.loadFontAsync(EMF);
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s; }
const rgb = h => { const n = parseInt(h.slice(1), 16); return { r: ((n >> 16) & 255) / 255, g: ((n >> 8) & 255) / 255, b: (n & 255) / 255 }; };
const solid = (h, o = 1) => ({ type: "SOLID", color: rgb(h), opacity: o });
const SHADOW = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.14 }, offset: { x: 0, y: 8 }, radius: 28, spread: 0, visible: true, blendMode: "NORMAL" }];
function AL(parent, name, dir, o = {}) {
  const f = figma.createFrame(); f.name = name; f.layoutMode = dir; f.itemSpacing = o.gap ?? 0;
  const p = o.pad ?? [0, 0, 0, 0]; [f.paddingTop, f.paddingRight, f.paddingBottom, f.paddingLeft] = p;
  f.fills = o.fill ? [solid(o.fill, o.op ?? 1)] : []; if (o.r != null) f.cornerRadius = o.r;
  f.primaryAxisAlignItems = o.align ?? "MIN"; f.counterAxisAlignItems = o.cross ?? "MIN"; f.clipsContent = false;
  parent.appendChild(f); f.primaryAxisSizingMode = "AUTO"; f.counterAxisSizingMode = "AUTO";
  if (o.shadow) f.effects = SHADOW;
  return f;
}
function box(parent, name, w, h, fill, r) {
  const f = AL(parent, name, "HORIZONTAL", { fill, r, align: "CENTER", cross: "CENTER" });
  f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(w, h); return f;
}
// 文字：套 text style 后再覆写颜色；一律居左。o.w 固定宽、o.lines 截断行数
async function TS(parent, s, st, color = INK, o = {}) {
  const t = figma.createText(); t.fontName = o.md ? MD : R; t.characters = s; t.fontSize = 14;
  parent.appendChild(t);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st].id);
  if (o.md) t.fontName = MD;
  if (o.italic) t.opacity = 0.9;
  t.fills = [solid(color)]; t.textAlignHorizontal = "LEFT";
  if (o.w) { t.textAutoResize = "HEIGHT"; t.resize(o.w, t.height); } else t.textAutoResize = "WIDTH_AND_HEIGHT";
  if (o.lines) { t.textTruncation = "ENDING"; t.maxLines = o.lines; }
  return t;
}
function EM(parent, e, size) {
  const t = figma.createText(); t.fontName = EMF; t.fontSize = size; t.characters = e; t.name = "emoji " + e;
  t.lineHeight = { unit: "PIXELS", value: Math.round(size * 1.2) }; t.textAutoResize = "WIDTH_AND_HEIGHT"; parent.appendChild(t); return t;
}
// 图标：线性 24 网格，stroke 2，按 size 缩放；路径为自绘（lucide 风格）
const IC = {
  emoji: "M12 2a10 10 0 1 0 0 20a10 10 0 1 0 0-20 M8 14s1.5 2 4 2 4-2 4-2 M9 9h.01 M15 9h.01",
  reply: "M9 17l-5-5 5-5 M4 12h11a5 5 0 0 1 5 5v2",
  copy: "M8 8h12v12H8z M4 16V4h12",
  trash: "M3 6h18 M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6 M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2",
  select: "M5 4h14 M12 4v16 M8 20h8",
  more: "M5 12h.01 M12 12h.01 M19 12h.01",
  plus: "M12 5v14 M5 12h14",
  x: "M18 6L6 18 M6 6l12 12",
  check: "M5 12l5 5 9-10",
  menu: "M4 6h16 M4 12h16 M4 18h16",
  send: "M12 19V5 M5 12l7-7 7 7",
};
function icon(parent, k, color = SEC, size = 20) {
  const paths = IC[k].split(" M").map((x, i) => `<path d="${i ? "M" : ""}${x}"/>`).join("");
  const n = figma.createNodeFromSvg(`<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${paths}</svg>`);
  n.name = "icon " + k; n.fills = []; n.rescale(size / 24); parent.appendChild(n); return n;
}
// 气泡：Puse 灰底左、用户浅蓝右；最大宽 maxW，文字居左
async function bubble(parent, who, text, maxW = 300) {
  const b = AL(parent, who === "user" ? "用户气泡" : "Puse 气泡", "HORIZONTAL", { pad: [10, 14, 10, 14], fill: who === "user" ? USER : AGENT, r: 20 });
  const t = await TS(b, text, "type-body", INK);
  if (t.width > maxW - 28) { t.textAutoResize = "HEIGHT"; t.resize(maxW - 28, t.height); }
  return b;
}
// 心情徽标：高 28、最小宽 38、白描边 2 = 背景色、底 = 助手气泡色；挂在气泡右下角 right 4 / bottom -20
function badge(frame, b, e, bg = PAGE) {
  const g = box(frame, "心情徽标 " + e, 38, 28, AGENT, 14); g.strokes = [solid(bg)]; g.strokeWeight = 2; g.strokeAlign = "OUTSIDE";
  EM(g, e, 16); const bb = b.absoluteBoundingBox, fb = frame.absoluteBoundingBox;
  g.x = bb.x - fb.x + bb.width - 4 - 38; g.y = bb.y - fb.y + bb.height - 8; return g;
}
// web 悬停栏：28×28 按钮、图标 20、间距 2；hot = 悬停中的那个键（底色 HOVER）
function rail(parent, keys, hot) {
  const r = AL(parent, "悬停栏", "HORIZONTAL", { gap: 2, cross: "CENTER" });
  for (const k of keys) { const b = box(r, "按钮 " + k, 28, 28, k === hot ? HOVER : null, 8); icon(b, k, SEC, 20); }
  return r;
}
async function tooltip(parent, s) {
  const t = AL(parent, "提示 " + s, "HORIZONTAL", { pad: [4, 8, 4, 8], fill: "#2B2D30", r: 6 }); await TS(t, s, "type-caption", WHITE); return t;
}
// 快捷心情胶囊：6 个 + 「+」；sel = 已选；btn 按钮边长、es emoji 字号
function capsule(parent, sel, btn = 28, es = 20) {
  const c = AL(parent, "快捷心情", "HORIZONTAL", { gap: 2, pad: [6, 10, 6, 10], fill: WHITE, r: 999, cross: "CENTER", shadow: true });
  for (const e of QUICK) { const b = box(c, "心情 " + e, btn, btn, e === sel ? HOVER : null, btn / 2); EM(b, e, es); }
  const p = box(c, "更多心情", btn, btn, null, btn / 2); icon(p, "plus", SEC, es - 2);
  return c;
}
// 完整选择器：页签 8 类 + 分类小标题 + 8 列网格；已选的加 accent 内圈和右上 ✓
async function picker(parent, L, W, cell, sel, mobile) {
  const f = AL(parent, "完整选择器", "VERTICAL", { gap: 8, pad: [mobile ? 8 : 10, 12, 12, 12], fill: WHITE, r: mobile ? 28 : 16, shadow: !mobile });
  f.counterAxisSizingMode = "FIXED"; f.resize(W, 10);
  if (mobile) { const h = box(f, "拖动条", W - 24, 12, null); const bar = figma.createRectangle(); bar.resize(32, 4); bar.cornerRadius = 2; bar.fills = [solid(LINE)]; h.appendChild(bar); }
  const tabs = AL(f, "分类页签", "HORIZONTAL", { gap: 2 }); tabs.layoutSizingHorizontal = "FILL"; tabs.primaryAxisAlignItems = "SPACE_BETWEEN";
  CATS.forEach(([ic], i) => { const t = box(tabs, "页签 " + ic, mobile ? 40 : 36, mobile ? 40 : 32, i === 1 ? HOVER : null, 8); EM(t, ic, mobile ? 20 : 18); });
  const sep = figma.createRectangle(); sep.name = "分隔线"; sep.resize(10, 1); sep.fills = [solid(LINE)]; f.appendChild(sep); sep.layoutSizingHorizontal = "FILL";
  for (const [ic, zh, en, list] of CATS.slice(0, mobile ? 3 : 2)) {
    await TS(f, L === "en" ? en : zh, "type-caption", SEC, { md: true });
    const g = AL(f, "网格", "HORIZONTAL", { gap: 0 }); g.layoutWrap = "WRAP"; g.counterAxisSpacing = 0; g.primaryAxisSizingMode = "FIXED"; g.resize(cell * 8, 10);
    for (const e of [...list]) {
      const b = box(g, "格 " + e, cell, cell, e === sel ? "#E6F0FC" : null, 8); EM(b, e, Math.round(cell * 0.6));
      if (e === sel) { b.strokes = [solid(ACC)]; b.strokeWeight = 1.5; b.strokeAlign = "INSIDE";
        const ck = box(b, "已选 ✓", 14, 14, ACC, 7); ck.layoutPositioning = "ABSOLUTE"; ck.x = cell - 15; ck.y = 1; icon(ck, "check", WHITE, 10); }
    }
  }
  if (!mobile) { f.primaryAxisSizingMode = "FIXED"; f.resize(W, 360); f.clipsContent = true; }
  return f;
}
// 菜单卡：时间行（type-caption、tertiary，无分隔线）→ 可选快捷心情行 + 分隔线 → 菜单项（图标 20 + type-body，行高 44/48）
async function menu(parent, L, items, o = {}) {
  const m = AL(parent, "菜单", "VERTICAL", { pad: [6, 6, 6, 6], fill: WHITE, r: 16, shadow: true });
  m.counterAxisSizingMode = "FIXED"; m.resize(o.w ?? 240, 10);
  const tr = AL(m, "时间行", "HORIZONTAL", { pad: [8, 8, 6, 8] }); await TS(tr, TX[L].time, "type-caption", TER);
  if (o.quick) {
    const q = AL(m, "快捷心情行", "HORIZONTAL", { gap: 2, pad: [2, 4, 6, 4], cross: "CENTER" });
    for (const e of QUICK) { const b = box(q, "心情 " + e, 28, 28, e === o.sel ? HOVER : null, 14); EM(b, e, 20); }
    const p = box(q, "更多心情", 28, 28, null, 14); icon(p, "plus", SEC, 18);
    const sep = figma.createRectangle(); sep.name = "分隔线"; sep.resize(10, 1); sep.fills = [solid(LINE)]; m.appendChild(sep); sep.layoutSizingHorizontal = "FILL";
  }
  for (const [k, label, red] of items) {
    const r = AL(m, label, "HORIZONTAL", { gap: 12, pad: [0, 10, 0, 10], cross: "CENTER", fill: o.hot === k ? HOVER : null, r: 10 });
    r.counterAxisSizingMode = "FIXED"; r.resize(10, o.rowH ?? 44); r.layoutSizingHorizontal = "FILL";
    icon(r, k, red ? RED : SEC, 20); await TS(r, label, "type-body", red ? RED : INK);
  }
  return m;
}
// 引用组：眉标（回复箭头 12 + type-caption 次要色，内缩 16）+ 引用条（助手气泡色、圆角 22、回复方下角 6、内距 8/16/24/16、最大宽 520，被气泡压住 16）+ 气泡
async function quoted(parent, who, brow, excerpt, text, maxW, o = {}) {
  const g = AL(parent, "引用组", "VERTICAL", { cross: who === "user" ? "MAX" : "MIN" });
  const br = AL(g, "眉标", "HORIZONTAL", { gap: 4, pad: [0, 16, 4, 16], cross: "CENTER" }); icon(br, "reply", SEC, 12); await TS(br, brow, "type-caption", SEC);
  const bar = AL(g, o.gone ? "引用条（已删除）" : "引用条", "HORIZONTAL", { pad: [8, 16, 24, 16], fill: AGENT, r: 22 });
  if (who === "user") bar.bottomRightRadius = 6; else bar.bottomLeftRadius = 6;
  const t = await TS(bar, excerpt, "type-caption", o.gone ? TER : SEC, { lines: 1 });
  if (t.width > Math.min(520, maxW) - 32) { t.textAutoResize = "NONE"; t.resize(Math.min(520, maxW) - 32, t.height); }
  bar.itemReverseZIndex = false;
  const b = await bubble(g, who, text, maxW); g.itemSpacing = -16;
  // itemSpacing 只作用于引用条与气泡之间：眉标与引用条之间用眉标下内距 4 + 16 补回
  br.paddingBottom = 20;
  return { g, b, bar };
}
// 输入框上方「正在回复」预览卡 + 输入框
async function composer(parent, L, who, excerpt, W, wide) {
  const c = AL(parent, "输入区", "VERTICAL", { gap: 0, pad: [12, 12, 12, 12], fill: WHITE, r: 24 });
  c.strokes = [solid(LINE)]; c.strokeWeight = 1; c.counterAxisSizingMode = "FIXED"; c.resize(W, 10);
  const p = AL(c, "正在回复预览卡", "HORIZONTAL", { gap: 8, pad: [8, 12, 8, 12], fill: "#F3F4F5", r: 18 }); p.layoutSizingHorizontal = "FILL";
  const col = AL(p, "文字", "VERTICAL", { gap: 2 }); col.layoutGrow = 1;
  await TS(col, TX[L].replying(who), "type-caption", SEC);
  const t = await TS(col, excerpt, "type-body", INK, { lines: wide ? 2 : 1 }); t.textAutoResize = "HEIGHT"; t.layoutSizingHorizontal = "FILL";
  const x = box(p, TX[L].dismiss, 20, 20, null); icon(x, "x", SEC, 16);
  const sp = AL(c, "间距", "HORIZONTAL"); sp.resize(1, 12); sp.primaryAxisSizingMode = "FIXED"; sp.counterAxisSizingMode = "FIXED";
  const row = AL(c, "输入行", "HORIZONTAL", { gap: 8, pad: [0, 0, 0, 4], cross: "CENTER" }); row.layoutSizingHorizontal = "FILL";
  const ph = await TS(row, TX[L].placeholder, "type-body", TER); ph.layoutGrow = 1;
  const s = box(row, "发送", 32, 32, ACC, 16); icon(s, "send", WHITE, 18);
  return c;
}
// 遮罩：整帧压暗，在 rect 处挖空（圆角 r；被可见区截断的一侧圆角 0 用 flat 指定 "top"/"bottom"）
function scrim(frame, rect, r, flat) {
  const a = figma.createRectangle(); a.resize(frame.width, frame.height); frame.appendChild(a);
  const h = figma.createRectangle(); h.resize(rect.w, rect.h); h.x = rect.x; h.y = rect.y; frame.appendChild(h);
  h.topLeftRadius = h.topRightRadius = flat === "top" ? 0 : r; h.bottomLeftRadius = h.bottomRightRadius = flat === "bottom" ? 0 : r;
  const s = figma.subtract([a, h], frame); s.name = "压暗（挖空被按的气泡）"; s.fills = [{ type: "SOLID", color: { r: 0, g: 0, b: 0 }, opacity: 0.32 }];
  return s;
}
const rel = (n, f) => { const a = n.absoluteBoundingBox, b = f.absoluteBoundingBox; return { x: a.x - b.x, y: a.y - b.y, w: a.width, h: a.height }; };
