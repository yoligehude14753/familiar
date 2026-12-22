// 第 2 行：抽屉入口、工作流页（已存 + 运行记录、空状态、加载失败）、参数框、运行详情（运行中 / 失败 / 已停止）、子 agent 只读会话。collab.md §4.5
async function drawer(f) {
  await statusBar(f); await shellTop(f); await bottomTabs(f);
  await rect(f, { x: 0, y: 0, w: 412, h: 915, color: V.text, opacity: 0.32, name: "遮罩" });
  const d = await rect(f, { x: 0, y: 0, w: 320, h: 915, color: V.bg, name: "抽屉" });
  d.topRightRadius = 24; d.bottomRightRadius = 24;
  await text(d, "Familiar", { style: "page", x: 20, y: 52 });
  await text(d, "选项卡", { style: "section", color: V.text2, x: 20, y: 100 });
  const tabs = [["chat", "主要聊天"], ["feed", "动态"], ["idea", "点子"], ["goal", "目标"], ["artifact", "产物"]];
  for (const [i, [ic, l]] of tabs.entries()) {
    const r = await rect(d, { x: 12, y: 124 + i * 44, w: 296, h: 44, r: 12, color: i === 0 ? V.fill3 : V.bg, name: "选项卡 · " + l });
    await icon(r, ic, { x: 10, y: 10 }); await text(r, l, { style: "body", x: 46, y: 11 });
  }
  await divider(d, 352, 20, 280);
  const w = await rect(d, { x: 12, y: 364, w: 296, h: 44, r: 12, color: V.bg, name: "工作流 入口" });
  await icon(w, "list", { x: 10, y: 10 }); await text(w, "工作流", { style: "body", x: 46, y: 11 });
  const b = await text(w, "1 个在跑", { style: "caption", color: V.accent, y: 14 }); b.x = 284 - b.width;
  await divider(d, 420, 20, 280);
  await text(d, "旁聊", { style: "section", color: V.text2, x: 20, y: 436 });
  await text(d, "整理 10 月账单", { style: "body", x: 22, y: 464 });
  const sb = await rect(d, { x: 12, y: 840, w: 46, h: 46, r: 23, color: V.bg, stroke: V.fill3, name: "设置" }); await icon(sb, "settings", { x: 11, y: 11 });
  const se = await rect(d, { x: 66, y: 841, w: 188, h: 44, r: 22, color: V.fill3, name: "搜索" }); await icon(se, "search", { x: 14, y: 12, size: 20, color: V.text2 }); await text(se, "搜索", { style: "body", color: V.text2, x: 40, y: 11 });
  const nb = await rect(d, { x: 262, y: 840, w: 46, h: 46, r: 23, color: V.bg, stroke: V.fill3, name: "新建旁聊" }); await icon(nb, "compose", { x: 11, y: 11 });
}
async function savedRow(f, y, name, desc, last, args) {
  const r = await rect(f, { x: 0, y, w: 412, h: 72, color: V.bg, name: "已存 · " + name });
  await text(r, name, { style: "card", x: 16, y: 12 });
  await text(r, desc, { style: "caption", color: V.text2, x: 16, y: 34, w: 280 });
  await text(r, last, { style: "caption", color: V.text2, x: 16, y: 52 });
  await button(r, args ? "运行…" : "运行", { x: 316, y: 16, w: 80, h: 36 });
  return y + 72;
}
async function runRow(f, y, st, name, when, dur) {
  const r = await rect(f, { x: 0, y, w: 412, h: 56, color: V.bg, name: "运行记录 · " + name });
  await dot(r, st, { x: 18, y: 24 });
  await text(r, name, { style: "body", x: 38, y: 8 });
  await text(r, `${STATUS[st][0]} · ${when}` + (dur ? ` · 用时 ${dur}` : ""), { style: "caption", color: st === "failed" ? V.danger : V.text2, x: 38, y: 32 });
  await icon(r, "chev", { x: 376, y: 18, size: 20, color: V.text2 });
  return y + 56;
}
async function pageTitle(f, title) { await titleRow(f, title); }
// P1 抽屉入口
{
  const f = await screen("P1 抽屉 · 工作流入口", 0, 1); await drawer(f);
  await note(f, "抽屉分隔线下一行「工作流」（图标 list），有运行在跑时右侧写「N 个在跑」。模块关着时这一行、运行卡、审批卡都不出现。");
}
// P2 工作流页
{
  const f = await screen("P2 工作流页", 1, 1); await statusBar(f); await pageTitle(f, "工作流");
  await text(f, "已存的工作流", { style: "section", color: V.text2, x: 16, y: 100 });
  let y = await savedRow(f, 124, "三方对比", "分头调研再汇总成对比表", "上次 今天 14:20 · 已完成", true);
  y = await savedRow(f, y, "周报整理", "按项目收集本周进展，写成周报", "还没运行过", false);
  await divider(f, y + 8);
  await text(f, "运行记录", { style: "section", color: V.text2, x: 16, y: y + 24 });
  y += 48;
  y = await runRow(f, y, "running", "三方对比", "今天 15:02 开始", null);
  y = await runRow(f, y, "done", "三方对比", "今天 14:20", "3 分 12 秒");
  y = await runRow(f, y, "failed", "竞品新闻汇总", "昨天 21:40", "1 分 05 秒");
  y = await runRow(f, y, "stopped", "周报整理", "10 月 28 日", "42 秒");
  await note(f, "上面「已存的工作流」：名字、描述、上次运行。脚本读了参数的显示「运行…」，先出参数框；否则直接出审批卡。下面「运行记录」：状态点、名字、开始时间、用时，点进运行详情。长按已存的一行可删除（运行记录保留）。");
}
// P3 空状态
{
  const f = await screen("P3 工作流页 · 空状态", 2, 1); await statusBar(f); await pageTitle(f, "工作流");
  await text(f, "已存的工作流", { style: "section", color: V.text2, x: 16, y: 100 });
  await text(f, "还没有存过工作流", { style: "card", x: 16, y: 128 });
  await text(f, "在聊天里让 Familiar 用工作流做一件事，觉得以后还会用，就让它存个名字。", { style: "body", color: V.text2, x: 16, y: 154, w: 380 });
  await divider(f, 216);
  await text(f, "运行记录", { style: "section", color: V.text2, x: 16, y: 232 });
  await text(f, "还没有运行过", { style: "body", color: V.text2, x: 16, y: 258 });
  await note(f, "空状态居左，和页面标题同一条左边缘。");
}
// P4 加载失败
{
  const f = await screen("P4 工作流页 · 加载失败", 3, 1); await statusBar(f); await pageTitle(f, "工作流");
  await text(f, "没能加载工作流", { style: "card", x: 16, y: 112 });
  await text(f, "检查一下和 Familiar 的连接，再试一次。", { style: "body", color: V.text2, x: 16, y: 138, w: 380 });
  await button(f, "重试", { x: 16, y: 178, w: 120, h: 40 });
  await note(f, "workflows.* 出错（断线等）时整页这样显示。操作失败用一行提示：停止失败「没能停止，稍后再试」；续跑时旧的还在跑「这次运行还没结束，先停止再续跑」；工作流已被删「这个工作流已经不在了」。");
}
// P5 参数框
{
  const f = await screen("P5 带参数运行 · 参数框", 4, 1); await statusBar(f); await pageTitle(f, "工作流");
  await savedRow(f, 124, "三方对比", "分头调研再汇总成对比表", "上次 今天 14:20 · 已完成", true);
  const s = await sheet(f, 520, 395);
  await text(s, "运行「三方对比」", { style: "card", x: 20, y: 28 });
  await text(s, "这个工作流需要下面的参数。", { style: "caption", color: V.text2, x: 20, y: 52 });
  await text(s, "topics（必填）", { style: "caption", color: V.text2, x: 20, y: 84 });
  const i1 = await rect(s, { x: 20, y: 104, w: 372, h: 44, r: 12, color: V.fill3, stroke: V.danger, name: "输入框 · topics" });
  await text(i1, "", { style: "body", x: 14, y: 11 });
  await text(s, "缺少参数：topics", { style: "caption", color: V.danger, x: 20, y: 154 });
  await text(s, "depth（选填，默认 \"brief\"）", { style: "caption", color: V.text2, x: 20, y: 184 });
  const i2 = await rect(s, { x: 20, y: 204, w: 372, h: 44, r: 12, color: V.fill3, name: "输入框 · depth" });
  await text(i2, "brief", { style: "body", color: V.text2, x: 14, y: 11 });
  await text(s, "列表写成 [\"A\", \"B\"]；其他按原样当文字。", { style: "caption", color: V.text2, x: 20, y: 256, w: 372 });
  await button(s, "下一步", { x: 20, y: 284, w: 372, h: 44, kind: "primary" });
  await button(s, "取消", { x: 20, y: 336, w: 372, h: 44 });
  await note(f, "参数框按脚本里读到的 args 生成：args[\"k\"] 必填，args.get(\"k\", 默认) 选填并预填默认值。必填没填就点「下一步」，该项红框加「缺少参数：k」。下一步出审批卡（W6）。");
}
// 详情页公共
async function detailHead(f, st, sub, actions) {
  await statusBar(f);
  await titleRow(f, "三方对比", { sub });
  let x = 412 - 16;
  for (const [l, k] of [...actions].reverse()) { const w = 16 * l.length + 28; x -= w; await button(f, l, { x, y: 40, w, h: 36, kind: k || "secondary" }); x -= 8; }
}
async function stepRow(f, y, st, label, right, err = null) {
  const r = await rect(f, { x: 0, y, w: 412, h: err ? 66 : 44, color: V.bg, name: "步骤 · " + label });
  await dot(r, st, { x: 22, y: 18 });
  await text(r, label, { style: "body", color: st === "failed" ? V.danger : V.text, x: 42, y: 11 });
  const t = await text(r, right, { style: "caption", color: V.text2, y: 14 }); t.x = 372 - t.width;
  await icon(r, "chev", { x: 376, y: 12, size: 20, color: V.text2 });
  if (err) await text(r, err, { style: "caption", color: V.danger, x: 42, y: 38, w: 320 });
  return y + r.height;
}
// P6 运行详情 · 运行中
{
  const f = await screen("P6 运行详情 · 运行中", 5, 1);
  await detailHead(f, "running", "运行中 · 2/4 个 agent", [["停止", "danger"]]);
  await progress(f, 2, 4, { x: 16, y: 96, w: 380 });
  await text(f, "调研", { style: "section", color: V.text2, x: 16, y: 116 });
  let y = 140;
  y = await stepRow(f, y, "done", "A", "48 秒");
  y = await stepRow(f, y, "done", "B", "1 分 02 秒");
  y = await stepRow(f, y, "running", "C", "运行中 · 35 秒");
  await text(f, "汇总", { style: "section", color: V.text2, x: 16, y: y + 12 });
  y = await stepRow(f, y + 36, "pending", "汇总", "等待中");
  await divider(f, y + 12);
  await text(f, "日志", { style: "section", color: V.text2, x: 16, y: y + 28 });
  await text(f, "开始调研 3 家", { style: "caption", color: V.text2, x: 16, y: y + 52 });
  await note(f, "按 meta.phases 分组，每一步：状态点、label、用时。点一步进那个子 agent 的会话（只读，P9）。实时：收到 workflows.updated 就重拉。等确认时顶部是「停止」，副标题「等待确认」。");
}
// P7 运行详情 · 失败（续跑过的）
{
  const f = await screen("P7 运行详情 · 失败", 6, 1);
  await detailHead(f, "failed", "失败 · 3/4 个 agent · 用时 2 分 10 秒", [["续跑", "primary"]]);
  const e = await rect(f, { x: 16, y: 96, w: 380, h: 56, r: 12, color: V.fillWarn, name: "错误条" });
  await text(e, "「汇总」失败：结果两次都不符合要求的格式。", { style: "body", color: V.danger, x: 12, y: 8, w: 356 });
  await text(f, "调研", { style: "section", color: V.text2, x: 16, y: 168 });
  let y = 192;
  y = await stepRow(f, y, "cached", "A", "沿用上次");
  y = await stepRow(f, y, "cached", "B", "沿用上次");
  y = await stepRow(f, y, "done", "D", "52 秒");
  await text(f, "汇总", { style: "section", color: V.text2, x: 16, y: y + 12 });
  y = await stepRow(f, y + 36, "failed", "汇总", "40 秒", "结果两次都不符合 schema：$.rows 类型应为 array");
  await note(f, "失败的步骤红色、下面写错误。续跑过的运行里，没改过的步骤显示「沿用上次」（直接用缓存，没有再派 agent）。「续跑」新建一次运行，只重跑失败、改过和新增的。");
}
// P8 运行详情 · 已停止
{
  const f = await screen("P8 运行详情 · 已停止", 7, 1);
  await detailHead(f, "stopped", "已停止 · 2/4 个 agent · 你停止了", [["续跑", "primary"]]);
  await text(f, "调研", { style: "section", color: V.text2, x: 16, y: 104 });
  let y = 128;
  y = await stepRow(f, y, "done", "A", "48 秒");
  y = await stepRow(f, y, "done", "B", "1 分 02 秒");
  y = await stepRow(f, y, "stopped", "C", "已停止");
  await text(f, "汇总", { style: "section", color: V.text2, x: 16, y: y + 12 });
  await text(f, "没有开始", { style: "caption", color: V.text2, x: 16, y: y + 36 });
  await note(f, "停止后正在跑的步骤记「已停止」，还没派出的阶段写「没有开始」。已完成的会话仍可点进去看。");
}
// P9 子 agent 只读会话
{
  const f = await screen("P9 子 agent 会话 · 只读", 8, 1); await statusBar(f);
  await titleRow(f, "C", { sub: "三方对比 · 调研" });
  let y = await bubble(f, "调研 C 的价格和限制，写清来源", { y: 112, user: true });
  y = await bubble(f, "C 按量计费：每千次 ¥2，无月费；单次最长 30 秒。来源：c.example.com/pricing（10 月 30 日）。", { y: y + 16 });
  const bar = await rect(f, { x: 0, y: 835, w: 412, h: 80, color: V.bg, name: "只读提示" });
  await divider(bar, 0, 0, 412);
  await text(bar, "这是工作流里的子 agent，只能查看。", { style: "caption", color: V.text2, x: 16, y: 20 });
  await note(f, "从运行详情点一步进来：显示派给它的任务和它交回的结果（chat.history），没有输入框。顶部返回回到运行详情。");
}
return { page: page.id, n: page.children.length };
