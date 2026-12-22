// 干什么：`2 Android` 页区块「data-import · Android」：导入数据与记忆的全部画面（入口、记忆搬家、手机一次授权、App 导出引导、分享接收、Shizuku、来源管理）
// 怎么跑：sh settings-direct.sh data-import-android shots（幂等：区块原地清空重画）
// 需要：lib.js + settings-icons.js + settings-common.js；方案 .kiro/specs/personal-ai-muse/data-import/design.md
const PG = await figma.getNodeByIdAsync("1:3"); await PG.loadAsync(); await figma.setCurrentPageAsync(PG);
const { s: SEC, fresh } = await section(PG, "data-import · Android");
const TOP = 200, STEP = 412 + 120;

// App 图标占位：圆角方块 + 首字（不用对方商标图）
async function appIcon(parent, s, bg) {
  const b = box(parent, "App 图标 / " + s, 36, 36, solid(bg), 10);
  await tx(b, s.slice(0, 1), "type-card-title", "#FFFFFF", { align: "CENTER", name: "首字" }); return b;
}
// 步骤列表：圆形序号 + 文字；st = done | now | todo
async function steps(parent, list) {
  const c = cardBox(parent, "步骤", [8, 16, 8, 16]);
  for (let i = 0; i < list.length; i++) {
    const [t, s, st] = list[i];
    if (i) hr(c, 40);
    const r = AL(c, "步骤 / " + t, "HORIZONTAL", { gap: 14, pad: [12, 0, 12, 0] }); fillW(r);
    const n = box(r, "序号", 26, 26, st === "done" ? solid(P.green) : st === "now" ? solid(P.text) : solid(P.fill3), 13);
    if (st === "done") ico(n, "check", 16, "#FFFFFF"); else await tx(n, String(i + 1), "type-caption", st === "now" ? "#FFFFFF" : P.text2, { align: "CENTER" });
    const v = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(v);
    await tx(v, t, "type-body", P.text, { fill: true });
    if (s) await tx(v, s, "type-caption", P.text3, { fill: true });
  }
  return c;
}
// 文件卡（分享进来的文件）
async function fileCard(parent, name, meta) {
  const c = cardBox(parent, "文件卡", [12, 14, 12, 14]);
  const r = AL(c, "行", "HORIZONTAL", { gap: 12, cross: "CENTER" }); fillW(r);
  const ib = box(r, "文件图标", 40, 40, solid(P.fill2), 10); ico(ib, "file", 22, P.text2);
  const v = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(v);
  await tx(v, name, "type-body", P.text, { fill: true, lines: 1 }); await tx(v, meta, "type-caption", P.text3, { fill: true });
  return c;
}
// Android 系统权限弹窗（系统样式，非 Puse 组件）
async function sysPerm(f, title, opts) {
  scrim(f);
  const w = f.width - 48;
  const d = AL(f, "系统权限弹窗", "VERTICAL", { gap: 14, pad: [24, 24, 18, 24], fill: solid("#F3F1F6"), r: 28, cross: "CENTER" });
  d.counterAxisSizingMode = "FIXED"; d.resize(w, 10); d.primaryAxisSizingMode = "AUTO";
  const ib = box(d, "权限图标", 28, 28, null, 14); ico(ib, "user", 24, "#4A4458");
  await tx(d, title, "type-card-title", "#1D1B20", { fill: true, align: "CENTER" });
  for (const o of opts) { const b = AL(d, "选项 / " + o, "HORIZONTAL", { pad: [12, 16, 12, 16], fill: solid("#E8DEF8"), r: 20, align: "CENTER" }); fillW(b); await tx(b, o, "type-body", "#1D1B20"); }
  d.x = 24; d.y = Math.round((f.height - d.height) / 2);
}

// ---------- 各画面 ----------
async function hub(col) {
  await head(col, "导入数据与记忆", { cap: "从其他 AI 和你常用的 App 把关于你的事带过来。每一类都单独授权，随时可以删。" });
  await sec(col, "从其他 AI");
  await group(col, "从其他 AI", [
    { i: "copy", t: "复制提示词，粘贴回答", s: "ChatGPT、豆包、Kimi 等记得的你" },
    { i: "upload", t: "上传聊天导出", s: "ChatGPT、Claude、Gemini、Meta AI 的 .zip，最大 100 MB" },
  ]);
  await sec(col, "这台手机");
  await group(col, "这台手机", [{ i: "phone", t: "通讯录、日历、相册、使用时长、通知", s: "已开启 3 项", dot: P.green }]);
  await sec(col, "其他 App 的导出文件");
  await group(col, "导出文件", [
    { i: "file", t: "微信、支付宝、京东账单", s: "在对方 App 里导出，分享给 Puse" },
    { i: "download", t: "个人信息副本", s: "抖音、B站、美团、淘宝、高德" },
  ]);
  await sec(col, "已导入");
  await group(col, "已导入", [{ i: "data", t: "管理数据来源", v: "4 个" }]);
  await sec(col, "高级");
  await group(col, "高级", [{ i: "terminal", t: "用 Shizuku 读取其他 App 的文件", s: "需要开发者选项和无线调试" }]);
}
async function paste(col) {
  await head(col, "从其他 AI 导入");
  await steps(col, [["复制下面的提示词", null, "done"], ["粘贴到你在用的 AI 助手里", "例如 ChatGPT、豆包、Kimi", "done"], ["把它的回答粘贴回这里", null, "now"]]);
  const c = cardBox(col, "提示词", [14, 16, 14, 16]); c.itemSpacing = 10;
  const h = AL(c, "标题行", "HORIZONTAL", { cross: "CENTER" }); fillW(h);
  await tx(h, "提示词", "type-section", P.text2); spacer(h); await btn(h, "复制", "secondary", { i: "copy", h: 32 });
  await tx(c, "列出你保存的所有关于我的记忆，以及你从我们过去的对话中了解到的关于我的情况。放进一个代码块，每行一条：[保存日期，如有] - 记忆内容。包括我希望你怎么回复、我的个人信息、在做的项目、常用工具、我纠正过你的地方。尽量保留我的原话。", "type-caption", P.text2, { fill: true, lines: 5 });
  await tx(c, "可以先删掉不想带过来的内容。", "type-caption", P.text3, { fill: true });
  await input(col, null, "[2026-09-12] - 在上海做产品经理\n[2026-09-20] - 不吃香菜\n[2026-10-02] - 回答要短，先说结论\n[2026-10-08] - 养了一只叫团子的橘猫", { multi: 132, bg: P.card, focus: true });
  await btn(col, "添加到记忆", "primary", { fill: true });
  await note(col, "Puse 会读取这些内容，记下其中长期有效的事，跳过临时和敏感的信息。这不是逐字复制。");
}
async function pasteDone(col) {
  await head(col, "从其他 AI 导入");
  const c = cardBox(col, "完成", [20, 16, 20, 16]); c.itemSpacing = 10; c.counterAxisAlignItems = "CENTER";
  const ok = box(c, "完成图标", 48, 48, solid(P.green, 0.12), 24); ico(ok, "circle-check", 28, P.green);
  await tx(c, "记下了 4 条", "type-card-title", P.text, { align: "CENTER" });
  await tx(c, "在上海做产品经理 · 不吃香菜 · 回答要短，先说结论 · 养了一只叫团子的橘猫", "type-body", P.text2, { fill: true, align: "CENTER" });
  await btn(col, "看看我了解到你什么", "primary", { fill: true });
  await btn(col, "再导入一份", "secondary", { fill: true });
  await note(col, "点上面的按钮会新开一段对话，问「我更新了记忆，你了解到我什么？」");
}
const PHONE = (st) => [
  { i: "user", t: "通讯录", s: "只读名字、分组、公司；不读电话号码", end: st[0] },
  { i: "calendar", t: "日历", s: "过去 12 个月和未来 3 个月的日程", end: st[1] },
  { i: "image", t: "相册信息", s: "拍摄时间和地点；不读照片内容，不上传照片", end: st[2] },
  { i: "clock", t: "应用使用时长", s: "每个 App 每天用了多久", end: st[3] },
  { i: "bell", t: "通知", s: "从现在起记下订单、快递、出行通知；验证码会被遮住", end: st[4] },
];
async function phone(col, st, done) {
  await head(col, "这台手机", { cap: "每一项单独授权，只读一次汇总成记忆；通知会从开启起持续记录。" });
  await group(col, "权限", PHONE(st));
  if (done) {
    await sec(col, "读到的");
    await group(col, "结果", [
      { t: "通讯录", v: "312 人 · 3 个分组", end: "none" }, { t: "日历", v: "486 个日程", end: "none" },
      { t: "相册信息", v: "8,214 张 · 37 个地点", end: "none" }, { t: "应用使用时长", v: "最近 6 个月", end: "none" },
    ], { lines: true });
    await btn(col, "看看我了解到你什么", "primary", { fill: true });
  } else {
    await btn(col, "全部开启", "primary", { fill: true });
    await note(col, "原始数据只存在你的云主机上，不会用来训练模型。短信和通话记录不读取。");
  }
}
async function apps(col) {
  await head(col, "其他 App 的导出文件", { cap: "这些 App 允许你下载自己的数据。在对方 App 里申请，文件到了分享给 Puse 就行。" });
  await sec(col, "账单");
  const g1 = cardBox(col, "账单");
  const A = async (c, name, color, s, v, first) => { if (!first) hr(c, 50); await row(c, { t: name, s, v, lead: r => appIcon(r, name, color) }); };
  await A(g1, "微信支付账单", "#07C160", "约 5 步 · 24 小时内送达", "已导入", true);
  await A(g1, "支付宝账单", "#1677FF", "约 4 步 · 发到邮箱");
  await A(g1, "京东账单", "#E1251B", "约 4 步 · 可直接下载");
  await sec(col, "个人信息副本");
  const g2 = cardBox(col, "副本");
  await A(g2, "抖音", "#111111", "约 4 步 · 链接发到邮箱", null, true);
  await A(g2, "B站", "#FB7299", "约 4 步");
  await A(g2, "美团", "#FFC300", "约 4 步");
  await A(g2, "淘宝", "#FF5000", "约 5 步");
  await A(g2, "高德地图", "#2D7BF4", "约 4 步");
  await note(col, "没有导出功能的 App（例如小红书、拼多多）暂不支持。");
}
async function wechat(col) {
  await head(col, "导出微信支付账单");
  const r = AL(col, "来源", "HORIZONTAL", { gap: 10, pad: [0, 16, 0, 16], cross: "CENTER" }); fillW(r);
  await appIcon(r, "微信", "#07C160"); await tx(r, "每次最长一年，含已删除的记录", "type-caption", P.text3, { fill: true });
  await steps(col, [
    ["打开微信，点「我」→「服务」→「钱包」", null, "todo"],
    ["点「账单」，再点右上角「…」→「下载账单」", null, "todo"],
    ["选「用于个人对账」，时间选最近一年", null, "todo"],
    ["接收方式选「微信」，刷脸验证", "选「微信」不需要解压码", "todo"],
    ["24 小时内「微信支付」服务号会发来文件，打开后点右上角分享到 Puse", null, "todo"],
  ]);
  await btn(col, "打开微信", "primary", { fill: true, i: "ext" });
  await note(col, "步骤来自微信支付帮助中心。Puse 只记按月汇总的消费习惯，不记单笔金额。");
}
async function shareSheet(f) {
  await sheet(f, async s => {
    await tx(s, "导入到记忆？", "type-card-title", P.text, { fill: true });
    await fileCard(s, "微信支付账单(20251031-20261030).xlsx", "Excel · 186 KB · 来自微信");
    await tx(s, "看起来是微信支付账单。我会按月汇总成消费习惯（常去哪、常买什么、什么时候买），原文件只存在你的云主机上。", "type-body", P.text2, { fill: true });
    await btn(s, "导入到记忆", "primary", { fill: true });
    await btn(s, "只发到对话里", "secondary", { fill: true });
  });
}
async function importing(col) {
  await head(col, "管理数据来源");
  await group(col, "进行中", [{ lead: r => appIcon(r, "微信", "#07C160"), t: "微信支付账单", s: "正在整理 · 12 个月里的 2,341 笔", end: "none", trail: r => tx(r, "62%", "type-caption", P.text3) }]);
}
async function shizuku(col) {
  await head(col, "用 Shizuku 读取", { cap: "Shizuku 借用无线调试给 Puse 读文件的权限，不需要 root。能读其他 App 收到和保存的文件，读不到聊天记录和订单。" });
  await steps(col, [
    ["安装 Shizuku", "从 Shizuku 官网或应用商店", "done"],
    ["打开开发者选项和无线调试", "设置 → 关于手机 → 连点版本号 7 次", "done"],
    ["在 Shizuku 里用配对码配对", "小米要另开「USB 调试（安全设置）」", "now"],
    ["回到 Puse，允许使用 Shizuku", null, "todo"],
  ]);
  await btn(col, "打开 Shizuku", "primary", { fill: true, i: "ext" });
  await note(col, "手机重启后要在 Shizuku 里重新点「启动」。鸿蒙手机没有无线调试，需要连电脑激活。");
}
async function shizukuPick(col) {
  await head(col, "选择要导入的文件", { cap: "Shizuku 已连接。下面是其他 App 保存的文件。" });
  const c = cardBox(col, "按 App");
  const rows = [["微信", "#07C160", "收到的文件 214 个", "check-on"], ["QQ", "#12B7F5", "收到的文件 38 个", "check"], ["钉钉", "#3296FA", "下载的文件 57 个", "check-on"], ["网易云音乐", "#E60026", "歌单缓存 1 个", "check"]];
  for (let i = 0; i < rows.length; i++) { if (i) hr(c, 50); const [n, col2, s, e] = rows[i]; await row(c, { lead: r => appIcon(r, n, col2), t: n, s, end: e }); }
  await btn(col, "导入 271 个文件", "primary", { fill: true });
  await note(col, "只导入你勾选的 App。认不出的文件只存档，不进记忆。");
}
async function sources(col) {
  await head(col, "管理数据来源");
  const c = cardBox(col, "来源");
  const rows = [["微信支付账单", "#07C160", "导入于 10月30日 · 学到 18 条"], ["ChatGPT", "#10A37F", "导入于 10月28日 · 学到 4 条"], ["这台手机", "#5F646C", "通讯录、日历、相册、使用时长 · 学到 23 条"], ["通知", "#5F646C", "持续记录中 · 学到 6 条"]];
  for (let i = 0; i < rows.length; i++) { if (i) hr(c, 50); const [n, cl, s] = rows[i]; await row(c, { lead: r => appIcon(r, n, cl), t: n, s }); }
  await note(col, "删除一个来源会删掉原文件和从它学到的记忆。");
}
async function sourceDetail(col) {
  await head(col, "微信支付账单");
  await group(col, "信息", [{ t: "导入时间", v: "10月30日 21:14", end: "none" }, { t: "时间范围", v: "2025-11 至 2026-10", end: "none" }, { t: "原文件", v: "1 个 · 186 KB", end: "none" }]);
  await sec(col, "从这里学到的");
  await group(col, "学到的", [
    { t: "工作日中午常点轻食和美式咖啡", s: "偏好 · 2026-03 至 2026-08", end: "none" },
    { t: "每月 1 日给健身房付月卡", s: "长期事实", end: "none" },
    { t: "7 月中去过成都", s: "长期事实 · 2026-07", end: "none" },
  ]);
  await note(col, "共 18 条。要改或删单条，去「记忆」页。");
  await btn(col, "删除这个来源", "dangerSoft", { fill: true });
}
const pages = [
  ["DI1 导入数据与记忆（入口）", "入口在 设置 › 数据控制 › 导入数据与记忆（Muse 放 Data controls）；分组列表照 Gemini Connectors；第一组照 Muse D3 导入记忆", hub],
  ["DI2 从其他 AI 导入", "照 Claude 导入页（三步 + 提示词卡 + 粘贴框）与 Muse「添加记忆」文案（这不是逐字复制）", paste],
  ["DI3 导入完成", "照 Claude「See what Claude learned about you」+ Muse「Confirm what you stored」", pasteDone],
  ["DI4 这台手机（未授权）", "逐项说明 + 单独授权照 vivo / 小米「经过你的授权」；默认全关照 Gemini Personal Intelligence", c => phone(c, ["off", "off", "off", "off", "off"])],
  ["DI5 系统授权弹窗", "Android 系统运行时权限对话框（非 Puse 组件）", c => phone(c, ["off", "off", "off", "off", "off"]), { overlay: f => sysPerm(f, "要允许 Puse 访问你的通讯录吗？", ["允许", "不允许"]) }],
  ["DI6 这台手机（读完）", "结果只给条数，点「看看我了解到你什么」进对话（同 DI3）", c => phone(c, ["on", "on", "on", "on", "off"], true)],
  ["DI7 其他 App 的导出文件", "列表照 Google Takeout 选产品 + Plaid 选机构；步数和送达方式取自 H1 档案", apps],
  ["DI8 导出微信支付账单", "步骤原文取自微信支付帮助中心（pay.weixin.qq.com/doc/user/4021834826）；编号步骤照 Takeout 导出说明", wechat],
  ["DI9 分享进来：导入到记忆？", "Android 系统分享 → Puse；底部弹层照 Muse D2 弹层样式", c => importing(c), { overlay: f => shareSheet(f) }],
  ["DI10 Shizuku 设置", "步骤照 Shizuku 官方引导与国内教程（无线调试配对）；失败时给出改用导出文件", shizuku],
  ["DI11 Shizuku 选文件", "按 App 勾选照 Google Takeout；只读外部目录 Android/data", shizukuPick],
  ["DI12 Shizuku 不可用", "探测失败的提示（Android 16 部分机型读不到，见 design §2.5）", shizuku, { overlay: f => dialog(f, "这台手机读不了", ["Shizuku 已连接，但系统不允许读取其他 App 的文件夹。可以改用 App 自己的导出功能。"], [["取消"], ["改用导出文件"]]) }],
  ["DI13 管理数据来源", "照小米「管理记忆来源」+ Windows Recall 按 App 删除", sources],
  ["DI14 来源详情", "「从这里学到的」照 Pally 人物卡出处；删除照 Recall Delete all（先告诉数量）", sourceDetail],
  ["DI15 删除来源确认", "照 Windows Recall「删除全部」先给数量；断开保留记忆、删除才清（用户已定）", sourceDetail, { overlay: f => dialog(f, "删除微信支付账单？", ["会删掉原文件和从它学到的 18 条记忆。其他来源学到的不受影响。"], [["取消"], ["删除", "danger"]]) }],
];
for (let i = 0; i < pages.length; i++) {
  const [t, n, b, o] = pages[i], x = 80 + (i % 8) * STEP, y = TOP + Math.floor(i / 8) * 1300;
  await aScreen(SEC, "data-import/android/" + t, x, y, b, { overlay: o && o.overlay, fixed: !!(o && o.overlay) }); label(SEC, t, n, x, y, 412);
}
return { section: fitSection(SEC, PG), fresh, frames: NAMES };
