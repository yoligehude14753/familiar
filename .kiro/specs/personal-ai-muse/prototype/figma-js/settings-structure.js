// 干什么：settings-structure 原型（规格 specs/settings-structure.md §3–§6、§12）：`2 Android` 412×915、`1 macOS` 1440×900 各一组设置根页与关于页（中英）；名字前缀 "settings-structure/"；旧 M10 / M10b 和 #360 的 R1 / MS1 / D5 帧名后加「（旧，见 settings-structure/）」
// 怎么跑：python3 figma-proto.py settings-structure shots（拼 lib.js + 本文件，注入统一图标集后直接调 figma MCP；幂等：先删两页上 "settings-structure/" 开头的顶层节点再建）
// 需要：lib.js；本地 text styles type-*；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取底色
const PFX = "settings-structure/";
const SEC = "#5B5E62", TER = "#8E9196", LINE = "#EAEAEA", BLUE = "#0860F0";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = o.center ? "CENTER" : "LEFT";
  return t;
}
// 自绘线性图标（24 网格、1.6 描边），不用 Meta 素材
// 图标：统一图标集（design/icons/svg，描边 1.5），PI() 由 figma-proto.py 注入；尺寸只用 16 / 20 / 24；概念名与 web Settings.tsx、Android SettingsScreen.kt 同表
const ic = (parent, k, size = 24, color = SEC) => PI(parent, k, size, color);
// 文案（§11）。账号卡名字为示例数据
const L = {
  zh: {
    settings: "设置", back: "返回", name: "小王", noName: "未设置称呼",
    rows: [[["grid4", "连接器"], ["hand", "权限"], ["device-glasses", "设备"]],
      [["bell", "通知"], ["brush", "外观"], ["house-keyhole", "应用锁"], ["phone-badge", "设为默认助手", "and"]],
      [["memory", "记忆"], ["tool", "技能"]],
      [["lock", "数据控制"], ["info", "报告问题"], ["info", "关于", "about"]]],
    ready: "新版本已就绪", about: "关于", version: "版本 0.1.0 (434099)",
    st: { idle: "检查更新", checking: "正在检查…", latest: "已是最新版本", downloading: "正在下载 0.1.0…", ready: "安装更新（0.1.0）", failed: "检查失败，点按重试" },
    dev: "开发者选项", devOff: "关闭开发者选项",
  },
  en: {
    settings: "Settings", back: "Back", name: "Sam", noName: "No name yet",
    rows: [[["grid4", "Connectors"], ["hand", "Permissions"], ["device-glasses", "Devices"]],
      [["bell", "Notifications"], ["brush", "Appearance"], ["house-keyhole", "App lock"], ["phone-badge", "Set as default assistant", "and"]],
      [["memory", "Memory"], ["tool", "Skills"]],
      [["lock", "Data controls"], ["info", "Report an issue"], ["info", "About", "about"]]],
    ready: "Update ready", about: "About", version: "Version 0.1.0 (434099)",
    st: { idle: "Check for updates", checking: "Checking…", latest: "You're up to date", downloading: "Downloading 0.1.0…", ready: "Install update (0.1.0)", failed: "Couldn't check. Tap to retry." },
    dev: "Developer options", devOff: "Turn off developer options",
  },
};
function rule(parent) { const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid(LINE)]; parent.appendChild(d); fillW(d); return d; }
function group(parent, name) { return fillW(AL(parent, "分组 · " + name, "VERTICAL", { fill: solid("#FFFFFF"), r: 18, stroke: "#E3E5E8" })); }
async function navRow(parent, icon, label, o = {}) {
  const r = AL(parent, "行 · " + label, "HORIZONTAL", { gap: 14, pad: [16, 16, 16, 16], cross: "CENTER" }); fillW(r);
  if (icon) ic(r, icon, 24, SEC);
  const t = await TS(r, label, "type-body", INK, { fill: true }); t.layoutSizingHorizontal = "FILL";
  if (o.ready) { const d = AL(r, "新版本已就绪", "HORIZONTAL", { gap: 6, cross: "CENTER" }); dot(d, BLUE, 7); await TS(d, o.ready, "type-caption", BLUE); }
  ic(r, "chev", 20, TER);
  return r;
}
async function valueRow(parent, label, value, accent) {
  const r = AL(parent, "行 · " + label, "HORIZONTAL", { gap: 14, pad: [16, 16, 16, 16], cross: "CENTER" }); fillW(r);
  const t = await TS(r, label, "type-body", INK, { fill: true }); t.layoutSizingHorizontal = "FILL";
  await TS(r, value, "type-body", accent ? BLUE : SEC);
  return r;
}
async function rootBody(sc, t, and, v) {
  const acc = group(sc, "账号卡");
  const ar = AL(acc, "账号", "HORIZONTAL", { gap: 14, pad: [12, 16, 12, 16], cross: "CENTER" }); fillW(ar);
  const av = box(ar, "头像", 48, 48, solid("#ECEDEF"), 24);
  if (v.noName) ic(av, "info", 24, SEC); else await TS(av, [...t.name][0], "type-card-title", SEC, { center: true });
  await TS(ar, v.noName ? t.noName : t.name, "type-card-title", INK);
  for (const g of t.rows) {
    const rows = g.filter(r => and || r[2] !== "and");
    const gp = group(sc, rows[0][1]);
    for (let i = 0; i < rows.length; i++) { if (i) rule(gp); await navRow(gp, rows[i][0], rows[i][1], { ready: rows[i][2] === "about" && v.ready ? t.ready : null }); }
  }
}
async function aboutBody(sc, t, and, v) {
  const g = group(sc, t.about);
  // 一行「版本 x (build)」+ 右侧文字按钮（照 Muse 桌面 About，muse-desktop.md §2）
  await valueRow(g, t.version, t.st[v.st], ["idle", "latest", "ready", "failed"].includes(v.st));
  if (v.dev) { const d = group(sc, t.dev); await navRow(d, "tool", t.dev); }
}
// [帧名, 类型 root|about, 参数]
const S = {
  root: ["设置根页", "root", {}], rootReady: ["设置根页 · 新版本已就绪", "root", { ready: true }], rootNoName: ["设置根页 · 未设置称呼", "root", { noName: true }],
  idle: ["关于 · 空闲", "about", { st: "idle" }], checking: ["关于 · 正在检查", "about", { st: "checking" }], latest: ["关于 · 已是最新", "about", { st: "latest" }],
  downloading: ["关于 · 正在下载", "about", { st: "downloading" }], ready: ["关于 · 新版本已就绪", "about", { st: "ready" }], failed: ["关于 · 检查失败", "about", { st: "failed" }],
  dev: ["关于 · 开发者选项已打开", "about", { st: "latest", dev: true }],
};
const ZH = ["root", "rootReady", "rootNoName", "idle", "checking", "latest", "downloading", "ready", "failed", "dev"];
const EN = ["root", "rootReady", "idle", "latest", "ready"];
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const navComp = await figma.getNodeByIdAsync("121:274");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
async function screen(and, lang, k) {
  const [label, kind, v] = S[k], t = L[lang];
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900, padX = and ? 12 : 0;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${label}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f;
  if (and) {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "07:42", "type-caption", INK);
  } else {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name.includes("设置") ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [28, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  }
  const sc = AL(col, and ? "滚动区" : "内容栏 760", "VERTICAL", { gap: 16, pad: [0, padX, 32, padX] });
  if (and) fillW(sc); else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO"; }
  // 页头：根页 = 圆形返回（仅 Android）+ 下方居左大标题；子页 = 圆形返回 + 居中标题（§3，同连接器页）
  const backBtn = p => { const b = box(p, t.back, and ? 46 : 40, and ? 46 : 40, solid("#FFFFFF"), and ? 23 : 20); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, "back", 20, INK); return b; };
  if (kind === "root") {
    if (and) { const top = AL(sc, "导航行", "HORIZONTAL", { pad: [6, 2, 0, 2] }); fillW(top); backBtn(top); }
    const h = AL(sc, "页面标题", "HORIZONTAL", { pad: [4, 4, 0, 4] }); fillW(h); await TS(h, t.settings, "type-page-title", INK);
    await rootBody(sc, t, and, v);
    // 根页行多（第三组 数据控制 / 报告问题 / 关于），帧高按内容加长，免得「关于」和就绪标记被裁掉
    const need = and ? f.children.reduce((a, c) => a + c.height, 0) : sc.height + 56;
    if (need > H) f.resize(W, Math.ceil(need));
  } else {
    const top = AL(sc, "导航行", "HORIZONTAL", { gap: 8, pad: [6, 2, 0, 2], cross: "CENTER" }); fillW(top);
    backBtn(top);
    const tt = await TS(top, t.about, "type-card-title", INK, { center: true }); tt.layoutSizingHorizontal = "FILL";
    const sp = box(top, "占位", and ? 46 : 40, 10, null, 0); sp.fills = [];
    await aboutBody(sc, t, and, v);
  }
  return f;
}
// 幂等：删两页上本项的顶层节点；旧帧标注已取代：M10 / M10b（10-29 设置），#360 设置原型里与本项重叠的设置根页 R1、桌面根页 MS1、关于 D5
// （以本项为准：行清单按 §0' + F55 与产品 Settings.tsx / SettingsScreen.kt 一致，云主机、模型、声音和虚拟形象 ready=false 不画）
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const OLD = "（旧，见 settings-structure/）", old = [];
for (const id of ["37:2", "38:2", "243:3222", "233:10409", "233:11151"]) { const n = await figma.getNodeByIdAsync(id); if (n) { if (!n.name.endsWith(OLD)) n.name += OLD; old.push(`${n.name} ${n.id}`); } }
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "设置页结构与关于 · 各状态（规格 specs/settings-structure.md §3–§6；F34 F42）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [lang, keys] of [["zh", ZH], ["en", EN]]) {
    let x = left, rowH = 0;
    for (const k of keys) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push([f.id, f.name]);
    }
    y += rowH + 200;
  }
}
return { nav: !!navComp, styles: Object.keys(ST).length, old, n: out.length, frames: out };
