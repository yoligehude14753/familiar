// 干什么：重建 `A6 产物`（61:201），照 android/screenshots/v2/30-artifacts-grid.png
// 怎么跑：sh build.sh a6 生成 out/a6.js，作为 use_figma code 执行
// 需要：lib.js
const { root, barInst, a1 } = await resetScreen("61:201");
const headerCount = cloneHeader(root, a1);
pageTitle(root, "产物");
const listIcon = svg(root, `<svg width="24" height="24" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><rect x="3" y="4" width="18" height="16" rx="1.5" fill="#111112"/><path d="M3 9.5H21M3 14.5H21M8 4V20" stroke="#FFFFFF" stroke-width="1.4"/></svg>`, "列表视图");
listIcon.x = 362; listIcon.y = 106;

const search = AL(root, "搜索", "HORIZONTAL", { gap: 10, pad: [0, 16, 0, 16], fill: solid("#F0F1F3"), r: 22, cross: "CENTER" });
search.primaryAxisSizingMode = "FIXED"; search.counterAxisSizingMode = "FIXED"; search.resize(384, 42);
search.x = 14; search.y = 172;
svg(search, `<svg width="18" height="18" viewBox="0 0 18 18" xmlns="http://www.w3.org/2000/svg"><circle cx="7.5" cy="7.5" r="5" stroke="#6B6E73" stroke-width="1.8" fill="none"/><path d="M11.5 11.5L16 16" stroke="#6B6E73" stroke-width="1.8" stroke-linecap="round"/></svg>`, "放大镜");
T(search, "搜索标题、类型、内容", 15, "#8A8F98", R);

const DOC = `<svg width="16" height="16" viewBox="0 0 16 16" xmlns="http://www.w3.org/2000/svg"><path d="M4 1.5H9.5L13 5V14.5H4Z" fill="#0064D4"/><path d="M6 8H11M6 10.5H11" stroke="#FFFFFF" stroke-width="1.2"/></svg>`;
const items = [
  ["文档", "Claude Duet 核验笔记", "两家来源对开放范围说法不一…", "10月28日 13:53"],
  ["简报", "每日 AI agent 简报 · 10/27", "今天 3 条：Duet 候补、Pixel 后台限制、开源框架 1.0", "10月27日 14:53"],
  ["JSON", "Android 冒烟测试结果", "{\"passed\": 19}", "10月26日 14:53"],
  ["网页", "周报草稿", "本周进展与下周计划", "10月25日 14:53"],
];
items.forEach(([type, title, sum, date], i) => {
  const c = AL(root, "构件卡 · " + title, "VERTICAL", { gap: 6, pad: [12, 12, 12, 12], fill: solid("#FFFFFF"), r: 20 });
  c.primaryAxisSizingMode = "FIXED"; c.counterAxisSizingMode = "FIXED"; c.resize(189, 170);
  c.x = 12 + (i % 2) * 199; c.y = 230 + Math.floor(i / 2) * 181;
  const h = AL(c, "类型", "HORIZONTAL", { gap: 6, cross: "CENTER" }); fillW(h);
  const ic = box(h, "图标底", 28, 28, solid("#E5F0FF"), 14); svg(ic, DOC, "文档图标");
  T(h, type, 12, GREY, R);
  T(c, title, 13, INK, MD, { fill: true, lh: 130, maxLines: 2 });
  T(c, sum, 11.5, GREY, R, { fill: true, lh: 135, maxLines: 2 });
  spacer(c, "V");
  T(c, date, 11.5, GREY, MD);
});
finish(root, barInst);
return { frame: root.id, headerCount, children: root.children.map(c => c.name + "@" + Math.round(c.y)) };
