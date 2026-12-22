// 干什么：`1 macOS` 页区块「data-import · macOS」：设置窗口「数据控制」下的导入数据与记忆（粘贴/上传/本机 AI 记忆）、管理数据来源
// 怎么跑：sh settings-direct.sh data-import-mac shots（幂等：区块原地清空重画）
// 需要：lib.js + settings-icons.js + settings-common.js；窗口外壳同 settings-mac.js；方案 data-import/design.md
const PG = await figma.getNodeByIdAsync("1:2"); await PG.loadAsync(); await figma.setCurrentPageAsync(PG);
const { s: SEC, fresh } = await section(PG, "data-import · macOS");
P = TK.mac;
const TABS = [["user", "账号"], ["grid", "连接器"], ["key", "安全凭证存储库"], ["hand", "权限"], ["chat", "消息频道"], ["phone", "设备"],
  ["server", "云主机"], ["cpu", "模型"], ["bell", "通知"], ["palette", "外观"], ["voice", "声音和虚拟形象"], ["data", "数据控制"], ["report", "报告问题"], ["info", "关于"]];
async function win(name, x, title, build) {
  P = TK.mac;
  const f = figma.createFrame(); f.name = name; f.resize(1440, 900); f.fills = [solid(P.page)]; f.clipsContent = true; SEC.appendChild(f); f.x = x; f.y = 160;
  const nav = AL(f, "分区导航", "VERTICAL", { gap: 2, pad: [28, 12, 16, 12], fill: solid("#F2F2F2") });
  nav.primaryAxisSizingMode = "FIXED"; nav.counterAxisSizingMode = "FIXED"; nav.resize(256, 900); nav.x = 0; nav.y = 0;
  const tw = AL(nav, "标题", "HORIZONTAL", { pad: [0, 8, 14, 8] }); fillW(tw); await tx(tw, "设置", "type-page-title", P.text);
  for (const [i, t] of TABS) {
    const on = t === "数据控制";
    const b = AL(nav, "分区 / " + t, "HORIZONTAL", { gap: 10, pad: [0, 10, 0, 10], cross: "CENTER", r: 10, fill: on ? solid("#000000", 0.07) : null }); fillW(b);
    b.layoutSizingVertical = "FIXED"; b.resize(b.width, 36);
    ico(b, i, 18, on ? P.text : P.text2); await tx(b, t, "type-body", on ? P.text : P.text2, { fill: true, lines: 1 });
  }
  const col = AL(f, "面板", "VERTICAL", { gap: 10 }); col.counterAxisSizingMode = "FIXED"; col.resize(640, 10); col.primaryAxisSizingMode = "AUTO";
  col.x = 256 + Math.round((1440 - 256 - 640) / 2); col.y = 32;
  await head(col, title);
  await build(col);
  const cl = box(f, "关闭", 32, 32, solid(P.fill2), 16); ico(cl, "close", 18, P.text2); cl.x = 1440 - 32 - 20; cl.y = 20;
  NAMES[name] = f.id; return f;
}
async function appIcon(parent, s, bg) {
  const b = box(parent, "App 图标 / " + s, 32, 32, solid(bg), 8);
  await tx(b, s.slice(0, 1), "type-body", "#FFFFFF", { align: "CENTER", name: "首字" }); return b;
}
async function importPage(col) {
  await sec(col, "上传聊天导出");
  const d = cardBox(col, "拖放区", [24, 16, 24, 16]); d.itemSpacing = 8; d.counterAxisAlignItems = "CENTER";
  d.dashPattern = [6, 4]; strokeIt(d, P.text3);
  ico(d, "upload", 26, P.text2);
  await tx(d, "把 .zip 拖到这里，或点击选择", "type-body", P.text, { align: "CENTER" });
  await tx(d, "支持 ChatGPT、Claude、Gemini、Meta AI 的导出，最大 100 MB", "type-caption", P.text3, { align: "CENTER" });
  await sec(col, "这台电脑上找到的记忆");
  const c = cardBox(col, "本机");
  const rows = [["Codex", "#111111", "~/.codex/memories · 12 个文件", "check-on"], ["Claude Code", "#D97757", "~/.claude/projects/*/memory · 38 个文件", "check-on"], ["Cursor", "#5F646C", "规则与计划 · 9 个文件", "check"]];
  for (let i = 0; i < rows.length; i++) { if (i) hr(c, 46); const [n, cl, s, e] = rows[i]; await row(c, { lead: r => appIcon(r, n, cl), t: n, s, end: e }); }
  await group(col, "选项", [{ t: "替换之前从这里导入的", s: "先备份再覆盖", end: "off" }]);
  const br = AL(col, "按钮行", "HORIZONTAL", { gap: 8, align: "MAX" }); fillW(br);
  await btn(br, "复制提示词，粘贴回答", "secondary", { i: "copy" }); await btn(br, "导入 50 个文件", "primary");
  await note(col, "原文件不改动，导入的内容单独存放；Puse 从中提炼长期有效的事进记忆。这不是逐字复制。");
}
async function sourcesPage(col) {
  const c = cardBox(col, "来源");
  const rows = [["微信支付账单", "#07C160", "手机 · 导入于 10月30日 · 学到 18 条"], ["ChatGPT", "#10A37F", "导入于 10月28日 · 学到 4 条"], ["Claude Code", "#D97757", "这台电脑 · 导入于 10月31日 · 学到 11 条"], ["手机：通讯录、日历、相册、使用时长", "#5F646C", "学到 23 条"], ["手机：通知", "#5F646C", "持续记录中 · 学到 6 条"]];
  for (let i = 0; i < rows.length; i++) { if (i) hr(c, 46); const [n, cl, s] = rows[i]; await row(c, { lead: r => appIcon(r, n, cl), t: n, s, end: "chev" }); }
  await note(col, "删除一个来源会删掉原文件和从它学到的记忆；停止通知记录不会删已学到的。");
}
const L = [
  ["DM1 导入数据与记忆（桌面）", "上传照 Muse Import memory（.zip ≤100 MB）；本机扫描照 OpenClaw Import Memory（选来源 → 看文件 → 确认、替换前备份）；外壳同 settings-mac", "导入数据与记忆", importPage],
  ["DM2 管理数据来源（桌面）", "同 Android DI13；来源跨设备汇总在云主机，桌面与手机看到同一份", "管理数据来源", sourcesPage],
];
for (let i = 0; i < L.length; i++) {
  const [t, n, title, b] = L[i], x = 80 + i * 1560;
  await win("data-import/mac/" + t, x, title, b); label(SEC, t, n, x, 160, 1440);
}
return { section: fitSection(SEC, PG), fresh, frames: NAMES };
