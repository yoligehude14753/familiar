// 干什么：`2 Android` 页区块「settings · L 第一组」：连接器、安全凭证存储库、权限、消息频道、设备，各一张列表页 + 一张详情页
// 怎么跑：sh settings-run.sh settings-android-l shots（幂等：区块原地清空重画）
// 需要：lib.js + settings-icons.js + settings-common.js；文案出处见每帧标注
const PG = await figma.getNodeByIdAsync("1:3"); await PG.loadAsync(); await figma.setCurrentPageAsync(PG);
const { s: SEC, fresh } = await section(PG, "settings · L 第一组");
const TOP = 160, STEP = 412 + 120;
async function search(col, s) {
  const p = AL(col, "搜索框", "HORIZONTAL", { gap: 8, pad: [0, 8, 0, 14], fill: solid(P.fill2), r: 21, cross: "CENTER" }); fillW(p);
  p.layoutSizingVertical = "FIXED"; p.resize(p.width, 42); ico(p, "search", 18, P.text3); await tx(p, s, "type-body", P.text3, { fill: true, name: "占位" });
}
// 渠道 / 站点没有品牌图标时用首字方块
async function tile(r, s, bg) { const b = box(r, "首字方块", 32, 32, solid(bg || P.fill2), 8); await tx(b, s, "type-body", P.text2, { align: "CENTER" }); }
const pages = [
  ["L1 连接器", "照 Muse 桌面 Connectors（搜索、已连接 / 可用两组）；行样式与 settings-connectors 同（已连接 >，可用 蓝字连接）", async col => {
    await head(col, "连接器"); await search(col, "搜索连接器");
    await sec(col, "已连接"); await group(col, "已连接", [{ i: "letter", t: "邮箱", s: "m***@example.com" }]);
    await sec(col, "可用"); await group(col, "可用", [{ i: "calendar", t: "日历", end: "连接" }, { i: "file", t: "网盘", end: "连接" }, { i: "globe", t: "浏览器", s: "始终在线", end: "chev" }]);
  }],
  ["L2 连接器详情 · 邮箱", "照 Muse 桌面连接器详情：绑定账户（默认）、权限（允许 / 请求 / 拒绝）、重置为默认、断开（红）", async col => {
    await head(col, "邮箱", { cap: "让 Puse 读取你的邮箱，帮你找邮件、看正文和附件列表。" });
    await sec(col, "绑定的账户"); await group(col, "账户", [{ t: "m***@example.com", v: "默认", end: "none" }, { i: "plus", t: "添加账户", tone: "accent", end: "none" }]);
    await sec(col, "权限"); await group(col, "权限", [{ t: "读取邮件", v: "允许", end: "none", trail: r => ico(r, "expand", 16, P.text3) }, { t: "搜索邮件", v: "允许", end: "none", trail: r => ico(r, "expand", 16, P.text3) }, { t: "发送邮件", v: "请求", end: "none", trail: r => ico(r, "expand", 16, P.text3) }]);
    await group(col, "操作", [{ t: "重置为默认", tone: "danger", end: "none" }, { t: "断开连接", tone: "danger", end: "none" }]);
  }],
  ["L3 安全凭证存储库", "照 Muse 桌面 Secure credentials store：说明、右上添加、「在 Puse 中使用」列表、不可用标签；云主机 SSH 凭证与 O3 添加云主机共用", async col => {
    await head(col, "安全凭证存储库", { cap: "安全存储密码以供你的智能体使用。智能体看不到明文密码。", right: r => btn(r, "添加", "secondary", { h: 36, i: "plus" }) });
    await sec(col, "在 Puse 中使用");
    await group(col, "凭证", [
      { lead: r => tile(r, "G"), t: "github.com", s: "yoli" },
      { lead: r => tile(r, "Q"), t: "mail.qq.com", s: "yoli@qq.com" },
      { lead: r => tile(r, "云"), t: "47.243.12.8", s: "云主机 · ubuntu" },
      { lead: r => tile(r, "淘"), t: "taobao.com", s: "yoli_88", v: "不可用", vc: P.amber },
    ]);
  }],
  ["L4 凭证详情", "照 Muse 桌面 CredentialDetail：登录信息只显示「密码已保存」、智能体权限二选一、删除（Muse 无确认框）", async col => {
    await head(col, "github.com", { right: r => btn(r, "编辑", "text", { h: 36 }) });
    await sec(col, "登录信息"); await group(col, "登录信息", [{ t: "账号", v: "yoli", end: "none" }, { t: "密码", v: "密码已保存", end: "none" }]);
    await sec(col, "智能体权限"); await group(col, "智能体权限", [{ t: "自动使用此登录信息", end: "radio-on" }, { t: "使用此登录信息前始终询问", end: "radio" }]);
    await group(col, "删除", [{ t: "删除", tone: "danger", end: "none" }]);
  }],
  ["L5 权限", "照 Muse 桌面 Permissions：连接器 / 网页访问默认（二选一）、脚注、管理权限（计数）、恢复默认审批（红）", async col => {
    await head(col, "权限");
    await sec(col, "连接器默认设置"); await group(col, "连接器默认", [{ t: "执行某些操作前询问", s: "在每次写入和部分读取操作之前", end: "radio-on" }, { t: "始终询问", s: "在任何操作之前", end: "radio" }]);
    await sec(col, "网页访问默认设置"); await group(col, "网页默认", [{ t: "执行某些操作前询问", s: "当你的信息可能被分享或你对该网站不熟悉时", end: "radio-on" }, { t: "始终询问", s: "访问任何网站前先询问", end: "radio" }]);
    await note(col, "没有保存过权限时使用这里的默认值。「始终允许」不会过期。");
    await sec(col, "管理权限"); await group(col, "管理权限", [{ i: "grid", t: "连接器", v: "1" }, { i: "globe", t: "网站", v: "3" }, { i: "file", t: "产物", v: "0" }, { i: "clock", t: "定时任务", v: "2" }]);
    await group(col, "重置", [{ t: "恢复默认审批", tone: "danger", end: "none" }]);
  }],
  ["L6 权限详情 · 网站", "照 Muse 桌面 ApprovalRulesList：按作用域分组（今天 / 定时任务），每条规则模式下拉 + 撤回", async col => {
    await head(col, "你已允许的网站");
    const rule = (d, m) => ({ t: d, v: m, end: "撤回", trail: r => ico(r, "expand", 16, P.text3) });
    await sec(col, "今天"); await group(col, "今天", [rule("github.com", "允许"), rule("docs.qq.com", "请求")]);
    await sec(col, "定时任务：每日新闻"); await group(col, "定时任务", [rule("news.ycombinator.com", "允许")]);
  }],
  ["L7 消息频道", "照 Muse 桌面 Messaging channels：说明、已连接 / 可用两组；渠道清单 = channel-hub 全部 17 个平台，国内常用在前（Muse 只有 WhatsApp / Telegram / iMessage / Messenger）", async col => {
    await head(col, "消息频道", { cap: "在其他聊天软件里和你的智能体聊天。" });
    await sec(col, "已连接"); await group(col, "已连接", [{ lead: r => tile(r, "飞"), t: "飞书", v: "已连接", dot: P.green }]);
    // channel-hub docs/coverage.md 全部 17 个平台，国内常用在前（飞书已连接放上面）
    const CH = [["微信", "微"], ["企业微信智能机器人", "企"], ["QQ", "Q"], ["钉钉", "钉"], ["微信公众号", "公"], ["企业微信客服", "客"], ["企业微信自建应用", "自"], ["邮箱", "邮"],
      ["Telegram", "T"], ["Discord", "D"], ["Slack", "S"], ["KOOK", "K"], ["LINE", "L"], ["Matrix", "M"], ["Mattermost", "M"], ["Satori 协议", "S"]];
    await sec(col, "可用"); await group(col, "可用", CH.map(([t, k]) => ({ lead: r => tile(r, k), t })));
  }],
  ["L8 消息频道详情 · Telegram", "照 Muse 桌面 TelegramChannelSettingsDetail：填智能助手口令 → 保存后出二维码；状态 / 断开见已连接态", async col => {
    await head(col, "Telegram", { cap: "在 Telegram 里和你的智能体聊天。" });
    const c = cardBox(col, "口令", [16, 16, 16, 16]); c.itemSpacing = 12;
    await input(c, "智能助手口令", "在这里粘贴口令", { ph: true });
    await tx(c, "在 Telegram 里联系 @BotFather，发送 /newbot 获取口令。", "type-caption", P.text3, { fill: true });
    await btn(c, "保存", "primary", { fill: true });
    await sec(col, "已连接时"); await group(col, "状态", [{ t: "状态", v: "已连接", dot: P.green, end: "none" }, { t: "解除关联", tone: "danger", end: "none" }]);
  }],
  ["L9 设备", "照 Muse 桌面 Devices：本设备 / 其他设备，状态 在线 / 可唤醒 / 离线；只读，没有改名和移除", async col => {
    await head(col, "设备");
    await sec(col, "本设备"); await group(col, "本设备", [{ i: "phone", t: "Pixel 8", v: "在线", dot: P.green }]);
    await sec(col, "其他设备"); await group(col, "其他设备", [{ i: "laptop", t: "Yoli 的 MacBook Pro", v: "在线", dot: P.green }, { i: "phone", t: "小米 14", v: "离线", dot: P.text3 }]);
  }],
  ["L10 设备详情", "照 Muse 桌面 DeviceDetailView：设备 / 上次查看 / 操作系统 / 网络 只读；管理权限每项「完全访问权限」", async col => {
    await head(col, "Yoli 的 MacBook Pro");
    await group(col, "信息", [["设备", "MacBook Pro"], ["上次查看", "现在"], ["操作系统", "macOS 15.1"], ["网络", "Wi-Fi"]].map(([t, v]) => ({ t, v, end: "none" })));
    await sec(col, "管理权限"); await group(col, "能力", ["辅助功能", "屏幕录制", "文件和文件夹", "日历", "通讯录"].map(t => ({ t, v: "完全访问权限", end: "none" })));
  }],
];
for (let i = 0; i < pages.length; i++) {
  const [t, n, b] = pages[i], x = 80 + i * STEP;
  await aScreen(SEC, "settings/android/" + t, x, TOP, b); label(SEC, t, n, x, TOP, 412);
}
return { section: fitSection(SEC, PG), fresh, frames: NAMES };
