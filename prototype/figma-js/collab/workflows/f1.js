// 第 1 行：聊天里的运行卡（运行中 / 完成 / 失败 / 已停止）、审批卡（没存的、已存第二次起）、没明确要求时的「运行工作流」选项卡。collab.md §4.2、§4.5
STATUS.pending = ["等待确认", V.text2];
async function chatBase(f) {
  await statusBar(f); await shellTop(f); await bottomTabs(f); await composer(f, "发消息");
}
async function runCard(f, y, st, { phase = "", done = 0, total = 0, body = "" } = {}) {
  const c = await card(f, { y, h: 10, name: "运行卡 · " + STATUS[st][0] });
  await icon(c, "list", { x: 16, y: 16, size: 20, color: V.text2 });
  await text(c, "三方对比", { style: "card", x: 44, y: 16 });
  const s = await text(c, STATUS[st][0], { style: "caption", color: STATUS[st][1], y: 19 }); s.x = 364 - s.width;
  let yy = 50;
  if (st === "running" || st === "pending") {
    await text(c, st === "pending" ? "确认后在后台跑 · 预计 4 个 agent" : `${phase} · ${done}/${total} 个 agent`, { style: "caption", color: V.text2, x: 16, y: yy });
    yy += 22;
    await progress(c, done, total, { x: 16, y: yy, w: 348 }); yy += 16;
  } else {
    const t = await text(c, body, { style: "body", color: st === "failed" ? V.danger : V.text, x: 16, y: yy, w: 348 }); yy += t.height + 14;
  }
  const btns = { pending: [["查看"], ["停止", "danger"]], running: [["查看"], ["停止", "danger"]], done: [["查看"], ["重跑"]],
    failed: [["查看"], ["续跑"]], stopped: [["查看"], ["续跑"]] }[st];
  for (const [i, [l, k]] of btns.entries()) await button(c, l, { x: 16 + i * 178, y: yy, w: 170, h: 40, kind: k || "secondary" });
  c.resize(380, yy + 56);
  return y + c.height;
}
async function approvalCard(f, y, { saved = false } = {}) {
  const c = await card(f, { y, h: 10, name: saved ? "审批卡 · 工作流（可始终允许）" : "审批卡 · 工作流" });
  const t = await text(c, "要运行工作流「三方对比」吗？", { style: "card", x: 16, y: 16, w: 348 });
  let yy = t.y + t.height + 4;
  const d = await text(c, "分头调研 A、B、C 三家，再汇总成一张对比表", { style: "caption", color: V.text2, x: 16, y: yy, w: 348 }); yy += d.height + 12;
  const rows = [["阶段", "调研 → 汇总"], ["预计", "4 个 agent（上限 10）"], ...(saved ? [["参数", "topics = A, B, C"]] : [])];
  for (const [k, v] of rows) {
    await text(c, k, { style: "caption", color: V.text2, x: 16, y: yy + 2 });
    const vt = await text(c, v, { style: "body", x: 96, y: yy, w: 268 }); yy += vt.height + 8;
  }
  const ft = await text(c, "会在后台派多个子 agent，用量比一次回复多。", { style: "caption", color: V.text2, x: 16, y: yy + 2, w: 348 }); yy += ft.height + 16;
  const btns = saved ? [["运行", "primary"], ["始终允许这个工作流"], ["取消"]] : [["运行", "primary"], ["取消"]];
  for (const [l, k] of btns) { await button(c, l, { x: 16, y: yy, w: 348, h: 40, kind: k || "secondary" }); yy += 48; }
  c.resize(380, yy + 8);
  return y + c.height;
}
const userQ = "用工作流并行调研 A、B、C 三家，再汇总成对比表";
// W1 运行中
{
  const f = await screen("W1 运行卡 · 运行中", 0, 0); await chatBase(f);
  let y = await bubble(f, userQ, { y: 112, user: true });
  y = await bubble(f, "好，三家各派一个 agent 调研，最后再派一个汇总。跑完我把对比表发给你。", { y: y + 16 });
  await runCard(f, y + 12, "running", { phase: "调研", done: 2, total: 4 });
  await note(f, "名字、当前阶段、进度条（已完成 / 已知 agent 数）、「查看」打开运行详情、「停止」立即停掉（正在跑的子 agent 一并取消）。进度按 workflows.updated 实时刷新。");
}
// W2 完成
{
  const f = await screen("W2 运行卡 · 完成", 1, 0); await chatBase(f);
  let y = await bubble(f, userQ, { y: 112, user: true });
  y = await runCard(f, y + 16, "done", { body: "| 方案 | 价格 | 限制 |\n| A | ¥99/月 | 每天 100 次 |\n| B | ¥59/月 | 不支持导出 |…" });
  await bubble(f, "三家对比好了：A 最贵但限制最少，B 最便宜但不能导出，C 按量计费。完整表格在上面的卡里。", { y: y + 16 });
  await note(f, "结束后显示结果摘要（前 200 字）和「重跑」（从头再跑一次，不用上次的结果）。Familiar 收到完成通知后自己写一条回复。");
}
// W3 失败
{
  const f = await screen("W3 运行卡 · 失败", 2, 0); await chatBase(f);
  let y = await bubble(f, userQ, { y: 112, user: true });
  y = await runCard(f, y + 16, "failed", { body: "「汇总」这一步失败：结果两次都不符合要求的格式。" });
  await bubble(f, "汇总那一步没交出表格，前面三份调研都在。要我改一下汇总的要求再续跑吗？", { y: y + 16 });
  await note(f, "失败文案写哪一步、为什么；「续跑」只重跑失败和改过的步骤，做完的直接用上次的结果。其他失败：超过运行时长（「超过 3600 秒没跑完，已停止」）、派的 agent 超过上限（「已经派了 10 个 agent，不能再派」）、脚本出错。");
}
// W4 已停止
{
  const f = await screen("W4 运行卡 · 已停止", 3, 0); await chatBase(f);
  let y = await bubble(f, userQ, { y: 112, user: true });
  y = await runCard(f, y + 16, "stopped", { body: "你停止了这次运行（完成了 2/4 个 agent）。" });
  await note(f, "停止原因：你停止了 / 你取消了这次运行 / 确认超时 / 工作流功能已关闭 / Familiar 重启时中断。用户自己停的不发完成通知；「续跑」接着做没完成的。");
}
// W5 审批卡（没存的脚本：每次都确认）
{
  const f = await screen("W5 审批卡 · 每次确认", 4, 0); await chatBase(f);
  let y = await bubble(f, userQ, { y: 112, user: true });
  y = await runCard(f, y + 16, "pending");
  await approvalCard(f, y + 12);
  await note(f, "workflow.run 之前出卡：名字、描述、阶段、预计 agent 数（脚本里 agent( 调用 × 列表长度，估不出写「不确定」）。没存的工作流只有「运行」「取消」，每次都问。取消后运行卡变「已停止 · 你取消了这次运行」。");
}
// W6 审批卡（已存工作流第二次起）
{
  const f = await screen("W6 审批卡 · 已存工作流", 5, 0); await statusBar(f); await shellTop(f); await bottomTabs(f);
  await approvalCard(f, 112, { saved: true });
  await note(f, "已存工作流同一版脚本跑过一次后，多一个「始终允许这个工作流」：之后同名同脚本直接跑；脚本改过（内容不同）要重新确认。在工作流页点「运行」时卡出现在页面里，同时也进主要聊天。");
}
// W7 没明确要求：先说打算，带选项卡
{
  const f = await screen("W7 先说打算 · 选项卡", 6, 0); await chatBase(f);
  let y = await bubble(f, "帮我对比一下 A、B、C 三家的价格和限制", { y: 112, user: true });
  y = await bubble(f, "这件事可以拆开并行做：三家各派一个 agent 查价格和限制，最后一个汇总成表，一共大约 4 个 agent，比我一个个查快，但用量多一些。要这样跑吗？", { y: y + 16 });
  const o = await card(f, { y: y + 12, h: 108, name: "选项卡" });
  await button(o, "运行工作流", { x: 12, y: 12, w: 356, h: 40 });
  await button(o, "不用，你直接做", { x: 12, y: 58, w: 356, h: 40 });
  await note(f, "用户没明确说「用工作流 / 并行派几个 agent」时，模型不直接调 workflow.run：先一两句说清怎么分、大约几个 agent，再给选项卡；点「运行工作流」才出审批卡。");
}
return { page: page.id, n: page.children.length };
