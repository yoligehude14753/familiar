// 干什么：onboarding-empty（首次启动与空态）两端共用：中英文案（与 web i18n/en.ts、Android strings.xml 一致）、颜色 token、线性图标、文字、按钮、连接横幅、空态块、区块定位与标注
// 怎么跑：不单独执行；figma-proto.py（onboarding-empty@mac|android）把 ../lib.js + oe-common.js + oe-<mac|android>.js 拼成一段给 use_figma
// 需要：本地 text styles type-*；规格 ~/Documents/pam-muse-ref/specs/onboarding-empty.md §5 §6 §8 §10
const PFX = "onboarding-empty/", SECTION_GAP = 400;
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
const FALLBACK = { "type-page-title": 22, "type-section": 13, "type-card-title": 15, "type-body": 14, "type-caption": 12 };
// 颜色：桌面取 web/src/styles.css 浅色 token，Android 取 ui/Theme.kt
const TOK = {
  mac: { page: "#FCFCFC", card: "#FFFFFF", text: ["#111112", 1], text2: ["#000409", 0.59], text3: ["#000711", 0.55], divider: ["#000000", 0.1],
    fill2: "#F3F4F5", accent: "#0064D4", link: "#0064D4", warnFill: ["#EAB308", 0.15], localFill: ["#0064D4", 0.06], okFill: ["#22C55E", 0.15],
    warn: "#C2410C", danger: "#C01F37", success: "#15803D", bubbleUser: "#CBE5FF", bubbleAgent: "#E9EAEB" },
  android: { page: "#FAFAFA", card: "#FFFFFF", text: ["#111418", 1], text2: ["#5F646C", 1], text3: ["#80868F", 1], divider: ["#E6E7EA", 1],
    fill2: "#F1F2F4", accent: "#0860F0", link: "#0860F0", warnFill: ["#FFF5E0", 1], localFill: ["#E7EFFE", 1], okFill: ["#E3F5E9", 1],
    warn: "#A25E00", danger: "#C4262E", success: "#14833B", bubbleUser: "#CBE5FF", bubbleAgent: "#E9EAEB" },
};
// 文案：zh = cn 渠道 / web 中文；en = global 渠道 / web en.ts（§5.1、§5.2、§6.3、§7、§8）
const TX = {
  zh: { lang: "zh",
    dTitle: "开始之前", cont: "继续",
    rows: [["sparkle", "替你行动", "Puse 会替你查资料、写文档、操作浏览器。对外发消息或付款之前，会先请你确认。"],
      ["clock", "在后台一直工作", "关掉 App 后，定时任务和动态照常运行，有需要你知道的事会通知你。"],
      ["warn", "可能会出错", "Puse 可能理解错你的意思，或者给出不准确的信息。日期、金额、收件人这类重要的事，请自己再核对一遍。"]],
    obTitle: "让 Puse 在后台保持运行", obBody: "打开下面三项，你不看手机的时候也能及时收到 Puse 的消息和确认请求。",
    steps: [["允许通知", "Puse 发来消息或需要你确认时，会通知你。", "允许通知"], ["允许后台运行", "在系统弹出的窗口或设置里，选「允许」或「不优化」。", "去设置"], ["允许自启动", "在系统设置里找到 Puse，打开自启动。", "去设置"]],
    done: "完成",
    connecting: "正在连接…", connectingPuse: "正在连接 Puse…", reconnecting: "正在重新连接…", offline: "你现在没有联网，联网后会自动重新连接。",
    unreachable: "暂时连不上 Puse，正在重试。", retryNow: "立即重试",
    local: "云端暂时连不上，现在由这台 Mac 回答。云端恢复后会自动切回。", back: "已切回云端。",
    fbTitle: "Puse", fbBody: "暂时打不开 Puse，正在重试。", retry: "重试",
    eTitle: "还没有产物", eBody: "我替你做的文档、表格和网页会放在这里。",
    secTitle: "追踪", secBody: "尚未追踪任何内容",
    errTitle: "没加载出来", errBody: "出了点问题，再试一次。",
    input: "消息", sendOff: "还没连上，暂时发不出去",
    chat: [["user", "明天早上 8 点提醒我带伞"], ["agent", "好，明天 8:00 提醒你带伞。"]],
    nav: null },
  en: { lang: "en",
    dTitle: "Before you start", cont: "Continue",
    rows: [["sparkle", "Acts for you", "Puse looks things up, writes documents and uses a browser for you. Before sending a message or paying for anything, it asks you first."],
      ["clock", "Keeps working in the background", "Scheduled tasks and your feed keep running after you close the app. Puse lets you know when something needs you."],
      ["warn", "Can make mistakes", "Puse can misread what you mean or get facts wrong. Double-check anything important, like dates, amounts and recipients."]],
    obTitle: "Keep Puse running in the background", obBody: "Turn these on so Puse's messages and requests still reach you when you're not using your phone.",
    steps: [["Allow notifications", "Get notified when Puse messages you or needs your OK.", "Allow notifications"], ["Allow background activity", "In the system prompt or settings, choose Allow or Don't optimize.", "Open settings"], ["Allow auto-launch", "Find Puse in system settings and turn on auto-launch.", "Open settings"]],
    done: "Done",
    connecting: "Connecting…", connectingPuse: "Connecting to Puse…", reconnecting: "Reconnecting…", offline: "You're offline. Puse will reconnect when your network is back.",
    unreachable: "Can't reach Puse right now. Retrying.", retryNow: "Retry now",
    local: "The cloud is unreachable, so this Mac is answering for now. It will switch back when the cloud is back.", back: "Back on the cloud.",
    fbTitle: "Puse", fbBody: "Can't open Puse right now. Retrying.", retry: "Try again",
    eTitle: "No artifacts yet", eBody: "Documents, sheets and pages I make for you will show up here.",
    secTitle: "Tracking", secBody: "Not tracking anything yet",
    errTitle: "Couldn't load this", errBody: "Something went wrong. Try again.",
    input: "Message", sendOff: "Not connected yet",
    chat: [["user", "Remind me to bring an umbrella at 8 tomorrow morning"], ["agent", "Sure, I'll remind you at 8:00 AM tomorrow."]],
    nav: { "选项卡": "Tabs", "你可以长按来重新排序": "Long-press to reorder", "主要聊天": "Main chat", "动态": "Feed", "点子": "Ideas", "目标": "Goals", "产物": "Artifacts",
      "旁聊": "Side chats", "搜索": "Search", "周末露营装备清单": "Weekend camping checklist", "整理 10 月账单": "Sort out October bills", "比较两款降噪耳机": "Compare two noise-canceling headphones", "给妈妈挑生日礼物": "Pick a birthday gift for Mom" } },
};
// 图标：统一图标集（design/icons/svg，描边 1.5），PI() 由 figma-proto.py 注入；尺寸只用 16 / 20 / 24
const ic = (parent, k, size, col) => PI(parent, k, size, col);
// 文字：只用 type-* 样式；居左
async function tx(parent, s, style, col, o = {}) {
  const t = figma.createText(); t.fontName = R; t.characters = s; t.fontSize = FALLBACK[style] || 14;
  if (ST[style]) await t.setTextStyleIdAsync(ST[style]);
  const [h, a] = Array.isArray(col) ? col : [col, 1];
  t.fills = [solid(h, a)]; t.textAlignHorizontal = o.align || "LEFT"; t.name = o.name || s.slice(0, 24);
  parent.appendChild(t);
  if (o.fill) { t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT"; }
  else t.textAutoResize = "WIDTH_AND_HEIGHT";
  return t;
}
// 按钮：primary 实底；ghost 描边；text 只有文字（链接色）
async function btn(parent, s, kind, tk, o = {}) {
  const r = o.r ?? (o.and ? 999 : 8);
  const b = AL(parent, "按钮 / " + s, "HORIZONTAL", { pad: o.pad || [8, 14, 8, 14], r, align: "CENTER", cross: "CENTER",
    fill: kind === "primary" ? solid(tk.accent) : kind === "ghost" ? solid("#FFFFFF") : null, stroke: kind === "ghost" ? "#D9DBDF" : null });
  if (o.fill) fillW(b);
  await tx(b, s, kind === "primary" ? "type-card-title" : "type-body", kind === "primary" ? ["#FFFFFF", 1] : kind === "text" ? [tk.link, 1] : tk.text, { name: "按钮文字" });
  return b;
}
// 能力告知页三行（§5.1）：左 24 图标次要色，右 标题 + 说明次要色，行距 20
async function disclosureRows(col, L, tk) {
  const ul = AL(col, "三件事（列表）", "VERTICAL", { gap: 20 }); fillW(ul);
  for (const [k, h, b] of L.rows) {
    const li = AL(ul, "行 / " + h, "HORIZONTAL", { gap: 12 }); fillW(li);
    ic(li, k, 24, tk.text2);
    const v = AL(li, "文字", "VERTICAL", { gap: 2 }); fillW(v);
    await tx(v, h, "type-card-title", tk.text, { name: "标题" });
    await tx(v, b, "type-body", tk.text2, { fill: true, name: "说明" });
  }
  return ul;
}
// 连接横幅（§8.1 §8.2）：kind = connecting|reconnecting|offline|unreachable|local|back；整宽底色，圆点 + 文字居左
async function connBar(parent, L, tk, kind, plat) {
  const text = { connecting: L.connecting, reconnecting: L.reconnecting, offline: L.offline, unreachable: L.unreachable, local: L.local, back: L.back }[kind];
  const fillTok = kind === "local" ? tk.localFill : kind === "back" ? tk.okFill : tk.warnFill;
  const dotCol = kind === "local" ? tk.accent : kind === "back" ? tk.success : (kind === "unreachable" || kind === "offline") ? tk.danger : tk.warn;
  const b = AL(parent, "连接横幅 · " + text, "HORIZONTAL", { gap: 8, pad: plat === "android" ? [8, 20, 8, 20] : [6, 24, 6, 24], fill: solid(fillTok[0], fillTok[1]), cross: "CENTER" });
  fillW(b);
  dot(b, dotCol, 8);
  const t = await tx(b, text, "type-caption", tk.text, { name: "状态文字" });
  if (kind === "unreachable") {
    if (plat === "android") { t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT"; await btn(b, L.retryNow, "ghost", tk, { and: true, pad: [4, 12, 4, 12] }); }
    else await tx(b, L.retryNow, "type-caption", [tk.link, 1], { name: "动作 / 立即重试" });
  } else if (plat === "android") { t.layoutSizingHorizontal = "FILL"; t.textAutoResize = "HEIGHT"; }
  return b;
}
// 空态组件（§6.1）：kind = page（标题 + 说明）| section（分区标题 + 一行灰字）| error（标题 + 说明 + 重试）
async function emptyComp(sec, L, tk, kind, w, plat) {
  const c = figma.createComponent(); sec.appendChild(c);
  c.name = PFX + plat + "/组件/" + { page: "整页空态", section: "分区内空态", error: "错误态" }[kind] + (L.lang === "en" ? " · en" : "");
  c.layoutMode = "VERTICAL"; c.itemSpacing = 4; c.fills = [solid(tk.page)];
  const px = plat === "android" ? 20 : 0; c.paddingTop = 16; c.paddingBottom = 16; c.paddingLeft = px; c.paddingRight = px;
  c.primaryAxisSizingMode = "AUTO"; c.counterAxisSizingMode = "FIXED"; c.resize(w, 10);
  if (kind === "page") { await tx(c, L.eTitle, "type-card-title", tk.text, { name: "标题" }); await tx(c, L.eBody, "type-body", tk.text2, { fill: true, name: "说明" }); }
  else if (kind === "section") {
    const h = AL(c, "分区标题行", "HORIZONTAL", { cross: "CENTER", pad: [0, 0, 4, 0] }); fillW(h);
    await tx(h, L.secTitle, "type-section", tk.text, { name: "分区标题" }); spacer(h); ic(h, "plus", 20, tk.text);
    await tx(c, L.secBody, "type-body", tk.text2, { fill: true, name: "一行说明" });
  } else {
    await tx(c, L.errTitle, "type-card-title", tk.text, { name: "标题" }); await tx(c, L.errBody, "type-body", tk.text2, { fill: true, name: "说明" });
    const a = AL(c, "动作", "HORIZONTAL", { pad: [4, 0, 0, 0] }); await btn(a, L.retry, "ghost", tk, { and: plat === "android", pad: [4, 12, 4, 12] });
  }
  return c;
}
async function bubble(parent, s, who, maxW, tk) {
  const row = AL(parent, "消息行 · " + (who === "user" ? "用户" : "agent"), "HORIZONTAL", { align: who === "user" ? "MAX" : "MIN" }); fillW(row);
  const b = AL(row, "气泡", "VERTICAL", { pad: [10, 14, 10, 14], fill: solid(who === "user" ? tk.bubbleUser : tk.bubbleAgent), r: 18 });
  const t = await tx(b, s, "type-body", tk.text);
  if (t.width > maxW - 28) { t.textAutoResize = "HEIGHT"; t.resize(maxW - 28, t.height); }
}
// 输入区：断线时发送键变灰（§8.3），读屏名写在节点名里
async function composer(parent, L, tk, padX, off) {
  const w = AL(parent, "输入区", "VERTICAL", { pad: [8, padX, 12, padX] }); fillW(w);
  const c = AL(w, "输入框", "HORIZONTAL", { gap: 8, pad: [8, 8, 8, 8], fill: solid("#FFFFFF"), r: 24, stroke: "#E3E5E8", cross: "CENTER" }); fillW(c);
  const p = box(c, "添加附件", 32, 32, null, 16); ic(p, "plus", 20, tk.text2);
  const t = await tx(c, L.input, "type-body", tk.text3); t.layoutSizingHorizontal = "FILL";
  const m = box(c, "语音输入", 32, 32, null, 16); ic(m, "mic", 20, tk.text2);
  const s = box(c, off ? "发送（灰，读屏：" + L.sendOff + "）" : "发送", 32, 32, solid("#ECEDEF"), 16); ic(s, "send", 16, tk.text3);
  return w;
}
// ---------- 区块定位、标注、连线（同 settings-permissions/perm-place.js 的做法） ----------
async function section(page, name) {
  let s = page.children.find(n => n.name === name && (n.type === "SECTION" || n.type === "FRAME"));
  let fresh = false;
  if (s) for (const k of [...s.children]) k.remove();
  else {
    fresh = true;
    try { s = figma.createSection(); } catch (e) { s = figma.createFrame(); s.fills = []; s.clipsContent = false; }
    page.appendChild(s); s.name = name;
    const others = page.children.filter(n => n !== s);
    s.x = 0; s.y = Math.round(Math.max(0, ...others.map(n => n.y + n.height)) + SECTION_GAP);
  }
  return { s, fresh };
}
function fit(s, page, pad = 80) {
  const w = Math.max(...s.children.map(n => n.x + n.width)) + pad, h = Math.max(...s.children.map(n => n.y + n.height)) + pad;
  if (s.type === "SECTION") s.resizeWithoutConstraints(w, h); else s.resize(w, h);
  let moved = 0;
  for (let i = 0; i < 20; i++) {
    const hit = page.children.filter(n => n !== s && n.x < s.x + s.width && n.x + n.width > s.x && n.y < s.y + s.height && n.y + n.height > s.y);
    if (!hit.length) break;
    s.y = Math.round(Math.max(...hit.map(n => n.y + n.height)) + SECTION_GAP); moved++;
  }
  return { x: s.x, y: s.y, w: Math.round(s.width), h: Math.round(s.height), moved };
}
const LINKS = [];
async function link(src, dst, label) {
  if (!src || !dst) { LINKS.push("跳过 " + label); return; }
  try {
    await src.setReactionsAsync([{ trigger: { type: "ON_CLICK" }, actions: [{ type: "NODE", destinationId: dst.id, navigation: "NAVIGATE", transition: { type: "DISSOLVE", easing: { type: "EASE_OUT" }, duration: 0.2 }, preserveScrollPosition: false }] }]);
    LINKS.push(label);
  } catch (e) { LINKS.push("失败 " + label + "：" + String(e).slice(0, 80)); }
}
// 帧上方标注（标注，不是界面文字）
function label(sec, title, note, x, y, w) {
  const g = AL(sec, PFX + "标签 · " + title.slice(0, 40), "VERTICAL", { gap: 4 });
  g.counterAxisSizingMode = "FIXED"; g.resize(w, 10); g.primaryAxisSizingMode = "AUTO";
  T(g, title, 24, INK, MD, { fill: true }); if (note) T(g, note, 16, GREY, R, { fill: true });
  g.x = x; g.y = y - g.height - 16; return g;
}

// §10 旧帧（A8 登录、M11 登录、M12 居中本机提示）：只在名字后加标记，便于识别已作废；幂等，不删除、不改内容；返回命中的帧名
const OLD_MARK = "（已由 onboarding-empty 取代）";
async function markOld(page, re) {
  const hit = page.findAll(n => (n.type === "FRAME" || n.type === "SECTION" || n.type === "COMPONENT") && re.test(n.name) && !n.name.startsWith(PFX));
  for (const n of hit) if (!n.name.endsWith(OLD_MARK)) n.name += OLD_MARK;
  return hit.map(n => n.name + " " + n.id);
}
