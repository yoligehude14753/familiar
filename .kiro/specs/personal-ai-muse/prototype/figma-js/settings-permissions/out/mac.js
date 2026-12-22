// 干什么：use_figma 共用辅助函数（字体、颜色、auto layout 帧、文字、进度条、清空帧、克隆顶部栏）
// 怎么跑：由 build.sh 拼到各画面脚本前面，整段作为 use_figma 的 code 执行
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag 的 `2 Android` 页（1:3）与 A1 聊天（45:2）
const page = await figma.getNodeByIdAsync("1:3");
await figma.setCurrentPageAsync(page);
const av = await figma.listAvailableFontsAsync();
const FAM = av.some(f => f.fontName.family === "Noto Sans SC") ? "Noto Sans SC" : "Inter";
async function font(style) {
  const f = av.find(x => x.fontName.family === FAM && x.fontName.style === style) || av.find(x => x.fontName.family === FAM);
  await figma.loadFontAsync(f.fontName);
  return f.fontName;
}
const R = await font("Regular"), MD = await font("Medium"), BD = await font("Bold");
const rgb = h => { const n = parseInt(h.slice(1), 16); return { r: ((n >> 16) & 255) / 255, g: ((n >> 8) & 255) / 255, b: (n & 255) / 255 }; };
const solid = (h, o = 1) => ({ type: "SOLID", color: rgb(h), opacity: o });
const grad = (a = "#0860F0", b = "#4C4EE8") => ({ type: "GRADIENT_LINEAR", gradientTransform: [[1, 0, 0], [0, 1, 0]], gradientStops: [{ position: 0, color: { ...rgb(a), a: 1 } }, { position: 1, color: { ...rgb(b), a: 1 } }] });
const GREY = "#6B6E73", INK = "#111112";

// auto layout 容器；放进 auto layout 父节点后可 fillW()
function AL(parent, name, dir, o = {}) {
  const f = figma.createFrame();
  f.name = name; f.layoutMode = dir; f.itemSpacing = o.gap ?? 0;
  const p = o.pad ?? [0, 0, 0, 0];
  f.paddingTop = p[0]; f.paddingRight = p[1]; f.paddingBottom = p[2]; f.paddingLeft = p[3];
  f.fills = o.fill ? [o.fill] : [];
  if (o.r) { f.cornerRadius = o.r; f.cornerSmoothing = 0.6; }
  if (o.stroke) { f.strokes = [solid(o.stroke)]; f.strokeWeight = 1; f.strokeAlign = "INSIDE"; }
  f.primaryAxisAlignItems = o.align ?? "MIN";
  f.counterAxisAlignItems = o.cross ?? "MIN";
  f.clipsContent = false;
  parent.appendChild(f);
  f.primaryAxisSizingMode = "AUTO"; f.counterAxisSizingMode = "AUTO";
  return f;
}
const fillW = n => { n.layoutSizingHorizontal = "FILL"; return n; };
// 固定尺寸、内容居中的盒子（按钮、圆钮）
function box(parent, name, w, h, fill, r) {
  const f = AL(parent, name, "HORIZONTAL", { fill, r, align: "CENTER", cross: "CENTER" });
  f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(w, h);
  return f;
}
function T(parent, s, size, color = INK, fnt = R, o = {}) {
  const t = figma.createText();
  t.fontName = fnt; t.fontSize = size; t.characters = s;
  t.fills = [solid(color, o.op ?? 1)];
  t.lineHeight = { unit: "PERCENT", value: o.lh ?? 140 };
  t.textAlignHorizontal = o.align ?? "LEFT";
  parent.appendChild(t);
  if (o.fill) { t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT"; }
  else if (o.w) { t.textAutoResize = "HEIGHT"; t.resize(o.w, t.height); }
  else t.textAutoResize = "WIDTH_AND_HEIGHT";
  if (o.maxLines) { t.textTruncation = "ENDING"; t.maxLines = o.maxLines; } // 先设截断再设 maxLines，否则 maxLines 回读为 1
  return t;
}
function chip(parent, s, bg, fg) {
  const c = AL(parent, "胶囊 " + s, "HORIZONTAL", { pad: [3, 9, 3, 9], fill: solid(bg), r: 12, cross: "CENTER" });
  T(c, s, 12.5, fg, MD);
  return c;
}
function dot(parent, color, d = 10) {
  const e = figma.createEllipse(); e.name = "状态点"; e.resize(d, d); e.fills = [solid(color)]; parent.appendChild(e); return e;
}
// 固定宽度进度条：灰轨 + 按比例的实色/渐变条
function bar(parent, w, pct, paint, h = 6) {
  const tr = figma.createFrame(); tr.name = "进度条"; tr.resize(w, h); tr.cornerRadius = h / 2; tr.fills = [solid("#ECEDEF")]; tr.clipsContent = true;
  parent.appendChild(tr);
  const r = figma.createRectangle(); r.name = "进度"; r.resize(Math.max(2, w * pct), h); r.cornerRadius = h / 2; r.fills = [paint];
  tr.appendChild(r); r.x = 0; r.y = 0;
  return tr;
}
function spacer(parent, dir = "H") {
  const s = figma.createFrame(); s.name = "间隔"; s.fills = []; s.resize(1, 1); parent.appendChild(s);
  if (dir === "H") s.layoutSizingHorizontal = "FILL"; else s.layoutSizingVertical = "FILL";
  return s;
}
function svg(parent, markup, name) { const n = figma.createNodeFromSvg(markup); n.name = name; parent.appendChild(n); return n; }

// 清空画面帧，只保留底栏实例；返回 { root, barInst }
async function resetScreen(id) {
  const root = await figma.getNodeByIdAsync(id);
  let barInst = null;
  for (const c of [...root.children]) {
    if (c.type === "INSTANCE" && !barInst) { barInst = c; continue; }
    c.remove();
  }
  const a1 = await figma.getNodeByIdAsync("45:2");
  root.fills = JSON.parse(JSON.stringify(a1.fills));
  root.clipsContent = true;
  return { root, barInst, a1 };
}
// 从 A1 克隆状态栏和顶部栏（不要左上菜单钮）
function cloneHeader(root, a1) {
  const rb = a1.absoluteBoundingBox;
  const clones = [];
  for (const c of a1.children) {
    if (c.type === "INSTANCE") continue;
    if (c.y + c.height > 106) continue;
    const k = c.clone(); root.appendChild(k); k.x = c.x; k.y = c.y; clones.push(k);
  }
  // 删菜单钮：位于左侧 56px 以内、y≥20 的节点
  const all = [...clones];
  for (const k of clones) if ("findAll" in k) all.push(...k.findAll(() => true));
  const kb = root.absoluteBoundingBox;
  for (const n of all) {
    if (n.removed) continue;
    const b = n.absoluteBoundingBox; if (!b) continue;
    if (b.x - kb.x + b.width <= 58 && b.y - kb.y >= 20 && b.width >= 20) n.remove();
  }
  return clones.filter(k => !k.removed).length;
}
function pageTitle(root, s) { const t = T(root, s, 34, INK, R, { lh: 120 }); t.x = 18; t.y = 112; return t; }
function content(root, y) {
  const c = AL(root, "内容", "VERTICAL", { gap: 10 });
  c.counterAxisSizingMode = "FIXED"; c.resize(388, 10); c.primaryAxisSizingMode = "AUTO";
  c.x = 12; c.y = y; return c;
}
function card(parent, name, o = {}) {
  const c = AL(parent, name, "VERTICAL", { gap: o.gap ?? 8, pad: o.pad ?? [16, 16, 16, 16], fill: solid("#FFFFFF"), r: o.r ?? 22, stroke: o.stroke === false ? null : "#E3E5E8" });
  fillW(c); return c;
}
function finish(root, barInst) { if (barInst) { root.appendChild(barInst); barInst.x = 0; barInst.y = 827; } }
// 干什么：settings-permissions（权限页）两端共用：中英文案（与 web i18n / Android strings.xml 一致）、颜色 token、线性图标、文字/行/页头/菜单/开关画法、区块定位、原型连线
// 怎么跑：不单独执行；run.sh 把 ../lib.js + perm-common.js + perm-screens.js + perm-<mac|android>.js 拼成一段给 use_figma
// 需要：本地 text styles type-*（type-styles.js 建的）；规格 ~/Documents/pam-muse-ref/specs/settings-permissions.md §4
const SECTION_GAP = 400, PFX = "settings-permissions/";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
const FALLBACK = { "type-page-title": 22, "type-section": 13, "type-card-title": 15, "type-body": 14, "type-caption": 12 };
const MODES = { zh: { ask: "每次询问", allow: "始终允许", deny: "始终拒绝" }, en: { ask: "Ask every time", allow: "Always allow", deny: "Always deny" } };
// 文案：规格 4.2–4.14；Mac 取 web/src/i18n/en.ts（被屏蔽的文件夹 = PR #272），Android 取 strings.xml（cn）/ global strings.xml
const PC = {
  zh: { title: "权限", actions: "操作", system: "系统授权", saved: "记住的选择", revoke: "撤销",
    on: "已开启", turnOn: "去开启", openSettings: "去设置", restricted: "已被限制", reopen: "重新打开", approx: "大致位置",
    reopenNote: "打开 Puse 后才会生效。", allowOnce: "允许一次", deny: "拒绝",
    savedEmpty: "你在审批卡的「更多选项」里选了始终允许、始终拒绝或对某个定时任务始终允许后，会显示在这里。",
    grants: [["始终允许：发给 妈妈", "allow"], ["今天允许：在 jd.com 上", "allow"], ["始终拒绝：在网页上传文件", "deny"], ["始终允许：发消息（只对定时任务「每天早报」）", "allow"]],
    oldShell: "更新 Puse 后才能在这里查看和修改本机权限。",
    mac: { actionsDesc: "Puse 在这台 Mac 上做这些事之前是否先问你。", systemDesc: "在系统设置里开关，点一项会跳到对应位置。",
      acts: [["computer_control", "monitor", "操作电脑", "截取屏幕，看你屏幕上的内容", ["screen_recording"]], ["system_run", "cmd", "运行命令", "在这台 Mac 上运行命令", ["accessibility", "automation"]],
        ["files_read", "file", "读取文件", "打开和列出这台 Mac 上的文件", ["full_disk_access"]], ["files_write", "edit", "修改文件", "在这台 Mac 上新建或覆盖文件", ["full_disk_access"]], ["clipboard_read", "copy", "读取剪贴板", "读你复制的文字", []]],
      sys: [["screen_recording", "monitor", "屏幕录制", "操作电脑时截取屏幕"], ["full_disk_access", "file", "完全磁盘访问权限", "读取和修改受保护位置的文件"],
        ["accessibility", "keyboard", "辅助功能", "运行命令时替你点击和按键"], ["automation", "grid", "自动化", "运行命令时操作其他 App"], ["notifications", "bell", "通知", "收到 Puse 的消息和审批"]],
      need: { screen_recording: "还要开启屏幕录制。", full_disk_access: "还要开启完全磁盘访问权限。", accessibility: "还要开启辅助功能。", automation: "还要开启自动化。" },
      askRun: "Puse 想在这台 Mac 上运行命令", askRunCmd: "cd ~/Downloads && ls -lh *.pdf", askRunIn: "在 ~/Downloads 中",
      blocked: "被屏蔽的文件夹", blockedDesc: "即使开了完全磁盘访问权限，Puse 也不会读取或修改这些文件夹里的文件。运行命令时会拦下写到这些文件夹的命令，但不能保证认出每一种写法；截取屏幕时，屏幕上正开着的这些文件夹里的内容也会被截到。", blockedAdd: "添加文件夹", blockedRemove: "移除",
      blockedList: ["~/Documents/报税", "~/Pictures/家人"],
      askWrite: "Puse 想写入一个文件", askWritePath: "~/Documents/旅行清单.md", askWriteNote: "会覆盖原文件。" },
    android: { actionsDesc: "Puse 在这部手机上做这些事之前是否先问你。", systemDesc: "点一项会跳到对应位置。",
      acts: [["contacts", "people", "通讯录", "按名字找联系人", ["contacts"]], ["calendar", "calendar", "日历", "查看你的日程", ["calendar"]]],
      alwaysAsk: "每次都先问我", alwaysAskDesc: "打开后，通讯录和日历设成始终允许的也会每次先问你",
      sys: [["notifications", "bell", "通知", "收到 Puse 的消息和审批，在通知里直接回复或允许"], ["location", "pin", "位置", "你问附近、天气、路线时用"],
        ["calendar", "calendar", "日历", "查看你的日程"], ["contacts", "people", "通讯录", "按名字找联系人"],
        ["background", "battery", "后台运行", "不开的话系统会关掉 Puse，收不到消息"], ["autostart", "power", "自启动", "开机后自动连上"]],
      needFmt: s => "还要开启" + s + "权限。", askContacts: "Puse 想查看你的通讯录", askNote: "允许一次或拒绝；2 分钟内没选按拒绝处理",
      permNeeded: "Puse 需要通讯录权限", permNeededBody: "点这里开启，然后再让 Puse 试一次。", app: "Puse" } },
  en: { title: "Permissions", actions: "Actions", system: "System permissions", saved: "Saved choices", revoke: "Revoke",
    on: "On", turnOn: "Turn on", openSettings: "Open settings", restricted: "Restricted", reopen: "Reopen", approx: "Approximate",
    reopenNote: "Takes effect after Puse reopens.", allowOnce: "Allow once", deny: "Deny",
    savedEmpty: "Choices you make under More options on approval cards, like Always allow, Always deny or Always allow for a scheduled task, show up here.",
    grants: [["Always allowed: send to Mom", "allow"], ["Allowed today: on jd.com", "allow"], ["Always denied: upload files on websites", "deny"], ["Always allowed: send messages (scheduled task \"Morning brief\" only)", "allow"]],
    oldShell: "Update Puse to see and change permissions for this Mac here.",
    mac: { actionsDesc: "Whether Puse asks you before doing these things on this Mac.", systemDesc: "These are turned on or off in System Settings. Click an item to open it.",
      acts: [["computer_control", "monitor", "Computer control", "Take screenshots to see what's on your screen", ["screen_recording"]], ["system_run", "cmd", "Run commands", "Run commands on this Mac", ["accessibility", "automation"]],
        ["files_read", "file", "Read files", "Open and list files on this Mac", ["full_disk_access"]], ["files_write", "edit", "Change files", "Create or overwrite files on this Mac", ["full_disk_access"]], ["clipboard_read", "copy", "Read clipboard", "Read text you've copied", []]],
      sys: [["screen_recording", "monitor", "Screen Recording", "Lets Puse capture your screen for Computer control"], ["full_disk_access", "file", "Full Disk Access", "Lets Puse read and change files in protected locations"],
        ["accessibility", "keyboard", "Accessibility", "Lets Puse click and press keys for you when running commands"], ["automation", "grid", "Automation", "Lets Puse control other apps when running commands"], ["notifications", "bell", "Notifications", "Get Puse messages and approvals"]],
      need: { screen_recording: "Screen Recording also needs to be turned on.", full_disk_access: "Full Disk Access also needs to be turned on.", accessibility: "Accessibility also needs to be turned on.", automation: "Automation also needs to be turned on." },
      askRun: "Puse wants to run a command on this Mac", askRunCmd: "cd ~/Downloads && ls -lh *.pdf", askRunIn: "In ~/Downloads",
      blocked: "Blocked folders", blockedDesc: "Even with Full Disk Access on, Puse won't read or change files in these folders. Commands that name these folders are blocked, but not every way of writing a path can be caught. Screenshots still capture these folders if they're open on screen.", blockedAdd: "Add folder", blockedRemove: "Remove",
      blockedList: ["~/Documents/Taxes", "~/Pictures/Family"],
      askWrite: "Puse wants to write a file", askWritePath: "~/Documents/Trip checklist.md", askWriteNote: "This replaces the existing file." },
    android: { actionsDesc: "Whether Puse asks you before doing these things on this phone.", systemDesc: "Tap an item to open it.",
      acts: [["contacts", "people", "Contacts", "Find people by name", ["contacts"]], ["calendar", "calendar", "Calendar", "See your schedule", ["calendar"]]],
      alwaysAsk: "Always ask first", alwaysAskDesc: "When on, Contacts and Calendar ask you first even if set to Always allow",
      sys: [["notifications", "bell", "Notifications", "Get Puse messages and approvals, and reply or allow right from the notification"], ["location", "pin", "Location", "Used when you ask about nearby places, weather or routes"],
        ["calendar", "calendar", "Calendar", "See your schedule"], ["contacts", "people", "Contacts", "Find people by name"],
        ["background", "battery", "Run in background", "Without this the system may close Puse and you'll miss messages"], ["autostart", "power", "Autostart", "Reconnect after the phone restarts"]],
      needFmt: s => s + " access also needs to be turned on.", askContacts: "Puse wants to look at your contacts", askNote: "Allow once or deny. If you don't choose in 2 minutes, it's denied.",
      permNeeded: "Puse needs Contacts access", permNeededBody: "Tap to turn it on, then ask Puse to try again.", app: "Puse Global" } },
};
PC.zh.lang = "zh"; PC.en.lang = "en";
// 颜色：桌面取 web/src/styles.css 浅色 token，Android 取 ui/Theme.kt（与 settings-connectors 原型同一套）
const TOK = {
  mac: { page: "#FCFCFC", card: "#FFFFFF", text: ["#111112", 1], text2: ["#000409", 0.59], text3: ["#000711", 0.55], divider: ["#000000", 0.1],
    fill2: "#F3F4F5", accent: "#0064D4", accentSoft: "#E6F0FB", danger: "#C01F37", scrim: ["#000000", 0.32], toggleOff: "#D7D9DC" },
  android: { page: "#FAFAFA", card: "#FFFFFF", text: ["#111418", 1], text2: ["#5F646C", 1], text3: ["#80868F", 1], divider: ["#E6E7EA", 1],
    fill2: "#F1F2F4", accent: "#0860F0", accentSoft: "#E7EFFE", danger: "#C4262E", scrim: ["#000000", 0.4], toggleOff: "#C9CCD1" },
};
// 线性图标（24 网格、1.8 描边，自绘；不用 Meta 素材）
const IP = {
  monitor: "M3 5h18v11H3zM8 20h8M12 16v4", cmd: "M4 5h16v14H4zM7 10l3 2-3 2M12 15h5", file: "M6 3h8l4 4v14H6zM14 3v4h4",
  edit: "M4 20h4L19 9l-4-4L4 16zM13 7l4 4", copy: "M8 8h12v12H8zM4 16V4h12", bell: "M6 16V11a6 6 0 0 1 12 0v5l2 2H4zM10 20a2 2 0 0 0 4 0",
  keyboard: "M3 6h18v12H3zM7 10h1M11 10h1M15 10h1M7 14h10", grid: "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z",
  pin: "M12 21s-6-5.5-6-11a6 6 0 0 1 12 0c0 5.5-6 11-6 11ZM12 12a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z", calendar: "M4 6h16v14H4zM4 10h16M8 3v4M16 3v4",
  people: "M9 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM3 20a6 6 0 0 1 12 0M16 5a3 3 0 0 1 0 6M18 14a5 5 0 0 1 3 6", battery: "M3 8h15v8H3zM21 11v2M6 11h6",
  power: "M12 3v8M7 6a7 7 0 1 0 10 0", shield: "M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z",
  folder: "M3 6h6l2 2h10v11H3z", plus: "M12 5v14M5 12h14",
  expand: "M7 10l5 5 5-5", check: "M5 12l4 4 10-10", chev: "M9 6l6 6-6 6", back: "M15 6l-6 6 6 6",
};
function ic(parent, k, size, col) {
  const [hex, a] = Array.isArray(col) ? col : [col, 1];
  const n = svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${hex}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${IP[k]}"/></svg>`, "图标/" + k);
  n.opacity = a; return n;
}
// 文字：只用 type-* 样式，不在样式上覆盖字体（覆盖会断开样式）
async function tx(parent, s, style, col, o = {}) {
  const t = figma.createText(); t.fontName = R; t.characters = s; t.fontSize = FALLBACK[style] || 14;
  if (ST[style]) await t.setTextStyleIdAsync(ST[style]);
  t.fills = [solid(col[0], col[1])]; t.textAlignHorizontal = o.align || "LEFT"; t.name = o.name || s.slice(0, 24);
  parent.appendChild(t);
  if (o.fill) { t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT"; }
  else if (o.w) { t.textAutoResize = "HEIGHT"; t.resize(o.w, t.height); }
  else t.textAutoResize = "WIDTH_AND_HEIGHT";
  return t;
}
function hline(parent, tk) { const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid(tk.divider[0], tk.divider[1])]; parent.appendChild(d); d.layoutSizingHorizontal = "FILL"; return d; }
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
// 干什么：`1 macOS` 页的区块「settings-permissions」：权限页（含被屏蔽的文件夹） 默认 / 档位菜单 / 缺授权与重开 / 记住的选择为空 / 老版本壳、确认框（运行命令、覆盖文件）中文 7 帧 + 英文 4 帧 + 说明板；行和菜单接原型跳转
// 怎么跑：sh run.sh mac（幂等：同名区块原地清空重建，位置不动）
// 需要：lib.js + perm-common.js + perm-screens.js + perm-place.js；第 0 页组件「导航 / 侧边栏 · 桌面」（找不到就画占位侧栏）
const P1 = await figma.getNodeByIdAsync("1:2"); await P1.loadAsync(); await figma.setCurrentPageAsync(P1);
const MW = 1440, MH = 900, SIDEW = 256, COLW = 760, GAPX = 200, ROWY = 1500, TOP = 200;
const P0 = figma.root.children.find(p => p.name.startsWith("0 ")); await P0.loadAsync();
const SIDE = P0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面");
const SIDE_EN = { "选项卡": "Tabs", "你可以长按来重新排序": "Long-press to reorder", "主要聊天": "Main chat", "动态": "Feed", "点子": "Ideas", "目标": "Goals", "产物": "Artifacts",
  "旁聊": "Side chats", "搜索": "Search", "周末露营装备清单": "Weekend camping checklist", "整理 10 月账单": "Sort out October bills", "比较两款降噪耳机": "Compare two noise-canceling headphones", "给妈妈挑生日礼物": "Pick a birthday gift for Mom" };
const { s: SEC, fresh } = await section(P1, "settings-permissions");
const tk = TOK.mac;
async function macFrame(name, lang) {
  const f = figma.createFrame(); f.name = PFX + "mac/" + name; f.resize(MW, MH); f.fills = [solid(tk.page)]; f.clipsContent = true; SEC.appendChild(f);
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
// 内容比一屏长时把帧拉长（滚动页，整页展示），侧栏跟着拉
function grow(f, col) { const h = Math.max(MH, Math.round(col.y + col.height + 48)); if (h > MH) { f.resize(MW, h); for (const c of f.children) if (c.name.startsWith("导航") || c.name.startsWith("侧边栏") || c.type === "INSTANCE") try { c.resize(SIDEW, h); } catch (e) {} } }
// 原生确认框（NSAlert sheet，挂在主窗口顶部）：App 图标、标题、正文、四个按钮竖排。系统框文字居中是 macOS 自带样式（例外）
async function alertSheet(f, L, kind) {
  scrim(f, tk);
  const P = L.mac, a = AL(f, "确认框", "VERTICAL", { gap: 10, pad: [20, 20, 16, 20], fill: solid("#F4F4F5"), r: 12, cross: "CENTER" });
  a.counterAxisSizingMode = "FIXED"; a.resize(300, 10); a.primaryAxisSizingMode = "AUTO";
  a.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.3 }, offset: { x: 0, y: 12 }, radius: 40, spread: 0, visible: true, blendMode: "NORMAL" }];
  const ico = box(a, "App 图标", 56, 56, grad(), 14); ic(ico, "shield", 30, "#FFFFFF");
  await tx(a, kind === "run" ? P.askRun : P.askWrite, "type-card-title", tk.text, { fill: true, align: "CENTER", name: "标题" });
  if (kind === "run") {
    const m = await tx(a, P.askRunCmd, "type-caption", tk.text, { fill: true, name: "命令原文（等宽）" });
    const mono = (await figma.listAvailableFontsAsync()).find(x => ["Menlo", "SF Mono", "JetBrains Mono", "Roboto Mono"].includes(x.fontName.family) && x.fontName.style === "Regular");
    if (mono) { await figma.loadFontAsync(mono.fontName); m.fontName = mono.fontName; }
    await tx(a, P.askRunIn, "type-caption", tk.text2, { fill: true, align: "CENTER", name: "目录" });
  } else {
    await tx(a, P.askWritePath + "\n" + P.askWriteNote, "type-caption", tk.text2, { fill: true, align: "CENTER", name: "路径" });
  }
  const bs = AL(a, "按钮", "VERTICAL", { gap: 8, pad: [6, 0, 0, 0] }); fillW(bs);
  for (const [s, primary] of [[L.allowOnce, true], [L.deny, false], [MODES[L.lang].allow, false], [MODES[L.lang].deny, false]]) {
    const b = AL(bs, "按钮 / " + s, "HORIZONTAL", { pad: [5, 12, 5, 12], fill: solid(primary ? tk.accent : "#FFFFFF"), r: 6, align: "CENTER", cross: "CENTER" }); fillW(b);
    if (!primary) { b.strokes = [solid("#000000", 0.12)]; b.strokeWeight = 1; }
    await tx(b, s, "type-body", primary ? ["#FFFFFF", 1] : tk.text, { name: "按钮文字" });
  }
  a.x = Math.round(SIDEW + (MW - SIDEW - 300) / 2); a.y = 28;
  return a;
}
const DEF = { blocked: true, modes: { computer_control: "ask", system_run: "ask", files_read: "allow", files_write: "ask", clipboard_read: "deny" },
  sys: { screen_recording: "granted", full_disk_access: "granted", accessibility: "granted", automation: "granted", notifications: "granted" } };
const NEED = { blocked: true, modes: { computer_control: "allow", system_run: "allow", files_read: "allow", files_write: "ask", clipboard_read: "ask" },
  sys: { screen_recording: "restart", full_disk_access: "denied", accessibility: "not_determined", automation: "restricted", notifications: "denied" } };
// [行, 列, 语言, 状态, 菜单锚点, 弹框, 标题, 备注]
const SCREENS = [
  [0, 0, "zh", DEF, null, null, "默认", "设置 > 权限。行名照 Muse 按能力分；档位、授权状态每次进页和回到前台时重读。被屏蔽的文件夹先于三档判断，命中直接拒绝、不弹确认框"],
  [0, 1, "zh", DEF, "computer_control", null, "档位菜单", "点行右侧的档位展开三项，当前项打勾；改了立即生效，不确认、不提示"],
  [0, 2, "zh", NEED, null, null, "缺授权 / 需重开", "始终允许但缺授权时行下出蓝字「还要开启…」，点了等于点对应系统授权行；屏幕录制刚开要重开 Puse"],
  [0, 3, "zh", { ...DEF, empty: true }, null, null, "记住的选择为空", "审批卡上记下的选择撤销完或从没记过"],
  [1, 0, "zh", { ...DEF, blocked: null, legacy: true, empty: true }, null, null, "老版本 Mac 壳", "壳太旧、读不到本机档位时只提示更新，不画空白行"],
  [1, 1, "zh", DEF, null, "run", "确认框 · 运行命令", "每次询问档：命令原文等宽最多 6 行；选「始终…」会同步改上面那一行；115 秒没答按拒绝"],
  [1, 2, "zh", DEF, null, "write", "确认框 · 覆盖文件", "文件已存在时多一句「会覆盖原文件。」"],
  [2, 0, "en", DEF, null, null, "Puse Global · Permissions", ""],
  [2, 1, "en", DEF, "computer_control", null, "Puse Global · Mode menu", ""],
  [2, 2, "en", NEED, null, null, "Puse Global · Needs access / Reopen", ""],
  [2, 3, "en", DEF, null, "run", "Puse Global · Confirm · Run command", ""],
];
const F = {};
for (const [r, c, lang, st, anchor, dlg, title, note] of SCREENS) {
  const L = PC[lang], { f, col } = await macFrame((lang === "en" ? "en/" : "") + title, lang);
  const ROWS = await permPage(col, L, "mac", st);
  grow(f, col);
  if (anchor) await menu(f, ROWS["act:" + anchor], L, st.modes[anchor], tk, null);
  if (dlg) await alertSheet(f, L, dlg);
  const x = 80 + c * (MW + GAPX), y = TOP + r * ROWY; f.x = x; f.y = y;
  label(SEC, "macOS · " + title, note, x, y, MW);
  F[lang + ":" + title] = { f, ROWS };
}
const g = k => F[k] && F[k].f;
await link(F["zh:默认"].ROWS["act:computer_control"], g("zh:档位菜单"), "档位 → 菜单");
await link(g("zh:档位菜单").findOne(n => n.name === "菜单项 / 始终允许"), g("zh:默认"), "菜单项 → 默认");
await link(F["zh:默认"].ROWS["act:system_run"], g("zh:确认框 · 运行命令"), "（演示）运行命令 → 确认框");
await link(g("zh:确认框 · 运行命令").findOne(n => n.name === "按钮 / 允许一次"), g("zh:默认"), "允许一次 → 默认");
await link(F["en:Puse Global · Permissions"].ROWS["act:computer_control"], g("en:Puse Global · Mode menu"), "en mode → menu");
const B = await board(SEC, "权限 · 说明板", [
  ["系统授权右侧状态（两端同一张表）", ["已开启 / On：灰字 + 右箭头，点了去系统设置方便关掉", "去开启 / Turn on：蓝字；没决定过直接弹系统授权框，被拒过跳到系统设置对应位置",
    "已被限制 / Restricted：灰字，不响应（MDM、家长控制）", "去设置 / Open settings：灰字 + 右箭头（Android 自启动检测不了）", "重新打开 / Reopen：蓝字，重启 Puse；说明下多一行「打开 Puse 后才会生效。」", "大致位置 / Approximate：灰字 + 右箭头（Android 只开了大致位置）"]],
  ["设置首页入口", ["第一组：连接器 → 权限 → 设备；行只有盾牌线性图标、「权限 / Permissions」、右箭头，不显示角标或计数", "普通浏览器打开 web 时不显示这一行（没有本机能力可管）"]],
  ["三档（照 Muse 档案：Ask every time / Always allow / Always deny）", ["中文统一「每次询问 / 始终允许 / 始终拒绝」；Mac 本机三档没有「本次会话」档，Muse 档案里未取证，不加",
    "本机能力默认始终允许（用户定）：Mac 全部能力、Android 除发短信 / 拨打电话 / 回复通知外的各组；这三组代表用户对外发出，默认每次询问；「每次都先问我」打开后都按每次询问。默认帧里的档位只演示各档长相"]],
  ["被屏蔽的文件夹（仅 Mac）", ["照 Muse「Blocked folders」：即使开了完全磁盘访问也不碰；放在本页、文案为自定（Muse 位置未取证）", "「添加文件夹」弹系统选文件夹面板；重复添加或已被上级覆盖时 toast 提示；「移除」后 toast 带 5 秒撤销；列表为空显示「还没有屏蔽的文件夹。」", "按磁盘上的同一个文件夹判断（大小写、firmlink、符号链接不同的写法都拦）；运行命令按原文里能认出的路径拦，截屏不受限，说明文案写明"]],
  ["不出现在界面上", ["命令名、node_id、JSON 参数、开发者路径；授权继承（升级后保住授权）由 PR #25 处理，本页只实时读状态，不弹「升级后请重新授权」"]],
], 80 + 4 * (MW + GAPX), TOP);
label(SEC, "说明板（两端共用）", "", B.x, B.y, 1200);
const pos = fit(SEC, P1);
return { page: "1 macOS", section: SEC.id, type: SEC.type, fresh, pos, sidebar: !!SIDE, frames: Object.fromEntries(Object.entries(F).map(([k, v]) => [k, v.f.id])), board: B.id, links: LINKS };
