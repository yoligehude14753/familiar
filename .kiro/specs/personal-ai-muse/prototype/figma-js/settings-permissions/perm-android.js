// 干什么：`2 Android` 页的区块「settings-permissions」：权限页 默认 / 档位菜单 / 每次都先问我 / 缺授权定位、询问对话框、后台通知（cn 6 帧）+ global 英文 4 帧；行和菜单接原型跳转
// 怎么跑：sh run.sh android（幂等：同名区块原地清空重建，位置不动）
// 需要：lib.js + perm-common.js + perm-screens.js + perm-place.js；说明板只画在 1 macOS 页（两端共用）
const P2 = await figma.getNodeByIdAsync("1:3"); await P2.loadAsync(); await figma.setCurrentPageAsync(P2);
const AW = 412, AH = 915, PADX = 14, GAPX = 120, ROWY = 1600, TOP = 200;
const { s: SEC, fresh } = await section(P2, "settings-permissions");
const tk = TOK.android;
// 设置子页是全屏覆盖页：只有系统状态栏和手势条
async function androidFrame(name) {
  const f = figma.createFrame(); f.name = PFX + "android/" + name; f.resize(AW, AH); f.fills = [solid(tk.page)]; f.clipsContent = true; SEC.appendChild(f);
  const sb = figma.createFrame(); sb.name = "系统状态栏"; sb.resize(AW, 36); sb.fills = []; f.appendChild(sb); sb.x = 0; sb.y = 0;
  const tm = await tx(sb, "9:41", "type-caption", tk.text, { name: "时间" }); tm.x = 24; tm.y = 10;
  const col = AL(f, "内容栏", "VERTICAL", { gap: 8 });
  col.counterAxisSizingMode = "FIXED"; col.resize(AW - 2 * PADX, 10); col.primaryAxisSizingMode = "AUTO"; col.x = PADX; col.y = 44;
  return { f, col };
}
function finishFrame(f, col) {
  const h = col ? Math.max(AH, Math.round(col.y + col.height + 32)) : AH; if (h > AH) f.resize(AW, h);
  const hb = figma.createRectangle(); hb.name = "手势条"; hb.resize(120, 4); hb.cornerRadius = 2; hb.fills = [solid(tk.text[0], 0.85)]; f.appendChild(hb);
  hb.x = Math.round((AW - 120) / 2); hb.y = f.height - 12;
}
// 应用内询问对话框（每次询问档、App 在前台）：标题 + 四个文字按钮竖排，居左
async function askDialog(f, L) {
  scrim(f, tk);
  const P = L.android, d = AL(f, "询问对话框", "VERTICAL", { gap: 0, pad: [24, 24, 12, 24], fill: solid(tk.card), r: 28 });
  d.counterAxisSizingMode = "FIXED"; d.resize(AW - 64, 10); d.primaryAxisSizingMode = "AUTO";
  await tx(d, P.askContacts, "type-card-title", tk.text, { fill: true, name: "标题" });
  const g = AL(d, "间距", "VERTICAL", { pad: [8, 0, 0, 0] }); fillW(g);
  for (const [s, acc] of [[L.allowOnce, true], [L.deny, false], [MODES[L.lang].allow, true], [MODES[L.lang].deny, false]]) {
    const b = AL(d, "按钮 / " + s, "HORIZONTAL", { pad: [12, 0, 12, 0] }); fillW(b);
    await tx(b, s, "type-body", acc ? [tk.accent, 1] : tk.text, { name: "按钮文字" });
  }
  d.x = 32; d.y = Math.round((AH - d.height) / 2);
}
// 后台：通知栏里的两条（询问 + 缺权限）
async function shade(f, L) {
  f.fills = [solid("#2B2F36")];
  const P = L.android, col = AL(f, "通知列表", "VERTICAL", { gap: 10 });
  col.counterAxisSizingMode = "FIXED"; col.resize(AW - 24, 10); col.primaryAxisSizingMode = "AUTO"; col.x = 12; col.y = 64;
  async function note(title, body, acts) {
    const n = AL(col, "通知 / " + title, "VERTICAL", { gap: 4, pad: [14, 16, 12, 16], fill: solid("#FFFFFF"), r: 22 }); fillW(n);
    const top = AL(n, "来源", "HORIZONTAL", { gap: 6, cross: "CENTER" });
    const i = box(top, "图标", 18, 18, grad(), 9); ic(i, "shield", 12, "#FFFFFF");
    await tx(top, P.app + " · 9:41", "type-caption", tk.text3, { name: "来源" });
    await tx(n, title, "type-card-title", tk.text, { fill: true, name: "标题" });
    await tx(n, body, "type-caption", tk.text2, { fill: true, name: "正文" });
    if (acts) { const a = AL(n, "动作", "HORIZONTAL", { gap: 24, pad: [8, 0, 0, 0] }); for (const s of acts) await tx(a, s, "type-body", [tk.accent, 1], { name: "动作 / " + s }); }
    return n;
  }
  const n1 = await note(P.askContacts, P.askNote, [L.deny, L.allowOnce]);
  const n2 = await note(P.permNeeded, P.permNeededBody, null);
  return { n1, n2 };
}
const DEF = { modes: { contacts: "allow", calendar: "ask" }, sys: { notifications: "granted", location: "approx", calendar: "granted", contacts: "granted", background: "granted", autostart: "unknown" } };
const NEED = { modes: { contacts: "allow", calendar: "allow" }, sys: { notifications: "denied", location: "not_determined", calendar: "granted", contacts: "denied", background: "denied", autostart: "unknown" }, hl: "contacts" };
// [行, 列, 语言, 状态, 菜单锚点, 特殊, 标题, 备注]
const SCREENS = [
  [0, 0, "zh", DEF, null, null, "默认", "设置 > 权限；原「后台」卡片并入系统授权（后台运行、自启动）"],
  [0, 1, "zh", DEF, "contacts", null, "档位菜单", "DropdownMenu 三项，当前项打勾，改了立即生效"],
  [0, 2, "zh", { ...DEF, alwaysAsk: true }, "contacts", null, "每次都先问我 · 开", "开关开着：始终允许的行按实际生效显示成每次询问，菜单里始终允许置灰"],
  [0, 3, "zh", NEED, null, null, "缺授权 · 从通知进来", "点「Puse 需要通讯录权限」通知进来：定位到通讯录行高亮 2.5 秒并弹系统授权框"],
  [0, 4, "zh", DEF, null, "ask", "询问对话框（前台）", "每次询问档、App 在前台；选「始终…」同步改行的档位；120 秒没答按拒绝"],
  [0, 5, "zh", null, null, "shade", "后台通知", "上：每次询问档 App 在后台；下：后台命令缺系统权限，点了进上面的缺授权页"],
  [1, 0, "en", DEF, null, null, "Puse Global · Permissions", ""],
  [1, 1, "en", { ...DEF, alwaysAsk: true }, "contacts", null, "Puse Global · Always ask first on", ""],
  [1, 2, "en", NEED, null, null, "Puse Global · Needs access", ""],
  [1, 3, "en", DEF, null, "ask", "Puse Global · Ask dialog", ""],
];
const F = {};
for (const [r, c, lang, st, anchor, sp, title, note] of SCREENS) {
  const L = PC[lang], { f, col } = await androidFrame((lang === "en" ? "en/" : "") + title);
  let ROWS = {}, extra = null;
  if (sp === "shade") { col.remove(); extra = await shade(f, L); finishFrame(f, null); }
  else {
    ROWS = await permPage(col, L, "android", st); finishFrame(f, col);
    if (anchor) await menu(f, ROWS["act:" + anchor], L, st.alwaysAsk && st.modes[anchor] === "allow" ? "ask" : st.modes[anchor], tk, st.alwaysAsk ? "allow" : null);
    if (sp === "ask") await askDialog(f, L);
  }
  const x = 80 + c * (AW + GAPX), y = TOP + r * ROWY; f.x = x; f.y = y;
  label(SEC, "Android · " + title, note, x, y, AW);
  F[lang + ":" + title] = { f, ROWS, extra };
}
const g = k => F[k] && F[k].f;
await link(F["zh:默认"].ROWS["act:contacts"], g("zh:档位菜单"), "档位 → 菜单");
await link(g("zh:档位菜单").findOne(n => n.name === "菜单项 / 每次询问"), g("zh:默认"), "菜单项 → 默认");
await link(F["zh:默认"].ROWS.toggle, g("zh:每次都先问我 · 开"), "开关 → 开");
await link(F["zh:后台通知"].extra.n2, g("zh:缺授权 · 从通知进来"), "缺权限通知 → 权限页定位");
await link(F["zh:后台通知"].extra.n1, g("zh:询问对话框（前台）"), "询问通知正文 → 对话框");
const pos = fit(SEC, P2);
return { page: "2 Android", section: SEC.id, type: SEC.type, fresh, pos, frames: Object.fromEntries(Object.entries(F).map(([k, v]) => [k, v.f.id])), links: LINKS };
