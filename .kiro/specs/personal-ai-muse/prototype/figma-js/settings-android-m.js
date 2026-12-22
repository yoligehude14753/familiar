// 干什么：`2 Android` 页区块「settings · M 模型与第二组」：模型（含云主机无可用模型空状态）、添加 API key（含测试失败）、通知、外观、声音和虚拟形象、应用锁、默认助手
// 怎么跑：sh settings-run.sh settings-android-m shots（幂等：区块原地清空重画）
// 需要：lib.js + settings-icons.js + settings-common.js（modelPanel、keyForm）
const PG = await figma.getNodeByIdAsync("1:3"); await PG.loadAsync(); await figma.setCurrentPageAsync(PG);
const { s: SEC, fresh } = await section(PG, "settings · M 模型与第二组");
const TOP = 160, STEP = 412 + 120;
const THEMES = [["#E9D9C6", "#C99D6E"], ["#DCE8FF", "#0860F0"], ["#E3F4E6", "#14833B"], ["#FDE3E1", "#D9473F"], ["#EFE4FB", "#7B4BC4"], ["#F1F2F4", "#111418"]];
async function themeCard(col) {
  const c = cardBox(col, "聊天主题", [16, 16, 16, 16]); c.itemSpacing = 14;
  const pv = AL(c, "预览", "VERTICAL", { gap: 8, pad: [14, 14, 14, 14], fill: solid("#F6EFE6"), r: 18 }); fillW(pv);
  const a = AL(pv, "助手气泡", "HORIZONTAL", { pad: [8, 12, 8, 12], fill: solid("#FFFFFF"), r: 16 }); await tx(a, "今天想做点什么？", "type-body", P.text);
  const ur = AL(pv, "用户行", "HORIZONTAL", { align: "MAX" }); fillW(ur);
  const u = AL(ur, "用户气泡", "HORIZONTAL", { pad: [8, 12, 8, 12], fill: solid("#C99D6E"), r: 16 }); await tx(u, "帮我订明早的会议室", "type-body", "#FFFFFF");
  const sw = AL(c, "色块", "HORIZONTAL", { gap: 12, cross: "CENTER" }); fillW(sw);
  const av = box(sw, "色块 / 使用虚拟形象颜色", 36, 36, grad("#E9D9C6", "#C99D6E"), 18); strokeIt(av, P.text); av.strokeWeight = 2;
  for (const [, b] of THEMES.slice(1)) box(sw, "色块 " + b, 36, 36, solid(b), 18);
  await tx(c, "使用虚拟形象颜色", "type-caption", P.text3, { fill: true, name: "选中名" });
}
const pages = [
  ["M1 模型", "三家都没有现成页（Muse 无；Grok Bot 有注册表不渲染；Today 是会员卡里单选）；版式按 Muse 单选行，内容按 PRD S4；不出现 chat、feed_writer 等内部角色", async col => {
    await head(col, "模型", { cap: "Puse 用哪里的模型回答你。" }); await modelPanel(col);
  }],
  ["M2 添加 API key", "字段照 PRD S4-K（服务商、key、接口地址预览、模型、测试并保存）；Muse 单选行版式", async col => { await head(col, "添加 API key"); await keyForm(col); }],
  ["M1b 模型 · 云主机没有可用模型", "PRD 补D6-07：发现了模型服务但没有可用模型时，这一行不可选，下面给说明和重新扫描", async col => {
    await head(col, "模型", { cap: "Puse 用哪里的模型回答你。" }); await modelPanel(col, { empty: true });
  }],
  ["M2b 添加 API key · 测试失败", "PRD S4 来源状态「测试失败」+ 补5-20：表单不关，key 框下行内红字说明原因，按钮变重试", async col => { await head(col, "添加 API key"); await keyForm(col, { fail: true }); }],
  ["M3 通知", "照 Muse Android HatchNotificationsSettingsScreen：只有一个开关 + 一句说明", async col => {
    await head(col, "通知"); await group(col, "通知", [{ t: "允许通知", end: "on" }]);
    await note(col, "在 Puse 回复或完成任务时接收通知。");
  }],
  ["M4 外观", "照 Muse Android HatchAppAppearanceSettingsScreen：聊天主题（预览 + 色块，首个「使用虚拟形象颜色」）、虚拟形象大小五档、模式三档；选了立即生效", async col => {
    await head(col, "外观");
    await sec(col, "聊天主题"); await themeCard(col);
    await sec(col, "虚拟形象大小"); await group(col, "大小", ["小", "中", "大", "超大", "已隐藏"].map((t, i) => ({ t, end: i === 0 ? "radio-on" : "radio" })));
    await sec(col, "模式"); await group(col, "模式", ["系统", "浅色", "深色"].map((t, i) => ({ t, end: i === 0 ? "radio-on" : "radio" })));
  }],
  ["M5 声音和虚拟形象", "照 Muse 桌面 Voice and avatar：声音（右侧当前声音名）→ 选择页；实时虚拟形象开关，下次通话生效", async col => {
    await head(col, "声音和虚拟形象");
    await group(col, "声音", [{ i: "voice", t: "声音", v: "温柔女声" }]);
    await group(col, "实时形象", [{ t: "实时虚拟形象", s: "通话时实时看到你的虚拟形象说话。", end: "on" }]);
    await note(col, "更改将在下次通话时生效。");
  }],
  ["M6 应用锁", "照 Muse Android BiometricsSettingsScreen：要求使用生物特征开关；开了才出现「锁定」四档，默认 15 分钟后", async col => {
    await head(col, "应用锁");
    await group(col, "生物特征", [{ i: "fingerprint", t: "要求使用生物特征", end: "on" }]);
    await note(col, "你需要使用面容或指纹来打开 Puse 应用。");
    await sec(col, "锁定"); await group(col, "锁定", ["立即", "1 分钟后", "5 分钟后", "15 分钟后"].map((t, i) => ({ t, end: i === 3 ? "radio-on" : "radio" })));
  }],
  ["M7 默认助手", "照 Muse Android HatchDefaultAssistantSettingsScreen：已是默认时的子页；不是默认时根页行叫「设为默认助手」，点了直接弹系统角色申请", async col => {
    await head(col, "默认助手");
    await group(col, "默认助手", [{ i: "defassist", t: "设为默认助手" }, { t: "旁聊中的对话", s: "开启时，通过默认助手触发的对话将开启新的旁聊。关闭时，这些对话将继续在主要聊天中进行。", end: "off" }]);
  }],
];
for (let i = 0; i < pages.length; i++) {
  const [t, n, b] = pages[i], x = 80 + i * STEP;
  await aScreen(SEC, "settings/android/" + t, x, TOP, b); label(SEC, t, n, x, TOP, 412);
}
return { section: fitSection(SEC, PG), fresh, frames: NAMES };
