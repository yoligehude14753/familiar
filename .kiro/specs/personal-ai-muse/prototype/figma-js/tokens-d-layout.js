// 干什么：第 0 页 `D 组件` 重排：每个组件放进灰底卡格（组件 + 来源标签），按分组成行，不重叠
// 怎么跑：sh build.sh tokens-d-layout 生成 out/tokens-d-layout.js，作为 use_figma code 执行（幂等：每次把组件取出后重建分组与卡格）
// 需要：第 0 页已有 `D 组件` Frame 与其中的组件；lib.js 的字体/颜色/AL 辅助
const p0 = figma.root.children.find(p => p.name.startsWith("0 "));
await figma.setCurrentPageAsync(p0);
const D = p0.children.find(n => n.name === "D 组件");
const GROUPS = [
  ["导航与输入", [["导航 / 侧边栏 · 桌面", "M1–M12 左侧常驻侧栏"], ["聊天 / 顶部标题", "M1"], ["输入框", "M1"], ["斜杠菜单", "M1b"]]],
  ["聊天消息", [["气泡 / 用户", "M1"], ["气泡 / agent", "M1"], ["工具卡", "M1"], ["链接卡", "M1"]]],
  ["审批与任务", [["审批卡", "M2"], ["审批 / 更多决策菜单", "M2"], ["浏览器任务卡", "M3"]]],
  ["动态与点子", [["动态单元卡", "M4"], ["动态指令弹窗", "M5"], ["点子卡", "M6"]]],
  ["目标与定时任务", [["目标行", "M7 / M8 · 状态=正常推进|有风险|落后"], ["定时任务表行", "M7"], ["运行记录弹窗", "M7b"]]],
  ["产物与状态", [["构件卡", "M9"], ["连接状态条", "M12"], ["登录卡", "M11"]]],
  ["Android", [["Android / 顶部栏", "A1 聊天"], ["Android / 输入框", "A1 聊天"], ["底栏 / 5 tab", "2 Android · 主组件在该页"], ["导航 / 抽屉 · Android", "A1b · 左上菜单打开"]]],
];
// 收集组件（不进入组件内部）
const items = {};
(function walk(n) {
  for (const c of n.children || []) {
    if (c.type === "COMPONENT" || c.type === "COMPONENT_SET" || c.type === "INSTANCE") { if (!items[c.name]) items[c.name] = c; }
    else walk(c);
  }
})(D);
const found = Object.keys(items);
// 先把组件挪到页面上暂存，再清空 D
for (const n of Object.values(items)) { p0.appendChild(n); }
for (const c of [...D.children]) c.remove();
D.layoutMode = "VERTICAL"; D.itemSpacing = 40;
D.paddingTop = 40; D.paddingBottom = 60; D.paddingLeft = 40; D.paddingRight = 40;
D.primaryAxisSizingMode = "AUTO"; D.counterAxisSizingMode = "FIXED"; D.resize(1600, D.height);
D.fills = [solid("#FFFFFF")]; D.cornerRadius = 24; D.clipsContent = false;
T(D, "D 组件", 32, INK, MD, { lh: 120 });
// 把组件尺寸撑到其子孙的实际渲染范围（克隆来的节点常有越界子节点）
function fitNode(c) {
  if (c.type === "COMPONENT_SET") { for (const v of c.children) fitNode(v); }
  if (c.type === "INSTANCE" || !("children" in c) || !c.children.length) return;
  if (c.clipsContent) return; // 已手工定好尺寸并裁切的组件不再自动撑开/收缩
  if (c.layoutMode && c.layoutMode !== "NONE") { c.primaryAxisSizingMode = "AUTO"; c.counterAxisSizingMode = "AUTO"; return; }
  const ob = c.absoluteBoundingBox; let x0 = 0, y0 = 0, x1 = c.width, y1 = c.height;
  for (const d of c.findAll(() => true)) {
    const b = d.absoluteRenderBounds || d.absoluteBoundingBox; if (!b || !d.visible) continue;
    x0 = Math.min(x0, b.x - ob.x); y0 = Math.min(y0, b.y - ob.y);
    x1 = Math.max(x1, b.x - ob.x + b.width); y1 = Math.max(y1, b.y - ob.y + b.height);
  }
  if (x0 < 0 || y0 < 0) for (const k of c.children) { k.x -= x0; k.y -= y0; }
  c.resize(Math.ceil(x1 - x0), Math.ceil(y1 - y0));
}
const missing = [];
const fitted = [];
for (const [g, list] of GROUPS) {
  const sec = AL(D, "组 · " + g, "VERTICAL", { gap: 16 }); fillW(sec);
  T(sec, g, 18, GREY, MD);
  const row = AL(sec, "组件行", "HORIZONTAL", { gap: 32 }); fillW(row);
  row.layoutWrap = "WRAP"; row.counterAxisSpacing = 32;
  for (const [name, src] of list) {
    const n = items[name] || Object.values(items).find(x => x.name.startsWith(name));
    if (!n) { missing.push(name); continue; }
    const cell = AL(row, "格 · " + name, "VERTICAL", { gap: 12, pad: [24, 24, 20, 24], fill: solid("#F3F4F5"), r: 20 });
    const w0 = Math.round(n.width), h0 = Math.round(n.height);
    fitNode(n);
    if (Math.round(n.width) !== w0 || Math.round(n.height) !== h0) fitted.push(`${n.name} ${w0}x${h0}→${Math.round(n.width)}x${Math.round(n.height)}`);
    cell.appendChild(n);
    if (n.layoutPositioning === "ABSOLUTE") n.layoutPositioning = "AUTO"; // 组件参与格内布局，不压标签
    n.x = 24; n.y = 24;
    T(cell, name, 13, INK, MD);
    T(cell, "来源：" + src, 12, GREY, R);
    delete items[n.name];
  }
}
const leftover = Object.keys(items);
for (const n of Object.values(items)) { D.appendChild(n); }
D.x = 80; D.y = 2500;
return { found: found.length, missing, leftover, fitted, height: D.height };
