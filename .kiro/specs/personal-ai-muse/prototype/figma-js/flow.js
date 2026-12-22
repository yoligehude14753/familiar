// 干什么：第 3 页 `3 流程` 画 5 行流程（缩小克隆的 macOS 画面 + 箭头 + 触发标注）
// 怎么跑：sh build.sh flow 生成 out/flow.js，作为 use_figma code 执行（幂等：先删掉第 3 页里名为"流程 …"的行）
// 需要：`1 macOS` 页 M Frame 节点 ID（见 M 表）；lib.js 的字体/颜色辅助
const p3 = figma.root.children.find(p => p.name.startsWith("3 "));
await figma.setCurrentPageAsync(p3);
for (const c of [...p3.children]) if (c.name.startsWith("流程")) c.remove();
const M = { M1: "20:2", M1b: "21:2", M2: "23:2", M3: "22:2", M3b: "27:2", M4: "28:2", M5: "29:2", M6: "30:2", M7: "32:2", M7b: "33:2", M8: "34:2", M9: "35:2", M10: "37:2", M11: "39:2", M12: "40:2" };
const CW = 480, CH = 300, STEP = 640, ROWH = 560;
const ROWS = [
  ["流程 1 · 动态 Discuss → 聊天", [["M4", "动态：单元卡"], ["M1", "新开讨论会话，带该单元上下文"]], ["点“Discuss”"]],
  ["流程 2 · 点子 → 执行 → 产物", [["M6", "点子卡"], ["M3", "聊天里执行，浏览器任务卡"], ["M9", "产物出现新构件"]], ["点“做”", "任务完成"]],
  ["流程 3 · 定时任务", [["M1", "在聊天里让 agent 建定时任务"], ["M7", "目标页追踪区出现该任务"], ["M1", "到点后结果消息出现在主聊天"], ["M7b", "该任务的运行记录"]], ["agent 创建任务", "到点运行", "点“查看运行记录”"]],
  ["流程 4 · 审批", [["M1", "agent 拟好要发出的消息"], ["M2", "审批卡：允许一次 / 更多决策"], ["M1", "发送完成"]], ["对外发送前弹出", "点“允许一次”"]],
  ["流程 5 · 登录与本地模式", [["M11", "口令登录"], ["M1", "主聊天"], ["M12", "主 Core 不可用：已切到本机"]], ["登录成功", "主 Core 断开（恢复后自动切回）"]],
];
const out = [];
for (let r = 0; r < ROWS.length; r++) {
  const [title, steps, triggers] = ROWS[r];
  const row = figma.createFrame(); row.name = title; row.fills = [solid("#FFFFFF")]; row.cornerRadius = 24; row.clipsContent = false;
  row.resize(80 + steps.length * STEP - (STEP - CW) + 80, ROWH - 60);
  p3.appendChild(row); row.x = 0; row.y = r * ROWH;
  const tt = T(row, title, 28, INK, MD, { lh: 120 }); tt.x = 40; tt.y = 28;
  for (let i = 0; i < steps.length; i++) {
    const [key, cap] = steps[i];
    const src = await figma.getNodeByIdAsync(M[key]);
    const k = src.clone(); row.appendChild(k); k.rescale(CW / src.width);
    k.x = 40 + i * STEP; k.y = 100; k.name = key + " · " + cap;
    k.strokes = [solid("#E3E5E8")]; k.strokeWeight = 1;
    const c = T(row, key + "  " + cap, 15, INK, R, { w: CW }); c.x = k.x; c.y = 100 + CH + 14;
    if (i < steps.length - 1) {
      const x0 = k.x + CW + 16, x1 = 40 + (i + 1) * STEP - 16, y = 100 + CH / 2;
      const v = figma.createVector(); v.name = "箭头";
      row.appendChild(v);
      await v.setVectorNetworkAsync({
        vertices: [{ x: 0, y: 0, strokeCap: "NONE" }, { x: x1 - x0, y: 0, strokeCap: "ARROW_EQUILATERAL" }],
        segments: [{ start: 0, end: 1 }], regions: [],
      });
      v.strokes = [solid("#0064D4")]; v.strokeWeight = 2.5; v.x = x0; v.y = y;
      const lab = T(row, triggers[i], 13, "#0064D4", MD, { w: x1 - x0, align: "CENTER" }); lab.x = x0; lab.y = y - 44;
    }
  }
  out.push(row.id);
}
return { page: p3.id, rows: out };
