// W2 补：表格下面和按钮之间留 14px（同其他运行卡）
const f = page.children.find(n => n.name === "W2 运行卡 · 完成");
const c = f.findOne(n => n.name === "运行卡 · 已完成");
for (const b of c.children.filter(n => n.name.startsWith("按钮 · "))) b.y += 16;
c.resize(c.width, c.height + 16);
const bub = f.children.filter(n => n.name.startsWith("气泡")).find(n => n.y > c.y);
if (bub) bub.y += 16;
return { ok: true };
