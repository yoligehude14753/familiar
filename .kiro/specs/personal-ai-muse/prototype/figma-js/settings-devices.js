// 干什么：settings-devices 原型（规格 specs/settings-devices.md §3–§7、§10）：`2 Android` 412×915、`1 macOS` 1440×900 各一组设备列表（浅 / 深 / 没有其他设备 / 加载骨架 / 没有找到设备）、详情（其他设备 / 本设备）、重命名、移除确认、被移除整屏，关键页补英文；名字前缀 "settings-devices/"
// 怎么跑：sh settings-devices-run.sh settings-devices（拼 lib.js + 本文件后经 codex figma MCP 执行；幂等：先删两页上本前缀的顶层节点再建）
// 需要：lib.js；本地 text styles type-*；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取浅色底
const PFX = "settings-devices/";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
// 两套语义色，取自 web/src/styles.css :root / .dark（ok = --green-500，bad = --text-destructive）
const PAL = {
  light: { ink: "#111112", sec: "#5B5E62", ter: "#8E9196", card: "#FFFFFF", stroke: ["#E3E5E8", 1], line: ["#EAEAEA", 1], acc: "#0860F0", btn: "#FFFFFF", btnLine: ["#000000", 0.08], side: null, sel: ["#000000", 0.06], ok: "#07B123", bad: "#C01F37", fillSec: ["#000000", 0.06], skel: ["#000000", 0.07], dlg: "#FFFFFF", input: ["#000000", 0.04] },
  dark: { ink: "#FFFFFF", sec: "#C9CDD3", ter: "#8B8F96", card: "#28292B", stroke: ["#FFFFFF", 0.08], line: ["#FFFFFF", 0.12], acc: "#4B93FF", btn: "#28292B", btnLine: ["#FFFFFF", 0.12], side: "#343435", sel: ["#FFFFFF", 0.1], bg: "#181819", ok: "#07B123", bad: "#FA4758", fillSec: ["#FFFFFF", 0.1], skel: ["#FFFFFF", 0.1], dlg: "#28292B", input: ["#FFFFFF", 0.06] },
};
let C = PAL.light;
async function TS(parent, s, st, color, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = o.center ? "CENTER" : "LEFT";
  return t;
}
// 自绘线性图标（24 网格），与 web/src/components/Icon.tsx 的 phone / monitor 同形，不用 Meta 素材
const PATH = {
  back: ["M15 18l-6-6 6-6"], chev: ["M9 6l6 6-6 6"],
  phone: ["M7 2h10a2 2 0 0 1 2 2v16a2 2 0 0 1 -2 2h-10a2 2 0 0 1 -2 -2v-16a2 2 0 0 1 2 -2Z", "M12 18h.01"],
  computer: ["M4 3h16a2 2 0 0 1 2 2v10a2 2 0 0 1 -2 2h-16a2 2 0 0 1 -2 -2v-10a2 2 0 0 1 2 -2Z", "M8 21L16 21", "M12 17L12 21"],
};
function ic(parent, k, size, color, sw = 1.6) {
  const d = PATH[k].map(p => `<path d="${p}"/>`).join("");
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`, "图标/" + k);
}
// 文案（规格 §10；与 web i18n/en.ts、Android strings.xml 一致）。示例设备名为虚构
const L = {
  zh: {
    back: "返回", devices: "设备", thisDev: "本设备", others: "其他设备", noOthers: "没有其他设备", noDevices: "没有找到设备。",
    phone: "手机", computer: "电脑", online: "在线", offline: "离线", seen: s => `${s}在线`,
    name: "名称", type: "类型", status: "状态", rename: "重命名", renameDev: "重命名设备", cancel: "取消", save: "保存", unnamed: "未命名设备",
    removeDev: "移除此设备", removeT: n => `移除“${n}”？`, removeB: "这台设备会退出 Puse。要再连上，在那台设备上点「重新连接」。", remove: "移除",
    gone: "这台设备已从 Puse 移除", goneB: "要重新连上，点下面的按钮。", reconnect: "重新连接", perms: "管理权限",
    and: { me: ["小米 14", "phone"], list: [["工作电脑", "computer", true], ["MacBook Air", "computer", false, "10月31日 21:40"], ["备用手机", "phone", false, null]] },
    mac: { me: ["我的 MacBook Pro", "computer"], list: [["小米 14", "phone", true], ["MacBook Air", "computer", false, "10月31日 21:40"], ["备用手机", "phone", false, null]] },
  },
  en: {
    back: "Back", devices: "Devices", thisDev: "This device", others: "Other devices", noOthers: "No other devices", noDevices: "No devices found.",
    phone: "Phone", computer: "Computer", online: "Online", offline: "Offline", seen: s => `Last seen ${s}`,
    name: "Name", type: "Type", status: "Status", rename: "Rename", renameDev: "Rename device", cancel: "Cancel", save: "Save", unnamed: "Unnamed device",
    removeDev: "Remove this device", removeT: n => `Remove "${n}"?`, removeB: { and: "This device will be signed out of Puse. To connect it again, tap Reconnect on that device.", mac: "This device will be signed out of Puse. To connect it again, click Reconnect on that device." }, remove: "Remove",
    gone: "This device was removed from Puse", goneB: { and: "Tap below to reconnect.", mac: "Click below to reconnect." }, reconnect: "Reconnect", perms: "Manage permissions",
    and: { me: ["Pixel 8", "phone"], list: [["Work laptop", "computer", true], ["MacBook Air", "computer", false, "Oct 31, 21:40"], ["Spare phone", "phone", false, null]] },
    mac: { me: ["My MacBook Pro", "computer"], list: [["Pixel 8", "phone", true], ["MacBook Air", "computer", false, "Oct 31, 21:40"], ["Spare phone", "phone", false, null]] },
  },
};
const pick = (v, and) => (typeof v === "object" ? v[and ? "and" : "mac"] : v);
function rule(parent) { const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid(...C.line)]; parent.appendChild(d); fillW(d); return d; }
function group(parent, name) { const g = fillW(AL(parent, "分组 · " + name, "VERTICAL", { fill: solid(C.card), r: 18 })); g.strokes = [solid(...C.stroke)]; g.strokeWeight = 1; g.strokeAlign = "INSIDE"; return g; }
async function sectionLabel(parent, s) { const h = AL(parent, "分区名 · " + s, "HORIZONTAL", { pad: [8, 16, 0, 16] }); fillW(h); await TS(h, s, "type-section", C.sec, { fill: true }); }
// 状态：在线 = 6px 绿点 + 在线；离线有时间 = {时间}在线；离线无时间 = 离线
async function status(parent, t, d, st) {
  const [, , on, seen] = d;
  if (on) dot(parent, C.ok, 6);
  return TS(parent, on ? t.online : seen ? t.seen(seen) : t.offline, st, st === "type-caption" ? C.ter : C.ink);
}
async function devRow(parent, t, d, and) {
  const [name, fam] = d;
  const r = AL(parent, "设备行 · " + name, "HORIZONTAL", { gap: 14, pad: [10, 16, 10, 16], cross: "CENTER" }); fillW(r);
  r.minHeight = and ? 64 : 56;
  ic(r, fam, 24, C.sec);
  const col = AL(r, "文字", "VERTICAL", { gap: 2 }); col.layoutSizingHorizontal = "FILL";
  await TS(col, name, "type-body", C.ink, { fill: true });
  const sub = AL(col, "副行", "HORIZONTAL", { gap: 4, cross: "CENTER" });
  await TS(sub, `${t[fam]} · `, "type-caption", C.ter);
  await status(sub, t, d, "type-caption");
  ic(r, "chev", 20, C.ter);
  return r;
}
function skelRow(parent) {
  const r = AL(parent, "骨架行", "HORIZONTAL", { gap: 14, pad: [12, 16, 12, 16], cross: "CENTER" }); fillW(r);
  box(r, "骨架 · 图标", 24, 24, solid(...C.skel), 6);
  const col = AL(r, "骨架 · 文字", "VERTICAL", { gap: 8 });
  box(col, "骨架 · 名称", 140, 12, solid(...C.skel), 6); box(col, "骨架 · 副行", 90, 12, solid(...C.skel), 6);
}
async function listBody(sc, t, and, v) {
  const data = t[and ? "and" : "mac"];
  if (v.empty) { const p = AL(sc, "空态", "HORIZONTAL", { pad: [8, 16, 0, 16] }); fillW(p); await TS(p, t.noDevices, "type-body", C.sec, { fill: true }); return; }
  await sectionLabel(sc, t.thisDev);
  const g1 = group(sc, t.thisDev);
  if (v.skel) skelRow(g1); else await devRow(g1, t, [...data.me, true], and);
  await sectionLabel(sc, t.others);
  const g2 = group(sc, t.others);
  if (v.skel) skelRow(g2);
  else if (v.none) { const r = AL(g2, "行 · " + t.noOthers, "HORIZONTAL", { pad: [16, 16, 16, 16] }); fillW(r); await TS(r, t.noOthers, "type-body", C.ter, { fill: true }); }
  else for (let i = 0; i < data.list.length; i++) { if (i) rule(g2); await devRow(g2, t, data.list[i], and); }
}
async function kv(parent, k, val, t, d) {
  const r = AL(parent, "键值 · " + k, "HORIZONTAL", { gap: 12, pad: [14, 16, 14, 16], cross: "CENTER" }); fillW(r);
  const kt = await TS(r, k, "type-body", C.sec); kt.textAutoResize = "HEIGHT"; kt.resize(72, kt.height);
  const vc = AL(r, "值", "HORIZONTAL", { gap: 6, cross: "CENTER" }); vc.layoutSizingHorizontal = "FILL";
  if (d) await status(vc, t, d, "type-body"); else await TS(vc, val, "type-body", C.ink);
}
async function actRow(parent, s, o = {}) {
  const r = AL(parent, "行 · " + s, "HORIZONTAL", { gap: 14, pad: [14, 16, 14, 16], cross: "CENTER" }); fillW(r);
  const tt = await TS(r, s, "type-body", o.danger ? C.bad : C.ink); tt.layoutSizingHorizontal = "FILL";
  if (!o.danger) ic(r, "chev", 20, C.ter);
}
function detailDev(t, and, mine) {
  const data = t[and ? "and" : "mac"];
  return mine ? [...data.me, true] : data.list[1];
}
async function detailBody(sc, t, and, v) {
  const d = detailDev(t, and, v.mine);
  const g = group(sc, "信息");
  await kv(g, t.name, d[0], t); rule(g); await kv(g, t.type, t[d[1]], t); rule(g); await kv(g, t.status, null, t, d);
  const a = group(sc, "操作");
  await actRow(a, t.rename);
  // 管理权限：只在本设备、且在 Android / macOS 壳内显示（规格 5.4）
  if (v.mine) { rule(a); await actRow(a, t.perms); }
  else { rule(a); await actRow(a, t.removeDev, { danger: true }); }
}
// 对话框：Android 是 Material AlertDialog（文字按钮，右对齐）；桌面是 web Dialog（胶囊按钮，右对齐）
async function dialog(f, and, t, k) {
  const d0 = detailDev(t, and, false);
  f.layoutMode = "NONE";
  const sc = figma.createRectangle(); f.appendChild(sc); sc.name = "遮罩"; sc.resize(f.width, f.height); sc.x = 0; sc.y = 0; sc.fills = [solid("#000000", 0.32)];
  const W = and ? 340 : 420;
  const d = AL(f, "对话框", "VERTICAL", { gap: 16, pad: and ? [24, 24, 16, 24] : [24, 24, 20, 24], fill: solid(C.dlg), r: and ? 28 : 22 });
  d.counterAxisSizingMode = "FIXED"; d.resize(W, 10); d.primaryAxisSizingMode = "AUTO";
  const title = k === "rename" ? t.renameDev : t.removeT(d0[0]);
  (await TS(d, title, "type-card-title", C.ink, { fill: true })).layoutSizingHorizontal = "FILL";
  if (k === "rename") {
    const inp = AL(d, "输入框 · 已全选", "HORIZONTAL", { pad: [12, 14, 12, 14], fill: solid(...C.input), r: 12, cross: "CENTER" }); fillW(inp);
    inp.strokes = [solid(C.acc)]; inp.strokeWeight = 1.5; inp.strokeAlign = "INSIDE";
    const sel = AL(inp, "选区", "HORIZONTAL", { fill: solid(C.acc, 0.22), r: 3 });
    await TS(sel, d0[0], "type-body", C.ink);
  } else {
    (await TS(d, pick(t.removeB, and), "type-body", C.sec, { fill: true })).layoutSizingHorizontal = "FILL";
  }
  const row = AL(d, "按钮", "HORIZONTAL", { gap: 8, align: "MAX", cross: "CENTER" }); fillW(row);
  const btns = k === "rename" ? [[t.cancel, "plain"], [t.save, "primary"]] : [[t.cancel, "plain"], [t.remove, "danger"]];
  for (const [s, kind] of btns) {
    if (and) { const b = AL(row, "按钮 · " + s, "HORIZONTAL", { pad: [10, 12, 10, 12] }); await TS(b, s, "type-body", kind === "danger" ? C.bad : C.acc); }
    else {
      const fill = kind === "primary" ? grad() : kind === "danger" ? solid(PAL.light.bad) : solid(...C.fillSec);
      const b = AL(row, "按钮 · " + s, "HORIZONTAL", { pad: [8, 16, 8, 16], fill, r: 999, cross: "CENTER" });
      await TS(b, s, "type-body", kind === "plain" ? C.ink : "#FFFFFF");
    }
  }
  d.x = Math.round((f.width - W) / 2); d.y = Math.round((f.height - d.height) / 2);
  return d;
}
// [帧名, 页 list|detail|gone, 深色?, 参数]
const S = {
  list: ["设备列表 · 浅色", "list", false, {}], listDark: ["设备列表 · 深色", "list", true, {}],
  none: ["设备列表 · 没有其他设备", "list", false, { none: true }], skel: ["设备列表 · 加载中（无缓存）", "list", false, { skel: true }],
  empty: ["设备列表 · 没有找到设备（失败且无缓存）", "list", false, { empty: true }],
  other: ["设备详情 · 其他设备", "detail", false, {}], mine: ["设备详情 · 本设备", "detail", false, { mine: true }],
  rename: ["重命名设备 · 对话框", "detail", false, { dlg: "rename" }], remove: ["移除确认 · 对话框", "detail", false, { dlg: "remove" }],
  removeDark: ["移除确认 · 对话框 · 深色", "detail", true, { dlg: "remove" }],
  gone: ["这台设备已被移除 · 整屏", "gone", false, {}],
};
const SETS = {
  zh: ["list", "listDark", "none", "skel", "empty", "other", "mine", "rename", "remove", "removeDark", "gone"],
  en: ["list", "listDark", "other", "mine", "rename", "remove", "gone"],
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
  f.layoutMode = and || kind === "gone" ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  if (and) { const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "07:42", "type-caption", C.ink); }
  // 被移除整屏：替换整个界面（无侧边栏），居左：标题、说明、主按钮（规格 7.4）
  if (kind === "gone") {
    const m = AL(f, "整屏 · 已移除", "VERTICAL", { gap: 12, pad: [48, 24, 24, 24] }); m.counterAxisSizingMode = "FIXED"; m.resize(560, 10); m.primaryAxisSizingMode = "AUTO";
    await TS(m, t.gone, "type-card-title", C.ink, { fill: true });
    await TS(m, pick(t.goneB, and), "type-body", C.sec, { fill: true });
    const sp = box(m, "间距", 10, 8, null, 0); sp.fills = [];
    const b = AL(m, "主按钮 · " + t.reconnect, "HORIZONTAL", { pad: [9, 16, 9, 16], fill: grad(), r: 999, cross: "CENTER" });
    await TS(b, t.reconnect, "type-body", "#FFFFFF");
    return f;
  }
  let col = f;
  if (!and) {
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
  // 顶栏：圆形返回 + 居中标题（设置子页统一页头，settings-structure §12；Muse 居中的除外）
  const top = AL(sc, "导航行", "HORIZONTAL", { gap: 8, pad: [6, 2, 4, 2], cross: "CENTER" }); fillW(top);
  const bs = and ? 46 : 40;
  const b = box(top, t.back, bs, bs, solid(C.btn), bs / 2); b.strokes = [solid(...C.btnLine)]; b.strokeWeight = 1; ic(b, "back", 20, C.ink, 1.8);
  const title = kind === "list" ? t.devices : detailDev(t, and, v.mine)[0];
  const tt = await TS(top, title, "type-card-title", C.ink, { center: true }); tt.layoutSizingHorizontal = "FILL";
  const sp = box(top, "占位", bs, 10, null, 0); sp.fills = [];
  if (kind === "list") await listBody(sc, t, and, v); else await detailBody(sc, t, and, v);
  if (v.dlg) await dialog(f, and, t, v.dlg);
  return f;
}
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "设置 · 设备（规格 specs/settings-devices.md §3–§7、§10；F42）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const lang of ["zh", "en"]) {
    let x = left, rowH = 0;
    for (const k of SETS[lang]) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push([f.id, f.name]);
    }
    y += rowH + 200;
  }
}
return { nav: !!navComp, styles: Object.keys(ST).length, n: out.length, frames: out };
