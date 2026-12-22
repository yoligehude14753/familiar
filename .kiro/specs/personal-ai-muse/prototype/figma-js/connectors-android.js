// 干什么：`2 Android` 页的区块「settings-connectors」：连接器列表 6 态 + 详情 3 态（cn 渠道）、列表 + 详情 2 态（global 渠道）；行和返回钮接原型跳转
// 怎么跑：python3 figma-proto.py connectors-android shots（幂等：同名区块原地清空重建，位置不动）
// 需要：lib.js + connectors-common.js；说明板只画在 1 macOS 页（两端共用）
const P2 = await figma.getNodeByIdAsync("1:3"); await P2.loadAsync(); await figma.setCurrentPageAsync(P2);
const AW = 412, AH = 915, PADX = 14, GAPX = 120, ROWY = 1160, TOP = 200;
const { s: SEC, fresh } = await section(P2, "settings-connectors");
// 设置子页是全屏覆盖页：没有顶部栏和底部 tab，只有系统状态栏和手势条
async function androidFrame(name, lang) {
  const tk = TOK.android;
  const f = figma.createFrame(); f.name = name; f.resize(AW, AH); f.fills = [solid(tk.page)]; f.clipsContent = true; SEC.appendChild(f);
  const sb = figma.createFrame(); sb.name = "系统状态栏"; sb.resize(AW, 36); sb.fills = []; f.appendChild(sb); sb.x = 0; sb.y = 0;
  const tm = await tx(sb, "9:41", "type-caption", tk.text, { name: "时间" }); tm.x = 24; tm.y = 10;
  const st = svg(sb, `<svg xmlns="http://www.w3.org/2000/svg" width="52" height="14" viewBox="0 0 52 14" fill="${tk.text[0]}"><rect x="0" y="9" width="3" height="5" rx="1"/><rect x="5" y="6" width="3" height="8" rx="1"/><rect x="10" y="3" width="3" height="11" rx="1"/><rect x="15" y="0" width="3" height="14" rx="1"/><rect x="26" y="2" width="22" height="10" rx="2.5" fill="none" stroke="${tk.text[0]}" stroke-width="1.4"/><rect x="28.5" y="4.5" width="15" height="5" rx="1"/><rect x="49" y="5" width="2" height="4" rx="1"/></svg>`, "信号与电量");
  st.x = AW - 24 - 52; st.y = 11;
  const col = AL(f, "内容栏", "VERTICAL", { gap: 8 });
  col.counterAxisSizingMode = "FIXED"; col.resize(AW - 2 * PADX, 10); col.primaryAxisSizingMode = "AUTO";
  col.x = PADX; col.y = 44;
  const hb = figma.createRectangle(); hb.name = "手势条"; hb.resize(120, 4); hb.cornerRadius = 2; hb.fills = [solid(tk.text[0], 0.85)]; f.appendChild(hb);
  hb.x = Math.round((AW - 120) / 2); hb.y = AH - 12;
  return { f, col };
}
const F = await screens(SEC, androidFrame, "android", AW, GAPX, ROWY, TOP, "Android");
const pos = fit(SEC, P2);
// #360 设置原型里的 L1 连接器、L2 连接器详情与本项重叠：以本项为准，旧帧名后加取代标记
const OLD = "（旧，见 settings-connectors）", old = [];
for (const id of ["233:1655", "233:1730"]) { const n = await figma.getNodeByIdAsync(id); if (n) { if (!n.name.endsWith(OLD)) n.name += OLD; old.push(`${n.name} ${n.id}`); } }
return { page: "2 Android", section: SEC.id, type: SEC.type, fresh, pos, old, frames: Object.fromEntries(Object.entries(F).map(([k, f]) => [k, f.id])), links: LINKS };
