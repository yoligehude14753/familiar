// 干什么：`2 Android` 页的区块「onboarding-empty」：能力告知页、后台保活页（两态）、主要聊天下的连接横幅（正在连接 / 正在重新连接 / 没有联网 / 暂时连不上）中文 7 帧 + global 英文 4 帧，空态组件三种中英各一套；按钮接原型跳转
// 怎么跑：python3 ../figma-proto.py onboarding-empty@android shots（幂等：同名区块原地清空重建，位置不动；旧 A8 登录 + 首次引导只在名字后加「（已由 onboarding-empty 取代）」，不删不改内容）
// 需要：lib.js + oe-common.js；底栏组件集 61:62、头像 78:223
const P2 = await figma.getNodeByIdAsync("1:3"); await P2.loadAsync(); await figma.setCurrentPageAsync(P2);
const AW = 412, AH = 915, GAPX = 120, ROWY = 1500, TOP = 200;
const tk = TOK.android;
const barSet = await figma.getNodeByIdAsync("61:62");
const barMain = barSet && barSet.children.find(v => v.name === "选中=聊天");
const avatarSrc = await figma.getNodeByIdAsync("78:223");
const { s: SEC, fresh } = await section(P2, "onboarding-empty");
async function frame(name) {
  const f = figma.createFrame(); f.name = PFX + "android/" + name; f.resize(AW, AH); f.fills = [solid(tk.page)]; f.clipsContent = true; SEC.appendChild(f);
  const sb = figma.createFrame(); sb.name = "系统状态栏"; sb.resize(AW, 36); sb.fills = []; f.appendChild(sb); sb.x = 0; sb.y = 0;
  const tm = await tx(sb, "9:41", "type-caption", tk.text, { name: "时间" }); tm.x = 24; tm.y = 10;
  return f;
}
function gesture(f) { const hb = figma.createRectangle(); hb.name = "手势条"; hb.resize(120, 4); hb.cornerRadius = 2; hb.fills = [solid(tk.text[0], 0.85)]; f.appendChild(hb); hb.x = 146; hb.y = AH - 12; }
function col(f, y) { const c = AL(f, "内容栏", "VERTICAL", { gap: 8 }); c.counterAxisSizingMode = "FIXED"; c.resize(AW - 40, 10); c.primaryAxisSizingMode = "AUTO"; c.x = 20; c.y = y; return c; }
// 底部固定的主按钮（左右 20dp、上下 16dp）
async function footBtn(f, s) { const w = AL(f, "底部按钮", "VERTICAL", { pad: [16, 20, 16, 20] }); w.counterAxisSizingMode = "FIXED"; w.resize(AW, 10); w.primaryAxisSizingMode = "AUTO"; const b = await btn(w, s, "primary", tk, { and: true, fill: true, pad: [13, 16, 13, 16] }); w.x = 0; w.y = AH - 24 - w.height; return b; }
// §5.1 能力告知页：全屏，无顶栏与底部 tab，内容居左，顶部状态栏下 36dp
async function disclosure(L) {
  const f = await frame((L.lang === "en" ? "en/" : "") + (L.lang === "en" ? "Before you start" : "能力告知页"));
  const c = col(f, 36 + 36); c.itemSpacing = 0;
  await tx(c, L.dTitle, "type-page-title", tk.text, { name: "页标题（标题语义）" });
  const g = AL(c, "间距", "VERTICAL", { pad: [28, 0, 0, 0] }); fillW(g);
  await disclosureRows(c, L, tk);
  const b = await footBtn(f, L.cont); gesture(f); return { f, b };
}
// §5.2 后台保活页：步骤不带序号，完成后标题右侧勾图标、隐藏按钮
async function keepAlive(L, doneSet) {
  const f = await frame((L.lang === "en" ? "en/Keep Puse running" : "后台保活页") + (doneSet.length ? (L.lang === "en" ? " · notifications on" : " · 通知已允许") : ""));
  const c = col(f, 36 + 36); c.itemSpacing = 24;
  const h = AL(c, "标题区", "VERTICAL", { gap: 8 }); fillW(h);
  await tx(h, L.obTitle, "type-page-title", tk.text, { fill: true, name: "页标题" });
  await tx(h, L.obBody, "type-body", tk.text2, { fill: true, name: "说明" });
  for (let i = 0; i < L.steps.length; i++) {
    const [t, d, a] = L.steps[i], ok = doneSet.includes(i);
    const s = AL(c, "步骤 / " + t, "VERTICAL", { gap: 4 }); fillW(s);
    const r = AL(s, "标题行", "HORIZONTAL", { cross: "CENTER", gap: 8 }); fillW(r);
    const tt = await tx(r, t, "type-card-title", tk.text, { name: "步骤标题" }); tt.layoutSizingHorizontal = "FILL";
    if (ok) ic(r, "check", 20, tk.success);
    await tx(s, d, "type-body", tk.text2, { fill: true, name: "步骤说明" });
    if (!ok) { const w = AL(s, "动作", "HORIZONTAL", { pad: [6, 0, 0, 0] }); await btn(w, a, "ghost", tk, { and: true, pad: [6, 14, 6, 14] }); }
  }
  const b = await footBtn(f, L.done); gesture(f); return { f, b };
}
// 主要聊天 + 连接横幅（§8.2：顶栏下方、内容上方，左右 20dp；立即重试在右）
async function chatWithBar(L, kind, name) {
  const f = await frame((L.lang === "en" ? "en/" : "") + name);
  f.layoutMode = "VERTICAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(AW, AH);
  const sb = f.children.find(n => n.name === "系统状态栏"); sb.layoutPositioning = "ABSOLUTE";
  const pad = AL(f, "状态栏占位", "HORIZONTAL"); pad.resize(AW, 36); pad.primaryAxisSizingMode = "FIXED"; pad.counterAxisSizingMode = "FIXED";
  const tb = AL(f, "顶部栏（同主要聊天）", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER" }); fillW(tb);
  const m = box(tb, "菜单", 44, 44, solid("#FFFFFF"), 22); m.strokes = [solid("#000000", 0.08)]; ic(m, "menu", 20, tk.text);
  spacer(tb);
  if (avatarSrc) { const a = avatarSrc.clone(); tb.appendChild(a); for (const x of a.findAll(n => n.type === "TEXT" && /Muse/.test(n.characters))) { await figma.loadFontAsync(x.fontName); x.characters = x.characters.replace(/Muse/g, "Puse"); } }
  else await tx(tb, "Puse", "type-card-title", tk.text);
  spacer(tb);
  const mo = box(tb, "更多选项", 44, 44, solid("#FFFFFF"), 22); mo.strokes = [solid("#000000", 0.08)]; ic(mo, "more", 20, tk.text);
  const bar = await connBar(f, L, tk, kind, "android");
  const ms = AL(f, "消息列表", "VERTICAL", { gap: 6, pad: [12, 12, 12, 12] }); fillW(ms); ms.layoutSizingVertical = "FILL";
  for (const [w, s] of L.chat) await bubble(ms, s, w, 320, tk);
  await composer(f, L, tk, 12, true);
  if (barMain) { const b = barMain.createInstance(); f.appendChild(b); fillW(b); }
  return { f, bar };
}
const F = {}, put = (k, o, r, c, title, note) => { const x = 80 + c * (AW + GAPX), y = TOP + r * ROWY; o.f.x = x; o.f.y = y; label(SEC, "Android · " + title, note, x, y, AW); F[k] = o; };
const Z = TX.zh, E = TX.en;
put("zh:disc", await disclosure(Z), 0, 0, "能力告知页", "首启第一页；只讲三件事，不做登录；系统返回 = 退出，不记标记");
put("zh:ka0", await keepAlive(Z, []), 0, 1, "后台保活页", "看过告知页后、onboarded 为 false 时出现；Muse 没有这一页，按设计保留");
put("zh:ka1", await keepAlive(Z, [0]), 0, 2, "后台保活页 · 通知已允许", "完成的步骤标题右侧出勾、按钮收起");
put("zh:s2", await chatWithBar(Z, "connecting", "主要聊天 · 正在连接"), 0, 3, "连接横幅 · 正在连接", "从没连上过；3 秒内连上不显示");
put("zh:s3", await chatWithBar(Z, "reconnecting", "主要聊天 · 正在重新连接"), 0, 4, "连接横幅 · 正在重新连接", "连上过又断开；3 秒内恢复不显示");
put("zh:s4", await chatWithBar(Z, "offline", "主要聊天 · 没有联网"), 0, 5, "连接横幅 · 没有联网", "系统没有可用网络");
put("zh:s5", await chatWithBar(Z, "unreachable", "主要聊天 · 暂时连不上"), 0, 6, "连接横幅 · 暂时连不上", "15 秒没连上或连续 3 次失败；不显示秒数、次数、地址；发送键变灰");
put("en:disc", await disclosure(E), 1, 0, "Puse Global · Before you start", "");
put("en:ka0", await keepAlive(E, []), 1, 1, "Puse Global · Keep Puse running", "");
put("en:s5", await chatWithBar(E, "unreachable", "Main chat · Can't reach"), 1, 2, "Puse Global · Can't reach Puse", "");
put("en:s4", await chatWithBar(E, "offline", "Main chat · Offline"), 1, 3, "Puse Global · Offline", "");
// 空态组件（§6.1）：左右 20dp，与 SectionTitle 对齐；无图标圆
const C = {};
let cy = TOP + 2 * ROWY;
for (const L of [Z, E]) {
  let cx = 80;
  for (const k of ["page", "section", "error"]) {
    const c = await emptyComp(SEC, L, tk, k, AW, "android"); c.x = cx; c.y = cy; C[L.lang + ":" + k] = c.id;
    label(SEC, (L.lang === "en" ? "Puse Global · " : "空态组件 · ") + { page: "整页空态", section: "分区内空态", error: "错误态" }[k],
      L.lang === "en" ? "" : { page: "标题 + 一句说明；最多一个动作；示例为产物页", section: "分区标题下一行灰字；分区自己的 + 在标题右侧；示例为目标页追踪", error: "标题固定「没加载出来」，说明用错误码映射文案，不显示原文" }[k], cx, cy, AW);
    cx += AW + GAPX;
  }
  cy += 500;
}
await link(F["zh:disc"].b, F["zh:ka0"].f, "继续 → 后台保活页");
await link(F["zh:ka0"].b, F["zh:s2"].f, "完成 → 主要聊天");
await link(F["zh:s5"].bar.findOne(n => n.name.startsWith("按钮 / ")), F["zh:s2"].f, "立即重试 → 正在连接");
await link(F["en:disc"].b, F["en:ka0"].f, "Continue → Keep running");
const OLD = await markOld(P2, /^A8\b/);
const pos = fit(SEC, P2);
return { old: OLD, page: "2 Android", section: SEC.id, type: SEC.type, fresh, pos, bar: !!barMain, avatar: !!avatarSrc, styles: Object.keys(ST).length,
  frames: Object.fromEntries(Object.entries(F).map(([k, v]) => [k, v.f.name.slice(PFX.length) + " " + v.f.id])), components: C, links: LINKS };
