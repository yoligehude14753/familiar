// 干什么：`1 macOS` 页的区块「onboarding-empty」：能力告知页（web 版式）、首次连接页两个时机、原生加载失败页、主要聊天顶部连接条（正在重新连接 / 没有联网 / 暂时连不上 / 本机接管 / 已切回云端）中文 8 帧 + 英文 4 帧，空态组件三种中英各一套；按钮接原型跳转
// 怎么跑：python3 ../figma-proto.py onboarding-empty@mac shots（幂等：同名区块原地清空重建，位置不动；旧 M11 登录、M12 本机提示只在名字后加「（已由 onboarding-empty 取代）」，不删不改内容）
// 需要：lib.js + oe-common.js；第 0 页组件「导航 / 侧边栏 · 桌面」（找不到就画占位侧栏）、头像 78:223
const P1 = await figma.getNodeByIdAsync("1:2"); await P1.loadAsync(); await figma.setCurrentPageAsync(P1);
const MW = 1440, MH = 900, SIDEW = 256, COLW = 760, GAPX = 200, ROWY = 1400, TOP = 200;
const tk = TOK.mac;
const P0 = figma.root.children.find(p => p.name.startsWith("0 ")); await P0.loadAsync();
const SIDE = P0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面");
const avatarSrc = await figma.getNodeByIdAsync("78:223");
const { s: SEC, fresh } = await section(P1, "onboarding-empty");
function frame(name) { const f = figma.createFrame(); f.name = PFX + "mac/" + name; f.resize(MW, MH); f.fills = [solid(tk.page)]; f.clipsContent = true; SEC.appendChild(f); return f; }
// web .first-run：内容栏最大宽 560、左右 24、上 48，文字居左；整块贴窗口左边（F23 居左，不居中）
function firstRunCol(f) { const c = AL(f, "内容栏 560（.first-run）", "VERTICAL"); c.counterAxisSizingMode = "FIXED"; c.resize(560, 10); c.primaryAxisSizingMode = "AUTO"; c.paddingLeft = 24; c.paddingRight = 24; c.paddingTop = 48; c.x = 0; c.y = 0; return c; }
async function disclosure(L) {
  const f = frame((L.lang === "en" ? "en/Before you start" : "能力告知页"));
  const c = firstRunCol(f);
  await tx(c, L.dTitle, "type-page-title", tk.text, { name: "页标题（h1）" });
  const g = AL(c, "间距", "VERTICAL", { pad: [28, 0, 0, 0] }); fillW(g);
  await disclosureRows(c, L, tk);
  const ft = AL(f, "底部（.first-run-foot）", "VERTICAL", { pad: [32, 24, 24, 24] }); ft.counterAxisSizingMode = "FIXED"; ft.resize(560, 10); ft.primaryAxisSizingMode = "AUTO";
  const b = await btn(ft, L.cont, "primary", tk, { fill: true, pad: [10, 16, 10, 16] });
  ft.x = 0; ft.y = MH - ft.height;
  return { f, b };
}
// §8.4 首次连接页：0–15 s 只有一行；15 s 后一行 + 立即重试
async function connecting(L, slow) {
  const f = frame((L.lang === "en" ? "en/" : "") + (slow ? (L.lang === "en" ? "First connect · after 15 s" : "首次连接页 · 15 秒后") : (L.lang === "en" ? "First connect · 0–15 s" : "首次连接页 · 0–15 秒")));
  const c = firstRunCol(f);
  await tx(c, slow ? L.unreachable : L.connectingPuse, "type-body", tk.text, { name: "状态（role=status）" });
  let b = null;
  if (slow) { const a = AL(c, "动作（.first-run-act）", "HORIZONTAL", { pad: [12, 0, 0, 0] }); b = await btn(a, L.retryNow, "ghost", tk, { pad: [4, 12, 4, 12] }); }
  return { f, b };
}
// §8.5 / §6.1 原生加载失败页 fallback.html：居左，宽 520，标题 Puse，原因一句，按钮「重试」；页面显示期间每 5 秒自动重试
async function fallback(L) {
  const f = frame((L.lang === "en" ? "en/" : "") + (L.lang === "en" ? "Native fallback · Can't open" : "原生加载失败页"));
  const c = AL(f, "内容（.box 520）", "VERTICAL", { gap: 8 }); c.counterAxisSizingMode = "FIXED"; c.resize(520, 10); c.primaryAxisSizingMode = "AUTO";
  await tx(c, L.fbTitle, "type-page-title", tk.text, { name: "标题" });
  await tx(c, L.fbBody, "type-body", tk.text2, { fill: true, name: "原因" });
  const a = AL(c, "动作", "HORIZONTAL", { pad: [8, 0, 0, 0] }); const b = await btn(a, L.retry, "ghost", tk, { pad: [6, 14, 6, 14] });
  c.x = (MW - 520) / 2; c.y = 160;
  return { f, b };
}
// 主要聊天 + 顶部连接条（§8.2：主区顶部整宽底色，圆点 + 文字 + 文字按钮居左）
async function chatWithBar(L, kind, name) {
  const f = frame((L.lang === "en" ? "en/" : "") + name);
  f.layoutMode = "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(MW, MH);
  if (SIDE) {
    const s = SIDE.createInstance(); f.appendChild(s); s.layoutSizingVertical = "FILL";
    for (const n of s.findAll(n => n.name.startsWith("选项卡 / ") || n.name === "设置按钮")) n.fills = n.name === "选项卡 / 主要聊天" ? [solid("#000000", 0.06)] : [];
    if (L.nav) for (const t of s.findAll(n => n.type === "TEXT")) {
      const v = L.nav[t.characters]; if (!v) continue;
      for (const fn of t.getRangeAllFontNames(0, t.characters.length)) await figma.loadFontAsync(fn);
      t.characters = v;
    }
  } else { const r = figma.createRectangle(); r.name = "侧边栏（占位）"; r.resize(SIDEW, MH); r.fills = [solid("#F2F2F2")]; f.appendChild(r); }
  const main = AL(f, "主区", "VERTICAL"); main.layoutSizingHorizontal = "FILL"; main.layoutSizingVertical = "FILL";
  const bar = await connBar(main, L, tk, kind, "mac");
  const colw = AL(main, "主栏", "VERTICAL", { cross: "CENTER", pad: [16, 32, 20, 32], gap: 8 }); fillW(colw); colw.layoutSizingVertical = "FILL";
  if (avatarSrc) { const a = avatarSrc.clone(); colw.appendChild(a); for (const x of a.findAll(n => n.type === "TEXT" && /Muse/.test(n.characters))) { await figma.loadFontAsync(x.fontName); x.characters = x.characters.replace(/Muse/g, "Puse"); } }
  const cc = AL(colw, "内容栏 760", "VERTICAL"); cc.counterAxisSizingMode = "FIXED"; cc.resize(COLW, 10); cc.layoutSizingVertical = "FILL";
  const ms = AL(cc, "消息列表", "VERTICAL", { gap: 6, pad: [12, 0, 12, 0] }); fillW(ms); ms.layoutSizingVertical = "FILL";
  for (const [w, s] of L.chat) await bubble(ms, s, w, 560, tk);
  await composer(cc, L, tk, 0, kind !== "local" && kind !== "back");
  return { f, bar };
}
const F = {}, put = (k, o, r, c, title, note) => { const x = 80 + c * (MW + GAPX), y = TOP + r * ROWY; o.f.x = x; o.f.y = y; label(SEC, "macOS · " + title, note, x, y, MW); F[k] = o; };
const Z = TX.zh, E = TX.en;
put("zh:disc", await disclosure(Z), 0, 0, "能力告知页", "web 层显示（macOS 内嵌同一套）；看过记 pam.disclosure_v1；同时在后台建会话；替代旧 M11 登录");
put("zh:c0", await connecting(Z, false), 0, 1, "首次连接页 · 0–15 秒", "点「继续」时会话还没好才出现");
put("zh:c1", await connecting(Z, true), 0, 2, "首次连接页 · 15 秒后", "不显示地址和秒数");
put("zh:fb", await fallback(Z), 0, 3, "原生加载失败页", "web 前端打不开时由原生显示；每 5 秒自动重试，连上自动换回；HTTP 码和地址只进日志");
put("zh:s3", await chatWithBar(Z, "reconnecting", "主要聊天 · 正在重新连接"), 1, 0, "连接条 · 正在重新连接", "已连接不显示；3 秒宽限；首次连接写「正在连接…」");
put("zh:s4", await chatWithBar(Z, "offline", "主要聊天 · 没有联网"), 1, 1, "连接条 · 没有联网", "");
put("zh:s5", await chatWithBar(Z, "unreachable", "主要聊天 · 暂时连不上"), 1, 2, "连接条 · 暂时连不上", "15 秒或连续 3 次失败；本地核也起不来时同样显示这条");
put("zh:s6", await chatWithBar(Z, "local", "主要聊天 · 本机接管"), 1, 3, "连接条 · 本机接管", "替代旧 M12；居左，不写机器名");
put("zh:s7", await chatWithBar(Z, "back", "主要聊天 · 已切回云端"), 2, 0, "连接条 · 已切回云端", "绿条 8 秒后消失");
put("en:disc", await disclosure(E), 2, 1, "Puse Global · Before you start", "");
put("en:c1", await connecting(E, true), 2, 2, "Puse Global · First connect after 15 s", "");
put("en:s5", await chatWithBar(E, "unreachable", "Main chat · Can't reach"), 2, 3, "Puse Global · Can't reach Puse", "");
put("en:s6", await chatWithBar(E, "local", "Main chat · This Mac answering"), 3, 0, "Puse Global · This Mac is answering", "");
// 空态组件（§6.1）：宽 760 与内容栏同宽，左边缘与页面标题对齐，上下 16，无图标圆
const C = {};
let cy = TOP + 4 * ROWY;
for (const L of [Z, E]) {
  let cx = 80;
  for (const k of ["page", "section", "error"]) {
    const c = await emptyComp(SEC, L, tk, k, COLW, "mac"); c.x = cx; c.y = cy; C[L.lang + ":" + k] = c.id;
    label(SEC, (L.lang === "en" ? "Puse Global · " : "空态组件 · ") + { page: "整页空态", section: "分区内空态", error: "错误态" }[k],
      L.lang === "en" ? "" : { page: "标题 + 一句说明；最多一个文字按钮；示例为产物页", section: "分区标题下一行灰字；示例为目标页追踪", error: "标题「没加载出来」+ 映射文案 + 重试" }[k], cx, cy, COLW);
    cx += COLW + GAPX;
  }
  cy += 500;
}
await link(F["zh:disc"].b, F["zh:c0"].f, "继续 → 首次连接页");
await link(F["zh:c1"].b, F["zh:c0"].f, "立即重试 → 0–15 秒");
await link(F["zh:fb"].b, F["zh:disc"].f, "重试 → 能力告知页");
await link(F["zh:s5"].bar.findOne(n => n.name.startsWith("动作")), F["zh:s3"].f, "立即重试 → 正在重新连接");
const OLD = await markOld(P1, /^M1[12]\b/);
const pos = fit(SEC, P1);
return { old: OLD, page: "1 macOS", section: SEC.id, type: SEC.type, fresh, pos, sidebar: !!SIDE, avatar: !!avatarSrc, styles: Object.keys(ST).length,
  frames: Object.fromEntries(Object.entries(F).map(([k, v]) => [k, v.f.name.slice(PFX.length) + " " + v.f.id])), components: C, links: LINKS };
