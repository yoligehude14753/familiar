// 按实现改的注明（10-31 对照 web 实际界面后补）：在帧底部加一行说明；同名说明先删再加，可重跑。
const NOTES = {
  "355:144": "按实现改：Bot 行头像 28、标签跟在名字后；群聊行用成员头像叠放，预览是最后一条正文（不带作者前缀，Core 的 snippet 不带作者）",
  "358:192": "按实现改：没选成员时提示合并成一行「少于 1 个 Bot 时「建群」不可点。输入一个新名字就能新建 Bot。」",
  "358:253": "按实现改：已归档的 Bot 不在下拉里（要先在设置里恢复）",
  "358:305": "按实现改：新建的 Bot 的 chip 带「新」字；点「建群」时输入框里有草稿就作为第一条一起发出",
  "360:228": "按实现改：web 窄屏消息下常驻表情 / 回复 / 复制三个操作（沿用现有聊天页）",
  "360:442": "按实现改：群名下多一行「不填就按成员名字显示」；有头像时可「去掉头像」",
  "368:245": "按实现改：已归档的 Bot 单独一页（这一行进去），列表里不再分区",
  "368:340": "按实现改：模型是输入框（Core 还没有可选模型列表），留空 = 同主 Bot；多一行「打开单聊」；保存在页头右边，有改动才可点",
  "368:390": "按实现改：表单下多一行「头像、模型和工具建好之后再改，不填就和主 Bot 一样。」",
};
const out = [];
for (const [id, s] of Object.entries(NOTES)) {
  const f = await figma.getNodeByIdAsync(id);
  if (!f) { out.push(id + " 不存在"); continue; }
  for (const c of f.children.filter(n => n.name === "按实现改")) c.remove();
  const box = await rect(f, { x: 8, y: f.height - 64, w: f.width - 16, h: 56, r: 8, color: V.fillWarn, name: "按实现改" });
  await text(box, s, { style: "caption", color: V.text, x: 8, y: 6, w: box.width - 16 });
  box.resize(box.width, Math.max(56, box.children[0].height + 12));
  box.y = f.height - box.height - 8;
  out.push(f.name);
}
return out;
