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
