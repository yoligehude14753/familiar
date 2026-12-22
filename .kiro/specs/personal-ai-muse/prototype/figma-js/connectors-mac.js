// 干什么：`1 macOS` 页的区块「settings-connectors」：连接器列表 6 态 + 详情 3 态（中文）、列表 + 详情 2 态（英文 Puse Global）、说明板；行和返回钮接原型跳转
// 怎么跑：python3 figma-proto.py connectors-mac shots（幂等：同名区块原地清空重建，位置不动）
// 需要：lib.js + connectors-common.js；第 0 页组件「导航 / 侧边栏 · 桌面」（nav.js 建的；找不到就画占位侧栏）
const P1 = await figma.getNodeByIdAsync("1:2"); await P1.loadAsync(); await figma.setCurrentPageAsync(P1);
const MW = 1440, MH = 900, SIDEW = 256, COLW = 760, GAPX = 200, ROWY = 1180, TOP = 200;
const P0 = figma.root.children.find(p => p.name.startsWith("0 ")); await P0.loadAsync();
const SIDE = P0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面");
const SIDE_EN = { "选项卡": "Tabs", "你可以长按来重新排序": "Long-press to reorder", "主要聊天": "Main chat", "动态": "Feed", "点子": "Ideas", "目标": "Goals", "产物": "Artifacts",
  "旁聊": "Side chats", "搜索": "Search", "周末露营装备清单": "Weekend camping checklist", "整理 10 月账单": "Sort out October bills", "比较两款降噪耳机": "Compare two noise-canceling headphones", "给妈妈挑生日礼物": "Pick a birthday gift for Mom" };
const { s: SEC, fresh } = await section(P1, "settings-connectors");
async function macFrame(name, lang) {
  const f = figma.createFrame(); f.name = name; f.resize(MW, MH); f.fills = [solid(TOK.mac.page)]; f.clipsContent = true; SEC.appendChild(f);
  if (SIDE) {
    const s = SIDE.createInstance(); f.appendChild(s); s.x = 0; s.y = 0; s.resize(SIDEW, MH);
    for (const n of s.findAll(n => n.name.startsWith("选项卡 / ") || n.name === "设置按钮")) n.fills = n.name === "设置按钮" ? [solid("#000000", 0.06)] : [];
    if (lang === "en") for (const t of s.findAll(n => n.type === "TEXT")) {
      const v = SIDE_EN[t.characters]; if (!v) continue;
      for (const fn of t.getRangeAllFontNames(0, t.characters.length)) await figma.loadFontAsync(fn);
      t.characters = v;
    }
  } else { const r = figma.createRectangle(); r.name = "侧边栏（占位）"; r.resize(SIDEW, MH); r.fills = [solid("#F2F2F2")]; f.appendChild(r); }
  const col = AL(f, "内容栏", "VERTICAL", { gap: 8 });
  col.counterAxisSizingMode = "FIXED"; col.resize(COLW, 10); col.primaryAxisSizingMode = "AUTO";
  col.x = SIDEW + Math.round((MW - SIDEW - COLW) / 2); col.y = 40;
  return { f, col };
}
const F = await screens(SEC, macFrame, "mac", MW, GAPX, ROWY, TOP, "macOS");
// 说明板：状态行全部取值、轻提示、图标、设置入口行、无障碍名称、交互
async function boardSec(b, title) { const v = AL(b, "说明 / " + title, "VERTICAL", { gap: 10 }); fillW(v); await tx(v, title, "type-section", TOK.mac.text2); return v; }
async function board(x, y) {
  const tk = TOK.mac, b = AL(SEC, "settings-connectors/说明板（状态行、轻提示、图标、入口行、无障碍名称、交互）", "VERTICAL", { gap: 28, pad: [40, 48, 48, 48], fill: solid("#FFFFFF"), r: 24 });
  b.counterAxisSizingMode = "FIXED"; b.resize(1200, 10); b.primaryAxisSizingMode = "AUTO"; b.x = x; b.y = y;
  await tx(b, "连接器 · 说明板", "type-page-title", tk.text);
  await tx(b, "规格：pam-muse-ref/specs/settings-connectors.md。只用 type-* 字号；除页头标题外文字居左；中英两套文案都在下面。", "type-caption", tk.text3, { fill: true });
  const s1 = await boardSec(b, "详情页状态行（状态点 + 状态文字）");
  for (const [c, zh, en, when] of [
    [tk.grey, "正在检查…", "Checking…", "进详情页时（只有当前是已连接才检查）"],
    [tk.green, "已连接 · m***@example.com", "Connected · m***@example.com", "检查通过；账号已打码"],
    [tk.amber, "账号或密码被拒绝", "Account or password was rejected", "检查时服务器拒绝了账号或密码"],
    [tk.amber, "暂时连不上服务器", "Can't reach the server right now", "检查时连不上服务器"],
    [tk.amber, "没能检查连接", "Couldn't check the connection", "检查出错、超时或断线"],
    [tk.grey, "未连接", "Not connected", "已在设置里断开"],
    [tk.grey, "未设置", "Not set up", "还没有填账号"]]) {
    const r = AL(s1, "状态 / " + zh, "HORIZONTAL", { gap: 12, cross: "CENTER" }); dot(r, c, 8);
    await tx(r, zh, "type-caption", tk.text3, { w: 230 }); await tx(r, en, "type-caption", tk.text3, { w: 280 }); await tx(r, when, "type-caption", tk.text2, { w: 520 });
  }
  const s2 = await boardSec(b, "轻提示（只在失败时出；成功不提示，行直接换到对应分区）");
  const tr = AL(s2, "轻提示样例", "HORIZONTAL", { gap: 16, cross: "CENTER" });
  for (const [s, plat] of [["没能连接，请稍后再试", "mac"], ["Couldn't connect. Try again later.", "mac"], ["没能断开连接，请稍后再试", "android"], ["Couldn't disconnect. Try again later.", "android"]]) {
    const t = TOK[plat], p = AL(tr, "轻提示 / " + s, "HORIZONTAL", { pad: [8, 16, 8, 16], fill: solid(t.toastBg), r: DIM[plat].toastR, cross: "CENTER" });
    await tx(p, s, "type-body", [t.toastFg, 1]);
  }
  await tx(s2, "左两个：桌面底部轻提示（胶囊）；右两个：Android 底部提示条（圆角 16）。", "type-caption", tk.text3);
  const s3 = await boardSec(b, "连接器图标（线性图标放在 32×32、圆角 8、白底加 1 像素浅边的方块里，不用品牌 logo）");
  const ir = AL(s3, "图标样例", "HORIZONTAL", { gap: 24, cross: "CENTER" });
  for (const [k, n] of [["letter", "邮箱"], ["calendar", "日历"], ["plug", "其他连接器（兜底）"]]) {
    const g = AL(ir, "图标 / " + n, "HORIZONTAL", { gap: 8, cross: "CENTER" }); icoBox(g, k, 32, 20, tk); await tx(g, n, "type-caption", tk.text2);
  }
  const s4 = await boardSec(b, "设置里的入口行（第一组第一行；分组和行样式归 settings-structure，这里只定图标和文字）");
  const er = AL(s4, "入口行 / 连接器", "HORIZONTAL", { gap: 12, pad: [0, 16, 0, 16], fill: solid(tk.card), r: 16, cross: "CENTER" });
  er.strokes = [solid(tk.divider[0], tk.divider[1])]; er.strokeWeight = 1; er.strokeAlign = "INSIDE";
  er.primaryAxisSizingMode = "FIXED"; er.counterAxisSizingMode = "FIXED"; er.resize(360, 52);
  ic(er, "grid4", 24, tk.text2); await tx(er, "连接器 / Connectors", "type-body", tk.text, { fill: true }); ic(er, "chev", 20, tk.text3);
  const s5 = await boardSec(b, "无障碍名称");
  for (const s of ["行：「邮箱，已连接」/ \"Email, Connected\"；「日历，未连接」/ \"Calendar, Not connected\"",
    "可用行的按钮：「连接 日历」/ \"Connect Calendar\"；返回钮：「返回」/ \"Back\"",
    "搜索框标签：「搜索连接器」/ \"Search connectors\"；清空钮：「清空搜索」/ \"Clear search\""]) await tx(s5, s, "type-body", tk.text, { fill: true });
  const s6 = await boardSec(b, "交互");
  for (const s of ["已连接行整行可点，进详情；可用行点「连接」直接连接，点行的其他地方进详情；未设置行整行进详情。",
    "「断开连接」直接生效，不弹确认；断开后这一行回到「可用」，右侧是「连接」。",
    "搜索按名称、说明、别名（如 imap、收件箱）做不区分大小写的包含匹配；某个分区没有行就连分区名一起隐藏。"]) await tx(s6, s, "type-body", tk.text, { fill: true });
  return b;
}
const B = await board(80 + 3 * (MW + GAPX), TOP + 2 * ROWY);
label(SEC, "说明板（两端共用）", "", B.x, B.y, 1200);
const pos = fit(SEC, P1);
return { page: "1 macOS", section: SEC.id, type: SEC.type, fresh, pos, sidebar: !!SIDE, frames: Object.fromEntries(Object.entries(F).map(([k, f]) => [k, f.id])), board: B.id, links: LINKS };
