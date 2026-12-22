// N1–N3 新建群聊栏、E1–E3 建群三种失败。collab.md §3.6（文案原样）
async function newBar(f, { chips = [], typed = "", enabled = false, name = "" } = {}) {
  await statusBar(f);
  const r = await titleRow(f, "新建群聊");
  const b = await button(r, "建群", { x: 330, y: 10, w: 66, h: 36, kind: "primary", disabled: !enabled });
  const to = await rect(f, { x: 0, y: 86, w: 412, h: 52, color: V.bg, name: "发给栏" });
  await text(to, "发给：", { style: "body", color: V.text2, x: 16, y: 15 });
  let x = 64;
  for (const c of chips) { const n = await chip(to, c, { x, y: 10 }); x += n.width + 8; }
  if (typed) { await text(to, typed, { style: "body", x, y: 15 }); await rect(to, { x: x + 14 * typed.length + 2, y: 15, w: 2, h: 22, color: V.accent, name: "光标" }); }
  else if (!chips.length) await text(to, "输入 Bot 名字", { style: "body", color: V.text2, x, y: 15 });
  await divider(f, 138, 0, 412);
  const gn = await rect(f, { x: 0, y: 139, w: 412, h: 52, color: V.bg, name: "群名栏" });
  await text(gn, "群名", { style: "body", color: V.text2, x: 16, y: 15 });
  await text(gn, name || (chips.length >= 2 ? chips.slice(0, -1).join("、") + " 和 " + chips.at(-1) : "可不填，不填按成员名拼"), { style: "body", color: name ? V.text : V.text2, x: 64, y: 15 });
  await divider(f, 191, 0, 412);
  await composer(f, "发给群", 849);
  return f;
}
// N1 空
{
  const f = await screen("N1 新建群聊 · 还没选成员", 0, 1); await newBar(f);
  await text(f, "少于 1 个 Bot 时「建群」不可点。", { style: "caption", color: V.text2, x: 16, y: 210, w: 380 });
  await text(f, "入口：抽屉「群聊」区的 +，或桌面 ⌘⇧N。", { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
// N2 下拉
{
  const f = await screen("N2 新建群聊 · 下拉已有 Bot + 新建 Bot", 1, 1); await newBar(f, { chips: ["研究员"], typed: "小", enabled: true });
  const m = await rect(f, { x: 12, y: 142, w: 388, h: 196, r: 16, color: V.bg, stroke: V.fill3, name: "收件人下拉" });
  await text(m, "Bot", { style: "section", color: V.text2, x: 16, y: 12 });
  const rows = [["小", "小账本", "记账"], ["小", "小红书运营", "运营"]];
  for (const [i, [ch, n, l]] of rows.entries()) {
    const r = await rect(m, { x: 4, y: 36 + i * 48, w: 380, h: 48, r: 10, color: i === 0 ? V.fill3 : V.bg, name: "候选 · " + n });
    await avatar(r, ch, { x: 12, y: 10, size: 28, color: V.ububble }); await text(r, n, { style: "body", x: 52, y: 13 }); await text(r, l, { style: "caption", color: V.text2, x: 52 + 14 * n.length + 10, y: 16 });
  }
  await divider(m, 136, 16, 356);
  const nb = await rect(m, { x: 4, y: 140, w: 380, h: 48, r: 10, color: V.bg, name: "新建 Bot 行" });
  await icon(nb, "plus", { x: 14, y: 12 }); await text(nb, "新建 Bot「小」", { style: "body", color: V.accent, x: 52, y: 13 });
  await text(f, "下拉按输入过滤已有 Bot；最后一行「新建 Bot「<名字>」」。输入的名字和已有 Bot 重名时直接选中已有的，不新建。选中的以 chip 显示，chip 上的 × 可删。", { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
// N3 已选成员 + 用量提示 + 草稿
async function ready(f, draft = "周末想去露营，帮我挑个营地，再写份装备清单") {
  await newBar(f, { chips: ["研究员", "写手", "小账本"], enabled: true });
  const u = await rect(f, { x: 12, y: 764, w: 388, h: 72, r: 14, color: V.fill3, name: "用量提示" });
  await icon(u, "info", { x: 12, y: 12, size: 20, color: V.text2 });
  await text(u, "群聊里每条消息会由多个 Bot 处理，用量更多", { style: "body", x: 42, y: 10, w: 290 });
  await icon(u, "close", { x: 356, y: 12, size: 20, color: V.text2 });
  const c = f.children.find(n => n.name.startsWith("输入栏"));
  for (const t of c.findAll(x => x.type === "TEXT")) if (t.characters === "发给群") { t.characters = draft; t.fills = [await paint(V.text)]; }
}
{
  const f = await screen("N3 新建群聊 · 选好成员，写第一条", 2, 1); await ready(f);
  await text(f, "群名不填按成员名拼「A、B 和 C」。第一次进群显示用量提示，× 关掉后不再出现。点发送：groups.create 成功后才发第一条消息。", { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
// 失败：错误条 + 重试，草稿和 chip 都还在
async function fail(idx, title, msg, btn, note) {
  const f = await screen(title, idx, 1); await ready(f);
  f.children.find(n => n.name === "用量提示").remove();
  const e = await rect(f, { x: 12, y: 700, w: 388, h: 10, r: 14, color: V.fillWarn, name: "建群失败" });
  await icon(e, "warn", { x: 12, y: 14, size: 20, color: V.danger });
  const t = await text(e, msg, { style: "body", x: 42, y: 12, w: 330 });
  let h = t.height + 24;
  if (btn) { await button(e, btn, { x: 42, y: h, w: 72, h: 32 }); h += 44; }
  e.resize(388, h); e.y = 840 - h;
  await text(f, note, { style: "caption", color: V.text2, x: 0, y: 930, w: 412 });
}
await fail(3, "E1 建群失败", "群聊没建成。草稿和成员都还在，检查一下再试。", "重试", "第一条消息不发；这次新建的 Bot 已回滚（groups.create 回 group_create_failed）。");
await fail(4, "E2 建群失败 · 新建的 Bot 没删掉", "群聊没建成，有些新建的 Bot 没能删掉。草稿还在，先看看 Bot 列表再试。", null, "回滚也失败（group_rollback_failed）：不给重试，先去 Bot 列表看看。");
await fail(5, "E3 建群结果不确定（超时）", "没确认群聊是否建好，草稿还在，消息没发出。先看看群聊列表再新建。", null, "ack 超时：不自动重试，不发消息。");
return { n: page.children.length };
