// 干什么：`1 macOS` 页的区块「settings-permissions」：权限页（含被屏蔽的文件夹） 默认 / 档位菜单 / 缺授权与重开 / 记住的选择为空 / 老版本壳、确认框（运行命令、覆盖文件）中文 7 帧 + 英文 4 帧 + 说明板；行和菜单接原型跳转
// 怎么跑：sh run.sh mac（幂等：同名区块原地清空重建，位置不动）
// 需要：lib.js + perm-common.js + perm-screens.js + perm-place.js；第 0 页组件「导航 / 侧边栏 · 桌面」（找不到就画占位侧栏）
const P1 = await figma.getNodeByIdAsync("1:2"); await P1.loadAsync(); await figma.setCurrentPageAsync(P1);
const MW = 1440, MH = 900, SIDEW = 256, COLW = 760, GAPX = 200, ROWY = 1500, TOP = 200;
const P0 = figma.root.children.find(p => p.name.startsWith("0 ")); await P0.loadAsync();
const SIDE = P0.findOne(n => n.type === "COMPONENT" && n.name === "导航 / 侧边栏 · 桌面");
const SIDE_EN = { "选项卡": "Tabs", "你可以长按来重新排序": "Long-press to reorder", "主要聊天": "Main chat", "动态": "Feed", "点子": "Ideas", "目标": "Goals", "产物": "Artifacts",
  "旁聊": "Side chats", "搜索": "Search", "周末露营装备清单": "Weekend camping checklist", "整理 10 月账单": "Sort out October bills", "比较两款降噪耳机": "Compare two noise-canceling headphones", "给妈妈挑生日礼物": "Pick a birthday gift for Mom" };
const { s: SEC, fresh } = await section(P1, "settings-permissions");
const tk = TOK.mac;
async function macFrame(name, lang) {
  const f = figma.createFrame(); f.name = PFX + "mac/" + name; f.resize(MW, MH); f.fills = [solid(tk.page)]; f.clipsContent = true; SEC.appendChild(f);
  if (SIDE) {
    const s = SIDE.createInstance(); f.appendChild(s); s.x = 0; s.y = 0; s.resize(SIDEW, MH);
    for (const n of s.findAll(n => n.name.startsWith("选项卡 / ") || n.name === "设置按钮")) n.fills = n.name === "设置按钮" ? [solid("#000000", 0.06)] : [];
    if (lang === "en") for (const t of s.findAll(n => n.type === "TEXT")) {
      const v = SIDE_EN[t.characters]; if (!v) continue;
      for (const fn of t.getRangeAllFontNames(0, t.characters.length)) await figma.loadFontAsync(fn);
      t.characters = v;
    }
  } else { const r = figma.createRectangle(); r.name = "侧边栏（占位）"; r.resize(SIDEW, MH); r.fills = [solid("#F2F2F2")]; f.appendChild(r); }
  const col = AL(f, "内容栏", "VERTICAL", { gap: 8 });
  col.counterAxisSizingMode = "FIXED"; col.resize(COLW, 10); col.primaryAxisSizingMode = "AUTO";
  col.x = SIDEW + Math.round((MW - SIDEW - COLW) / 2); col.y = 40;
  return { f, col };
}
// 内容比一屏长时把帧拉长（滚动页，整页展示），侧栏跟着拉
function grow(f, col) { const h = Math.max(MH, Math.round(col.y + col.height + 48)); if (h > MH) { f.resize(MW, h); for (const c of f.children) if (c.name.startsWith("导航") || c.name.startsWith("侧边栏") || c.type === "INSTANCE") try { c.resize(SIDEW, h); } catch (e) {} } }
// 原生确认框（NSAlert sheet，挂在主窗口顶部）：App 图标、标题、正文、四个按钮竖排。系统框文字居中是 macOS 自带样式（例外）
async function alertSheet(f, L, kind) {
  scrim(f, tk);
  const P = L.mac, a = AL(f, "确认框", "VERTICAL", { gap: 10, pad: [20, 20, 16, 20], fill: solid("#F4F4F5"), r: 12, cross: "CENTER" });
  a.counterAxisSizingMode = "FIXED"; a.resize(300, 10); a.primaryAxisSizingMode = "AUTO";
  a.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.3 }, offset: { x: 0, y: 12 }, radius: 40, spread: 0, visible: true, blendMode: "NORMAL" }];
  const ico = box(a, "App 图标", 56, 56, grad(), 14); ic(ico, "shield", 30, "#FFFFFF");
  await tx(a, kind === "run" ? P.askRun : P.askWrite, "type-card-title", tk.text, { fill: true, align: "CENTER", name: "标题" });
  if (kind === "run") {
    const m = await tx(a, P.askRunCmd, "type-caption", tk.text, { fill: true, name: "命令原文（等宽）" });
    const mono = (await figma.listAvailableFontsAsync()).find(x => ["Menlo", "SF Mono", "JetBrains Mono", "Roboto Mono"].includes(x.fontName.family) && x.fontName.style === "Regular");
    if (mono) { await figma.loadFontAsync(mono.fontName); m.fontName = mono.fontName; }
    await tx(a, P.askRunIn, "type-caption", tk.text2, { fill: true, align: "CENTER", name: "目录" });
  } else {
    await tx(a, P.askWritePath + "\n" + P.askWriteNote, "type-caption", tk.text2, { fill: true, align: "CENTER", name: "路径" });
  }
  const bs = AL(a, "按钮", "VERTICAL", { gap: 8, pad: [6, 0, 0, 0] }); fillW(bs);
  for (const [s, primary] of [[L.allowOnce, true], [L.deny, false], [MODES[L.lang].allow, false], [MODES[L.lang].deny, false]]) {
    const b = AL(bs, "按钮 / " + s, "HORIZONTAL", { pad: [5, 12, 5, 12], fill: solid(primary ? tk.accent : "#FFFFFF"), r: 6, align: "CENTER", cross: "CENTER" }); fillW(b);
    if (!primary) { b.strokes = [solid("#000000", 0.12)]; b.strokeWeight = 1; }
    await tx(b, s, "type-body", primary ? ["#FFFFFF", 1] : tk.text, { name: "按钮文字" });
  }
  a.x = Math.round(SIDEW + (MW - SIDEW - 300) / 2); a.y = 28;
  return a;
}
const DEF = { blocked: true, modes: { computer_control: "ask", system_run: "ask", files_read: "allow", files_write: "ask", clipboard_read: "deny" },
  sys: { screen_recording: "granted", full_disk_access: "granted", accessibility: "granted", automation: "granted", notifications: "granted" } };
const NEED = { blocked: true, modes: { computer_control: "allow", system_run: "allow", files_read: "allow", files_write: "ask", clipboard_read: "ask" },
  sys: { screen_recording: "restart", full_disk_access: "denied", accessibility: "not_determined", automation: "restricted", notifications: "denied" } };
// [行, 列, 语言, 状态, 菜单锚点, 弹框, 标题, 备注]
const SCREENS = [
  [0, 0, "zh", DEF, null, null, "默认", "设置 > 权限。行名照 Muse 按能力分；档位、授权状态每次进页和回到前台时重读。被屏蔽的文件夹先于三档判断，命中直接拒绝、不弹确认框"],
  [0, 1, "zh", DEF, "computer_control", null, "档位菜单", "点行右侧的档位展开三项，当前项打勾；改了立即生效，不确认、不提示"],
  [0, 2, "zh", NEED, null, null, "缺授权 / 需重开", "始终允许但缺授权时行下出蓝字「还要开启…」，点了等于点对应系统授权行；屏幕录制刚开要重开 Puse"],
  [0, 3, "zh", { ...DEF, empty: true }, null, null, "记住的选择为空", "审批卡上记下的选择撤销完或从没记过"],
  [1, 0, "zh", { ...DEF, blocked: null, legacy: true, empty: true }, null, null, "老版本 Mac 壳", "壳太旧、读不到本机档位时只提示更新，不画空白行"],
  [1, 1, "zh", DEF, null, "run", "确认框 · 运行命令", "每次询问档：命令原文等宽最多 6 行；选「始终…」会同步改上面那一行；115 秒没答按拒绝"],
  [1, 2, "zh", DEF, null, "write", "确认框 · 覆盖文件", "文件已存在时多一句「会覆盖原文件。」"],
  [2, 0, "en", DEF, null, null, "Puse Global · Permissions", ""],
  [2, 1, "en", DEF, "computer_control", null, "Puse Global · Mode menu", ""],
  [2, 2, "en", NEED, null, null, "Puse Global · Needs access / Reopen", ""],
  [2, 3, "en", DEF, null, "run", "Puse Global · Confirm · Run command", ""],
];
const F = {};
for (const [r, c, lang, st, anchor, dlg, title, note] of SCREENS) {
  const L = PC[lang], { f, col } = await macFrame((lang === "en" ? "en/" : "") + title, lang);
  const ROWS = await permPage(col, L, "mac", st);
  grow(f, col);
  if (anchor) await menu(f, ROWS["act:" + anchor], L, st.modes[anchor], tk, null);
  if (dlg) await alertSheet(f, L, dlg);
  const x = 80 + c * (MW + GAPX), y = TOP + r * ROWY; f.x = x; f.y = y;
  label(SEC, "macOS · " + title, note, x, y, MW);
  F[lang + ":" + title] = { f, ROWS };
}
const g = k => F[k] && F[k].f;
await link(F["zh:默认"].ROWS["act:computer_control"], g("zh:档位菜单"), "档位 → 菜单");
await link(g("zh:档位菜单").findOne(n => n.name === "菜单项 / 始终允许"), g("zh:默认"), "菜单项 → 默认");
await link(F["zh:默认"].ROWS["act:system_run"], g("zh:确认框 · 运行命令"), "（演示）运行命令 → 确认框");
await link(g("zh:确认框 · 运行命令").findOne(n => n.name === "按钮 / 允许一次"), g("zh:默认"), "允许一次 → 默认");
await link(F["en:Puse Global · Permissions"].ROWS["act:computer_control"], g("en:Puse Global · Mode menu"), "en mode → menu");
const B = await board(SEC, "权限 · 说明板", [
  ["系统授权右侧状态（两端同一张表）", ["已开启 / On：灰字 + 右箭头，点了去系统设置方便关掉", "去开启 / Turn on：蓝字；没决定过直接弹系统授权框，被拒过跳到系统设置对应位置",
    "已被限制 / Restricted：灰字，不响应（MDM、家长控制）", "去设置 / Open settings：灰字 + 右箭头（Android 自启动检测不了）", "重新打开 / Reopen：蓝字，重启 Puse；说明下多一行「打开 Puse 后才会生效。」", "大致位置 / Approximate：灰字 + 右箭头（Android 只开了大致位置）"]],
  ["设置首页入口", ["第一组：连接器 → 权限 → 设备；行只有盾牌线性图标、「权限 / Permissions」、右箭头，不显示角标或计数", "普通浏览器打开 web 时不显示这一行（没有本机能力可管）"]],
  ["三档（照 Muse 档案：Ask every time / Always allow / Always deny）", ["中文统一「每次询问 / 始终允许 / 始终拒绝」；Mac 本机三档没有「本次会话」档，Muse 档案里未取证，不加",
    "本机能力默认始终允许（用户定）：Mac 全部能力、Android 除发短信 / 拨打电话 / 回复通知外的各组；这三组代表用户对外发出，默认每次询问；「每次都先问我」打开后都按每次询问。默认帧里的档位只演示各档长相"]],
  ["被屏蔽的文件夹（仅 Mac）", ["照 Muse「Blocked folders」：即使开了完全磁盘访问也不碰；放在本页、文案为自定（Muse 位置未取证）", "「添加文件夹」弹系统选文件夹面板；重复添加或已被上级覆盖时 toast 提示；「移除」后 toast 带 5 秒撤销；列表为空显示「还没有屏蔽的文件夹。」", "按磁盘上的同一个文件夹判断（大小写、firmlink、符号链接不同的写法都拦）；运行命令按原文里能认出的路径拦，截屏不受限，说明文案写明"]],
  ["不出现在界面上", ["命令名、node_id、JSON 参数、开发者路径；授权继承（升级后保住授权）由 PR #25 处理，本页只实时读状态，不弹「升级后请重新授权」"]],
], 80 + 4 * (MW + GAPX), TOP);
label(SEC, "说明板（两端共用）", "", B.x, B.y, 1200);
const pos = fit(SEC, P1);
return { page: "1 macOS", section: SEC.id, type: SEC.type, fresh, pos, sidebar: !!SIDE, frames: Object.fromEntries(Object.entries(F).map(([k, v]) => [k, v.f.id])), board: B.id, links: LINKS };
