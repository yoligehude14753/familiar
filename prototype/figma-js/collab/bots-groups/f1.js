// D1/D2：抽屉里的 Bot 区和群聊区（分开显示、合并显示「Bot 与群聊」）。collab.md §3.7
async function drawerBase(f) {
  await statusBar(f); await shellTop(f); await bottomTabs(f);
  await rect(f, { x: 0, y: 0, w: 412, h: 915, color: V.text, opacity: 0.32, name: "遮罩" });
  const d = await rect(f, { x: 0, y: 0, w: 320, h: 915, r: 0, color: V.bg, name: "抽屉" });
  d.topRightRadius = 24; d.bottomRightRadius = 24;
  await text(d, "Familiar", { style: "page", x: 20, y: 52 });
  await text(d, "选项卡", { style: "section", color: V.text2, x: 20, y: 100 });
  const tabs = [["chat", "主要聊天"], ["feed", "动态"], ["idea", "点子"], ["goal", "目标"], ["artifact", "产物"]];
  for (const [i, [ic, l]] of tabs.entries()) {
    const r = await rect(d, { x: 12, y: 124 + i * 44, w: 296, h: 44, r: 12, color: i === 0 ? V.fill3 : V.bg, name: "选项卡 · " + l });
    await icon(r, ic, { x: 10, y: 10 }); await text(r, l, { style: "body", x: 46, y: 11 });
  }
  await divider(d, 352, 20, 280);
  // 底部：设置 · 搜索 · 新建
  const sb = await rect(d, { x: 12, y: 840, w: 46, h: 46, r: 23, color: V.bg, stroke: V.fill3, name: "设置" }); await icon(sb, "settings", { x: 11, y: 11 });
  const se = await rect(d, { x: 66, y: 841, w: 188, h: 44, r: 22, color: V.fill3, name: "搜索" }); await icon(se, "search", { x: 14, y: 12, size: 20, color: V.text2 }); await text(se, "搜索", { style: "body", color: V.text2, x: 40, y: 11 });
  const nb = await rect(d, { x: 262, y: 840, w: 46, h: 46, r: 23, color: V.bg, stroke: V.fill3, name: "新建旁聊" }); await icon(nb, "compose", { x: 11, y: 11 });
  return d;
}
async function head(d, y, title, icons) {
  await text(d, title, { style: "section", color: V.text2, x: 20, y });
  for (const [i, ic] of icons.entries()) await icon(d, ic, { x: 284 - i * 32, y: y - 2, size: 20, color: V.text2 });
}
async function botRow(d, y, ch, name, label) {
  const r = await rect(d, { x: 12, y, w: 296, h: 44, r: 12, color: V.bg, name: "Bot · " + name });
  await avatar(r, ch, { x: 8, y: 8, size: 28 }); await text(r, name, { style: "body", x: 46, y: 11 });
  if (label) { const t = await text(r, label, { style: "caption", color: V.text2, y: 14 }); t.x = 46 + 14 * name.length + 10; }
  return r;
}
async function groupRow(d, y, chs, name, preview, unread) {
  const r = await rect(d, { x: 12, y, w: 296, h: 52, r: 12, color: V.bg, name: "群 · " + name });
  for (const [i, ch] of chs.slice(0, 2).entries()) await avatar(r, ch, { x: 8 + i * 10, y: 6 + i * 10, size: 24, color: i ? V.ububble : V.fill3 });
  await text(r, name, { style: "body", x: 50, y: 6 });
  await text(r, preview, { style: "caption", color: V.text2, x: 50, y: 28 });
  if (unread) await rect(r, { x: 278, y: 21, w: 8, h: 8, r: 4, color: V.accent, name: "未读点" });
  return r;
}
// D1 分开
{
  const f = await screen("D1 抽屉 · Bot 区和群聊区", 0, 0); const d = await drawerBase(f);
  await head(d, 368, "Bot", ["plus"]);
  await botRow(d, 392, "研", "研究员", "调研"); await botRow(d, 436, "写", "写手", "写作");
  await head(d, 492, "群聊", ["plus"]);
  await groupRow(d, 516, ["研", "写"], "周末出行小组", "研究员：第二个营地最近", true);
  await groupRow(d, 568, ["研", "P"], "研究员、Familiar 和写手", "写手：初稿放在产物里了", false);
  await head(d, 632, "旁聊", ["archive"]);
  await text(d, "整理 10 月账单", { style: "body", x: 22, y: 660 });
  await text(d, "比较两款降噪耳机", { style: "body", x: 22, y: 700 });
  await text(f, "「Bot」区列非主 Bot，点进单聊；「群聊」区列群名、最近一条预览、未读点；两个 + 分别是新建 Bot、新建群聊（⌘⇧N）。模块关着时对应区不显示。", { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
// D2 合并
{
  const f = await screen("D2 抽屉 · 合并显示「Bot 与群聊」", 1, 0); const d = await drawerBase(f);
  await head(d, 368, "Bot 与群聊", ["plus"]);
  await botRow(d, 392, "研", "研究员", "调研"); await botRow(d, 436, "写", "写手", "写作");
  await groupRow(d, 480, ["研", "写"], "周末出行小组", "研究员：第二个营地最近", true);
  await groupRow(d, 532, ["研", "P"], "研究员、Familiar 和写手", "写手：初稿放在产物里了", false);
  await head(d, 600, "旁聊", ["archive"]);
  await text(d, "整理 10 月账单", { style: "body", x: 22, y: 628 });
  // + 菜单
  const m = await rect(d, { x: 160, y: 390, w: 150, h: 92, r: 12, color: V.bg, stroke: V.fill3, name: "+ 菜单" });
  await icon(m, "assistant", { x: 12, y: 12, size: 20 }); await text(m, "新建 Bot", { style: "body", x: 42, y: 11 });
  await icon(m, "people", { x: 12, y: 58, size: 20 }); await text(m, "新建群聊", { style: "body", x: 42, y: 57 });
  await text(f, "设置 › Bot 里打开「合并显示」后，两区并成一个「Bot 与群聊」区：先列 Bot，再列群聊；栏头 + 弹出「新建 Bot / 新建群聊」。只是入口合并，各自还能单独关。", { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
return { page: page.id, n: page.children.length };
