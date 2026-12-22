// S1 设置 › Bot 列表、S2 Bot 编辑页、S3 新建 Bot。collab.md §3.2
{
  const f = await screen("S1 设置 › Bot", 0, 3); await statusBar(f); await titleRow(f, "Bot");
  await text(f, "Bot", { style: "page", x: 16, y: 96 });
  await text(f, "每个 Bot 有自己的名字、性格和记忆，可以单聊，也可以拉进群聊。关于你的资料（USER.md）所有 Bot 共用。", { style: "caption", color: V.text2, x: 16, y: 130, w: 380 });
  let y = 178;
  await row(f, y, { av: "P", title: "Familiar", sub: "就是现在的助理，不能删除或归档", right: "chev", h: 64 });
  const tag = await rect(f, { x: 0, y: 0, w: 52, h: 22, r: 11, color: V.ububble, name: "主 Bot 标" }); f.appendChild(tag); tag.x = 112; tag.y = y + 12;
  await text(tag, "主 Bot", { style: "caption", color: V.accent, x: 8, y: 3 });
  y += 64; await divider(f, y);
  for (const [ch, n, l] of [["研", "研究员", "调研 · 查资料、比较方案"], ["写", "写手", "写作 · 写文案和清单"], ["小", "小账本", "记账 · 整理每月开销"]]) { await row(f, y + 1, { av: ch, title: n, sub: l, right: "chev", h: 64 }); y += 64; }
  await row(f, y + 8, { ic: "plus", title: "新建 Bot", titleColor: V.accent }); y += 72;
  await divider(f, y);
  await row(f, y + 8, { ic: "archive", title: "已归档的 Bot", rightText: "1", right: "chev" }); y += 72;
  await divider(f, y);
  const m = await rect(f, { x: 0, y: y + 8, w: 412, h: 72, color: V.bg, name: "行 · 合并显示" });
  await text(m, "合并显示", { style: "body", x: 16, y: 12 });
  await text(m, "抽屉里把「Bot」和「群聊」并成一个「Bot 与群聊」区", { style: "caption", color: V.text2, x: 16, y: 38, w: 300 });
  await toggle(m, false, { x: 352, y: 23 });
  await text(f, "主 Bot 置顶并标「主 Bot」。归档不删数据，归档的 Bot 不出现在抽屉和群路由里。「合并显示」只改客户端入口。", { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
async function field(f, y, label, value, { ph = false, lines = 1, chev = false } = {}) {
  await text(f, label, { style: "section", color: V.text2, x: 16, y });
  const h = 48 + (lines - 1) * 21;
  const b = await rect(f, { x: 16, y: y + 22, w: 380, h, r: 12, color: V.fill3, name: "输入 · " + label });
  await text(b, value, { style: "body", color: ph ? V.text2 : V.text, x: 14, y: 13, w: chev ? 320 : 352 });
  if (chev) await icon(b, "expand", { x: 346, y: (h - 20) / 2, size: 20, color: V.text2 });
  return y + 22 + h + 16;
}
{
  const f = await screen("S2 Bot 编辑页", 1, 3, 1100); await statusBar(f); await titleRow(f, "研究员");
  await avatar(f, "研", { x: 16, y: 100, size: 64, color: V.ububble }); await text(f, "更换头像", { style: "body", color: V.accent, x: 96, y: 122 });
  let y = 184;
  y = await field(f, y, "名字", "研究员");
  y = await field(f, y, "它做什么", "替我查资料、比较几个方案，给出推荐和理由。", { lines: 2 });
  y = await field(f, y, "标签", "调研");
  y = await field(f, y, "模型", "同主 Bot", { chev: true });
  await text(f, "工具", { style: "section", color: V.text2, x: 16, y }); y += 22;
  for (const [n, on] of [["同主 Bot（全部工具）", false], ["文件与命令（pam）", true], ["浏览器（browser）", true], ["定时任务（cron）", false]]) {
    const r = await rect(f, { x: 0, y, w: 412, h: 48, color: V.bg, name: "工具 · " + n }); await text(r, n, { style: "body", x: 16, y: 13 }); await toggle(r, on, { x: 352, y: 11 }); y += 48;
  }
  await divider(f, y + 8);
  await row(f, y + 16, { ic: "archive", title: "归档这个 Bot" });
  await text(f, "「它做什么」写进它的 IDENTITY.md。模型、工具不选就和主 Bot 一样。归档不删数据，可在「已归档的 Bot」里恢复。主 Bot 的编辑页没有名字输入（改名走记忆页 IDENTITY）、没有归档。", { style: "caption", color: V.text2, x: 0, y: 1115, w: 412 });
}
{
  const f = await screen("S3 新建 Bot", 2, 3); await statusBar(f);
  const r = await titleRow(f, "新建 Bot"); await button(r, "创建", { x: 330, y: 10, w: 66, h: 36, kind: "primary", disabled: true });
  let y = 100;
  y = await field(f, y, "名字", "小账本");
  y += 12;
  y = await field(f, y, "它做什么（可不填）", "比如：帮我整理每月开销", { ph: true, lines: 2 });
  y = await field(f, y, "标签（可不填）", "比如：调研、写作、记账", { ph: true });
  const e = await text(f, "已经有叫「小账本」的 Bot 了", { style: "caption", color: V.danger, x: 16, y: 174 });
  await text(f, "其余用默认值，之后在 Bot 设置里改。和已有 Bot 重名时名字下方提示，「创建」不可点（bots.create 回 name_taken）。新建群聊栏里输入新名字也能直接建（只填名字）。", { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
return { n: page.children.length };
