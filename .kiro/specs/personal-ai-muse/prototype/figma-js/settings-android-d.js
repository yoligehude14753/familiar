// 干什么：`2 Android` 页区块「settings · D 第三组」：数据控制、重置确认（输入名字）、导入记忆、报告问题、关于、开发者选项
// 怎么跑：sh settings-run.sh settings-android-d shots（幂等：区块原地清空重画）
// 需要：lib.js + settings-icons.js + settings-common.js
const PG = await figma.getNodeByIdAsync("1:3"); await PG.loadAsync(); await figma.setCurrentPageAsync(PG);
const { s: SEC, fresh } = await section(PG, "settings · D 第三组");
const TOP = 160, STEP = 412 + 120;
async function dataPage(col) {
  await head(col, "数据控制");
  await group(col, "数据", [{ i: "upload", t: "把记忆导入 Puse" }, { i: "download", t: "下载你的智能体数据", end: "none" }]);
  await group(col, "重置", [{ i: "trash", t: "重置 Puse", s: "永久删除你的 Puse 数据，包括聊天记录、文件和正在进行的任务。", tone: "danger", end: "none" }]);
}
async function kv(col, name, rows) {
  const c = cardBox(col, name, [12, 16, 12, 16]); c.itemSpacing = 6;
  for (const [k, v] of rows) { const r = AL(c, "键值 / " + k, "HORIZONTAL", { gap: 12 }); fillW(r); await tx(r, k, "type-caption", P.text3, { w: 110 }); await tx(r, v, "type-caption", P.text, { fill: true }); }
}
const pages = [
  ["D1 数据控制", "照 Muse Android HatchDataPrivacySettingsScreen 的 3b / 3c / 4 段；按 brief 不画隐私卡、训练开关、已归档旁聊", dataPage],
  ["D2 重置确认", "照 Muse Android ResetHatchConfirmationSheet：输入智能体名称完全一致（区分大小写）才能点重置", dataPage, { overlay: f => sheet(f, async s => {
    await tx(s, "重置 Puse？", "type-card-title", P.text, { fill: true });
    await tx(s, "这将重置 Puse 和永久删除你的数据，包括聊天记录、文件和正在进行的任务。", "type-body", P.text2, { fill: true });
    await tx(s, "这项操作无法撤销。请在下方输入智能体名称以确认。", "type-body", P.text2, { fill: true });
    await input(s, "智能体名称", "Puse", { ph: true, focus: true });
    await btn(s, "重置", "disabled", { fill: true }); await btn(s, "取消", "secondary", { fill: true });
  }) }],
  ["D3 导入记忆", "照 Muse Android HatchImportMemoryToHatchScreen：导入聊天（.zip，100 MB）+ 添加记忆（复制提示词、粘贴回复）", async col => {
    await head(col, "把记忆导入 Puse");
    await sec(col, "导入聊天");
    const a = cardBox(col, "导入聊天", [16, 16, 16, 16]); a.itemSpacing = 10;
    await tx(a, "从支持的 AI 助手导出你的聊天，并将 .zip 文件上传到 Puse。", "type-body", P.text, { fill: true });
    await tx(a, "支持：ChatGPT、Claude、Gemini、Meta AI。", "type-caption", P.text3, { fill: true });
    await btn(a, "添加", "secondary", { i: "plus" });
    await sec(col, "添加记忆");
    const b = cardBox(col, "添加记忆", [16, 16, 16, 16]); b.itemSpacing = 10;
    await tx(b, "把这个提示复制到与其他 AI 提供商的聊天中，然后在下方粘贴回复。", "type-body", P.text, { fill: true });
    await btn(b, "复制提示词", "secondary", { i: "copy" });
    await input(b, null, "在这里粘贴你的信息…", { ph: true, multi: 96 });
    await btn(b, "添加记忆", "primary", { fill: true });
    await tx(b, "Puse 会读取这条内容，并记住其中的持久信息。这不是一份逐字复制的副本。", "type-caption", P.text3, { fill: true });
  }],
  ["D4 报告问题", "照 Muse Android AuraBugReportScreen：描述、附件（截图可注释）、日志与诊断、类别 chips、提交；Puse 自托管，报告存用户云主机，开发者选项可查看导出", async col => {
    await head(col, "报告问题");
    await input(col, "出了什么问题？", "描述你遇到的问题…", { ph: true, multi: 110, bg: P.card });
    await sec(col, "附件");
    const at = AL(col, "附件行", "HORIZONTAL", { gap: 10, pad: [0, 16, 0, 16] }); fillW(at);
    const th = box(at, "截图缩略图", 72, 96, solid(P.fill3), 12); ico(th, "image", 22, P.text3);
    const ad = box(at, "添加附件", 72, 96, solid(P.card), 12); strokeIt(ad); ico(ad, "plus", 22, P.text2);
    await note(col, "点截图可以注释。");
    await group(col, "诊断", [{ t: "添加记录和诊断信息", end: "off" }, { t: "查看记录" }]);
    await sec(col, "类别");
    const ch = AL(col, "类别", "HORIZONTAL", { gap: 8, pad: [0, 16, 0, 16] }); fillW(ch); ch.layoutWrap = "WRAP"; ch.counterAxisSpacing = 8;
    const cats = ["账户", "主要聊天", "旁聊", "动态", "点子", "目标", "产物", "连接器", "设置", "语音", "其他"];
    for (let i = 0; i < cats.length; i++) await chipT(ch, cats[i], i === 1);
    await note(col, "报告保存在你自己的云主机上，不会发送到外部。可在开发者选项里查看和导出。");
    await btn(col, "提交报告", "primary", { fill: true });
  }],
  ["D5 关于", "settings-structure §6：一张卡三行（版本 / 构建号 / 检查更新），检查更新各状态见 §6.3；连点「版本」7 次打开开发者选项", async col => {
    await head(col, "关于");
    await group(col, "版本", [{ t: "版本", v: "0.1.0", end: "none" }, { t: "构建号", v: "434099", end: "none" }, { t: "检查更新", v: "新版本已就绪", dot: P.accent, end: "安装新版本" }]);
    await sec(col, "开发者"); await group(col, "开发者", [{ i: "terminal", t: "开发者选项" }]);
    await note(col, "「开发者」一组只在连点版本 7 次后出现。");
  }],
  ["D6 开发者选项（示意）", "settings-structure §8.2：连接状态、Core 地址、node_id、core.status、design.list；只读，可出现英文字段名", async col => {
    await head(col, "开发者选项");
    await sec(col, "连接"); await kv(col, "连接", [["状态", "已连接"], ["Core", "https://heyi:8443"], ["node_id", "android-7f3a"]]);
    await sec(col, "core.status"); await kv(col, "core", [["core_id", "heyi-01"], ["role", "primary"], ["relay_ok", "true"], ["peers", "daheng-01"]]);
    await sec(col, "design.list"); await kv(col, "design", [["persona", "effective · ~/.pam/persona.md"], ["feed", "effective · default"]]);
  }],
];
for (let i = 0; i < pages.length; i++) {
  const [t, n, b, o] = pages[i], x = 80 + i * STEP;
  await aScreen(SEC, "settings/android/" + t, x, TOP, b, { overlay: o && o.overlay, fixed: !!(o && o.overlay) }); label(SEC, t, n, x, TOP, 412);
}
return { section: fitSection(SEC, PG), fresh, frames: NAMES };
