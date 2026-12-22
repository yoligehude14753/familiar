// 干什么：A6 各构件卡摘要改为最多 2 行（maxLines 回读为 1 时改用固定 2 行高 + ENDING 截断）
// 怎么跑：整段作为 use_figma code 执行（幂等）
// 需要：A6 产物 61:201
const p2 = await figma.getNodeByIdAsync("1:3"); await figma.setCurrentPageAsync(p2);
const A6 = await figma.getNodeByIdAsync("61:201");
const res = [];
for (const c of A6.children.filter(n => n.name.startsWith("构件卡 · "))) {
  const t = c.children.filter(n => n.type === "TEXT")[1];
  await figma.loadFontAsync(t.fontName);
  t.textTruncation = "DISABLED"; t.maxLines = null;
  t.textAutoResize = "HEIGHT";
  t.textTruncation = "ENDING"; t.maxLines = 2;
  let mode = "maxLines";
  if (t.maxLines !== 2) { // 回退：固定两行高度
    const lh = t.lineHeight.unit === "PERCENT" ? t.fontSize * t.lineHeight.value / 100 : t.lineHeight.value;
    t.textAutoResize = "NONE"; t.resize(t.width, Math.ceil(lh * 2)); t.textTruncation = "ENDING"; mode = "fixed";
  }
  res.push({ s: t.characters.slice(0, 10), h: Math.round(t.height), ml: t.maxLines, mode });
}
return res;
