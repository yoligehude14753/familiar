// 干什么：`2 Android` 页区块「settings · H 云主机」：云主机页、重置确认弹窗、更新二次点击、定时更新弹层、停止并更新确认、添加云主机（密码 / 密钥 / 云账号：选厂商 → 授权 → 选实例 → 安装）、换主机迁移（选目标 → 选数据 → 进度 → 完成）
// 怎么跑：sh settings-run.sh settings-android-h shots（幂等：区块原地清空重画）
// 需要：lib.js + settings-icons.js + settings-common.js（cloudPanel）
const PG = await figma.getNodeByIdAsync("1:3"); await PG.loadAsync(); await figma.setCurrentPageAsync(PG);
const { s: SEC, fresh } = await section(PG, "settings · H 云主机");
const TOP = 160, STEP = 412 + 120;
async function tile(r, s, bg) { const b = box(r, "首字方块", 32, 32, solid(bg || P.fill2), 8); await tx(b, s, "type-body", P.text2, { align: "CENTER" }); }
const cloud = async col => { await head(col, "云主机"); await cloudPanel(col); };
async function steps(col, list) {
  const c = cardBox(col, "进度", [16, 16, 16, 16]); c.itemSpacing = 14;
  for (const [st, t, s] of list) {
    const r = AL(c, "步骤 / " + t, "HORIZONTAL", { gap: 12, cross: "MIN" }); fillW(r);
    ico(r, st === "done" ? "circle-check" : st === "run" ? "loader" : "circle", 22, st === "done" ? P.green : st === "run" ? P.accent : P.text3);
    const v = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(v);
    await tx(v, t, "type-body", st === "todo" ? P.text3 : P.text, { fill: true }); if (s) await tx(v, s, "type-caption", P.text3, { fill: true });
  }
}
const pages = [
  ["H1 云主机", "主机卡 = Grok Bot Your computer（名字、在线）+ PRD O3.1 规格行；更新 / 重置 = Grok Bot Bot's computer；换主机 = Muse Confidential VM 切换", cloud],
  ["H2 云主机 · 重置确认", "照 Grok Bot 重置确认弹窗（文案转中文）：点「重置」先弹这个", cloud, { overlay: f => dialog(f, "重置云主机？",
    "会按最近一次快照重建，已安装的应用和软件包会被移除，聊天、文件和登录保留。", [["取消"], ["重置", "danger"]]) }],
  ["H2b 云主机 · 更新二次点击", "照 Grok Bot「Click Again to Confirm」：点「立即更新」后变红「再点一次确认」，3 秒内有效", async col => { await head(col, "云主机"); await cloudPanel(col, { updateArmed: true }); }],
  ["H3 定时更新", "照 Grok Bot Schedule update：选本地时间（{time} in {zone}），可勾选以后都自动安排", cloud, { overlay: f => sheet(f, async s => {
    await tx(s, "定时更新", "type-card-title", P.text, { fill: true });
    await tx(s, "到时间后云主机自动更新，期间 Puse 暂停几分钟。", "type-body", P.text2, { fill: true });
    await input(s, "更新时间", "今天 03:00（北京时间）", { ri: "expand" });
    const r = AL(s, "勾选行", "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(r); check(r, false); await tx(r, "以后的更新都自动安排在这个时间", "type-body", P.text, { fill: true });
    await btn(s, "定时更新", "primary", { fill: true }); await btn(s, "取消", "secondary", { fill: true });
  }) }],
  ["H4 停止并更新确认", "照 Grok Bot「Stop {name} and Update?」：Bot 正在运行时点「立即更新」先弹这个", cloud, { overlay: f => dialog(f, "停止 Puse 并更新？",
    "Puse 正在执行任务，会马上停止。聊天记录会保留，文件、登录状态和已安装的应用也都会保留。", [["取消"], ["停止并更新", "danger"]]) }],
  ["H5 添加云主机", "照 PRD O3.1（Muse / Grok Bot / Today 都没有）：IP 或域名 + 可连接探测、用户名、密码进安全凭证存储库；「改用密钥」→ H5b，「用云账号添加」→ H5c", async col => {
    await head(col, "添加云主机", { cap: "填 IP 和密码，剩下的我们来做。云主机不在身边也可以。" });
    const c = cardBox(col, "表单", [16, 16, 16, 16]); c.itemSpacing = 14;
    await input(c, "云主机 IP 或域名", "47.243.12.8", { right: "✓ 可连接 · Ubuntu", rc: P.green });
    await input(c, "用户名", "ubuntu", { right: "改", rc: P.accent });
    await input(c, "密码", "••••••••••", { ri: "eye" });
    const lk = AL(c, "链接行", "HORIZONTAL", { gap: 16 }); await tx(lk, "改用密钥", "type-body", P.accent); await tx(lk, "不知道密码？用云账号添加", "type-body", P.accent);
    const r = AL(c, "勾选行", "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(r); check(r, true); await tx(r, "记住密码，以后维护时不再问", "type-body", P.text, { fill: true });
    await tx(c, "密码只存进安全凭证存储库，不会进入对话和模型。", "type-caption", P.text3, { fill: true });
    await btn(c, "添加", "primary", { fill: true });
    await note(col, "也可以在对话里说「把我的云主机加进来」。");
  }],
  ["H5b 添加云主机 · 用密钥", "PRD O3.1 #4「改用密钥」：密码框换成私钥文本框，可选文件", async col => {
    await head(col, "添加云主机", { cap: "填 IP 和私钥，剩下的我们来做。" });
    const c = cardBox(col, "表单", [16, 16, 16, 16]); c.itemSpacing = 14;
    await input(c, "云主机 IP 或域名", "47.243.12.8", { right: "✓ 可连接 · Ubuntu", rc: P.green });
    await input(c, "用户名", "ubuntu", { right: "改", rc: P.accent });
    await input(c, "私钥", "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW…\n-----END OPENSSH PRIVATE KEY-----", { multi: 120 });
    await btn(c, "选择文件", "secondary", { i: "file" });
    await input(c, "私钥口令（没有就留空）", "口令", { ph: true, ri: "eye" });
    const lk = AL(c, "链接行", "HORIZONTAL", { gap: 16 }); await tx(lk, "改用密码", "type-body", P.accent); await tx(lk, "没有密钥？用云账号添加", "type-body", P.accent);
    const r = AL(c, "勾选行", "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(r); check(r, true); await tx(r, "记住密钥，以后维护时不再问", "type-body", P.text, { fill: true });
    await tx(c, "私钥只存进安全凭证存储库，不会进入对话和模型。", "type-caption", P.text3, { fill: true });
    await btn(c, "添加", "primary", { fill: true });
  }],
  ["H5c 用云账号添加 · 选云厂商", "PRD O3.4：不知道密码时授权云账号，列出名下云主机；PRD 写第一版先做腾讯云，阿里云 OAuth 没有执行命令权限", async col => {
    await head(col, "用云账号添加", { cap: "授权你的云账号，我们列出名下的云主机，选一台就能装好。不用服务器密码。" });
    await sec(col, "选择云厂商");
    await group(col, "云厂商", [{ lead: r => tile(r, "腾"), t: "腾讯云", s: "轻量应用服务器" }, { lead: r => tile(r, "阿"), t: "阿里云", s: "云服务器 ECS" }]);
    await note(col, "授权只存在你自己设备的安全凭证存储库里，平台不保存。");
  }],
  ["H5d 用云账号添加 · 授权", "PRD O3.4 第 1 步：App 内浏览器面板打开腾讯云登录授权页，扫码或输密码登录后点授权；范围只要列实例、执行命令、查结果", async col => {
    await head(col, "授权腾讯云");
    const b = cardBox(col, "浏览器面板", [0, 0, 16, 0]); b.itemSpacing = 14; b.clipsContent = true;
    const ub = AL(b, "地址栏", "HORIZONTAL", { gap: 8, pad: [10, 14, 10, 14], fill: solid(P.fill2), cross: "CENTER" }); fillW(ub);
    ico(ub, "lock", 16, P.text3); await tx(ub, "cloud.tencent.com", "type-caption", P.text2, { fill: true });
    const in2 = AL(b, "授权内容", "VERTICAL", { gap: 12, pad: [4, 16, 0, 16] }); fillW(in2);
    await tx(in2, "Puse 申请访问你的腾讯云账号", "type-card-title", P.text, { fill: true });
    for (const t of ["查看轻量应用服务器实例", "在实例上执行命令（自动化助手 TAT）", "查看命令执行结果"]) {
      const r = AL(in2, "权限 / " + t, "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(r); ico(r, "check", 18, P.green); await tx(r, t, "type-body", P.text, { fill: true });
    }
    await btn(in2, "授权", "primary", { fill: true }); await btn(in2, "拒绝", "secondary", { fill: true });
    await note(col, "只申请这三项权限。授权后可以在 设置 › 账号 里撤销。");
  }],
  ["H5e 用云账号添加 · 选实例", "PRD O3.4 第 2 步：列出名下轻量服务器，标推荐 / 内存不足 / 已关机；只有一台时直接预选", async col => {
    await head(col, "选择你的云主机");
    const a = AL(col, "已授权行", "HORIZONTAL", { gap: 8, pad: [0, 16, 0, 16], cross: "CENTER" }); fillW(a);
    await tx(a, "已授权：腾讯云账号 1000****8821", "type-caption", P.text3, { fill: true }); await tx(a, "切换", "type-caption", P.accent);
    await group(col, "实例", [
      { t: "lhins-7qx2 · 香港 · 2 核 4 GB", s: "47.243.12.8 · 运行中 · Ubuntu 24.04 · 推荐", end: "radio-on" },
      { t: "lhins-a91c · 上海 · 2 核 2 GB", s: "101.35.x.x · 运行中 · 内存不足，云浏览器不可用", end: "radio" },
      { t: "lhins-0b3f", s: "已关机", end: "none", tone: undefined },
    ]);
    await btn(col, "在这台上安装", "primary", { fill: true });
  }],
  ["H5f 用云账号添加 · 安装", "PRD O3.4 第 3 步：经腾讯云自动化助手在实例上执行安装命令，之后同 O3.1 进度卡", async col => {
    await head(col, "正在添加 lhins-7qx2", { cap: "47.243.12.8 · 腾讯云" });
    await steps(col, [["done", "连接实例", "经腾讯云自动化助手"], ["done", "检查", "Ubuntu 24.04 · 2 核 4 GB · 无 GPU"], ["run", "安装 agent…", "约 1 分钟"], ["todo", "登录你的账号"], ["todo", "连接"]]);
    await note(col, "可以离开这个页面，装好会通知你。");
  }],
  ["H6 换主机 · 选目标", "流程照 Muse Confidential VM 切换；目标列表照 PRD S7（已接入的云主机 / 新的服务器）", async col => {
    await head(col, "换主机", { cap: "把 Puse 搬到另一台云主机上运行。" });
    await sec(col, "从"); await group(col, "从", [{ i: "server", t: "heyi", s: "当前主机", end: "none" }]);
    await sec(col, "到"); await group(col, "到", [{ i: "server", t: "daheng", s: "已接入 · 在线", end: "radio-on" }, { i: "plus", t: "新的云主机", s: "先添加，再迁移", end: "radio" }]);
    await btn(col, "继续", "primary", { fill: true });
  }],
  ["H7 换主机 · 选要带的数据", "照 Muse CvmResetSwitchDataChoice「选择要迁移的内容」两选项；不带 API key 照 PRD S7", async col => {
    await head(col, "选择要迁移的内容");
    await group(col, "数据", [
      { t: "保留我的现有数据", s: "带上聊天、任务、文件和记忆。约 5–15 分钟。", end: "radio-on" },
      { t: "删除你的数据并重新开始", s: "新主机从空开始。", end: "radio" },
    ]);
    await note(col, "自己的 API key 不会带过去，迁移完成后需要重新填写。迁移期间不能使用 Puse。");
    await btn(col, "继续", "primary", { fill: true }); await btn(col, "取消", "secondary", { fill: true });
  }],
  ["H8 换主机 · 进度", "步骤照 Muse「Switching to Confidential VM」：准备中 / 导出中 / 导入中 / 收尾中；时长与可离开照 PRD S7 / O3", async col => {
    await head(col, "正在切换云主机", { cap: "heyi → daheng" });
    await steps(col, [["done", "准备中"], ["done", "导出中", "聊天、任务、文件、记忆"], ["run", "导入中", "已完成 62%"], ["todo", "收尾中"]]);
    await note(col, "约 5–15 分钟，可以离开，完成后会通知你。");
  }],
  ["H9 换主机 · 完成", "Muse 档案没有完成页；内容照 PRD S7（要重填的 key、旧主机数据不删）", async col => {
    await head(col, "已切换到 daheng", { cap: "聊天、任务、文件和记忆都已迁移。" });
    await sec(col, "需要重新填写"); await group(col, "重填", [{ i: "key", t: "DeepSeek API key", end: "填写" }]);
    await note(col, "heyi 上原来的数据没有删除。");
    await btn(col, "完成", "primary", { fill: true });
  }],
];
for (let i = 0; i < pages.length; i++) {
  const [t, n, b, o] = pages[i], x = 80 + i * STEP;
  await aScreen(SEC, "settings/android/" + t, x, TOP, b, { overlay: o && o.overlay, fixed: !!(o && o.overlay) }); label(SEC, t, n, x, TOP, 412);
}
return { section: fitSection(SEC, PG), fresh, frames: NAMES };
