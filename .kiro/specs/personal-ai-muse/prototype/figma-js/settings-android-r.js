// 干什么：`2 Android` 页区块「settings · R 入口与账号」：设置根页（用量卡 + 账号行）、账号页、退出确认、注销确认、修改密码、邮箱验证码重置；A1 / A1b 隐藏顶栏齿轮，A1b 抽屉底部设置按钮挂 OTA 小圆点
// 怎么跑：sh settings-run.sh settings-android-r shots（幂等：区块原地清空重画；齿轮只设 visible=false）
// 需要：lib.js + settings-icons.js + settings-common.js；A1 聊天 45:2、A1b 侧边抽屉 121:1265；用量卡照 ~/Documents/pam-muse-ref/specs/settings-re/muse-android.md §2
const PG = await figma.getNodeByIdAsync("1:3"); await PG.loadAsync(); await figma.setCurrentPageAsync(PG);
const { s: SEC, fresh } = await section(PG, "settings · R 入口与账号");
const GX = 120, TOP = 160, STEP = 412 + GX;
const changed = [];
// 1 入口：A1、A1b 顶栏右上「设置按钮」隐藏；抽屉底部设置按钮查一下在不在
for (const id of ["45:2", "121:1265"]) {
  const f = await figma.getNodeByIdAsync(id); if (!f) continue;
  const gear = f.findOne(n => n.name === "设置按钮" && n.parent && n.parent.name === "顶部栏");
  if (gear) { gear.visible = false; changed.push(`${f.name} 顶栏齿轮 ${gear.id} 已隐藏`); }
}
const drawer = (await figma.getNodeByIdAsync("121:1265")).findOne(n => n.name === "导航 / 抽屉 · Android");
const dSet = drawer && drawer.findOne(n => /设置/.test(n.name));
changed.push(dSet ? `抽屉底部已有设置按钮 ${dSet.id}（${dSet.name}）` : "抽屉里没找到设置按钮");
// OTA 小标记：挂在 A1b 抽屉底部设置按钮右上角（按钮在实例里，圆点放 A1b 顶层按绝对坐标叠上去；同名先删）
{
  const A1b = await figma.getNodeByIdAsync("121:1265");
  for (const n of A1b.children.filter(n => n.name === "OTA 小圆点")) n.remove();
  if (dSet) {
    const bb = dSet.absoluteBoundingBox, fb = A1b.absoluteBoundingBox;
    const e = figma.createEllipse(); e.name = "OTA 小圆点"; e.resize(10, 10); e.fills = [solid("#0860F0")]; e.strokes = [solid("#FFFFFF")]; e.strokeWeight = 2; e.strokeAlign = "OUTSIDE";
    A1b.appendChild(e); e.x = Math.round(bb.x - fb.x + bb.width - 12); e.y = Math.round(bb.y - fb.y + 4);
    changed.push(`A1b OTA 小圆点 ${e.id}`);
  }
}

// 用量卡：照 Muse AuraSubscriptionUsageCard（若干用量条 + 已使用 N% + 重置时间 + 底部管理）；Puse 只显示平台模型额度，不做订阅
async function usageCard(col) {
  const c = cardBox(col, "用量", [16, 16, 16, 16]); c.itemSpacing = 14;
  const h = AL(c, "标题行", "HORIZONTAL", { gap: 8, cross: "CENTER" }); fillW(h);
  await tx(h, "平台模型", "type-card-title", P.text, { fill: true, name: "标题" }); await tx(h, "Qwen3.8-Flash", "type-caption", P.text3, { name: "模型" });
  for (const [t, pct, rs] of [["今日额度", 0.37, "明天 00:00 重置"], ["本周额度", 0.58, "周一 00:00 重置"]]) {
    const m = AL(c, "用量条 / " + t, "VERTICAL", { gap: 6 }); fillW(m);
    const r = AL(m, "名称行", "HORIZONTAL", { gap: 8 }); fillW(r);
    await tx(r, t, "type-body", P.text, { fill: true }); await tx(r, `已使用 ${Math.round(pct * 100)}%`, "type-caption", P.text2);
    bar(m, 352, pct, solid(P.accent), 6);
    await tx(m, rs, "type-caption", P.text3, { fill: true, name: "重置时间" });
  }
  await btn(c, "管理", "secondary", { fill: true });
}
async function rootPage(col) {
  await head(col, "设置");
  await usageCard(col);
  await group(col, "账号", [{ i: "user", t: "账号" }]);
  await group(col, "第一组", [{ i: "grid", t: "连接器" }, { i: "key", t: "安全凭证存储库" }, { i: "hand", t: "权限" }, { i: "chat", t: "消息频道" }, { i: "phone", t: "设备" }]);
  await group(col, "云主机与模型", [{ i: "server", t: "云主机" }, { i: "cpu", t: "模型" }]);
  await group(col, "第二组", [{ i: "bell", t: "通知" }, { i: "palette", t: "外观" }, { i: "voice", t: "声音和虚拟形象" }, { i: "applock", t: "应用锁" }, { i: "defassist", t: "设为默认助手" }]);
  await group(col, "第三组", [{ i: "data", t: "数据控制" }, { i: "report", t: "报告问题" }, { i: "info", t: "关于" }]);
  const lo = cardBox(col, "退出登录"); await row(lo, { t: "退出登录", end: "none", tone: "danger" });
}
async function accountPage(col) {
  await head(col, "账号");
  await group(col, "资料", [
    { t: "头像", trail: r => avatar(r, 36, "Y") },
    { t: "昵称", v: "Yoli", end: "edit" },
    { t: "邮箱", v: "yoli@example.com", end: "none" },
    { t: "修改密码" },
  ]);
  const c = cardBox(col, "退出与注销");
  await row(c, { t: "退出登录", end: "none" }); hr(c); await row(c, { t: "注销账号", end: "none", tone: "danger" });
}
async function linkRow(col, s) { const w = AL(col, "链接行", "HORIZONTAL", { pad: [0, 4, 0, 4] }); fillW(w); await tx(w, s, "type-body", P.accent, { fill: true, name: "链接" }); }
async function passwordPage(col) {
  await head(col, "修改密码");
  const c = cardBox(col, "表单", [16, 16, 16, 16]); c.itemSpacing = 14;
  await input(c, "旧密码", "••••••••", { ri: "eye" });
  await input(c, "新密码", "至少 8 位", { ph: true, ri: "eye" });
  await input(c, "确认新密码", "再输入一次新密码", { ph: true, ri: "eye" });
  await linkRow(c, "忘记旧密码？用邮箱验证码重置");
  const r = AL(c, "勾选行", "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(r); check(r, true); await tx(r, "同时退出其他所有设备", "type-body", P.text, { fill: true });
  await btn(c, "保存", "primary", { fill: true });
}
async function resetPage(col) {
  await head(col, "重置密码", { cap: "我们向 y***@example.com 发了 6 位验证码，10 分钟内有效。" });
  const c = cardBox(col, "表单", [16, 16, 16, 16]); c.itemSpacing = 14;
  await input(c, "验证码", "6 位数字", { ph: true, right: "重新发送（58 秒）" });
  await input(c, "新密码", "至少 8 位", { ph: true, ri: "eye" });
  await input(c, "确认新密码", "再输入一次新密码", { ph: true, ri: "eye" });
  const r = AL(c, "勾选行", "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(r); check(r, true); await tx(r, "同时退出其他所有设备", "type-body", P.text, { fill: true });
  await btn(c, "重置密码", "primary", { fill: true });
  await note(col, "没收到？看看垃圾邮件，或 1 分钟后重新发送。");
}
const X = i => 80 + i * STEP;
const L = [
  ["R1 设置根页", "行与顺序照 Muse Android HatchSettingsScreen（A/B/D 组）；顶部用量卡照 Muse AuraSubscriptionUsageCard（只显示平台模型额度 + 管理）；账号单独一行；行尾只留箭头；新版本小标记在 A1b 抽屉设置按钮", rootPage, null],
  ["R2 账号", "照 Today /settings/account（昵称弹窗编辑、注销红字）；头像、邮箱、修改密码是 Today 没有的，按 brief 加", accountPage, null],
  ["R3 退出登录确认", "文案照 Today 首页「退出登录？」；Muse Android 是「确定退出？」", accountPage,
    f => dialog(f, "退出登录？", "你将在此设备上退出 Puse 账号。", [["取消"], ["退出登录", "danger"]])],
  ["R4 注销账号确认", "文案照 Today /settings/account 注销确认", accountPage,
    f => dialog(f, "要注销你的账号吗？", "你的账号、聊天记录、记忆、任务，以及从已连接应用同步的所有数据都将被永久删除，且无法恢复。", [["取消"], ["注销账号", "danger"]])],
  ["R5 修改密码", "PRD S1 #2：当前密码 + 新密码两次 +「同时退出其他所有设备」（默认勾）；忘记旧密码走 R6", passwordPage, null],
  ["R6 邮箱验证码重置密码", "PRD D1 / A4：验证码只用于注册、找回密码、换绑邮箱；邮箱掩码显示", resetPage, null],
];
for (let i = 0; i < L.length; i++) {
  const [t, n, b, ov] = L[i];
  const f = await aScreen(SEC, "settings/android/" + t, X(i), TOP, b, { overlay: ov, fixed: !!ov });
  label(SEC, t, n, X(i), TOP, 412);
}
const pos = fitSection(SEC, PG);
return { section: pos, fresh, frames: NAMES, changed };
