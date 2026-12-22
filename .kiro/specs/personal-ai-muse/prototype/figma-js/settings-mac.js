// 干什么：`1 macOS` 页区块「settings · macOS」：设置窗口（左侧分区导航 + 右侧面板）三张：根页（账号）、云主机、模型
// 怎么跑：sh settings-run.sh settings-mac shots（幂等：区块原地清空重画）
// 需要：lib.js + settings-icons.js + settings-common.js（cloudPanel、modelPanel）；布局照 Muse 桌面 HatchSettingsDialogContent / SettingsTabButton
const PG = await figma.getNodeByIdAsync("1:2"); await PG.loadAsync(); await figma.setCurrentPageAsync(PG);
const { s: SEC, fresh } = await section(PG, "settings · macOS");
P = TK.mac;
// 左栏顺序：Muse 桌面左栏去掉 Puse 不做的项（钱包、Pairs、帮助、法律、语音输入），插入云主机、模型；通知 / 外观单列（Muse 桌面在「通用」里）
const TABS = [["user", "账号"], ["grid", "连接器"], ["key", "安全凭证存储库"], ["hand", "权限"], ["chat", "消息频道"], ["phone", "设备"],
  ["server", "云主机"], ["cpu", "模型"], ["bell", "通知"], ["palette", "外观"], ["voice", "声音和虚拟形象"], ["data", "数据控制"], ["report", "报告问题"], ["info", "关于"]];
async function win(name, x, sel, build) {
  P = TK.mac;
  const f = figma.createFrame(); f.name = name; f.resize(1440, 900); f.fills = [solid(P.page)]; f.clipsContent = true; SEC.appendChild(f); f.x = x; f.y = 160;
  const nav = AL(f, "分区导航", "VERTICAL", { gap: 2, pad: [28, 12, 16, 12], fill: solid("#F2F2F2") });
  nav.primaryAxisSizingMode = "FIXED"; nav.counterAxisSizingMode = "FIXED"; nav.resize(256, 900); nav.x = 0; nav.y = 0;
  const tw = AL(nav, "标题", "HORIZONTAL", { pad: [0, 8, 14, 8] }); fillW(tw); await tx(tw, "设置", "type-page-title", P.text);
  for (const [i, t] of TABS) {
    const on = t === sel;
    const b = AL(nav, "分区 / " + t, "HORIZONTAL", { gap: 10, pad: [0, 10, 0, 10], cross: "CENTER", r: 10, fill: on ? solid("#000000", 0.07) : null }); fillW(b);
    b.layoutSizingVertical = "FIXED"; b.resize(b.width, 36);
    ico(b, i, 18, on ? P.text : P.text2); await tx(b, t, "type-body", on ? P.text : P.text2, { fill: true, lines: 1 });
  }
  spacer(nav, "V");
  const lo = AL(nav, "退出登录", "HORIZONTAL", { gap: 10, pad: [0, 10, 0, 10], cross: "CENTER" }); fillW(lo); lo.layoutSizingVertical = "FIXED"; lo.resize(lo.width, 36);
  ico(lo, "logout", 18, P.text2); await tx(lo, "退出登录", "type-body", P.text2);
  const col = AL(f, "面板", "VERTICAL", { gap: 10 }); col.counterAxisSizingMode = "FIXED"; col.resize(640, 10); col.primaryAxisSizingMode = "AUTO";
  col.x = 256 + Math.round((1440 - 256 - 640) / 2); col.y = 40;
  await head(col, sel, { back: false });
  await build(col);
  const cl = box(f, "关闭", 32, 32, solid(P.fill2), 16); ico(cl, "close", 18, P.text2); cl.x = 1440 - 32 - 20; cl.y = 20;
  NAMES[name] = f.id; return f;
}
async function account(col) {
  const ac = cardBox(col, "账号", [16, 16, 16, 16]);
  const r = AL(ac, "账号卡", "HORIZONTAL", { gap: 14, cross: "CENTER" }); fillW(r);
  await avatar(r, 56, "Y");
  const v = AL(r, "文字", "VERTICAL", { gap: 2 }); fillW(v);
  await tx(v, "Yoli", "type-card-title", P.text, { fill: true }); await tx(v, "yoli@example.com", "type-caption", P.text3, { fill: true });
  await btn(r, "更换头像", "secondary");
  await group(col, "资料", [{ t: "昵称", v: "Yoli", end: "edit" }, { t: "邮箱", v: "yoli@example.com", end: "none" }, { t: "修改密码" }]);
  await group(col, "退出与注销", [{ t: "退出登录", end: "none" }, { t: "注销账号", tone: "danger", end: "none" }]);
}
const L = [
  ["MS1 设置 · 账号（根页）", "外壳照 Muse 桌面：左栏 w-56 分区按钮、右栏面板、右上关闭、退出登录固定在左栏底部；账号内容照 Today 账号设置 + Grok Bot 账号卡", "账号", account],
  ["MS2 设置 · 云主机", "同 Android H1：Grok Bot Bot's computer（更新可定时、重置）+ Muse Confidential VM 切换", "云主机", cloudPanel],
  ["MS3 设置 · 模型", "同 Android M1：三家都没有，按 Muse 单选行 + PRD S4", "模型", modelPanel],
];
for (let i = 0; i < L.length; i++) {
  const [t, n, sel, b] = L[i], x = 80 + i * 1560;
  await win("settings/mac/" + t, x, sel, b); label(SEC, t, n, x, 160, 1440);
}
return { section: fitSection(SEC, PG), fresh, frames: NAMES };
