// 「按实现改」注记（Android 逐帧对照后，实现更合理、改 Figma 的几帧）：在帧下方说明文字后追加一行。重跑会先删旧注记。
// 用法：node ~/Documents/channel-hub/prototype/figma/figma-mcp.mjs use_figma <{"codeFile":"android-notes.js"}>；只改「8b Bot 与群聊」页的文字，不动布局。
const page = figma.root.children.find(p => p.name === "8b Bot 与群聊") || figma.root.children.find(p => p.id === "352:29");
await figma.setCurrentPageAsync(page);
await Promise.race([figma.loadFontAsync({ family: "Noto Sans SC", style: "Regular" }), new Promise(r => setTimeout(r, 3000))]);
const NOTES = {
  "D1": "按实现改：群聊行的预览是最近一条消息的正文，不带「作者：」前缀（groups.list 的 snippet 不带作者）。",
  "D2": "按实现改：同 D1，预览不带作者前缀。「合并显示」开关在 设置 › 开发者选项 › 功能模块（多 Bot、群聊两行下面，两者都开着才显示），不在 设置 › Bot。",
  "N2": "按实现改：已归档的 Bot 也列在下拉里（排最后，标「已归档」，照 Grok 的 Hidden Bots）；选中后 chip 标「已归档」，下面一行「「X」已归档。恢复后才能加进群。」+「恢复」，没恢复时「建群」不可点。",
  "I1": "按实现改：Android 群信息是整页，不是底部面板。群头像只有「更换头像」（相册选图，走 /v1/files），有头像时多「去掉头像」；Bot 编辑页才有 emoji / 一个字的输入框。",
  "S1": "按实现改：「合并显示」开关挪到 设置 › 开发者选项 › 功能模块（见 D2），这页不再有。",
  "S2": "按实现改：头像是「上传图片」+ emoji / 一个字输入框，已上传时多「移除图片」。工具做成开关行：「同主 Bot（全部工具）」、文件与命令、浏览器、定时任务，勾了任意一项就是白名单。",
};
const out = [];
for (const [k, s] of Object.entries(NOTES)) {
  const f = page.children.find(n => n.type === "FRAME" && n.name.startsWith(k + " "));
  if (!f) { out.push(k + ": 没找到帧"); continue; }
  for (const old of page.children.filter(n => n.name === "按实现改 " + k)) old.remove();
  const t = figma.createText(); t.fontName = { family: "Noto Sans SC", style: "Regular" }; t.fontSize = 13; t.characters = s;
  t.fills = [{ type: "SOLID", color: { r: 0.85, g: 0.35, b: 0.1 } }]; t.textAlignHorizontal = "LEFT"; t.name = "按实现改 " + k;
  t.textAutoResize = "HEIGHT"; t.resize(412, t.height);
  const below = page.children.filter(n => n.type === "TEXT" && n.x >= f.x - 1 && n.x <= f.x + 1 && n.y > f.y + f.height).sort((a, b) => b.y + b.height - a.y - a.height)[0];
  page.appendChild(t); t.x = f.x; t.y = (below ? below.y + below.height : f.y + f.height) + 8;
  out.push(k + ": " + f.id);
}
return out;
