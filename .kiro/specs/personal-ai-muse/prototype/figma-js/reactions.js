// 干什么：给 `1 macOS` 页 M Frame 里的按钮加 ON_CLICK → NAVIGATE 原型交互，并把 M11 设为原型起点
// 怎么跑：sh build.sh reactions 生成 out/reactions.js，作为 use_figma code 执行（幂等：每次覆盖同一节点的 reactions）
// 需要：M Frame 节点 ID；lib.js 的页/字体辅助（只用到 figma 对象）
const p1 = await figma.getNodeByIdAsync("1:2");
await figma.setCurrentPageAsync(p1);
const M = { M1: "20:2", M1b: "21:2", M2: "23:2", M3: "22:2", M3b: "27:2", M4: "28:2", M5: "29:2", M6: "30:2", M7: "32:2", M7b: "33:2", M8: "34:2", M9: "35:2", M10: "37:2", M10b: "38:2", M11: "39:2", M12: "40:2" };
const frames = {}; for (const [k, id] of Object.entries(M)) frames[k] = await figma.getNodeByIdAsync(id);
const done = [], skipped = [];
// 文字节点 → 可点击祖先：取第一个宽高都 ≥ 24 且不是画面 Frame 本身的祖先（按钮/导航项容器），没有就用文字自己
function target(t, frame) {
  let n = t;
  while (n.parent && n.parent !== frame) {
    if (n.type !== "TEXT" && n.width >= 24 && n.height >= 24 && n.width <= 600) return n;
    n = n.parent;
  }
  return t;
}
async function link(srcKey, text, dstKey, o = {}) {
  const f = frames[srcKey];
  const hits = f.findAll(n => n.type === "TEXT" && (o.exact === false ? n.characters.includes(text) : n.characters.trim() === text));
  const pick = o.left ? hits.filter(h => h.absoluteBoundingBox.x - f.absoluteBoundingBox.x < 80) : hits;
  if (!pick.length) { skipped.push(`${srcKey} "${text}"`); return; }
  const node = target(pick[0], f);
  await node.setReactionsAsync([{ trigger: { type: "ON_CLICK" }, actions: [{ type: "NODE", destinationId: frames[dstKey].id, navigation: "NAVIGATE", transition: { type: "DISSOLVE", easing: { type: "EASE_OUT" }, duration: 0.2 }, preserveScrollPosition: false }] }]);
  done.push(`${srcKey} "${text}" → ${dstKey}`);
}
await link("M4", "Discuss", "M1");
await link("M4", "讨论", "M1");
// M4 第一张动态卡"讨论"按钮（28:156）按节点 ID 绑定
await (await figma.getNodeByIdAsync("28:156")).setReactionsAsync([{ trigger: { type: "ON_CLICK" }, actions: [{ type: "NODE", destinationId: frames.M1.id, navigation: "NAVIGATE", transition: { type: "DISSOLVE", easing: { type: "EASE_OUT" }, duration: 0.2 }, preserveScrollPosition: false }] }]); done.push("M4 讨论(28:156) → M1");
await link("M4", "编辑动态指令", "M5", { exact: false });
await link("M6", "就这么办", "M3");
await link("M6", "做", "M3");
await link("M3", "浏览器", "M9");
await link("M7", "运行记录", "M7b");
await link("M2", "允许一次", "M1");
await link("M1", "给 Muse 发消息", "M1b");
await link("M11", "登录", "M1");
const NAV = [["聊天", "M1"], ["动态", "M4"], ["点子", "M6"], ["目标", "M7"], ["产物", "M9"], ["设置", "M10"]];
for (const k of Object.keys(M)) { if (k === "M11") continue; for (const [s, d] of NAV) if (k !== d) await link(k, s, d, { left: true }); }
p1.flowStartingPoints = [{ nodeId: frames.M11.id, name: "登录开始" }];
return { count: done.length, done, skipped };
