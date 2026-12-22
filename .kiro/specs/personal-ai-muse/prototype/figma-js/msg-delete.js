// 干什么：聊天单条消息删除（msg-delete）原型：已有长按 / 右键消息菜单（含「回复」「复制」的容器）末尾加红色「删除」项；
//         另在 `1 macOS`、`2 Android` 页底部各建一组 msg-delete/ 帧：菜单（含删除）+ 确认弹层，中文和 English 各一份
// 怎么跑：sh chat-messages-run.sh msg-delete（独立脚本，不拼 lib.js）；幂等：已有「删除」项的菜单跳过，msg-delete/ 帧先删再建
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag；字体 Noto Sans SC Regular / Medium；text styles type-body / type-card-title / type-caption
const RED = { r: 0xc0 / 255, g: 0x1f / 255, b: 0x37 / 255 };
const INK = { r: 0.09, g: 0.09, b: 0.1 }, SUB = { r: 0.42, g: 0.43, b: 0.45 }, WHITE = { r: 1, g: 1, b: 1 };
const SCRIM = { r: 0, g: 0, b: 0 }, LINE = { r: 0.9, g: 0.9, b: 0.91 }, CANVAS = { r: 0.97, g: 0.97, b: 0.97 }, BUBBLE = { r: 0.94, g: 0.94, b: 0.95 };
const TRASH = "M10 11v6 M14 11v6 M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6 M3 6h18 M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2";
const COPY = { zh: { del: "删除", title: "删除这条消息？", body: "删除后无法恢复，Puse 也不会再看到这条消息。", cancel: "取消", reply: "回复", copy: "复制", time: "今天 14:05", msg: "周末想去喝咖啡，顺便看看书" },
  en: { del: "Delete", title: "Delete this message?", body: "It can't be undone, and Puse won't see it again.", cancel: "Cancel", reply: "Reply", copy: "Copy", time: "Today at 2:05 PM", msg: "Thinking of grabbing coffee this weekend" } };
for (const s of ["Regular", "Medium"]) await Promise.race([figma.loadFontAsync({ family: "Noto Sans SC", style: s }), new Promise(r => setTimeout(r, 3000))]);
const pages = figma.root.children;
for (const p of pages) await p.loadAsync();
const P = k => pages.find(p => p.name.startsWith(k + " "));
const styles = Object.fromEntries((await figma.getLocalTextStylesAsync()).map(s => [s.name, s.id]));
const solid = c => [{ type: "SOLID", color: c }];
const done = [], skipped = [];

async function txt(parent, s, size, color, style, weight = "Regular") {
  const t = figma.createText();
  t.fontName = { family: "Noto Sans SC", style: weight }; t.characters = s; t.fontSize = size; t.fills = solid(color);
  if (style && styles[style]) { try { await t.setTextStyleIdAsync(styles[style]); t.fills = solid(color); } catch (e) { /* 样式不可用时保留手写字号 */ } }
  parent.appendChild(t); return t;
}
function icon(parent, d, color, size = 20) {
  const hex = "#" + [color.r, color.g, color.b].map(v => Math.round(v * 255).toString(16).padStart(2, "0")).join("");
  const paths = d.split(" M").map((x, i) => `<path d="${i ? "M" : ""}${x}"/>`).join("");
  const f = figma.createNodeFromSvg(`<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="${hex}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${paths}</svg>`);
  f.name = "icon"; f.fills = []; f.rescale(size / 24);
  parent.appendChild(f); return f;
}
function auto(name, dir, gap, pad) {
  const f = figma.createFrame(); f.name = name; f.layoutMode = dir; f.itemSpacing = gap;
  [f.paddingTop, f.paddingRight, f.paddingBottom, f.paddingLeft] = pad; f.primaryAxisSizingMode = "AUTO"; f.counterAxisSizingMode = "AUTO"; f.fills = [];
  return f;
}

// ---------- 1) 已有菜单加「删除」 ----------
const texts = n => n.findAll(x => x.type === "TEXT");
for (const page of [P("1"), P("2")].filter(Boolean)) {
  const copies = page.findAll(n => n.type === "TEXT" && ["复制", "Copy"].includes(n.characters.trim()) && !n.name.startsWith("msg-delete"));
  for (const c of copies) {
    // 菜单行 = 「复制」文字的祖先里第一个兄弟中有「回复」行的；跳过实例内部和 msg-delete/ 自己的帧
    let row = c, menu = null;
    while (row.parent && row.parent.type !== "PAGE") {
      const sib = row.parent.children.filter(x => x !== row);
      if (sib.some(x => (x.type === "TEXT" ? [x] : ("findAll" in x ? texts(x) : [])).some(t => ["回复", "Reply"].includes(t.characters.trim())))) { menu = row.parent; break; }
      row = row.parent;
    }
    if (!menu || row.type === "TEXT") { skipped.push(`${page.name} ${c.id} 找不到菜单行`); continue; }
    let inInst = false; for (let n = menu; n; n = n.parent) if (n.type === "INSTANCE" || (n.name || "").startsWith("msg-delete/")) inInst = true;
    if (inInst) { skipped.push(`${page.name} ${menu.id} 在实例或本脚本帧内`); continue; }
    if (texts(menu).some(t => ["删除", "Delete"].includes(t.characters.trim()))) { skipped.push(`${page.name} ${menu.id} 已有删除`); continue; }
    const en = c.characters.trim() === "Copy";
    const del = row.clone(); del.name = "msg-delete/删除项";
    const idx = menu.children.indexOf(row);
    menu.insertChild(idx + 1, del);
    for (const t of texts(del)) { await figma.loadFontAsync(t.fontName); t.characters = en ? "Delete" : "删除"; t.fills = solid(RED); }
    for (const v of del.findAll(x => ["VECTOR", "BOOLEAN_OPERATION", "LINE", "ELLIPSE", "RECTANGLE"].includes(x.type) && x.strokes && x.strokes.length)) v.strokes = solid(RED);
    if (!menu.layoutMode || menu.layoutMode === "NONE") {  // 非自动布局：手动放到复制行下方，菜单加高
      del.y = row.y + row.height; for (const x of menu.children) if (x !== del && x.y > row.y + 1) x.y += row.height;
      if ("resize" in menu) menu.resize(menu.width, menu.height + row.height);
    }
    done.push(`${page.name} 菜单 ${menu.id}（${menu.name.slice(0, 30)}）加删除 ${del.id}`);
  }
}

// ---------- 2) msg-delete/ 帧：菜单 + 确认弹层（桌面、Android × 中文、English） ----------
for (const page of [P("1"), P("2")].filter(Boolean)) for (const n of page.children.filter(x => x.name.startsWith("msg-delete/"))) n.remove();
function menuCard(parent, L, w) {
  const m = auto("菜单", "VERTICAL", 0, [6, 6, 6, 6]); m.fills = solid(WHITE); m.cornerRadius = 16; m.resize(w, 10); m.counterAxisSizingMode = "FIXED"; m.primaryAxisSizingMode = "AUTO";
  m.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.16 }, offset: { x: 0, y: 10 }, radius: 32, spread: 0, visible: true, blendMode: "NORMAL" }];
  parent.appendChild(m); return m;
}
async function item(m, L, label, d, color) {
  const r = auto(label, "HORIZONTAL", 12, [0, 10, 0, 10]); r.counterAxisAlignItems = "CENTER"; r.primaryAxisSizingMode = "FIXED"; r.counterAxisSizingMode = "FIXED";
  m.appendChild(r); r.layoutAlign = "STRETCH"; r.resize(r.width, 44);
  icon(r, d, color === RED ? RED : SUB); await txt(r, label, 14, color, "type-body"); return r;
}
const REPLY = "M9 17l-5-5 5-5 M4 12h11a5 5 0 0 1 5 5v2", COPYI = "M8 8h12v12H8z M4 16V4h12";
async function build(page, x0, y0, plat, lang) {
  const L = COPY[lang], W = plat === "mac" ? 720 : 412, H = plat === "mac" ? 480 : 915;
  const out = [];
  for (const state of ["菜单", "确认"]) {
    const f = figma.createFrame(); f.name = `msg-delete/${plat === "mac" ? "桌面" : "Android"} · ${lang === "zh" ? "中文" : "English"} · ${state === "菜单" ? "长按菜单（含删除）" : "删除确认"}`;
    f.resize(W, H); f.x = x0 + out.length * (W + 80); f.y = y0; f.fills = solid(CANVAS); f.clipsContent = true; page.appendChild(f);
    const b = figma.createFrame(); b.name = "气泡"; b.fills = solid(BUBBLE); b.cornerRadius = 20; f.appendChild(b);
    b.layoutMode = "HORIZONTAL"; [b.paddingTop, b.paddingRight, b.paddingBottom, b.paddingLeft] = [10, 14, 10, 14]; b.primaryAxisSizingMode = "AUTO"; b.counterAxisSizingMode = "AUTO";
    await txt(b, L.msg, 14, INK, "type-body"); b.x = W - b.width - 24; b.y = plat === "mac" ? 120 : 260;
    const sc = figma.createRectangle(); sc.name = "压暗"; sc.resize(W, H); sc.fills = [{ type: "SOLID", color: SCRIM, opacity: state === "确认" ? 0.32 : 0.2 }]; f.appendChild(sc);
    if (state === "菜单") {
      f.appendChild(b.clone());  // 长按：被按的气泡浮在压暗之上
      const m = menuCard(f, L, plat === "mac" ? 220 : 240);
      const tr = auto("时间行", "HORIZONTAL", 0, [6, 10, 8, 10]); m.appendChild(tr); const tm = await txt(tr, L.time, 12, SUB, "type-caption"); tm.name = "时间";
      const sep = figma.createRectangle(); sep.name = "分隔线"; sep.resize(10, 1); sep.fills = solid(LINE); m.appendChild(sep); sep.layoutAlign = "STRETCH";
      await item(m, L, L.reply, REPLY, INK); await item(m, L, L.copy, COPYI, INK);
      const d = await item(m, L, L.del, TRASH, RED); d.name = "msg-delete/删除项";
      m.x = W - m.width - 24; m.y = b.y + b.height + 8;
    } else {
      const dw = plat === "mac" ? 400 : W - 48;
      const dl = auto("确认弹层", "VERTICAL", 12, [24, 24, 20, 24]); dl.fills = solid(WHITE); dl.cornerRadius = plat === "mac" ? 16 : 28;
      dl.counterAxisSizingMode = "FIXED"; dl.resize(dw, 10); dl.primaryAxisSizingMode = "AUTO"; f.appendChild(dl);
      const t = await txt(dl, L.title, 17, INK, "type-card-title", "Medium"); t.name = "标题";
      const p = await txt(dl, L.body, 14, SUB, "type-body"); p.name = "说明"; p.layoutAlign = "STRETCH"; p.textAutoResize = "HEIGHT";
      const row = auto("按钮", "HORIZONTAL", 8, [8, 0, 0, 0]); row.primaryAxisAlignItems = "MAX"; dl.appendChild(row); row.layoutAlign = "STRETCH"; row.primaryAxisSizingMode = "FIXED";
      for (const [lab, bg, fg] of [[L.cancel, BUBBLE, INK], [L.del, RED, WHITE]]) {
        const bt = auto(lab, "HORIZONTAL", 0, [0, 16, 0, 16]); bt.counterAxisAlignItems = "CENTER"; bt.counterAxisSizingMode = "FIXED"; bt.resize(10, plat === "mac" ? 32 : 40); bt.primaryAxisSizingMode = "AUTO";
        bt.fills = solid(bg); bt.cornerRadius = plat === "mac" ? 8 : 20; row.appendChild(bt); await txt(bt, lab, 14, fg, "type-body", "Medium");
      }
      dl.x = (W - dw) / 2; dl.y = plat === "mac" ? (H - dl.height) / 2 : H - dl.height - 32;
    }
    out.push(f);
  }
  return out;
}
const result = { done, skipped, frames: [] };
for (const [k, plat] of [["1", "mac"], ["2", "android"]]) {
  const page = P(k); if (!page) { skipped.push(`没有页 ${k}`); continue; }
  const y0 = Math.max(0, ...page.children.map(n => n.y + n.height)) + 200;
  const t = figma.createText(); t.fontName = { family: "Noto Sans SC", style: "Medium" }; t.characters = "msg-delete：长按菜单最后一项「删除」（红）→ 确认弹层；流式中和卡片不出删除；删后气泡消失，引用块写「消息已删除」";
  t.fontSize = 24; t.fills = solid(INK); t.name = "msg-delete/标题"; t.x = 0; t.y = y0 - 80; page.appendChild(t);
  let x = 0;
  for (const lang of ["zh", "en"]) {
    const fs = await build(page, x, y0, plat, lang);
    for (const f of fs) result.frames.push({ id: f.id, name: f.name, page: page.name });
    x = fs[fs.length - 1].x + fs[fs.length - 1].width + 160;
  }
}
return result;
