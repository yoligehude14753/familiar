// 干什么：default-assistant 原型（规格 specs/default-assistant.md §5）：`2 Android` 页 设置第二组行两态、子页「默认助手」、快速对话浮层七态（中英两套，412×915）；`1 macOS` 页 设置第二组中英各一帧（桌面没有这一行）；名字前缀 "default-assistant/"
// 怎么跑：python3 figma-proto.py default-assistant shots（拼 lib.js + 本文件，注入统一图标集后直接调 figma MCP；幂等：先删两页上 "default-assistant/" 开头的顶层节点再建）
// 需要：lib.js；本地 text styles type-*；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取底色；文案与 Android cn/global strings.xml 的 da_* / qc_* 一致
const PFX = "default-assistant/";
const SEC = "#5B5E62", TER = "#8E9196", LINE = "#EAEAEA", BLUE = "#0860F0", RED = "#C4352B";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = o.center ? "CENTER" : "LEFT";
  return t;
}
// 自绘线性图标（24 网格），不用 Meta 素材
// 图标：统一图标集（design/icons/svg，描边 1.5），PI() 由 figma-proto.py 注入；尺寸只用 16 / 20 / 24；设置行图标与 Settings.tsx / SettingsScreen.kt 同表
const ic = (parent, k, size = 24, color = SEC) => PI(parent, k, size, color);
const N = "Puse";
const LL = {
  zh: {
    title: "设为默认助手", held: "默认助手", side: "旁聊中的对话", back: "返回", settings: "设置",
    sideDesc: "开启时，通过默认助手触发的对话将开启新的旁聊。关闭时，这些对话将继续在主要聊天中进行。",
    ph: "消息", view: "在主要聊天中查看 ›", viewSide: "在旁聊中查看 ›", openMain: "打开主要聊天", openSide: "打开旁聊",
    connecting: "连接中…", offline: "离线", working: "努力工作中",
    errOffline: `没连上 ${N}，消息没发出去。`, errBusy: `${N} 还在回复上一条，等它说完再发。`,
    rows: [["bell", "通知"], ["brush", "外观"], ["house-keyhole", "应用锁"], ["phone-badge", "设为默认助手"]],
    // 示例对话（自定内容）
    q: "明早 8 点提醒我带伞", typing: "帮我看看今天下午", partial: "好的，明天早上", card: "这条提醒需要你确认一下。",
  },
  en: {
    title: "Set as default assistant", held: "Default assistant", side: "Conversations in side chat", back: "Back", settings: "Settings",
    sideDesc: "When on, conversations started from the default assistant open a new side chat. When off, they continue in your main chat.",
    ph: "Message", view: "View in main chat ›", viewSide: "View in side chat ›", openMain: "Open main chat", openSide: "Open side chat",
    connecting: "Connecting…", offline: "Offline", working: "Working hard",
    errOffline: `Couldn't reach ${N}. Your message wasn't sent.`, errBusy: `${N} is still replying. Send again when it's done.`,
    rows: [["bell", "Notifications"], ["brush", "Appearance"], ["house-keyhole", "App lock"], ["phone-badge", "Set as default assistant"]],
    q: "Remind me to bring an umbrella at 8 tomorrow", typing: "Check my afternoon", partial: "Sure, tomorrow at", card: "Please confirm this reminder.",
  },
};
let L = LL.zh;
function rule(parent) { const d = figma.createRectangle(); d.name = "分隔线"; d.resize(10, 1); d.fills = [solid(LINE)]; parent.appendChild(d); fillW(d); return d; }
async function settingsRow(sc, held) {
  const g = fillW(AL(sc, "分组 · " + L.rows[0][1], "VERTICAL", { fill: solid("#FFFFFF"), r: 18, stroke: "#E3E5E8" }));
  for (let i = 0; i < L.rows.length; i++) {
    if (i) rule(g);
    const k = L.rows[i][0], s = held && k === "phone-badge" ? L.held : L.rows[i][1];
    const r = AL(g, "行 · " + s, "HORIZONTAL", { gap: 14, pad: [16, 16, 16, 16], cross: "CENTER" }); fillW(r);
    ic(r, k, 24, SEC);
    const t = await TS(r, s, "type-body", INK, { fill: true }); t.layoutSizingHorizontal = "FILL";
    ic(r, "chev", 20, TER);
  }
}
// 已是默认助手时的子页：一行跳系统设置 + 一行开关（muse-android.md §5）
async function sub(sc) {
  const top = AL(sc, "导航行", "HORIZONTAL", { gap: 8, pad: [6, 2, 0, 2], cross: "CENTER" }); fillW(top);
  const b = box(top, L.back, 46, 46, solid("#FFFFFF"), 23); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, "back", 20, INK);
  const tt = await TS(top, L.held, "type-card-title", INK, { center: true }); tt.layoutSizingHorizontal = "FILL";
  const sp = box(top, "占位", 46, 10, null, 0); sp.fills = [];
  const g = fillW(AL(sc, "分组", "VERTICAL", { fill: solid("#FFFFFF"), r: 18, stroke: "#E3E5E8" }));
  const r1 = AL(g, "行 · " + L.title, "HORIZONTAL", { gap: 14, pad: [16, 16, 16, 16], cross: "CENTER" }); fillW(r1);
  const t1 = await TS(r1, L.title, "type-body", INK, { fill: true }); t1.layoutSizingHorizontal = "FILL";
  ic(r1, "chev", 20, TER);
  rule(g);
  const r2 = AL(g, "行 · " + L.side, "HORIZONTAL", { gap: 12, pad: [12, 16, 12, 16], cross: "CENTER" }); fillW(r2);
  const col = AL(r2, "文字", "VERTICAL", { gap: 2 }); col.layoutSizingHorizontal = "FILL";
  await TS(col, L.side, "type-body", INK, { fill: true });
  await TS(col, L.sideDesc, "type-caption", TER, { fill: true });
  const sw = box(r2, "开关（关）", 52, 32, solid("#EDEEF0"), 16); sw.strokes = [solid(LINE)]; sw.strokeWeight = 1;
}
// 浮层：遮罩 + 底部卡片（头部 / 对话区 / 错误行 / 输入框）
async function overlay(f, v) {
  const scrim = figma.createRectangle(); scrim.name = "遮罩 32%"; f.appendChild(scrim); scrim.layoutPositioning = "ABSOLUTE";
  scrim.resize(f.width, f.height); scrim.x = 0; scrim.y = 0; scrim.fills = [solid("#000000", 0.32)];
  const card = AL(f, "底部卡片", "VERTICAL", { gap: 0, pad: [14, 0, 10, 0], fill: solid("#FFFFFF") });
  card.layoutPositioning = "ABSOLUTE"; card.topLeftRadius = 28; card.topRightRadius = 28;
  card.counterAxisSizingMode = "FIXED"; card.resize(f.width, 10);
  const head = AL(card, "头部", "VERTICAL", { gap: 2, pad: [0, 8, 4, 20] }); fillW(head);
  const hr = AL(head, "名字行", "HORIZONTAL", { gap: 8, cross: "CENTER" }); fillW(hr);
  box(hr, "头像 24", 24, 24, grad(), 12);
  const nm = await TS(hr, N, "type-card-title", INK); nm.layoutGrow = 1;
  const ob = box(hr, v.side ? L.openSide : L.openMain, 40, 40, null, 20); ic(ob, "ext", 20, SEC);
  if (v.status) await TS(head, v.status, "type-caption", TER);
  if (v.msgs) {
    const m = AL(card, "对话区", "VERTICAL", { gap: 8, pad: [8, 14, 8, 14] }); fillW(m);
    for (const [mine, text, o] of v.msgs) {
      if (mine) {
        const w = AL(m, "用户", "HORIZONTAL", { align: "MAX" }); fillW(w);
        const bb = AL(w, "用户气泡", "HORIZONTAL", { pad: [9, 14, 9, 14], fill: solid("#E6EEFD"), r: 20 });
        await TS(bb, text, "type-body", INK);
      } else {
        const w = AL(m, "回复", "VERTICAL", { gap: 4 }); fillW(w);
        const bb = AL(w, "回复气泡", "HORIZONTAL", { pad: [9, 14, 9, 14], fill: solid("#F1F2F4"), r: 20 });
        await TS(bb, text + (o?.cursor ? " ▍" : ""), "type-body", INK);
        if (o?.cards) { const l = AL(w, "链接", "HORIZONTAL", { pad: [0, 0, 0, 6] }); await TS(l, v.side ? L.viewSide : L.view, "type-caption", BLUE); }
      }
    }
  }
  if (v.err) { const e = AL(card, "错误行", "HORIZONTAL", { pad: [4, 20, 4, 20] }); fillW(e); await TS(e, v.err, "type-caption", RED, { fill: true }); }
  const cw = AL(card, "输入框外", "HORIZONTAL", { pad: [6, 12, 4, 12] }); fillW(cw);
  const comp = AL(cw, "输入胶囊", "HORIZONTAL", { gap: 8, pad: [6, 6, 6, 18], fill: solid("#F1F2F4"), r: 24, cross: "CENTER" }); fillW(comp);
  const t = await TS(comp, v.draft || L.ph, "type-body", v.draft ? INK : TER); t.layoutGrow = 1;
  const on = !!v.draft || v.stop;
  const btn = box(comp, v.stop ? "停止" : "发送" + (on ? "" : "（不可用）"), 36, 36, solid(on ? INK : "#D5D7DB"), 18);
  ic(btn, v.stop ? "stop-filled" : "send", 16, "#FFFFFF");
  card.x = 0; card.y = f.height - card.height;
}
// v 里的文字用 L 的键名，按语言取
const FR = [
  ["row", "设置 / 第二组 / 设为默认助手行", "row", false, 1], ["rowHeld", "设置 / 第二组 / 默认助手行（已是默认）", "row", true, 1],
  ["sub", "默认助手 / 子页", "sub", null, 1],
  ["empty", "快速对话 / 空", "qc", {}, 1],
  ["typing", "快速对话 / 输入中", "qc", { draft: "typing" }],
  ["streaming", "快速对话 / 回复中", "qc", { status: "working", stop: true, msgs: [[true, "q"], [false, "partial", { cursor: true }]] }],
  ["cards", "快速对话 / 回复含卡片", "qc", { msgs: [[true, "q"], [false, "card", { cards: true }]] }, 1],
  ["offline", "快速对话 / 离线", "qc", { status: "offline", err: "errOffline", draft: "q" }, 1],
  ["busy", "快速对话 / 主要聊天忙", "qc", { err: "errBusy", draft: "q" }],
  ["side", "快速对话 / 旁聊中（开关开）", "qc", { side: true, msgs: [[true, "q"], [false, "card", { cards: true }]] }],
];
const tr = v => v && typeof v === "object" ? { ...v, status: v.status && L[v.status], err: v.err && L[v.err], draft: v.draft && L[v.draft], msgs: v.msgs && v.msgs.map(([m, k, o]) => [m, L[k], o]) } : v;
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const pg = await figma.getNodeByIdAsync("1:3"); await pg.loadAsync();
const navComp = await figma.getNodeByIdAsync("121:274");
const BG = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
for (const p of [p1, pg]) for (const n of [...p.children]) if (n.name.startsWith(PFX)) n.remove();
async function heading(p, s, dy) {
  const others = p.children;
  const bottom = Math.max(0, ...others.map(n => n.y + n.height)), left = others.length ? Math.min(...others.map(n => n.x)) : 0;
  const label = figma.createText(); p.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = s; label.name = PFX + "标题"; label.x = left; label.y = bottom + dy;
  return label;
}
// #360 设置原型里的 M7 默认助手与本项重叠：以本项为准，旧帧名后加取代标记
const OLD = "（旧，见 default-assistant/）", old = [];
for (const id of ["233:10367"]) { const n = await figma.getNodeByIdAsync(id); if (n) { if (!n.name.endsWith(OLD)) n.name += OLD; old.push(`${n.name} ${n.id}`); } }
const out = [];
const label = await heading(pg, "设为默认助手 · 设置行 / 默认助手子页 / 快速对话浮层（规格 specs/default-assistant.md §5；F42）", 240);
let y = label.y + 120;
for (const lang of ["zh", "en"]) {
  L = LL[lang];
  let x = label.x;
  for (const [, name, kind, v0, en] of FR) {
    const v = tr(v0);
    const f = figma.createFrame(); pg.appendChild(f);
    f.name = `${PFX}Android · ${lang === "zh" ? "中文" : "English"} · ${name}`; f.fills = BG; f.clipsContent = true;
    f.layoutMode = "VERTICAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(412, kind === "row" ? 320 : 915);
    const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "07:42", "type-caption", INK);
    const sc = AL(f, "滚动区", "VERTICAL", { gap: 16, pad: [0, 12, 32, 12] }); fillW(sc);
    if (kind === "row") await settingsRow(sc, v);
    else if (kind === "sub") await sub(sc);
    else await overlay(f, v);
    f.x = x; f.y = y; x += 412 + 80;
    out.push([f.id, f.name]);
  }
  y += 915 + 160;
}
// 桌面：macOS 不能当系统默认助理（规格 §0），设置第二组只有 通知 / 外观 / 应用锁
const mlabel = await heading(p1, "设为默认助手 · 桌面设置第二组（桌面没有这一行；规格 specs/default-assistant.md §0；F42）", 240);
for (const [li, lang] of ["zh", "en"].entries()) {
  L = LL[lang];
  const f = figma.createFrame(); p1.appendChild(f);
  f.name = `${PFX}桌面 · ${lang === "zh" ? "中文" : "English"} · 设置 / 第二组（无默认助手行）`; f.fills = BG_MAC; f.clipsContent = true;
  f.layoutMode = "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(1440, 900);
  const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
  if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = r.name.includes("设置") ? [solid("#000000", 0.06)] : [];
  nav.layoutSizingVertical = "FILL";
  const col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [28, 32, 28, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  const sc = AL(col, "内容栏 760", "VERTICAL", { gap: 16, pad: [0, 0, 32, 0] }); sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO";
  const h = AL(sc, "页面标题", "HORIZONTAL", { pad: [4, 4, 0, 4] }); fillW(h); await TS(h, L.settings, "type-page-title", INK);
  const g = fillW(AL(sc, "分组 · " + L.rows[0][1], "VERTICAL", { fill: solid("#FFFFFF"), r: 18, stroke: "#E3E5E8" }));
  const rows = L.rows.slice(0, 3);
  for (let i = 0; i < rows.length; i++) {
    if (i) rule(g);
    const r = AL(g, "行 · " + rows[i][1], "HORIZONTAL", { gap: 14, pad: [14, 16, 14, 16], cross: "CENTER" }); fillW(r);
    ic(r, rows[i][0], 24, SEC);
    const t = await TS(r, rows[i][1], "type-body", INK, { fill: true }); t.layoutSizingHorizontal = "FILL";
    ic(r, "chev", 20, TER);
  }
  f.x = mlabel.x + li * (1440 + 120); f.y = mlabel.y + 120;
  out.push([f.id, f.name]);
}
return { styles: Object.keys(ST).length, old, n: out.length, frames: out };
