// 干什么：settings-notify-appearance 原型（规格 specs/settings-notify-appearance.md §3、§4、§6）：`2 Android` 412×915、`1 macOS` 1440×900 各一组「设置 · 通知」「设置 · 外观」，浅色 / 深色，另加通知页“总开关关”“系统已关”（Android 再加“渠道被关”），英文与中文同一组状态；名字前缀 "settings-notify-appearance/"
// 怎么跑：python3 figma-proto.py settings-notify-appearance shots（拼 lib.js + 本文件，注入统一图标集后直接调 figma MCP；幂等：先删两页上本前缀的顶层节点再建）
// 需要：lib.js；本地 text styles type-*；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取浅色底
const PFX = "settings-notify-appearance/";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
// 两套语义色，取自 web/src/styles.css :root / .dark
const PAL = {
  light: { ink: "#111112", sec: "#5B5E62", ter: "#8E9196", card: "#FFFFFF", stroke: ["#E3E5E8", 1], line: ["#EAEAEA", 1], acc: "#0860F0", off: ["#E9EAEB", 1], btn: "#FFFFFF", btnLine: ["#000000", 0.08], side: null, sel: ["#000000", 0.06] },
  dark: { ink: "#FFFFFF", sec: "#C9CDD3", ter: "#8B8F96", card: "#28292B", stroke: ["#FFFFFF", 0.08], line: ["#FFFFFF", 0.12], acc: "#4B93FF", off: ["#FFFFFF", 0.15], btn: "#28292B", btnLine: ["#FFFFFF", 0.12], side: "#343435", sel: ["#FFFFFF", 0.1], bg: "#181819" },
};
let C = PAL.light;
async function TS(parent, s, st, color, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = o.center ? "CENTER" : "LEFT";
  return t;
}
// 图标：统一图标集（design/icons/svg，描边 1.5），PI() 由 figma-proto.py 注入；尺寸只用 16 / 20 / 24
const ic = (parent, k, size, color) => PI(parent, k, size, color);
// 文案（规格 §3.10、§4.8；与 strings_sna.xml / en.ts 一致）
const L = {
  zh: {
    back: "返回", notify: "通知", appearance: "外观",
    allow: "允许通知", allowDesc: "关闭后不再弹出通知，内容照常出现在 Puse 里。", sysOff: "系统设置里关闭了 Puse 的通知", turnOn: "去开启",
    cats: "通知类别", rows: [["主动推送", "Puse 主动找你说的消息；找你说哪些事，在下面的「主动消息」里选"], ["定时任务结果", "定时任务跑完、有结果时"], ["审批请求", "替你对外发消息或付款前，先等你确认"], ["动态更新", "新一期动态准备好时；在这台设备上自己点生成的不提醒"]],
    chOff: "已在系统设置里关闭", bg: "让 Puse 在后台保持运行", device: "只对这台设备生效。",
    proSec: "Puse 什么时候主动找你", pro: "主动消息", proSum: "每天最多 3 条 · 22:00–08:00 安静", proShared: "频率、安静时段和话题，所有设备共用。",
    themes: [["跟随系统", "和这台设备的浅色、深色设置保持一致"], ["浅色"], ["深色"]],
  },
  en: {
    back: "Back", notify: "Notifications", appearance: "Appearance",
    allow: "Allow notifications", allowDesc: "When off, you won't get notifications. Everything still shows up in Puse.", sysOff: "Notifications for Puse are off in system settings", turnOn: "Turn on",
    cats: "Categories", rows: [["Proactive updates", "Messages Puse sends on its own. Choose what it reaches out about in Proactive messages below."], ["Scheduled task results", "When a scheduled task finishes with a result"], ["Approval requests", "When Puse needs your OK before sending a message or paying for something"], ["Feed updates", "When a new edition of your feed is ready. Editions you generate on this device don't notify."]],
    chOff: "Turned off in system settings", bg: "Keep Puse running in the background", device: "Applies to this device only.",
    proSec: "When Puse reaches out", pro: "Proactive messages", proSum: "Up to 3 a day · Quiet 22:00–08:00", proShared: "How often, quiet hours and topics. Shared across all your devices.",
    themes: [["System", "Matches this device's light or dark setting"], ["Light"], ["Dark"]],
  },
};
function rule(parent) { const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid(...C.line)]; parent.appendChild(d); fillW(d); return d; }
function group(parent, name) { const g = fillW(AL(parent, "分组 · " + name, "VERTICAL", { fill: solid(C.card), r: 18 })); g.strokes = [solid(...C.stroke)]; g.strokeWeight = 1; g.strokeAlign = "INSIDE"; return g; }
function sw(parent, on) {
  const tr = box(parent, on ? "开关 · 开" : "开关 · 关", 51, 31, on ? solid(C.acc) : solid(...C.off), 15.5);
  tr.primaryAxisAlignItems = on ? "MAX" : "MIN"; tr.paddingLeft = tr.paddingRight = 2;
  const k = figma.createEllipse(); k.name = "滑块"; k.resize(27, 27); k.fills = [solid("#FFFFFF")];
  k.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.15 }, offset: { x: 0, y: 1 }, radius: 3, spread: 0, visible: true, blendMode: "NORMAL" }];
  tr.appendChild(k); return tr;
}
// 行：左侧文字列（名称 + 说明 / 状态），右侧开关、“去开启”或勾
async function row(parent, label, desc, right, o = {}) {
  const r = AL(parent, "行 · " + label, "HORIZONTAL", { gap: 14, pad: [14, 16, 14, 16], cross: "CENTER" }); fillW(r);
  if (o.icon) ic(r, o.icon, 24, C.sec);
  const col = AL(r, "文字", "VERTICAL", { gap: 2 }); col.layoutSizingHorizontal = "FILL";
  await TS(col, label, "type-body", C.ink, { fill: true });
  if (desc) await TS(col, desc, "type-caption", o.warn ? C.sec : C.sec, { fill: true });
  if (right === "on" || right === "off") sw(r, right === "on");
  else if (right === "link") await TS(r, o.link, "type-body", C.acc);
  else if (right === "check") ic(r, "check", 20, C.acc);
  else if (right === "chev") { if (o.sum) await TS(r, o.sum, "type-caption", C.sec); ic(r, "chev", 20, C.ter); }
  else if (right === "none") { const p = box(r, "占位", 22, 22, null, 0); p.fills = []; }
  if (o.dim) r.opacity = 0.4;
  return r;
}
async function sectionLabel(parent, s) { const h = AL(parent, "分区名 · " + s, "HORIZONTAL", { pad: [8, 16, 0, 16] }); fillW(h); await TS(h, s, "type-section", C.sec, { fill: true }); }
async function footer(parent, s) { const h = AL(parent, "页脚", "HORIZONTAL", { pad: [0, 16, 0, 16] }); fillW(h); await TS(h, s, "type-caption", C.sec, { fill: true }); }
async function notifyBody(sc, t, and, v) {
  const g = group(sc, t.allow);
  if (v.sys) await row(g, t.allow, t.sysOff, "link", { link: t.turnOn });
  else await row(g, t.allow, t.allowDesc, v.master === false ? "off" : "on");
  await sectionLabel(sc, t.cats);
  const cg = group(sc, t.cats);
  for (let i = 0; i < t.rows.length; i++) {
    if (i) rule(cg);
    const [n, d] = t.rows[i];
    if (v.chOff === i) await row(cg, n, t.chOff, "link", { link: t.turnOn });
    else await row(cg, n, d, (v.offIdx === i) ? "off" : "on", { dim: v.master === false || v.sys });
  }
  if (and) { const bg = group(sc, t.bg); await row(bg, t.bg, null, "chev"); }
  await footer(sc, t.device);
  await sectionLabel(sc, t.proSec);
  const pg = group(sc, t.proSec); await row(pg, t.pro, null, "chev", { icon: "chat", sum: t.proSum });
  await footer(sc, t.proShared);
}
async function appearanceBody(sc, t, and, v) {
  const g = group(sc, t.appearance);
  for (let i = 0; i < 3; i++) { if (i) rule(g); const [n, d] = t.themes[i]; await row(g, n, d, v.pick === i ? "check" : "none"); }
  await footer(sc, t.device);
}
// [帧名, 页 notify|appearance, 深色?, 参数]
const S = {
  nLight: ["通知 · 浅色", "notify", false, { offIdx: 3 }], nDark: ["通知 · 深色", "notify", true, { offIdx: 3 }],
  nMaster: ["通知 · 总开关关", "notify", false, { master: false, offIdx: 3 }], nSys: ["通知 · 系统已关", "notify", false, { sys: true, offIdx: 3 }],
  nCh: ["通知 · 渠道被关", "notify", false, { chOff: 2, offIdx: 3 }],
  aLight: ["外观 · 浅色", "appearance", false, { pick: 0 }], aDark: ["外观 · 深色", "appearance", true, { pick: 2 }],
};
const SETS = {
  and: { zh: ["nLight", "nDark", "nMaster", "nSys", "nCh", "aLight", "aDark"], en: ["nLight", "nDark", "nMaster", "nSys", "nCh", "aLight", "aDark"] },
  mac: { zh: ["nLight", "nDark", "nMaster", "nSys", "aLight", "aDark"], en: ["nLight", "nDark", "nMaster", "nSys", "aLight", "aDark"] },
};
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const navComp = await figma.getNodeByIdAsync("121:274");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
async function screen(and, lang, k) {
  const [label, kind, dark, v] = S[k], t = L[lang];
  C = dark ? PAL.dark : PAL.light;
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900, padX = and ? 12 : 0;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${label}`;
  f.fills = dark ? [solid(C.bg)] : (and ? BG_AND : BG_MAC); f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f;
  if (and) {
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "07:42", "type-caption", C.ink);
  } else {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
    if (navComp) {
      for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name.includes("设置") ? [solid(...C.sel)] : [];
      if (dark) {
        nav.fills = [solid(C.side)];
        for (const n of nav.findAll(n => n.type === "TEXT")) n.fills = [solid(C.ink, 0.86)];
        for (const n of nav.findAll(n => n.type === "VECTOR" && n.strokes && n.strokes.length)) n.strokes = [solid(C.ink, 0.7)];
      }
    }
    nav.layoutSizingVertical = "FILL";
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [28, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  }
  const sc = AL(col, and ? "滚动区" : "内容栏 760", "VERTICAL", { gap: 12, pad: [0, padX, 32, padX] });
  if (and) fillW(sc); else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO"; }
  // 顶栏：圆形返回 + 居中标题（同 settings-structure 子页，照 Muse 二级页）
  const top = AL(sc, "导航行", "HORIZONTAL", { gap: 8, pad: [6, 2, 4, 2], cross: "CENTER" }); fillW(top);
  const bs = and ? 46 : 40;
  const b = box(top, t.back, bs, bs, solid(C.btn), bs / 2); b.strokes = [solid(...C.btnLine)]; b.strokeWeight = 1; ic(b, "back", 20, C.ink);
  const tt = await TS(top, kind === "notify" ? t.notify : t.appearance, "type-card-title", C.ink, { center: true }); tt.layoutSizingHorizontal = "FILL";
  const sp = box(top, "占位", bs, 10, null, 0); sp.fills = [];
  if (kind === "notify") await notifyBody(sc, t, and, v); else await appearanceBody(sc, t, and, v);
  return f;
}
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
// #360 设置原型里的 M3 通知、M4 外观与本项重叠：以本项为准（规格 settings-notify-appearance.md），旧帧名后加取代标记
const OLD = "（旧，见 settings-notify-appearance/）", old = [];
for (const id of ["233:10134", "233:10164"]) { const n = await figma.getNodeByIdAsync(id); if (n) { if (!n.name.endsWith(OLD)) n.name += OLD; old.push(`${n.name} ${n.id}`); } }
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120, set = SETS[and ? "and" : "mac"];
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "设置 · 通知与外观（规格 specs/settings-notify-appearance.md §3、§4、§6；F42）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const lang of ["zh", "en"]) {
    let x = left, rowH = 0;
    for (const k of set[lang]) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push([f.id, f.name]);
    }
    y += rowH + 200;
  }
}
return { nav: !!navComp, styles: Object.keys(ST).length, old, n: out.length, frames: out };
