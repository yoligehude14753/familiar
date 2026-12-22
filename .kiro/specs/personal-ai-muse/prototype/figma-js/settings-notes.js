// 干什么：在设置原型里给「未验证」的画面挂黄色备注（frame 下方），说明缺什么验证；按名字幂等，重跑先删旧备注
// 怎么跑：sh settings-direct.sh settings-notes（会拼 lib.js 等，本脚本只用 figma API）
// 需要：2 Android 页上 H5c/H5d/L7/L8 frame 已存在
const NOTES = [
  ["319:6594", "未验证：阿里云 OAuth 没有执行命令权限，改用 RAM 子用户密钥（只给列实例、执行命令、查结果）。这条链路没有实测。腾讯云 OAuth 是否对第三方开放也没查清（PRD Q7）。两家都保持可选。"],
  ["319:6640", "未验证：腾讯云第三方 OAuth 授权页是否可用没查清（PRD Q7），不可用时改用子用户密钥。"],
  ["326:4888", "未验证：17 个平台的 channel-hub 适配器都没连过真实账号，接入方式照各平台成熟产品。全部保持可选。"],
  ["326:5069", "未验证：Telegram 适配器没连过真实 bot。"],
];
const out = {};
const nf = await Promise.race([figma.loadFontAsync({ family: FAM, style: "Regular" }).then(() => ({ family: FAM, style: "Regular" })), new Promise(r => setTimeout(() => r(R), 3000))]);
for (const [id, text] of NOTES) {
  const f = await figma.getNodeByIdAsync(id);
  if (!f) { out[id] = "missing"; continue; }
  const name = "备注 · 未验证 · " + f.name.split("/").pop();
  for (const old of f.parent.findChildren(n => n.name === name)) old.remove();
  const box = figma.createFrame();
  box.name = name; box.layoutMode = "VERTICAL"; box.paddingTop = box.paddingBottom = 12; box.paddingLeft = box.paddingRight = 14;
  box.cornerRadius = 8; box.fills = [solid("#FFF4C2")]; box.strokes = [solid("#E8C547")]; box.strokeWeight = 1;
  box.resize(f.width, 10); box.primaryAxisSizingMode = "AUTO"; box.counterAxisSizingMode = "FIXED";
  const t = figma.createText(); t.fontName = nf; t.fontSize = 13; t.lineHeight = { value: 19, unit: "PIXELS" };
  t.characters = text; t.fills = [solid("#5C4A00")]; t.textAutoResize = "HEIGHT";
  box.appendChild(t); t.layoutSizingHorizontal = "FILL";
  f.parent.appendChild(box); box.x = f.x; box.y = f.y + f.height + 16;
  out[f.name] = box.id;
}
return { notes: out };
