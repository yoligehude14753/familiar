// 干什么：重建 `A5 目标 + 定时任务`（61:159），照 android/screenshots/v2/23-goals-tree.png
// 怎么跑：sh build.sh a5 生成 out/a5.js，作为 use_figma code 执行
// 需要：lib.js
const { root, barInst, a1 } = await resetScreen("61:159");
const headerCount = cloneHeader(root, a1);
pageTitle(root, "目标");
const list = content(root, 170);
const G = "#138A45", O = "#B05E00", RD = "#C01F37";
const chev = d => `<svg width="16" height="16" viewBox="0 0 16 16" xmlns="http://www.w3.org/2000/svg"><path d="${d}" stroke="#6B6E73" stroke-width="1.6" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const UP = "M4 10 L8 6 L12 10", DOWN = "M4 6 L8 10 L12 6";

function head(parent, color, title, chips, open, size = 17) {
  const h = AL(parent, "标题行", "HORIZONTAL", { gap: 10, cross: "CENTER" }); fillW(h);
  dot(h, color);
  const t = T(h, title, size, INK, MD); t.layoutGrow = 1;
  for (const [s, bg, fg] of chips) chip(h, s, bg, fg);
  svg(h, chev(open ? UP : DOWN), "展开");
  return h;
}
function indented(parent, w, pct, color) {
  const r = AL(parent, "进度", "HORIZONTAL", { pad: [0, 0, 0, 20] }); fillW(r);
  bar(r, w, pct, solid(color), 6);
  return r;
}

// 卡 1
const c1 = card(list, "目标卡 · 做出个人 AI 助理", { gap: 8 });
head(c1, G, "做出个人 AI 助理", [["进展顺利", "#DDF5E5", G]], true);
indented(c1, 336, 0.62, G);
const body = AL(c1, "详情", "VERTICAL", { gap: 6, pad: [4, 0, 0, 20] }); fillW(body);
T(body, "复刻 Muse 的单用户版本", 15, GREY, R, { fill: true });
T(body, "最新进展", 13, GREY, MD);
for (const [s, d] of [["· Core 冒烟通过", "10月27日 14:53"], ["· Android 登录与聊天可用", "10月26日 14:53"]]) {
  const row = AL(body, s, "HORIZONTAL", { gap: 8, cross: "CENTER" }); fillW(row);
  const t = T(row, s, 13.5, INK, R); t.layoutGrow = 1;
  T(row, d, 12, GREY, MD);
}
const sug = AL(body, "建议", "VERTICAL", { gap: 2, pad: [10, 12, 10, 12], fill: solid("#E5F0FF"), r: 16 }); fillW(sug);
T(sug, "建议", 13.5, "#0064D4", MD);
T(sug, "先跑通 Android 交互细节", 13.5, INK, R, { fill: true });
T(body, "追踪中的任务", 13, GREY, MD);
T(body, "⏱ 每日 AI agent 简报 · 下次 10月29日 09:30", 13.5, INK, R, { fill: true });
// 子目标：左侧竖线
const sub = AL(body, "子目标", "VERTICAL", { gap: 12, pad: [4, 0, 4, 12] }); fillW(sub);
sub.strokes = [solid("#E3E5E8")]; sub.strokeLeftWeight = 2; sub.strokeTopWeight = 0; sub.strokeRightWeight = 0; sub.strokeBottomWeight = 0; sub.strokeAlign = "INSIDE";
for (const [color, title, chips, pct] of [
  [O, "Android 端交互打磨", [["有风险", "#FFF1DA", O]], 0.4],
  [G, "macOS 菜单栏端", [["已暂停", "#F1F2F4", GREY], ["进展顺利", "#DDF5E5", G]], 0.8],
]) {
  const g = AL(sub, "子目标 · " + title, "VERTICAL", { gap: 8 }); fillW(g);
  head(g, color, title, chips, false, 15);
  indented(g, 278, pct, color);
}
// 卡 2
const c2 = card(list, "目标卡 · 每周运动 3 次", { gap: 8 });
head(c2, RD, "每周运动 3 次", [["落后", "#FDE5E7", RD]], true);
indented(c2, 336, 0.3, RD);
// 定时任务
const sec = AL(list, "定时任务标题", "HORIZONTAL", { pad: [14, 0, 2, 6] }); fillW(sec);
T(sec, "定时任务", 22, INK, MD);
const tk = card(list, "定时任务卡 · 每日 AI agent 简报", { gap: 4 });
T(tk, "每日 AI agent 简报", 16, INK, R, { fill: true });
T(tk, "daily@09:00 · 下次 10月29日 09:30", 13.5, GREY, R, { fill: true });
const st = AL(tk, "最近运行", "HORIZONTAL", { gap: 8, cross: "CENTER", pad: [4, 0, 0, 0] });
chip(st, "成功", "#DDF5E5", G);
T(st, "10月25日 15:53", 13, GREY, R);
finish(root, barInst);
return { frame: root.id, headerCount, children: root.children.map(c => c.name + "@" + Math.round(c.y)) };
