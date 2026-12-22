// 干什么：chat-messages 聊天消息渲染原型（规格 specs/chat-messages.md §3–§5.1）：`2 Android` 412 宽、`1 macOS` 1440 宽各一组画面，`0 令牌与组件` 一组组件；名字前缀 "chat-messages/"
// 怎么跑：sh chat-messages-run.sh chat-messages（拼 lib.js + chat-messages-lib.js + chat-messages-content.js + 本文件；幂等：先删三页上 "chat-messages/" 开头的顶层节点再建，不动 M1/A1 等旧帧）
// 需要：本地 text styles type-*；底栏组件集 61:62；桌面侧边栏组件 121:274；头像胶囊 78:223；A1 45:2、M1 20:2 取底色
Object.assign(PATH, {
  menu: "M4 7h16M4 12h16M4 17h16", more: "M5 12h.01M12 12h.01M19 12h.01", plus: "M12 5v14M5 12h14", up: "M12 19V5M6 11l6-6 6 6",
});
const p0 = await figma.getNodeByIdAsync("0:1"); await p0.loadAsync();
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const barSet = await figma.getNodeByIdAsync("61:62");
const barOf = k => barSet && barSet.children && barSet.children.find(v => v.name === "选中=" + k);
const navComp = await figma.getNodeByIdAsync("121:274");
const avatarSrc = await figma.getNodeByIdAsync("78:223");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
function circleBtn(parent, name, k, d = 44) { const b = box(parent, name, d, d, solid("#FFFFFF"), d / 2); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, k, 20, INK, k === "more" ? 2.8 : 1.8); return b; }
async function avatar(parent) {
  if (!avatarSrc) { await TS(parent, "Puse", "type-card-title"); return; }
  const a = avatarSrc.clone(); parent.appendChild(a);
  for (const x of a.findAll(n => n.type === "TEXT" && /Muse/.test(n.characters))) { await figma.loadFontAsync(x.fontName); x.characters = x.characters.replace(/Muse/g, "Puse"); for (const p of a.findAll(n => n.name === "标题胶囊")) p.fills = []; }
}
async function composer(parent, padX) {
  const w = AL(parent, "输入栏（归 chat-composer）", "HORIZONTAL", { pad: [8, padX, 8, padX] }); fillW(w);
  const c = AL(w, "输入框", "HORIZONTAL", { pad: [6, 6, 6, 6], gap: 8, fill: solid("#FFFFFF"), r: 24, stroke: "#E3E5E8", cross: "CENTER" }); c.layoutSizingHorizontal = "FILL";
  const p = box(c, "添加", 36, 36, null, 18); ic(p, "plus", 20, SEC);
  const t = await TS(c, LBL.ph, "type-body", TER); t.layoutSizingHorizontal = "FILL";
  const s = box(c, "发送", 36, 36, solid("#000000", 0.08), 18); ic(s, "up", 18, TER, 2);
}
// 画一屏；sc = 场景（content.js 的 SCN 项），o.anchor 顶部 / 底部，o.viewer 叠全屏看图
async function screen(and, lang, key) {
  LBL = TXT[lang];
  const scn = SCN[lang][key], side = key === "side";
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${scn.label}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f;
  if (!and) {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); if (navComp) f.appendChild(nav);
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [16, 32, 20, 32], gap: 8 }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
    const top = AL(col, "顶部", "HORIZONTAL", { cross: "CENTER", gap: 10 });
    if (side) { top.counterAxisSizingMode = "FIXED"; top.primaryAxisSizingMode = "FIXED"; top.resize(760, 44); circleBtn(top, LBL.back, "back", 36); await TS(top, scn.title, "type-card-title"); }
    else await avatar(top);
  } else {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "19:28", "type-caption", INK);
    const t = AL(f, "顶部栏", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER", gap: 10 }); fillW(t);
    if (side) { circleBtn(t, LBL.back, "back"); await TS(t, scn.title, "type-card-title"); spacer(t); }
    else { circleBtn(t, "菜单", "menu"); spacer(t); await avatar(t); spacer(t); circleBtn(t, "更多", "more"); }
  }
  const topAnchor = ["long", "loading", "loadfail", "paging"].includes(key);
  const sc = AL(col, "消息列表", "VERTICAL", { pad: [8, and ? 16 : 0, 12, and ? 16 : 0], align: topAnchor ? "MIN" : "MAX" });
  sc.clipsContent = true;
  if (and) fillW(sc); else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); }
  sc.layoutSizingVertical = "FILL";
  const list = AL(sc, "消息", "VERTICAL"); fillW(list);
  await thread(list, scn.items, and ? 334 : 600);
  if (and) await composer(f, 12);
  else { const w = AL(col, "输入栏 760", "VERTICAL"); w.counterAxisSizingMode = "FIXED"; w.resize(760, 10); w.primaryAxisSizingMode = "AUTO"; await composer(w, 0); }
  const bar = and && !side && barOf("聊天");
  if (bar) { const b = bar.createInstance(); f.appendChild(b); fillW(b); }
  if (scn.jump !== undefined) {
    const j = await jumpBtn(sc, scn.jump); j.layoutPositioning = "ABSOLUTE";
    j.x = Math.round(sc.width / 2 - 18); j.y = sc.height - 36 - 12;
  }
  if (scn.viewer) await viewer(f, and);
  return f;
}
// E21 全屏看图：黑底、图按比例居中、左上关闭、右上保存
async function viewer(f, and) {
  const ov = figma.createFrame(); ov.name = "全屏看图"; f.appendChild(ov); ov.layoutPositioning = "ABSOLUTE";
  ov.resize(f.width, f.height); ov.x = 0; ov.y = 0; ov.fills = [solid("#000000", 0.94)]; ov.clipsContent = true;
  const iw = and ? 412 : 640, ih = Math.round(iw * 1.25);
  const im = imgRect(ov, iw, Math.min(ih, f.height - 160), 0); im.x = Math.round((f.width - iw) / 2); im.y = Math.round((f.height - im.height) / 2);
  const mk = (k, name, x) => { const b = box(ov, name, 44, 44, solid("#FFFFFF", 0.14), 22); ic(b, k, 20, "#FFFFFF", 1.9); b.x = x; b.y = and ? 44 : 24; };
  mk("close", LBL.close, 16); mk("save", LBL.save, f.width - 60);
}
// ---------- 第 0 页组件 ----------
async function components(y0) {
  LBL = TXT.zh;
  const sheet = AL(p0, PFX + "组件", "VERTICAL", { gap: 40, pad: [40, 40, 40, 40], fill: solid("#FFFFFF"), r: 24 });
  sheet.x = 80; sheet.y = y0;
  const head = await TS(sheet, "聊天消息渲染 · 组件（规格 specs/chat-messages.md E03–E24）", "type-page-title");
  const sec = async (title) => { const s = AL(sheet, title, "VERTICAL", { gap: 16 }); await TS(s, title, "type-section", SEC); const r = AL(s, "内容", "HORIZONTAL", { gap: 24, cross: "MIN" }); return r; };
  const out = [];
  const comp = (node, name) => { const c = figma.createComponentFromNode(node); c.name = name; out.push(c); return c; };
  // 气泡 8 变体
  const r1 = await sec("消息气泡 · 作者 × 位置（组内角 6、外角 22）");
  const vs = [];
  for (const who of ["agent", "user"]) for (const pos of ["首", "中", "末", "单"]) {
    const b = await bubble(r1, who, pos, who === "agent" ? "好的，周三 19:00 订好了。" : "订吧，找家安静点的", { maxW: 334 });
    const c = figma.createComponentFromNode(b); c.name = `作者=${who === "agent" ? "Puse" : "用户"}, 位置=${pos}`; vs.push(c);
  }
  const set = figma.combineAsVariants(vs, r1); set.name = "消息气泡"; set.layoutMode = "HORIZONTAL"; set.itemSpacing = 16; set.counterAxisSizingMode = "AUTO"; set.primaryAxisSizingMode = "AUTO";
  set.layoutWrap = "WRAP"; set.primaryAxisSizingMode = "FIXED"; set.resize(1500, set.height); set.counterAxisSpacing = 16; set.paddingTop = set.paddingBottom = set.paddingLeft = set.paddingRight = 16; out.push(set);
  const r2 = await sec("用户气泡 · 右下角回应徽标（直径 24，白圈 2）");
  const ub = AL(r2, "徽标留白", "VERTICAL", { pad: [0, 0, 14, 0] }); comp(await bubble(ub, "user", "单", "订吧，找家安静点的本帮菜", { maxW: 334, badge: "✍️" }), "用户气泡 · 带徽标");
  const r3 = await sec("图片 · 单张 / 四宫格 +N / 加载中 / 失败（单张高 ≤ 320，圆角 16）");
  comp(await images(r3, "agent", "单", 1, null, 334), "图片 · 单张");
  comp(await images(r3, "user", "单", 6, null, 334), "图片 · 四宫格 +N");
  comp(await images(r3, "agent", "单", 1, "加载中", 334), "图片 · 加载中");
  comp(await images(r3, "agent", "单", 1, "失败", 334), "图片 · 失败");
  const r4 = await sec("代码块 · 语言名 + 复制代码 / 已复制");
  comp(await codeBlock(r4, CODE, "python", 520), "代码块");
  comp(await codeBlock(r4, CODE, "python", 520, true), "代码块 · 已复制");
  const r5 = await sec("表格 · 表头灰字、只画横线、按对齐");
  const tw = AL(r5, "表格", "VERTICAL"); tw.counterAxisSizingMode = "FIXED"; tw.resize(334, 10); tw.primaryAxisSizingMode = "AUTO";
  await tableBlock(tw, [["", "Pegasus 41", "Novablast 5"], ["重量", "283 g", "**255 g**"], ["落差", "10 mm", "8 mm"]], ["l", "r", "r"], 334); comp(tw, "表格");
  const r6 = await sec("时间分隔 · 跳到最新（直径 36）");
  const ts = AL(r6, "时间分隔", "VERTICAL"); ts.counterAxisSizingMode = "FIXED"; ts.resize(240, 10); ts.primaryAxisSizingMode = "AUTO"; await timeSep(ts, "昨天 21:40"); comp(ts, "时间分隔");
  const jw = AL(r6, "跳到最新", "HORIZONTAL", { pad: [8, 8, 8, 8] }); await jumpBtn(jw, 0); comp(jw, "跳到最新 · 无未读");
  const jw2 = AL(r6, "跳到最新", "HORIZONTAL", { pad: [8, 8, 8, 8] }); await jumpBtn(jw2, 3); comp(jw2, "跳到最新 · 有未读");
  const r7 = await sec("标题层级 · h1/h2 = type-card-title，h3–h6 = 正文加粗（不大于页面标题）");
  const hw = AL(r7, "标题层级", "VERTICAL"); hw.counterAxisSizingMode = "FIXED"; hw.resize(334, 10); hw.primaryAxisSizingMode = "AUTO";
  await blocks(hw, [{ h: "二级标题", lv: 2 }, "正文 type-body。", { h: "三级标题", lv: 3 }, "正文 type-body。"], 334); comp(hw, "标题层级");
  return out.length;
}
// 幂等：删三页上本项的顶层节点
for (const pg of [p0, p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const ZH = ["split", "md", "code", "image", "viewer", "long", "states", "loading", "loadfail", "paging", "side"];
const EN = ["split", "md", "states"];
SCN.zh.viewer = { ...SCN.zh.image, label: "图片消息 · 全屏看图（关闭 / 保存图片）", viewer: true };
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "聊天消息渲染（规格 specs/chat-messages.md §3；F23 F25）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [lang, keys] of [["zh", ZH], ["en", EN]]) {
    let x = left, rowH = 0;
    for (const k of keys) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push({ id: f.id, name: f.name });
    }
    y += rowH + 200;
  }
}
const bottom0 = Math.max(0, ...p0.children.map(n => n.y + n.height));
const nComp = await components(bottom0 + 200);
return { bar: !!barSet, nav: !!navComp, avatar: !!avatarSrc, styles: Object.keys(ST).length, n: out.length, comps: nComp, frames: out };
