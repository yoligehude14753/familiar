// 干什么：macos-native 原型（规格 specs/macos-native.md §4.1–§4.12）：`1 macOS` 页 1440×900 一组：主菜单（应用/文件/显示/窗口/帮助）、兜底页菜单置灰、菜单栏状态项（连上/正在连接）、Dock 未读角标、系统通知（消息/定时任务/审批/新设备/缺权限/需要确认）、缺权限 sheet、执行前确认 sheet、兜底页、最小窗口 900×600；中英各一套；名字前缀 "macos-native/"
// 怎么跑：sh macos-native-run.sh macos-native（拼 lib.js + 本文件后经 codex figma MCP 执行；幂等：先删 `1 macOS` 页上 "macos-native/" 开头的顶层节点再建）
// 需要：lib.js；本地 text styles type-*；M1 20:2 取窗口底色。Mac 系统画的控件（菜单、通知、NSAlert）按系统样式示意，NSAlert 文字居中是系统行为；Puse 图标为示意方块，不用 Meta / Apple 素材
const PFX = "macos-native/";
const SEC = "#5B5E62", TER = "#8E9196", LINE = "#E3E5E8", BLUE = "#0A63E8", DIS = "#B4B7BC";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = o.center ? "CENTER" : "LEFT";
  return t;
}
const shadow = (a = 0.18, y = 8, r = 24) => [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a }, offset: { x: 0, y }, radius: r, spread: 0, visible: true, blendMode: "NORMAL" }];
const sp = (p, w, h) => { const s = box(p, "间距", w, h, null, 0); s.fills = []; return s; };
// 文案：取自 macos/Sources 的 L() 与 Resources/en.lproj/Localizable.strings；系统菜单项按 macOS 自带本地化
const L = {
  zh: {
    app: "Puse", bar: ["文件", "编辑", "显示", "窗口", "帮助"], tabs: ["主要聊天", "动态", "点子", "目标", "产物"], settings: "设置",
    mApp: [["关于 Puse"], "-", ["设置…", "⌘,"], "-", ["服务", "›"], "-", ["隐藏 Puse", "⌘H"], ["隐藏其他", "⌥⌘H"], ["全部显示"], "-", ["退出 Puse", "⌘Q"]],
    mFile: [["新旁聊", "⌘N"], ["搜索…", "⌘K"], "-", ["关闭窗口", "⌘W"]],
    mView: [["主要聊天", "⌘1"], ["动态", "⌘2"], ["点子", "⌘3"], ["目标", "⌘4"], ["产物", "⌘5"], "-", ["进入全屏幕", "⌃⌘F"]],
    mWin: [["最小化", "⌘M"], ["缩放"], "-", ["前置全部窗口"], "-", ["✓ Puse"]],
    mHelp: [["快捷键"]],
    st: { connected: [["打开 Puse"], ["设置…"], "-", ["退出 Puse", "⌘Q"]], connecting: "正在连接…", reconnecting: "正在重新连接…" },
    notes: [
      ["", "明天早上有雨，出门前记得带伞。我把提醒放在 7:30 了。", "现在"],
      ["定时任务", "今天要处理的 3 件事：交水电费、回复房东、取快递。", "1 分钟前"],
      ["需要你批准：发邮件", "收件人：wang@example.com\n主题：周五聚餐改到 7 点", "2 分钟前"],
      ["有新设备要使用 Puse", "“手机” · 确认码 4821。点开核对后允许或拒绝。", "3 分钟前"],
      ["需要屏幕录制权限", "要让 Puse 看到你的屏幕，请在“系统设置 › 隐私与安全性 › 屏幕与系统录音”里打开 Puse，然后重新打开 Puse。", "5 分钟前"],
      ["需要你确认", "Puse 想在这台 Mac 上运行命令", "6 分钟前"],
    ],
    permT: "需要屏幕录制权限", permB: "要让 Puse 看到你的屏幕，请在“系统设置 › 隐私与安全性 › 屏幕与系统录音”里打开 Puse，然后重新打开 Puse。", permBtn: ["打开系统设置", "以后再说"],
    askT: "Puse 想在这台 Mac 上运行命令", askB: "在 ~/Documents/旅行", askCmd: "ls -la\ndu -sh *", askBtn: ["允许一次", "拒绝", "始终允许", "始终拒绝"],
    fbT: "Puse", fbB: "暂时打不开 Puse，正在重试。", fbBtn: "重试",
  },
  en: {
    app: "Puse Global", bar: ["File", "Edit", "View", "Window", "Help"], tabs: ["Main chat", "Feed", "Ideas", "Goals", "Artifacts"], settings: "Settings",
    mApp: [["About Puse Global"], "-", ["Settings…", "⌘,"], "-", ["Services", "›"], "-", ["Hide Puse Global", "⌘H"], ["Hide Others", "⌥⌘H"], ["Show All"], "-", ["Quit Puse Global", "⌘Q"]],
    mFile: [["New Side Chat", "⌘N"], ["Search…", "⌘K"], "-", ["Close Window", "⌘W"]],
    mView: [["Main chat", "⌘1"], ["Feed", "⌘2"], ["Ideas", "⌘3"], ["Goals", "⌘4"], ["Artifacts", "⌘5"], "-", ["Enter Full Screen", "⌃⌘F"]],
    mWin: [["Minimize", "⌘M"], ["Zoom"], "-", ["Bring All to Front"], "-", ["✓ Puse Global"]],
    mHelp: [["Keyboard Shortcuts"]],
    st: { connected: [["Open Puse Global"], ["Settings…"], "-", ["Quit Puse Global", "⌘Q"]], connecting: "Connecting…", reconnecting: "Reconnecting…" },
    notes: [
      ["", "Rain tomorrow morning, so take an umbrella. I set a reminder for 7:30.", "now"],
      ["Scheduled task", "3 things for today: pay the utility bill, reply to the landlord, pick up the parcel.", "1m ago"],
      ["Needs your approval: Email", "Recipient: wang@example.com\nSubject: Friday dinner moved to 7", "2m ago"],
      ["A new device wants to use Puse", "“Phone” · code 4821. Open to check, then allow or decline.", "3m ago"],
      ["Screen recording permission needed", "To let Puse Global see your screen, turn on Puse Global in System Settings › Privacy & Security › Screen & System Audio Recording, then reopen Puse Global.", "5m ago"],
      ["Needs your confirmation", "Puse wants to run a command on this Mac", "6m ago"],
    ],
    permT: "Screen recording permission needed", permB: "To let Puse Global see your screen, turn on Puse Global in System Settings › Privacy & Security › Screen & System Audio Recording, then reopen Puse Global.", permBtn: ["Open System Settings", "Not Now"],
    askT: "Puse wants to run a command on this Mac", askB: "In ~/Documents/Trips", askCmd: "ls -la\ndu -sh *", askBtn: ["Allow once", "Deny", "Always allow", "Always deny"],
    fbT: "Puse Global", fbB: "Can't open Puse Global right now. Retrying.", fbBtn: "Retry",
  },
};
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
const ICON = solid("#E9E2D6");
// 屏幕顶部系统菜单栏；hi = 高亮的菜单下标（-1 应用名，0.. 为 bar）；返回各菜单标题节点
async function sysBar(f, t, hi, statusHi) {
  const b = AL(f, "系统菜单栏", "HORIZONTAL", { gap: 4, pad: [3, 12, 3, 12], cross: "CENTER", fill: solid("#F4F4F6", 0.92) });
  b.primaryAxisSizingMode = "FIXED"; b.resize(1440, 28); b.x = 0; b.y = 0;
  box(b, "系统菜单（示意）", 14, 14, solid("#1D1D1F"), 4); sp(b, 6, 2);
  const items = [];
  const names = [t.app, ...t.bar];
  for (let i = 0; i < names.length; i++) {
    const it = AL(b, "菜单 · " + names[i], "HORIZONTAL", { pad: [2, 8, 2, 8], r: 5, fill: i - 1 === hi ? solid("#000000", 0.12) : null });
    const tx = await TS(it, names[i], "type-body", INK); if (i === 0) tx.fontName = BD;
    items.push(it);
  }
  spacer(b, "H");
  const si = box(b, "菜单栏状态项", 26, 22, statusHi ? solid("#000000", 0.12) : null, 5); if (!statusHi) si.fills = [];
  svg(si, `<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#1D1D1F" stroke-width="1.8" stroke-linejoin="round"><path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M19 15l.7 2.3L22 18l-2.3.7L19 21l-.7-2.3L16 18l2.3-.7z"/></svg>`, "图标 · sparkles");
  sp(b, 8, 2); await TS(b, "10月31日 周五 21:40", "type-body", INK);
  return items;
}
// 下拉菜单（系统样式）；rows: [label, shortcut] 或 "-"；opt.dis 全部置灰的标签集合；opt.status 顶部不可点状态行
async function menu(f, x, y, rows, opt = {}) {
  const m = AL(f, opt.name || "下拉菜单", "VERTICAL", { pad: [5, 5, 5, 5], fill: solid("#F6F6F8", 0.97), r: 9, stroke: "#D4D6DA" });
  m.counterAxisSizingMode = "FIXED"; m.resize(opt.w || 260, 10); m.primaryAxisSizingMode = "AUTO"; m.effects = shadow(0.2, 10, 28);
  m.x = x; m.y = y;
  if (opt.status) { const r = AL(m, "状态行（不可点）", "HORIZONTAL", { pad: [4, 10, 4, 10] }); fillW(r); await TS(r, opt.status, "type-body", DIS); rows = ["-", ...rows]; }
  for (const row of rows) {
    if (row === "-") { const w = AL(m, "分隔", "VERTICAL", { pad: [4, 10, 4, 10] }); fillW(w); const d = figma.createRectangle(); d.name = "线"; d.resize(10, 1); d.fills = [solid("#000000", 0.1)]; w.appendChild(d); fillW(d); continue; }
    const [lb, sc] = row, on = opt.hi === lb, dis = opt.dis && opt.dis.has(lb);
    const r = AL(m, "项 · " + lb, "HORIZONTAL", { gap: 16, pad: [4, 10, 4, 10], r: 5, cross: "CENTER", fill: on ? solid(BLUE) : null }); fillW(r);
    const c = on ? "#FFFFFF" : dis ? DIS : INK;
    (await TS(r, lb, "type-body", c)).layoutSizingHorizontal = "FILL";
    if (sc) await TS(r, sc, "type-body", on ? "#FFFFFF" : dis ? DIS : TER);
  }
  return m;
}
// Puse 主窗口（标题栏 + 侧边栏 + 主栏示意）；kind: chat | fallback | blank
async function win(f, t, x, y, w, h, kind = "chat", o = {}) {
  const W = AL(f, o.name || "Puse 主窗口", "VERTICAL", { r: 12, stroke: "#C9CBD0" });
  W.fills = BG_MAC; W.clipsContent = true; W.primaryAxisSizingMode = "FIXED"; W.counterAxisSizingMode = "FIXED"; W.resize(w, h); W.x = x; W.y = y;
  W.effects = shadow(o.dim ? 0.08 : 0.22, 16, 40);
  const tb = AL(W, "标题栏", "HORIZONTAL", { gap: 8, pad: [0, 14, 0, 14], cross: "CENTER", fill: solid("#F2F2F4") }); fillW(tb); tb.counterAxisSizingMode = "FIXED"; tb.resize(w, 32);
  for (const c of ["#FF5F57", "#FEBC2E", "#28C840"]) dot(tb, o.dim ? "#D0D1D4" : c, 12);
  sp(tb, 8, 2); await TS(tb, t.app, "type-caption", SEC);
  const body = AL(W, "窗口内容", "HORIZONTAL", {}); fillW(body); body.layoutSizingVertical = "FILL";
  if (kind === "fallback") { // 兜底页：web 没加载出来，没有侧边栏；居左，字号同 web token
    const c = AL(body, "兜底页（居左）", "VERTICAL", { gap: 8, pad: [72, 48, 0, 48] }); c.layoutSizingHorizontal = "FILL"; c.layoutSizingVertical = "FILL";
    await TS(c, t.fbT, "type-page-title", INK);
    await TS(c, t.fbB, "type-body", SEC); sp(c, 2, 8);
    const b = AL(c, "按钮 · " + t.fbBtn, "HORIZONTAL", { pad: [6, 16, 6, 16], r: 8, stroke: "#D9D9D9", fill: solid("#FFFFFF") });
    const bt = await TS(b, t.fbBtn, "type-body", INK); bt.fontName = BD;
    return W;
  }
  const nav = AL(body, "侧边栏（示意）", "VERTICAL", { gap: 2, pad: [16, 10, 16, 10], fill: solid("#F4F4F5") }); nav.counterAxisSizingMode = "FIXED"; nav.resize(w < 1000 ? 200 : 232, 10); nav.layoutSizingVertical = "FILL";
  for (const [i, s] of [...t.tabs, t.settings].entries()) {
    const r = AL(nav, "选项卡 / " + s, "HORIZONTAL", { pad: [8, 12, 8, 12], r: 10, fill: i === 0 ? solid("#000000", 0.06) : null }); fillW(r);
    await TS(r, s, "type-body", i === 0 ? INK : SEC);
    if (i === 4) spacer(nav, "V");
  }
  const main = AL(body, "主栏", "VERTICAL", { gap: 14, pad: [28, 32, 24, 32], cross: "CENTER" }); main.layoutSizingHorizontal = "FILL"; main.layoutSizingVertical = "FILL";
  const col = AL(main, "内容栏（居左）", "VERTICAL", { gap: 12 }); col.counterAxisSizingMode = "FIXED"; col.resize(Math.min(760, w - 320), 10); col.layoutSizingVertical = "FILL";
  await TS(col, t.tabs[0], "type-page-title", INK);
  for (const ww of [0.62, 0.48, 0.7]) { const r = box(col, "消息（示意）", Math.round(col.width * ww), 44, solid("#FFFFFF"), 18); r.strokes = [solid(LINE)]; r.strokeWeight = 1; }
  spacer(col, "V");
  const cp = box(col, "输入框（示意）", col.width, 52, solid("#FFFFFF"), 26); cp.strokes = [solid(LINE)]; cp.strokeWeight = 1;
  return W;
}
// 通知横幅（系统样式，右上角）
async function note(f, t, n, x, y) {
  const [title, bodyS, when] = n;
  const c = AL(f, "通知 · " + (title || t.app), "HORIZONTAL", { gap: 10, pad: [12, 14, 12, 12], r: 16, fill: solid("#F5F5F7", 0.96), stroke: "#D8DADD" });
  c.primaryAxisSizingMode = "FIXED"; c.resize(360, 10); c.counterAxisSizingMode = "AUTO"; c.effects = shadow(0.16, 6, 20); c.x = x; c.y = y;
  box(c, "Puse 图标（示意）", 36, 36, ICON, 9);
  const tx = AL(c, "文字", "VERTICAL", { gap: 2 }); tx.layoutSizingHorizontal = "FILL";
  const hd = AL(tx, "标题行", "HORIZONTAL", { gap: 8 }); fillW(hd);
  const tt = await TS(hd, title || t.app, "type-body", INK, { fill: true }); tt.fontName = BD; tt.layoutSizingHorizontal = "FILL";
  await TS(hd, when, "type-caption", TER);
  const b = await TS(tx, bodyS, "type-caption", INK, { fill: true, maxLines: 4 }); b.layoutSizingHorizontal = "FILL";
  return c;
}
// NSAlert sheet（系统样式：图标、标题、正文居中，按钮竖排）
async function sheet(f, W, title, bodyS, btns, mono) {
  const s = AL(f, "系统确认框（sheet，系统样式居中）", "VERTICAL", { gap: 10, pad: [20, 16, 16, 16], r: 12, fill: solid("#ECECEE"), stroke: "#C9CBD0", cross: "CENTER" });
  s.counterAxisSizingMode = "FIXED"; s.resize(260, 10); s.primaryAxisSizingMode = "AUTO"; s.effects = shadow(0.25, 12, 30);
  box(s, "Puse 图标（示意）", 56, 56, ICON, 13);
  const tt = await TS(s, title, "type-body", INK, { fill: true, center: true }); tt.fontName = BD; tt.layoutSizingHorizontal = "FILL";
  if (bodyS) { const b = await TS(s, bodyS, "type-caption", INK, { fill: true, center: true }); b.layoutSizingHorizontal = "FILL"; }
  if (mono) {
    const m = AL(s, "命令原文（等宽，最多 6 行，居左）", "VERTICAL", { pad: [8, 10, 8, 10], r: 6, fill: solid("#FFFFFF") }); fillW(m);
    const mt = await TS(m, mono, "type-caption", INK, { fill: true }); mt.layoutSizingHorizontal = "FILL";
    try { const mf = { family: "Menlo", style: "Regular" }; await figma.loadFontAsync(mf); mt.fontName = mf; } catch (e) {}
  }
  sp(s, 2, 4);
  for (const [i, lb] of btns.entries()) {
    const b = AL(s, "按钮 · " + lb, "HORIZONTAL", { pad: [5, 10, 5, 10], r: 6, align: "CENTER", fill: solid(i === 0 ? BLUE : "#FFFFFF"), stroke: i === 0 ? null : "#D0D2D6" }); fillW(b);
    await TS(b, lb, "type-body", i === 0 ? "#FFFFFF" : INK, { center: true });
  }
  s.x = W.x + Math.round((W.width - 260) / 2); s.y = W.y + 32;
  return s;
}
// 桌面（壁纸）帧
function desk(name) {
  const f = figma.createFrame(); p1.appendChild(f); f.name = name; f.clipsContent = true; f.resize(1440, 900);
  f.fills = [{ type: "GRADIENT_LINEAR", gradientTransform: [[0.6, 0.8, 0], [-0.8, 0.6, 0.6]], gradientStops: [{ position: 0, color: { ...rgb("#D9E2EE"), a: 1 } }, { position: 1, color: { ...rgb("#E9E1EC"), a: 1 } }] }];
  return f;
}
// Dock（底部居中），Puse 图标带未读角标
async function dock(f, badge) {
  const d = AL(f, "Dock", "HORIZONTAL", { gap: 10, pad: [8, 12, 8, 12], r: 22, fill: solid("#FFFFFF", 0.55), stroke: "#FFFFFF", cross: "CENTER" });
  for (let i = 0; i < 7; i++) {
    if (i === 3) {
      const ic = AL(d, "Puse 图标 · 未读角标 " + badge, "VERTICAL", { cross: "CENTER", gap: 3 });
      const sq = box(ic, "Puse 图标（示意）", 56, 56, ICON, 14); sq.layoutMode = "NONE";
      const bd = AL(sq, "未读角标", "HORIZONTAL", { pad: [1, 6, 1, 6], r: 11, fill: solid("#FF3B30"), align: "CENTER", cross: "CENTER" });
      bd.minWidth = 22; bd.minHeight = 22; await TS(bd, badge, "type-caption", "#FFFFFF");
      bd.x = 56 - bd.width + 6; bd.y = -6;
      dot(ic, "#3A3A3C", 4);
    } else { const g = AL(d, "其他 App", "VERTICAL", { cross: "CENTER", gap: 3 }); box(g, "图标（通用）", 56, 56, solid(["#C7D3E3", "#D6D0E6", "#CFE0D5", "", "#E4D6C9", "#D2D9DE", "#DCD3DB"][i]), 14); sp(g, 4, 4); }
  }
  d.x = Math.round((1440 - d.width) / 2); d.y = 900 - d.height - 8;
  return d;
}
const allDis = t => new Set([...t.mFile, ...t.mView, ...t.mHelp, ...t.mApp].filter(r => r !== "-").map(r => r[0]).filter(s => !/⌘W|关闭窗口|Close Window|进入全屏|Full Screen|关于|About|服务|Services|隐藏|Hide|显示|Show All|退出|Quit/.test(s)));
// [key, 帧名, 说明]
const SCR = [
  ["mApp", "主菜单 · 应用", "§4.1 ⌘, 拉起主窗口到设置页；不加登出（一期不做）"],
  ["mFile", "主菜单 · 文件", "§4.1/4.3 ⌘N 新旁聊、⌘K 搜索都转发给页面；⌘W 只关窗口，App 留在后台"],
  ["mView", "主菜单 · 显示", "§4.1 ⌘1–⌘5 名称与顺序随侧边栏（含重排、日记开着时最多 ⌘9）；没有工具栏项"],
  ["mWin", "主菜单 · 窗口", "§4.1 单窗口，关掉自动标签页；系统默认项"],
  ["mHelp", "主菜单 · 帮助", "§4.1 只有“快捷键”，打开页面里的快捷键表"],
  ["mFb", "主菜单 · 兜底页时置灰", "§4.12 页面没就绪：设置、新旁聊、搜索、显示各项、快捷键置灰"],
  ["stOk", "菜单栏状态项 · 已连接", "§4.2 连上时不显示状态行，不露内部信息"],
  ["stNo", "菜单栏状态项 · 正在重新连接", "§4.2 图标半透明；本次运行没连上过写“正在连接…”，断开后写“正在重新连接…”"],
  ["dock", "Dock · 未读角标", "§4.5 主窗口不在前台时收到的回复条数；回前台清零；超过 99 显示 99+；审批不计入"],
  ["notes", "系统通知 · 各类", "§4.6 主聊天不写标题、定时任务不露任务名、审批不写原因；点击落到对应会话或系统设置"],
  ["perm", "缺权限引导 · sheet", "§4.8 主窗口在前台时弹 sheet；不在前台发通知；同一种 10 分钟内只提示一次"],
  ["ask", "执行前确认 · sheet", "§4.9 只挂主窗口、不抢焦点；默认“允许一次”；命令原文等宽最多 6 行"],
  ["fb", "兜底页 · 暂时打不开", "§4.11 原因只写日志，界面只给“重试”，每 5 秒自动重载"],
  ["min", "窗口 · 最小尺寸 900×600", "§4.4 默认 1200×800，最小 900×600，不进窄屏底栏布局"],
];
async function screen(lang, k, label) {
  const t = L[lang];
  const f = desk(`${PFX}桌面 · ${lang === "zh" ? "中文" : "English"} · ${label}`);
  const menuKey = { mApp: -1, mFile: 0, mView: 2, mWin: 3, mHelp: 4, mFb: 0 };
  const kindW = k === "fb" || k === "mFb" ? "fallback" : "chat";
  if (k === "min") { await win(f, t, 270, 150, 900, 600, "chat"); await sysBar(f, t, -9, false); return f; }
  const W = await win(f, t, 120, 52, 1200, k === "dock" ? 740 : 800, kindW, { dim: k === "dock" || k === "notes" || k.startsWith("st") });
  const items = await sysBar(f, t, k in menuKey ? menuKey[k] : -9, k.startsWith("st"));
  if (k in menuKey) {
    const it = items[menuKey[k] + 1];
    const rows = k === "mFb" ? t.mFile : t[k];
    await menu(f, it.x, 27, rows, { hi: k === "mFb" ? null : (rows.find(r => r !== "-" && r[1] && r[1].startsWith("⌘")) || rows[0])[0], dis: k === "mFb" ? allDis(t) : null, name: "下拉菜单 · " + label });
  }
  if (k === "stOk") await menu(f, 1440 - 280 - 150, 27, t.st.connected, { w: 240, name: "状态项菜单" });
  if (k === "stNo") {
    const ic = f.findOne(n => n.name === "图标 · sparkles"); if (ic) ic.opacity = 0.4;
    await menu(f, 1440 - 280 - 150, 27, t.st.connected, { w: 240, status: t.st.reconnecting, name: "状态项菜单" });
  }
  if (k === "dock") await dock(f, "3");
  if (k === "notes") { let y = 40; for (const n of t.notes) { const c = await note(f, t, n, 1440 - 360 - 16, y); y += c.height + 10; } }
  if (k === "perm") await sheet(f, W, t.permT, t.permB, t.permBtn);
  if (k === "ask") await sheet(f, W, t.askT, t.askB, t.askBtn, t.askCmd);
  return f;
}
for (const n of [...p1.children]) if (n.name.startsWith(PFX)) n.remove();
const bottom = Math.max(0, ...p1.children.map(n => n.y + n.height)), left = Math.min(...p1.children.map(n => n.x));
const head = figma.createText(); p1.appendChild(head); head.fontName = BD; head.fontSize = 40; head.fills = [solid(INK)];
head.characters = "macOS 原生 · 菜单、快捷键、窗口、Dock、通知、授权引导（规格 specs/macos-native.md §4；F14 只管兜底页字号）"; head.name = PFX + "标题"; head.x = left; head.y = bottom + 240;
const out = [];
let y = head.y + 120;
for (const lang of ["zh", "en"]) {
  let x = left, col = 0;
  for (const [k, label, why] of SCR) {
    const f = await screen(lang, k, label); f.x = x; f.y = y;
    const nt = await TS(p1, why, "type-caption", SEC); nt.name = PFX + "说明 · " + label; nt.textAutoResize = "HEIGHT"; nt.resize(1440, nt.height); nt.x = x; nt.y = y + 916;
    out.push([f.id, f.name]);
    x += 1440 + 120; col++;
    if (col === 7) { col = 0; x = left; y += 900 + 200; }
  }
  if (col) y += 900 + 200;
}
return { styles: Object.keys(ST).length, n: out.length, frames: out };
