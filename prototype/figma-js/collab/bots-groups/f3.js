// G1–G3 群聊页（作者行、多人输入中、@ 菜单、用量提示），I1–I2 群信息面板。collab.md §3.4、§3.6、§3.7
async function groupTop(f) { await statusBar(f); return titleRow(f, "周末出行小组", { right: "info", avatars: ["研", "写", "小"], sub: "3 个 Bot" }); }
async function convo(f, y0 = 110) {
  let y = await bubble(f, "周末想去露营，帮我挑个营地，再写份装备清单", { y: y0, user: true });
  y = await bubble(f, "查了三个营地，第二个开车 1 小时、有淋浴，最合适。", { y: y + 16, author: "研究员" });
  y = await bubble(f, "@写手 按第二个营地写装备清单吧。", { y: y + 6 });
  y = await bubble(f, "清单写好了：帐篷、睡袋、防潮垫、头灯……完整版放在产物里。", { y: y + 16, author: "写手" });
  return y;
}
// G1 消息 + 多人输入中
{
  const f = await screen("G1 群聊页 · 作者行与多人输入中", 0, 2); await groupTop(f);
  let y = await convo(f);
  y = await bubble(f, "这周六 @研究员 再查一下天气", { y: y + 16, user: true });
  await typing(f, "研究员", "研", y + 18); await typing(f, "小账本", "小", y + 48);
  const c = await composer(f, "发给群", 849);
  const st = await rect(f, { x: 356, y: 862, w: 40, h: 40, r: 20, color: V.text, name: "停止" });
  await rect(st, { x: 14, y: 14, w: 12, h: 12, r: 2, color: V.bg, name: "停止图标" });
  await text(f, "Bot 的消息上方是作者行（Bot 头像 + 名字），连续同一作者只画第一条。多个 Bot 同时在写时每个一行「<Bot> 正在输入…」；输入框右侧换成停止，停掉所有成员这一轮。", { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
// G2 @ 菜单
{
  const f = await screen("G2 群聊页 · @ 菜单", 1, 2); await groupTop(f); await convo(f);
  const c = await composer(f, "发给群", 849);
  for (const t of c.findAll(x => x.type === "TEXT")) if (t.characters === "发给群") { t.characters = "@"; t.fills = [await paint(V.text)]; }
  const m = await rect(f, { x: 12, y: 680, w: 300, h: 164, r: 16, color: V.bg, stroke: V.fill3, name: "@ 菜单" });
  await text(m, "Bot", { style: "section", color: V.text2, x: 16, y: 12 });
  for (const [i, [ch, n, l]] of [["研", "研究员", "调研"], ["写", "写手", "写作"], ["小", "小账本", "记账"]].entries()) {
    const r = await rect(m, { x: 4, y: 36 + i * 42, w: 292, h: 42, r: 10, color: i === 0 ? V.fill3 : V.bg, name: "成员 · " + n });
    await avatar(r, ch, { x: 12, y: 8, size: 26, color: V.ububble }); await text(r, n, { style: "body", x: 48, y: 10 }); await text(r, l, { style: "caption", color: V.text2, x: 48 + 14 * n.length + 10, y: 13 });
  }
  await text(f, "输入 @ 弹出成员 Bot（只列本群成员）；选中插入「@名字 」。@ 了谁就只发给谁；不 @ 发给全部成员（成员多于 4 个时只给最近发过言的和主 Bot）。", { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
// G3 第一次进群：用量提示 + 空群
{
  const f = await screen("G3 群聊页 · 第一次进群（用量提示）", 2, 2); await groupTop(f);
  await bubble(f, "周末想去露营，帮我挑个营地，再写份装备清单", { y: 110, user: true });
  await typing(f, "研究员", "研", 200); await typing(f, "写手", "写", 230); await typing(f, "小账本", "小", 260);
  const u = await rect(f, { x: 12, y: 770, w: 388, h: 72, r: 14, color: V.fill3, name: "用量提示" });
  await icon(u, "info", { x: 12, y: 12, size: 20, color: V.text2 });
  await text(u, "群聊里每条消息会由多个 Bot 处理，用量更多", { style: "body", x: 42, y: 10, w: 290 });
  await icon(u, "close", { x: 356, y: 12, size: 20, color: V.text2 });
  await composer(f, "发给群", 849);
  await text(f, "用量提示可关（×），关掉后这台设备不再显示。输入框占位「发给群」。", { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
// 群信息面板
async function info(f, members, hint) {
  await statusBar(f); await titleRow(f, "群信息");
  const a = await avatar(f, "周", { x: 16, y: 100, size: 64, color: V.ububble });
  await text(f, "更换头像", { style: "body", color: V.accent, x: 96, y: 122 });
  await text(f, "群名", { style: "section", color: V.text2, x: 16, y: 184 });
  const n = await rect(f, { x: 16, y: 208, w: 380, h: 48, r: 12, color: V.fill3, name: "群名输入" });
  await text(n, "周末出行小组", { style: "body", x: 14, y: 13 }); await icon(n, "edit", { x: 344, y: 14, size: 20, color: V.text2 });
  await text(f, "成员", { style: "section", color: V.text2, x: 16, y: 280 });
  let y = 304;
  for (const [ch, nm, l] of members) { await row(f, y, { av: ch, title: nm, sub: l, rightText: "移除", rightColor: V.danger }); y += 56; }
  await row(f, y, { ic: "plus", title: "添加成员", titleColor: V.accent }); y += 56;
  if (hint) {
    const h = await rect(f, { x: 16, y: y + 4, w: 380, h: 44, r: 12, color: V.fillWarn, name: "至少一个 Bot" });
    await icon(h, "warn", { x: 12, y: 12, size: 20, color: V.danger }); await text(h, "群里至少要有一个 Bot", { style: "body", x: 42, y: 11 });
    y += 56;
  }
  await divider(f, y + 8);
  await row(f, y + 16, { ic: "archive", title: "归档群聊" });
}
{
  const f = await screen("I1 群信息面板", 3, 2);
  await info(f, [["研", "研究员", "调研"], ["写", "写手", "写作"], ["小", "小账本", "记账"]], false);
  await text(f, "聊天页右上 ⓘ 打开。群名、头像可改；每行 Bot 头像名字和「移除」；「添加成员」打开同一个收件人下拉；「归档群聊」不删数据。", { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
{
  const f = await screen("I2 群信息面板 · 移除最后一个 Bot", 4, 2);
  await info(f, [["研", "研究员", "调研"]], true);
  await text(f, "只剩一个 Bot 时点「移除」：不生效，显示「群里至少要有一个 Bot」（groups.remove_members 回 group_needs_bot）。", { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
return { n: page.children.length };
