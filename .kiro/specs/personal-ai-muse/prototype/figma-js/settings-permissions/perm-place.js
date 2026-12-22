// 干什么：权限页原型的区块定位（同名 Section 原地清空重建）、防重叠、帧上方标注、原型连线
// 怎么跑：不单独执行；由 run.sh 拼在 perm-screens.js 之后
// 需要：lib.js 的 AL / T / INK / GREY / MD / R
async function section(page, name) {
  let s = page.children.find(n => n.name === name && (n.type === "SECTION" || n.type === "FRAME"));
  let fresh = false;
  if (s) for (const k of [...s.children]) k.remove();
  else {
    fresh = true;
    try { s = figma.createSection(); } catch (e) { s = figma.createFrame(); s.fills = []; s.clipsContent = false; }
    page.appendChild(s); s.name = name;
    const others = page.children.filter(n => n !== s);
    s.x = 0; s.y = Math.round(Math.max(0, ...others.map(n => n.y + n.height)) + SECTION_GAP);
  }
  return { s, fresh };
}
function fit(s, page, pad = 80) {
  const w = Math.max(...s.children.map(n => n.x + n.width)) + pad, h = Math.max(...s.children.map(n => n.y + n.height)) + pad;
  if (s.type === "SECTION") s.resizeWithoutConstraints(w, h); else s.resize(w, h);
  let moved = 0;
  for (let i = 0; i < 20; i++) {
    const hit = page.children.filter(n => n !== s && n.x < s.x + s.width && n.x + n.width > s.x && n.y < s.y + s.height && n.y + n.height > s.y);
    if (!hit.length) break;
    s.y = Math.round(Math.max(...hit.map(n => n.y + n.height)) + SECTION_GAP); moved++;
  }
  return { x: s.x, y: s.y, w: Math.round(s.width), h: Math.round(s.height), moved };
}
const LINKS = [];
async function link(src, dst, label) {
  if (!src || !dst) { LINKS.push("跳过 " + label); return; }
  try {
    await src.setReactionsAsync([{ trigger: { type: "ON_CLICK" }, actions: [{ type: "NODE", destinationId: dst.id, navigation: "NAVIGATE", transition: { type: "DISSOLVE", easing: { type: "EASE_OUT" }, duration: 0.2 }, preserveScrollPosition: false }] }]);
    LINKS.push(label);
  } catch (e) { LINKS.push("失败 " + label + "：" + String(e).slice(0, 80)); }
}
// 帧上方标注（标注，不是界面文字）
function label(sec, title, note, x, y, w) {
  const g = AL(sec, PFX + "标签 · " + title.slice(0, 40), "VERTICAL", { gap: 4 });
  g.counterAxisSizingMode = "FIXED"; g.resize(w, 10); g.primaryAxisSizingMode = "AUTO";
  T(g, title, 24, INK, MD, { fill: true }); if (note) T(g, note, 16, GREY, R, { fill: true });
  g.x = x; g.y = y - g.height - 16; return g;
}
// 说明板：标题 + 若干段（[小标题, [行...]]）
async function board(sec, title, parts, x, y, w = 1200) {
  const tk = TOK.mac, b = AL(sec, PFX + "说明板", "VERTICAL", { gap: 24, pad: [40, 48, 48, 48], fill: solid("#FFFFFF"), r: 24 });
  b.counterAxisSizingMode = "FIXED"; b.resize(w, 10); b.primaryAxisSizingMode = "AUTO"; b.x = x; b.y = y;
  await tx(b, title, "type-page-title", tk.text);
  for (const [h, lines] of parts) {
    const v = AL(b, "说明 / " + h, "VERTICAL", { gap: 8 }); fillW(v);
    await tx(v, h, "type-section", tk.text2);
    for (const s of lines) await tx(v, s, "type-body", tk.text, { fill: true });
  }
  return b;
}
