// 干什么：app-lock 原型（规格 specs/app-lock.md §3.2–§3.8、§3.14，照 Muse settings-re/muse-android.md §7）：`2 Android` 412×915、`1 macOS` 1440×900 各一组 应用锁页（关 / 开）、锁屏（默认 / 尝试次数过多 / Android 设备没有锁屏密码）、macOS 无登录密码对话框，中英各一套；名字前缀 "app-lock/"
// 怎么跑：python3 figma-proto.py app-lock shots（拼 lib.js + 本文件，注入统一图标集后直接调 figma MCP；幂等：先删两页上 "app-lock/" 开头的顶层节点再建）
// 需要：lib.js；本地 text styles type-*；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取底色。锁屏图标为示意圆
const PFX = "app-lock/";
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
// 图标：统一图标集（design/icons/svg，描边 1.5），PI() 由 figma-proto.py 注入；尺寸只用 16 / 20 / 24
const ic = (parent, k, size = 24, color = SEC) => PI(parent, k, size, color);
// 文案（规格 §4，照 Muse settings-re/muse-android.md §7）
const L = {
  zh: {
    back: "返回", title: "应用锁", swA: "要求使用生物特征", swM: "要求使用触控 ID",
    descA: "你需要使用面容或指纹来打开 Puse 应用。", descM: "你需要使用触控 ID 或 Mac 登录密码来打开 Puse 应用。",
    auto: "锁定", opts: ["立即", "1 分钟后", "5 分钟后", "15 分钟后"],
    locked: "应用已锁定", hint: "解锁即可继续使用 Puse。", noPin: "设置设备 PIN 码、图案或密码，以使用生物特征数据解锁。", openSet: "打开设置",
    tooMany: "尝试次数过多，请稍后再试。", unlock: "解锁",
    macT: "这台 Mac 没有设置登录密码", macB: "应用锁要用触控 ID 或 Mac 登录密码验证。设置登录密码后再开启。", gotIt: "知道了",
  },
  en: {
    back: "Back", title: "App lock", swA: "Require biometrics", swM: "Require Touch ID",
    descA: "You'll need to use your face or fingerprint to open Puse.", descM: "You'll need to use Touch ID or your Mac login password to open Puse.",
    auto: "Lock", opts: ["Immediately", "After 1 minute", "After 5 minutes", "After 15 minutes"],
    locked: "App Locked", hint: "Unlock to continue using Puse.", noPin: "Set a device PIN, pattern or password to unlock with biometrics.", openSet: "Open settings",
    tooMany: "Too many attempts. Try again later.", unlock: "Unlock",
    macT: "This Mac doesn't have a login password", macB: "App lock uses Touch ID or your Mac login password. Set a login password, then turn it on.", gotIt: "OK",
  },
};
function rule(parent) { const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid(LINE)]; parent.appendChild(d); fillW(d); return d; }
function group(parent, name) { return fillW(AL(parent, "分组 · " + name, "VERTICAL", { fill: solid("#FFFFFF"), r: 18, stroke: "#E3E5E8" })); }
function toggle(parent, on) {
  const tr = box(parent, on ? "开关 · 开" : "开关 · 关", 52, 32, solid(on ? BLUE : "#E6E7EA"), 16);
  tr.primaryAxisAlignItems = on ? "MAX" : "MIN"; tr.paddingLeft = 4; tr.paddingRight = 4;
  if (!on) { tr.strokes = [solid("#D5D7DB")]; tr.strokeWeight = 1; }
  box(tr, "滑块", on ? 24 : 16, on ? 24 : 16, solid(on ? "#FFFFFF" : TER), 12);
  return tr;
}
async function pageBody(sc, t, and, on) {
  const g = group(sc, t.title);
  const sw = and ? t.swA : t.swM;
  const r = AL(g, "行 · " + sw, "HORIZONTAL", { gap: 14, pad: [12, 16, 12, 16], cross: "CENTER" }); fillW(r);
  const lb = await TS(r, sw, "type-body", INK, { fill: true }); lb.layoutSizingHorizontal = "FILL";
  toggle(r, on);
  const d = AL(sc, "说明", "HORIZONTAL", { pad: [0, 16, 0, 16] }); fillW(d);
  (await TS(d, and ? t.descA : t.descM, "type-caption", SEC, { fill: true })).layoutSizingHorizontal = "FILL";
  if (!on) return;
  const h = AL(sc, "分区 · " + t.auto, "HORIZONTAL", { pad: [8, 4, 0, 4] }); fillW(h); await TS(h, t.auto, "type-section", INK);
  const og = group(sc, t.auto);
  for (let i = 0; i < 4; i++) {
    if (i) rule(og);
    const o = AL(og, "单选 · " + t.opts[i], "HORIZONTAL", { gap: 14, pad: [16, 16, 16, 16], cross: "CENTER" }); fillW(o);
    (await TS(o, t.opts[i], "type-body", INK, { fill: true })).layoutSizingHorizontal = "FILL";
    if (i === 3) ic(o, "check", 20, BLUE); // 默认 15 分钟（Muse AppLockTimeout）
  }
}
// 锁屏：居中限宽内容栏，栏内居左；Logo 用 Puse App 图标示意（代替 Muse hatch_logo）
async function lockBody(f, t, and, hint, btn) {
  const col = AL(f, "锁屏", "VERTICAL", { cross: "CENTER", pad: [96, 24, 0, 24] }); fillW(col); col.layoutSizingVertical = "FILL";
  const c = AL(col, "内容（居左）", "VERTICAL", {}); c.counterAxisSizingMode = "FIXED"; c.resize(and ? 364 : 760, 10); c.primaryAxisSizingMode = "AUTO";
  box(c, "Puse 图标（示意）", 64, 64, solid("#E9E2D6"), 32);
  const sp0 = box(c, "间距", 10, 24, null, 0); sp0.fills = [];
  await TS(c, t.locked, "type-page-title", INK);
  const sp1 = box(c, "间距", 10, 8, null, 0); sp1.fills = [];
  const h = await TS(c, hint, "type-caption", SEC, { fill: true }); h.layoutSizingHorizontal = "FILL";
  const sp = box(c, "间距", 10, 24, null, 0); sp.fills = [];
  const b = AL(c, "主按钮 · " + btn, "HORIZONTAL", { pad: [12, 24, 12, 24], fill: grad(), r: 999, cross: "CENTER" });
  await TS(b, btn, "type-body", "#FFFFFF");
}
async function dialog(f, title, body, btns) {
  f.layoutMode = "NONE";
  const sc = figma.createRectangle(); f.appendChild(sc); sc.name = "遮罩"; sc.resize(f.width, f.height); sc.fills = [solid("#000000", 0.32)];
  const W = Math.min(340, f.width - 48);
  const d = AL(f, "对话框", "VERTICAL", { gap: 12, pad: [24, 24, 16, 24], fill: solid("#FFFFFF"), r: 28 }); d.counterAxisSizingMode = "FIXED"; d.resize(W, 10); d.primaryAxisSizingMode = "AUTO";
  (await TS(d, title, "type-card-title", INK, { fill: true })).layoutSizingHorizontal = "FILL";
  (await TS(d, body, "type-body", SEC, { fill: true })).layoutSizingHorizontal = "FILL";
  const row = AL(d, "按钮", "HORIZONTAL", { gap: 8, align: "MAX", pad: [8, 0, 0, 0] }); fillW(row);
  for (const [s, c] of btns) { const b = AL(row, "按钮 · " + s, "HORIZONTAL", { pad: [10, 12, 10, 12] }); await TS(b, s, "type-body", c); }
  d.x = Math.round((f.width - W) / 2); d.y = Math.round((f.height - d.height) / 2);
}
// [帧名, 类型 page|lock|dialog, 参数]
const S = {
  off: ["应用锁页 · 关", "page", { on: false }], on: ["应用锁页 · 开（含锁定时间）", "page", { on: true }],
  lock: ["锁屏", "lock", { hint: "def" }], tooMany: ["锁屏 · 尝试次数过多", "lock", { hint: "tooMany" }],
  noPin: ["锁屏 · 设备没有锁屏密码", "lock", { hint: "noPin" }], need: ["对话框 · 无登录密码", "dialog", {}],
};
const KA = ["off", "on", "lock", "tooMany", "noPin"], KM = ["off", "on", "lock", "tooMany", "need"];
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
  if (and) { const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "07:42", "type-caption", INK); }
  if (kind === "lock") { // 锁屏盖住整窗（macOS 连侧边栏一起盖）
    if (!and) f.layoutMode = "VERTICAL";
    const hint = v.hint === "tooMany" ? t.tooMany : v.hint === "noPin" ? t.noPin : t.hint;
    await lockBody(f, t, and, hint, v.hint === "noPin" ? t.openSet : t.unlock);
    return f;
  }
  let col = f;
  if (!and) {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name.includes("设置") ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [28, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  }
  const sc = AL(col, and ? "滚动区" : "内容栏 760", "VERTICAL", { gap: 12, pad: [0, padX, 32, padX] });
  if (and) fillW(sc); else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO"; }
  const top = AL(sc, "导航行", "HORIZONTAL", { gap: 8, pad: [6, 2, 0, 2], cross: "CENTER" }); fillW(top);
  const b = box(top, t.back, and ? 46 : 40, and ? 46 : 40, solid("#FFFFFF"), and ? 23 : 20); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, "back", 20, INK);
  const tt = await TS(top, t.title, "type-card-title", INK, { center: true }); tt.layoutSizingHorizontal = "FILL";
  const sp = box(top, "占位", and ? 46 : 40, 10, null, 0); sp.fills = [];
  await pageBody(sc, t, and, kind === "page" ? v.on : false);
  if (kind === "dialog") await dialog(f, t.macT, t.macB, [[t.gotIt, BLUE]]);
  return f;
}
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
// #360 设置原型里与本项重叠的帧：以本项为准，旧帧名后加取代标记
const OLD = "（旧，见 app-lock/）", old = [];
for (const id of ["233:10301"]) { const n = await figma.getNodeByIdAsync(id); if (n) { if (!n.name.endsWith(OLD)) n.name += OLD; old.push(`${n.name} ${n.id}`); } }
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "应用锁 · 各状态（规格 specs/app-lock.md §3.2–§3.8；F42）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const lang of ["zh", "en"]) {
    let x = left, rowH = 0;
    for (const k of and ? KA : KM) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push([f.id, f.name]);
    }
    y += rowH + 200;
  }
}
return { nav: !!navComp, styles: Object.keys(ST).length, old, n: out.length, frames: out };
