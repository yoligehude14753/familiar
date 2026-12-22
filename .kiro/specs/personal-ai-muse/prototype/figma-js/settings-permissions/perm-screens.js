// 干什么：权限页的画面构件（页头、分区、三档行、系统授权行、下拉菜单、开关、记住的选择、Mac 确认框、Android 对话框 / 通知）和画面清单的状态
// 怎么跑：不单独执行；由 run.sh 拼在 perm-common.js 之后
// 需要：perm-common.js 的 PC / TOK / ic / tx / hline
// 页头：返回钮在左，标题 type-page-title 居左（规格 4.2）
async function header(col, title, tk, plat) {
  const h = AL(col, "页头", "VERTICAL", { gap: 12 }); fillW(h);
  const d = plat === "mac" ? 36 : 44;
  const b = box(h, "返回", d, d, solid(plat === "mac" ? tk.fill2 : tk.card), d / 2);
  if (plat === "android") { b.strokes = [solid(tk.divider[0], tk.divider[1])]; b.strokeWeight = 1; b.strokeAlign = "INSIDE"; }
  ic(b, "back", 20, tk.text);
  await tx(h, title, "type-page-title", tk.text, { name: "标题" });
  return h;
}
async function sect(col, title, desc, tk) {
  const s = AL(col, "分区 / " + title, "VERTICAL", { gap: 2, pad: [8, 4, 6, 4] }); fillW(s);
  await tx(s, title, "type-section", tk.text, { name: "分区标题" });
  if (desc) await tx(s, desc, "type-caption", tk.text3, { fill: true, name: "分区说明" });
  return s;
}
function group(col, name, tk) { const c = AL(col, "卡片 / " + name, "VERTICAL", { fill: solid(tk.card), r: 16, stroke: tk.divider[0] }); c.strokes = [solid(tk.divider[0], tk.divider[1])]; fillW(c); c.clipsContent = true; return c; }
// 一行：图标 24 + 名称（type-body 500）/ 说明（type-caption）/ 可选第三行，右侧控件
async function prow(parent, k, name, desc, tk, o = {}) {
  const r = AL(parent, "行 / " + name, "HORIZONTAL", { gap: 14, pad: [10, 16, 10, 16], cross: "CENTER", fill: o.hl ? solid(tk.accentSoft) : null }); fillW(r);
  try { r.minHeight = 56; } catch (e) {} ic(r, k, 24, tk.text2);
  const v = AL(r, "文字", "VERTICAL", { gap: 1 }); fillW(v);
  await tx(v, name, "type-body", tk.text, { fill: true, name: "名称" });
  await tx(v, desc, "type-caption", tk.text3, { fill: true, name: "说明" });
  if (o.extra) await tx(v, o.extra, "type-caption", o.extraAccent ? [tk.accent, 1] : tk.text3, { fill: true, name: o.extraAccent ? "还要开启 按钮" : "附注" });
  return r;
}
async function modeCtl(r, L, mode, tk) {
  const c = AL(r, "档位 / " + MODES[L.lang][mode], "HORIZONTAL", { gap: 2, cross: "CENTER" });
  await tx(c, MODES[L.lang][mode], "type-caption", tk.text2, { name: "当前档" }); ic(c, "expand", 16, tk.text3); return c;
}
// 系统授权右侧：规格 4.7 状态表
async function stateCtl(r, L, st, tk) {
  const [s, acc, chev] = st === "restart" ? [L.reopen, true, false] : st === "granted" ? [L.on, false, true] : st === "approx" ? [L.approx, false, true]
    : st === "restricted" ? [L.restricted, false, false] : st === "unknown" ? [L.openSettings, false, true] : [L.turnOn, true, false];
  const c = AL(r, "状态 / " + s, "HORIZONTAL", { gap: 2, cross: "CENTER" });
  await tx(c, s, "type-caption", acc ? [tk.accent, 1] : tk.text3, { name: "状态" }); if (chev) ic(c, "chev", 18, tk.text3); return c;
}
function toggle(parent, on, tk) {
  const t = box(parent, "开关 / " + (on ? "开" : "关"), 44, 26, solid(on ? tk.accent : tk.toggleOff), 13);
  t.layoutMode = "NONE"; const k = figma.createEllipse(); k.name = "滑块"; k.resize(20, 20); k.fills = [solid("#FFFFFF")]; t.appendChild(k); k.x = on ? 21 : 3; k.y = 3; return t;
}
// 下拉菜单：三项，当前项打勾；disable = 置灰的档（Android「每次都先问我」开着时的始终允许）
async function menu(frame, anchor, L, cur, tk, disable) {
  const m = AL(frame, "下拉菜单", "VERTICAL", { pad: [6, 0, 6, 0], fill: solid(tk.card), r: 14 });
  m.counterAxisSizingMode = "FIXED"; m.resize(196, 10); m.primaryAxisSizingMode = "AUTO";
  m.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.14 }, offset: { x: 0, y: 6 }, radius: 24, spread: 0, visible: true, blendMode: "NORMAL" }];
  m.strokes = [solid(tk.divider[0], tk.divider[1])]; m.strokeWeight = 1;
  for (const k of ["ask", "allow", "deny"]) {
    const it = AL(m, "菜单项 / " + MODES[L.lang][k], "HORIZONTAL", { gap: 10, pad: [9, 14, 9, 12], cross: "CENTER" }); fillW(it);
    const slot = box(it, "勾位", 20, 20, null, 0); if (k === cur) ic(slot, "check", 18, tk.text);
    await tx(it, MODES[L.lang][k], "type-body", k === disable ? tk.text3 : tk.text, { name: "档名" });
    if (k === disable) it.opacity = 0.5;
  }
  const fb = frame.absoluteBoundingBox, ab = anchor.absoluteBoundingBox;
  m.x = Math.round(ab.x - fb.x + ab.width - 196); m.y = Math.round(ab.y - fb.y + ab.height + 4);
  return m;
}
async function savedBlock(col, L, tk, empty) {
  await sect(col, L.saved, null, tk);
  if (empty) { const w = AL(col, "记住的选择 / 空", "VERTICAL", { pad: [0, 4, 0, 4] }); fillW(w); await tx(w, L.savedEmpty, "type-caption", tk.text3, { fill: true }); return; }
  const g = group(col, L.saved, tk);
  for (let i = 0; i < L.grants.length; i++) {
    if (i) hline(g, tk);
    const r = AL(g, "记录 / " + L.grants[i][0].slice(0, 20), "HORIZONTAL", { gap: 12, pad: [14, 16, 14, 16], cross: "CENTER" }); fillW(r);
    await tx(r, L.grants[i][0], "type-body", tk.text, { fill: true, name: "选择" });
    await tx(r, L.revoke, "type-caption", [tk.accent, 1], { name: "撤销 按钮" });
  }
}
// 整页：st = { modes:{key:ask|allow|deny}, sys:{key:state}, alwaysAsk, hl, empty, legacy }
async function permPage(col, L, plat, st) {
  const tk = TOK[plat], P = L[plat], ROWS = {};
  await header(col, L.title, tk, plat);
  if (st.legacy) { const w = AL(col, "老版本提示", "VERTICAL", { pad: [4, 4, 4, 4] }); fillW(w); await tx(w, L.oldShell, "type-caption", tk.text3, { fill: true }); await savedBlock(col, L, tk, st.empty); return ROWS; }
  await sect(col, L.actions, P.actionsDesc, tk);
  const ga = group(col, L.actions, tk);
  const sysName = Object.fromEntries(P.sys.map(s => [s[0], s[2]]));
  for (let i = 0; i < P.acts.length; i++) {
    const [key, icon, name, desc, needs] = P.acts[i];
    let mode = st.modes[key] || "ask"; const raw = mode;
    if (st.alwaysAsk && mode === "allow") mode = "ask";
    const miss = raw === "allow" && !st.alwaysAsk ? needs.find(n => st.sys[n] && !["granted", "approx", "unknown", "restart"].includes(st.sys[n])) : null;
    const extra = miss ? (P.need ? P.need[miss] : P.needFmt(sysName[miss])) : null;
    if (i) hline(ga, tk);
    const r = await prow(ga, icon, name, desc, tk, { extra, extraAccent: true });
    ROWS["act:" + key] = await modeCtl(r, L, mode, tk); ROWS["actrow:" + key] = r;
  }
  if (plat === "android") {
    hline(ga, tk);
    const r = AL(ga, "行 / " + P.alwaysAsk, "HORIZONTAL", { gap: 14, pad: [10, 16, 10, 16], cross: "CENTER" }); fillW(r);
    ic(r, "shield", 24, tk.text2); const v = AL(r, "文字", "VERTICAL", { gap: 1 }); fillW(v);
    await tx(v, P.alwaysAsk, "type-body", tk.text, { fill: true }); await tx(v, P.alwaysAskDesc, "type-caption", tk.text3, { fill: true });
    ROWS.toggle = toggle(r, !!st.alwaysAsk, tk);
  }
  hline(col, tk);
  await sect(col, L.system, P.systemDesc, tk);
  const gs = group(col, L.system, tk);
  for (let i = 0; i < P.sys.length; i++) {
    const [key, icon, name, desc] = P.sys[i]; const s = st.sys[key] || "granted";
    if (i) hline(gs, tk);
    const r = await prow(gs, icon, name, desc, tk, { extra: s === "restart" ? L.reopenNote : null, hl: st.hl === key });
    await stateCtl(r, L, s, tk); ROWS["sys:" + key] = r;
  }
  hline(col, tk);
  // 被屏蔽的文件夹（仅 Mac，PR #272；老版本壳不带该字段时不画）：每行文件夹图标 + 路径 + 「移除」，末行「添加文件夹」
  if (plat === "mac" && st.blocked) {
    await sect(col, P.blocked, P.blockedDesc, tk);
    const gb = group(col, P.blocked, tk);
    for (const path of (st.blocked === true ? P.blockedList : st.blocked)) {
      const r = AL(gb, "文件夹 / " + path, "HORIZONTAL", { gap: 14, pad: [14, 16, 14, 16], cross: "CENTER" }); fillW(r);
      ic(r, "folder", 24, tk.text2); await tx(r, path, "type-body", tk.text, { fill: true, name: "路径" });
      await tx(r, P.blockedRemove, "type-caption", [tk.accent, 1], { name: "移除 按钮" }); hline(gb, tk);
    }
    const a = AL(gb, "行 / " + P.blockedAdd, "HORIZONTAL", { gap: 14, pad: [14, 16, 14, 16], cross: "CENTER" }); fillW(a);
    ic(a, "plus", 24, tk.accent); await tx(a, P.blockedAdd, "type-body", [tk.accent, 1], { fill: true, name: "添加文件夹 按钮" });
    ROWS.blockedAdd = a;
    hline(col, tk);
  }
  await savedBlock(col, L, tk, st.empty);
  return ROWS;
}
// 遮罩
function scrim(f, tk) { const s = figma.createRectangle(); s.name = "遮罩"; s.resize(f.width, f.height); s.fills = [solid(tk.scrim[0], tk.scrim[1])]; f.appendChild(s); s.x = 0; s.y = 0; return s; }
