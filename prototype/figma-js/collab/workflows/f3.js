// 对照实际截图（web + Android，2026-11-01）后按实现改 Figma：W2 结果摘要按 Markdown 画成表格；P2 已存工作流的删除从长按改成行尾 ⋯ 菜单。
// 改动的帧在说明末尾标「（按实现改）」。
async function frame(name) { return page.children.find(n => n.name === name); }
async function setNote(f, s) {
  for (const n of f.children.filter(x => x.name === "说明")) n.remove();
  await note(f, s);
}
// W2：摘要从纯文字改成 Markdown 表格
{
  const f = await frame("W2 运行卡 · 完成");
  const c = f.findOne(n => n.name === "运行卡 · 已完成");
  const body = c.findAll(n => n.type === "TEXT").find(t => t.characters.startsWith("| 方案"));
  const by = body.y; body.remove();
  const rows = [["方案", "价格", "限制"], ["A", "¥99/月", "每天 100 次"], ["B", "¥59/月", "不支持导出"]];
  for (const [i, r] of rows.entries()) {
    for (const [j, cell] of r.entries()) await text(c, cell, { style: i === 0 ? "caption" : "body", color: i === 0 ? V.text2 : V.text, x: 16 + [0, 64, 180][j], y: by + i * 26 });
    if (i < rows.length - 1) await rect(c, { x: 16, y: by + i * 26 + 23, w: 348, h: 1, color: V.fill3, name: "表格线" });
  }
  await setNote(f, "结束后显示结果摘要（前 200 字，按 Markdown 画，表格就画成表格，限高约 6 行）和「重跑」（从头再跑一次，不用上次的结果）。Familiar 收到完成通知后自己写一条回复。（按实现改：摘要原来画成纯文字）");
}
// P2：每行右侧 ⋯ 菜单 → 删除
{
  const f = await frame("P2 工作流页");
  for (const r of f.children.filter(n => n.name.startsWith("已存 · "))) {
    const b = r.findOne(n => n.name.startsWith("按钮 · ")); if (b) b.x = 268;
    await icon(r, "more", { x: 364, y: 22, size: 24, color: V.text2 });
  }
  const m = await rect(f, { x: 236, y: 172, w: 160, h: 48, r: 12, color: V.bg, stroke: V.fill3, name: "⋯ 菜单" });
  await text(m, "删除", { style: "body", color: V.danger, x: 16, y: 13 });
  await setNote(f, "上面「已存的工作流」：名字、描述、上次运行（等审批时写「等待确认」）。脚本读了参数的显示「运行…」，先出参数框；否则直接出审批卡。行尾 ⋯ 菜单里「删除」（运行记录保留）。下面「运行记录」：状态点、名字、开始时间、用时，点进运行详情。（按实现改：删除原来写的是长按）");
}
return { page: page.id, n: page.children.length };
