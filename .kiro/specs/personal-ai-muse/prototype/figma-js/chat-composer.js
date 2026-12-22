// 干什么：chat-composer 输入框原型（规格 specs/chat-composer.md §2）：`2 Android` 412 宽、`1 macOS` 1440 宽各一组状态帧，名字前缀 "chat-composer/"
// 怎么跑：sh chat-composer-run.sh（拼 lib.js + 本文件后经 codex figma MCP 执行；幂等：先删两页上 "chat-composer/" 开头的顶层节点再建，不动其他帧）
// 需要：lib.js；本地 text styles type-*；底栏组件集 61:62（选中=聊天）；桌面侧边栏组件 121:274；A1 45:2、M1 20:2 取底色；头像 78:223
const PFX = "chat-composer/";
const SEC = "#5B5E62", TER = "#8E9196", LINE = "#EAEAEA", RED = "#D9343A", BLUE = "#0860F0", FILLG = "#E9EAEB", OFF = "#ECEDEF";
const ST = {};
for (const s of await figma.getLocalTextStylesAsync()) if (s.name.startsWith("type-")) { await figma.loadFontAsync(s.fontName); ST[s.name] = s.id; }
async function TS(parent, s, st, color = INK, o = {}) {
  const t = T(parent, s, 14, color, R, o);
  if (ST[st]) await t.setTextStyleIdAsync(ST[st]);
  t.fills = [solid(color, o.op ?? 1)];
  t.textAlignHorizontal = "LEFT";
  return t;
}
const PATH = {
  more: "M5 12h.01M12 12h.01M19 12h.01", menu: "M5 9h14M5 15h14", plus: "M12 5v14M5 12h14",
  mic: "M12 15a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3ZM18.5 11.5a6.5 6.5 0 0 1-13 0M12 18v3",
  send: "M12 19V5M5 12l7-7 7 7", close: "M6 6l12 12M18 6L6 18",
  photo: "M4 6.5A2.5 2.5 0 0 1 6.5 4h11A2.5 2.5 0 0 1 20 6.5v11a2.5 2.5 0 0 1-2.5 2.5h-11A2.5 2.5 0 0 1 4 17.5v-11ZM4.5 16l4.5-4.5 4 4 2.5-2.5 4 4M15.5 9h.01",
  file: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5ZM14 3v5h5",
  retry: "M4 12a8 8 0 1 0 2.3-5.6M4 4v4h4",
};
function ic(parent, k, size = 24, color = TER, sw = 1.6) {
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round"><path d="${PATH[k]}"/></svg>`, "图标/" + k);
}
// 文案：与 web/src/i18n/en.ts、android strings.xml（cc_*、composer_placeholder）已合并的产品文案一致。示例对话内容为自定
const L = {
  zh: {
    ph: "消息", add: "添加附件", photos: "照片", files: "文件", micTip: "语音输入还没开通",
    up: "正在上传", wait: "等待上传", err: "没传上去，点一下重试", tooMany: "一次最多 10 个附件", tooBig: "文件太大，单个不能超过 4 GB",
    failNet: "没发出去，连上后点重发", resend: "重发",
    slash: [["/status", "显示当前会话状态"], ["/compact", "压缩对话上下文"], ["/clear", "下一条消息起使用新的上下文"], ["/usage", "用量"], ["/subagents", "子任务列表"], ["/stop", "停止当前回复"], ["/latest", "最近一次回复"], ["/activity", "后台活动"]],
    hist: [["user", "周末想去郊外徒步，帮我挑条路线"], ["agent", "可以走凤凰岭北线，全程约 9 公里，爬升 600 米，四个小时左右。要我顺便看看周六的天气吗？"]],
    typing: "先不看天气了。\n帮我看看这份租房合同里押金和退租那几条，\n有没有对我不利的地方",
    ask: "帮我看看合同里押金和退租那几条",
    draft: "再看看违约金那条",
    partial: "我先读一下合同，押金在第 7 条…",
    reply: "第 7 条写押金是两个月房租，退租要提前 30 天书面通知，否则押金不退。这条比常见的一个月押金严，可以和房东谈谈改成一个月。",
    shareText: "这家店周六有空位吗",
  },
  en: {
    ph: "Message", add: "Add attachment", photos: "Photos", files: "Files", micTip: "Voice input isn't available yet",
    up: "Uploading", wait: "Waiting to upload", err: "Didn't upload. Tap to retry", tooMany: "Up to 10 attachments at a time", tooBig: "File too large. Each file must be 4 GB or less",
    failNet: "Didn't send. Tap Resend once you're connected", resend: "Resend",
    slash: [["/status", "Show current session status"], ["/compact", "Compact conversation context"], ["/clear", "Start a fresh context on the next message"], ["/usage", "Usage"], ["/subagents", "Subagents"], ["/stop", "Stop the current response"], ["/latest", "Latest reply"], ["/activity", "Background activity"]],
    hist: [["user", "Want to go hiking outside the city this weekend. Pick a trail for me?"], ["agent", "Try the north trail at Phoenix Ridge: about 9 km with 600 m of climbing, roughly four hours. Want me to check Saturday's weather too?"]],
    typing: "Skip the weather for now.\nCan you check the deposit and move-out clauses in this lease\nand tell me if anything works against me?",
    ask: "Check the deposit and move-out clauses in this lease",
    draft: "Also look at the penalty clause",
    partial: "Reading the lease now. The deposit is in clause 7…",
    reply: "Clause 7 sets the deposit at two months' rent and requires 30 days' written notice before moving out, or you lose the deposit. That's stricter than the usual one month, so it's worth asking the landlord to change it.",
    shareText: "Does this place have a table on Saturday?",
  },
};
// 附件示例（自定）：[类型 img|file, 名字, 大小, 状态 done|up|err|wait, 进度, 渐变色或扩展名色]
const A = {
  lease: ["file", "租房合同.pdf", "2.4 MB", "done", 1], leaseEn: ["file", "lease.pdf", "2.4 MB", "done", 1],
  img1: ["img", "IMG_2041.jpg", "3.1 MB", "done", 1, ["#9CC9A8", "#4E8F6A"]], img2: ["img", "IMG_2042.jpg", "2.8 MB", "up", 0.6, ["#F2C38B", "#C9773A"]],
  img3: ["img", "IMG_2043.jpg", "2.9 MB", "done", 1, ["#A9C3EB", "#4C6FB0"]],
  sheet: ["file", "报价单.xlsx", "86 KB", "err", 0], sheetEn: ["file", "quote.xlsx", "86 KB", "err", 0],
  waitF: ["file", "租房合同.pdf", "2.4 MB", "wait", 0], waitFEn: ["file", "lease.pdf", "2.4 MB", "wait", 0],
};
const EXT = { pdf: "#E5483E", xlsx: "#1E8E4E", docx: "#2F6FE4", txt: "#6B6E73" };
// ---------- 小部件 ----------
const SHADOW = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.14 }, offset: { x: 0, y: 8 }, radius: 28, spread: 0, visible: true, blendMode: "NORMAL" }];
function fileBadge(parent, name, d = 36) {
  const ext = name.split(".").pop().toLowerCase();
  const b = box(parent, "类型色块 · " + ext, d, d, solid(EXT[ext] || EXT.txt), 8);
  const t = T(b, ext.toUpperCase().slice(0, 4), d > 30 ? 10 : 8, "#FFFFFF", BD, { lh: 100 });
  return b;
}
function ring(parent, p) {
  const a = 2 * Math.PI * p - Math.PI / 2, r = 10, cx = 12, cy = 12;
  const x = cx + r * Math.cos(a), y = cy + r * Math.sin(a), big = p > 0.5 ? 1 : 0;
  return svg(parent, `<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10" stroke="#FFFFFF" stroke-opacity="0.45" stroke-width="2.4"/><path d="M12 2A10 10 0 ${big} 1 ${x.toFixed(2)} ${y.toFixed(2)}" stroke="#FFFFFF" stroke-width="2.4" stroke-linecap="round"/></svg>`, "进度环 " + Math.round(p * 100) + "%");
}
async function attItem(parent, lang, [k, name, size, st, p, g]) {
  const t = L[lang];
  const w = AL(parent, `附件 · ${name} · ${st === "done" ? "已传完" : st === "up" ? "上传中" : st === "err" ? "失败" : "等待上传"}`, "HORIZONTAL", { pad: [6, 6, 0, 0] });
  let body;
  if (k === "img") {
    body = box(w, "缩略图", 56, 56, grad(g[0], g[1]), 12);
    if (st === "up") { const ov = box(body, "上传遮罩", 56, 56, solid("#000000", 0.32), 12); ring(ov, p); }
  } else {
    body = AL(w, "文件", "HORIZONTAL", { gap: 8, pad: [10, 12, 10, 10], fill: solid("#000000", 0.05), r: 12, cross: "CENTER" });
    body.counterAxisSizingMode = "FIXED"; body.resize(body.width, 56); body.primaryAxisSizingMode = "AUTO";
    fileBadge(body, name);
    const m = AL(body, "名称与大小", "VERTICAL", { gap: 1 });
    await TS(m, name, "type-caption", INK, { maxLines: 1 });
    const sub = st === "err" ? t.err : st === "wait" ? t.wait : st === "up" ? t.up : size;
    await TS(m, sub, "type-caption", st === "err" ? RED : TER, { maxLines: 1 });
  }
  if (st === "err") { body.strokes = [solid(RED)]; body.strokeWeight = 1.5; body.strokeAlign = "INSIDE"; }
  const x = box(w, "移除", 20, 20, solid("#1F2024"), 10); x.strokes = [solid("#FFFFFF")]; x.strokeWeight = 1.5; x.strokeAlign = "OUTSIDE";
  ic(x, "close", 12, "#FFFFFF", 2.2);
  x.layoutPositioning = "ABSOLUTE"; x.x = w.width - 20; x.y = 0;
  return w;
}
async function toast(frame, text, cx, bottomGap) {
  const b = AL(frame, "提示 · " + text, "HORIZONTAL", { gap: 16, pad: [12, 18, 12, 18], fill: solid("#1F2024"), r: 14, cross: "CENTER" });
  b.layoutPositioning = "ABSOLUTE"; await TS(b, text, "type-body", "#FFFFFF");
  b.x = Math.round(cx - b.width / 2); b.y = frame.height - bottomGap - b.height;
}
// ---------- 消息 ----------
async function bubble(parent, text, who, maxW) {
  const row = AL(parent, "消息行 · " + (who === "user" ? "用户" : "agent"), "HORIZONTAL", { align: who === "user" ? "MAX" : "MIN" }); fillW(row);
  const b = AL(row, who === "user" ? "气泡 / 用户" : "气泡 / agent", "VERTICAL", { pad: [10, 14, 10, 14], fill: solid(who === "user" ? "#CBE5FF" : FILLG), r: 18 });
  const tx = await TS(b, text, "type-body", INK);
  if (tx.width > maxW - 28) { tx.textAutoResize = "HEIGHT"; tx.resize(maxW - 28, tx.height); }
  return row;
}
// 用户气泡里的附件（§2.19）：图片靠右在文字气泡上方，2–4 张两列；文件同 #27 文件卡
async function userAtts(parent, lang, imgs, files, and) {
  const col = AL(parent, "用户附件", "VERTICAL", { gap: 6, cross: "MAX" }); fillW(col);
  if (imgs.length) {
    const cell = and ? 118 : 150;
    const grid = AL(col, `图片网格 · ${imgs.length} 张`, "HORIZONTAL", { gap: 4 });
    for (const g of imgs) box(grid, "图片", cell, cell, grad(g[0], g[1]), 14);
  }
  for (const [name, meta] of files) {
    const c = AL(col, "文件卡 · " + name, "HORIZONTAL", { gap: 10, pad: [10, 14, 10, 10], fill: solid("#FFFFFF"), r: 16, stroke: "#E3E5E8", cross: "CENTER" });
    c.primaryAxisSizingMode = "FIXED"; c.resize(and ? 240 : 300, c.height); c.counterAxisSizingMode = "AUTO";
    fileBadge(c, name, 40);
    const m = AL(c, "名称与类型", "VERTICAL", { gap: 1 }); fillW(m);
    await TS(m, name, "type-card-title", INK, { maxLines: 1 });
    await TS(m, meta, "type-caption", TER, { maxLines: 1 });
  }
}
// ---------- 输入栏 ----------
// o: { and, text, atts, slot: mic|send|sendOff|stop, tip, slash, drop, padX }
async function composer(parent, lang, o) {
  const t = L[lang];
  const w = AL(parent, "输入区", "VERTICAL", { pad: [8, o.padX, 12, o.padX] }); fillW(w);
  if (o.slash) {
    const m = AL(w, "斜杠菜单", "VERTICAL", { pad: [4, 0, 4, 0], fill: solid("#FFFFFF"), r: 18, stroke: "#E3E5E8" }); fillW(m);
    m.effects = SHADOW;
    let i = 0;
    for (const [cmd, desc] of t.slash) {
      const r = AL(m, "命令 · " + cmd, "HORIZONTAL", { gap: 12, pad: [10, 16, 10, 16], cross: "CENTER", fill: i === 0 ? solid("#000000", 0.05) : null }); fillW(r);
      const c = AL(r, "命令名", "HORIZONTAL"); c.counterAxisSizingMode = "AUTO"; c.primaryAxisSizingMode = "FIXED"; c.resize(o.and ? 104 : 120, 10); c.counterAxisSizingMode = "AUTO";
      await TS(c, cmd, ST["type-code"] ? "type-code" : "type-body", BLUE);
      const d = await TS(r, desc, "type-body", SEC, { maxLines: 1 }); d.layoutSizingHorizontal = "FILL";
      if (i === 0 && !o.and) { const k = AL(r, "Tab 提示", "HORIZONTAL", { pad: [1, 6, 1, 6], r: 5, stroke: "#D5D7DA" }); await TS(k, "Tab", "type-caption", TER); }
      i++;
    }
    w.itemSpacing = 6;
  }
  if (o.tip) { const tp = AL(w, "麦克风提示（约 2 秒后消失）", "HORIZONTAL", { pad: [0, 12, 6, 12] }); fillW(tp); await TS(tp, t.micTip, "type-caption", SEC); }
  const c = AL(w, o.drop ? "输入框（拖动经过，描边高亮）" : "输入框", "VERTICAL", { fill: solid(o.and ? FILLG : "#FFFFFF"), r: o.and ? 28 : 24, stroke: o.and ? null : "#E3E5E8" }); fillW(c);
  if (!o.and) c.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.06 }, offset: { x: 0, y: 2 }, radius: 10, spread: 0, visible: true, blendMode: "NORMAL" }];
  if (o.drop) { c.strokes = [solid(BLUE)]; c.strokeWeight = 1.5; }
  if (o.atts && o.atts.length) {
    const s = AL(c, "已选附件条（横向可滚）", "HORIZONTAL", { gap: 8, pad: [6, 10, 0, 10], cross: "MAX" }); fillW(s); s.clipsContent = true;
    for (const a of o.atts) await attItem(s, lang, a);
  }
  const row = AL(c, "输入行", "HORIZONTAL", { gap: 4, pad: [o.and ? 4 : 6, 6, o.and ? 4 : 6, 6], cross: "MAX" }); fillW(row);
  const d = o.and ? 40 : 34;
  const add = box(row, "添加附件（+）", d, d, null, d / 2); ic(add, "plus", 22, SEC, 1.8);
  const tx = AL(row, "文字", "HORIZONTAL", { pad: [o.and ? 9 : 7, 6, o.and ? 9 : 7, 6], cross: "CENTER" }); fillW(tx);
  if (o.text) { const tt = await TS(tx, o.text, "type-body", INK); tt.layoutSizingHorizontal = "FILL"; tt.textAutoResize = "HEIGHT"; }
  else await TS(tx, t.ph, "type-body", TER);
  if (o.slot === "mic") { const m = box(row, "语音输入（麦克风）", d, d, null, d / 2); ic(m, "mic", 22, SEC, 1.7); }
  else if (o.slot === "stop") { const s = box(row, "停止回复", d, d, solid(INK), d / 2); const q = figma.createRectangle(); q.name = "停止方块"; q.resize(12, 12); q.cornerRadius = 2.5; q.fills = [solid("#FFFFFF")]; s.appendChild(q); }
  else { const on = o.slot === "send"; const s = box(row, on ? "发送" : "发送（不可用）", d, d, solid(on ? BLUE : OFF), d / 2); ic(s, "send", 18, on ? "#FFFFFF" : TER, 2.2); }
  return c;
}
async function chatBody(sc, lang, kind, o) {
  const t = L[lang], en = lang === "en";
  const m = AL(sc, "消息列表", "VERTICAL", { gap: 6, pad: [12, o.padX, 12, o.padX] }); fillW(m);
  if (kind === "none") return;
  for (const [who, text] of t.hist) await bubble(m, text, who, o.maxW);
  if (kind === "hist") return;
  const gap = AL(m, "间隔", "HORIZONTAL"); gap.resize(1, 10);
  if (kind !== "failed") await userAtts(m, lang, [A.img1[5], A.img3[5]], [[en ? "lease.pdf" : "租房合同.pdf", "PDF · 2.4 MB"]], o.and);
  await bubble(m, t.ask, "user", o.maxW);
  if (kind === "failed") {
    const r = AL(m, "发送失败行", "HORIZONTAL", { gap: 6, align: "MAX", pad: [0, 6, 0, 6] }); fillW(r);
    await TS(r, t.failNet, "type-caption", RED); await TS(r, t.resend, "type-card-title", RED);
  } else await bubble(m, kind === "replying" ? t.partial : t.reply, "agent", o.maxW);
}
// ---------- 屏幕 ----------
// [帧名, 消息 hist|sent|replying|failed|none, 输入栏参数, 浮层 menu|toast:<key>]
const S = {
  empty: ["空 · 占位「消息」+ 麦克风", "hist", { slot: "mic" }],
  typing: ["多行输入 · 发送键", "hist", { text: "typing", slot: "send" }],
  plusMenu: ["点 + · 照片 / 文件", "hist", { slot: "mic" }, "menu"],
  drop: ["拖文件进来 · 输入框描边高亮（点 + 直接弹系统文件框）", "hist", { slot: "mic", drop: true }],
  attaching: ["附件上传中 · 传完前不能发送", "hist", { text: "ask", atts: ["lease", "img1", "img2"], slot: "sendOff" }],
  attachErr: ["附件没传上去 · 点一下重传", "hist", { text: "ask", atts: ["lease", "img1", "sheet"], slot: "send" }],
  tooBig: ["单个超过 4 GB · 当场拒收", "hist", { atts: ["lease"], slot: "send" }, "toast:tooBig"],
  tooMany: ["超过 10 个附件 · 当场拒收", "hist", { atts: ["img1", "img3", "lease", "img1", "img3", "lease"], slot: "send" }, "toast:tooMany"],
  slash: ["输入 / · 命令菜单（点选补全，不直接发）", "hist", { text: "/", slot: "send", slash: true }],
  mic: ["点麦克风 · 提示语音输入还没开通", "hist", { slot: "mic", tip: true }],
  replying: ["回复中 · 停止键（新写的字留在框里）", "replying", { text: "draft", slot: "stop" }],
  sent: ["已发出 · 用户气泡里的图片与文件", "sent", { slot: "mic" }],
  failed: ["发送失败 · 重发", "failed", { slot: "mic" }],
  offline: ["没连上 · 发送灰掉、附件等待上传", "hist", { text: "ask", atts: ["waitF"], slot: "sendOff" }],
  share: ["从其他 App 分享进来 · 预填不自动发", "none", { text: "shareText", atts: ["img1"], slot: "send" }],
};
const ZH_AND = ["empty", "typing", "plusMenu", "attaching", "attachErr", "tooBig", "tooMany", "slash", "mic", "replying", "sent", "failed", "offline", "share"];
const ZH_MAC = ["empty", "typing", "drop", "attaching", "attachErr", "tooBig", "tooMany", "slash", "mic", "replying", "sent", "failed", "offline"];
const EN_AND = ["empty", "plusMenu", "attaching", "slash", "replying", "sent", "failed"];
const EN_MAC = ["empty", "attaching", "slash", "replying", "sent", "failed"];
const p1 = await figma.getNodeByIdAsync("1:2"); await p1.loadAsync();
const p2 = await figma.getNodeByIdAsync("1:3"); await p2.loadAsync();
const barSet = await figma.getNodeByIdAsync("61:62");
const barOf = k => barSet && barSet.children.find(v => v.name === "选中=" + k);
const navComp = await figma.getNodeByIdAsync("121:274");
const avatarSrc = await figma.getNodeByIdAsync("78:223");
const BG_AND = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("45:2")).fills));
const BG_MAC = JSON.parse(JSON.stringify((await figma.getNodeByIdAsync("20:2")).fills));
async function circleBtn(parent, name, k) { const b = box(parent, name, 44, 44, solid("#FFFFFF"), 22); b.strokes = [solid("#000000", 0.08)]; b.strokeWeight = 1; ic(b, k, 20, INK, k === "more" ? 2.8 : 1.8); return b; }
async function andTop(f) {
  const sb = AL(f, "状态栏", "HORIZONTAL", { pad: [10, 24, 4, 24] }); fillW(sb); await TS(sb, "19:28", "type-caption", INK);
  const t = AL(f, "顶部栏", "HORIZONTAL", { pad: [6, 14, 6, 14], cross: "CENTER" }); fillW(t);
  await circleBtn(t, "菜单（汉堡）", "menu"); spacer(t);
  if (avatarSrc) { const a = avatarSrc.clone(); t.appendChild(a); for (const x of a.findAll(n => n.type === "TEXT" && /Muse/.test(n.characters))) { await figma.loadFontAsync(x.fontName); x.characters = x.characters.replace(/Muse/g, "Puse"); for (const p of a.findAll(n => n.name === "标题胶囊")) p.fills = []; } }
  spacer(t); await circleBtn(t, "更多选项（⋯）", "more");
}
const rel = (n, f) => [n.absoluteBoundingBox.x - f.absoluteBoundingBox.x, n.absoluteBoundingBox.y - f.absoluteBoundingBox.y];
async function plusMenu(f, lang, comp) {
  const t = L[lang];
  const m = AL(f, "+ 菜单（照片 / 文件）", "VERTICAL", { pad: [6, 0, 6, 0], fill: solid("#FFFFFF"), r: 16 }); m.layoutPositioning = "ABSOLUTE"; m.effects = SHADOW;
  for (const [k, s] of [["photo", t.photos], ["file", t.files]]) {
    const r = AL(m, "菜单项 · " + s, "HORIZONTAL", { gap: 12, pad: [12, 20, 12, 16], cross: "CENTER" });
    r.primaryAxisSizingMode = "FIXED"; r.resize(180, r.height); r.counterAxisSizingMode = "AUTO";
    ic(r, k, 18, SEC, 1.7); await TS(r, s, "type-body", INK);
  }
  const add = comp.findOne(n => n.name === "添加附件（+）");
  const [ax, ay] = rel(add, f);
  m.x = Math.round(ax); m.y = Math.round(ay - m.height - 8);
  add.fills = [solid("#000000", 0.08)];
}
async function screen(and, lang, key) {
  const [label, msgs, co, ov] = S[key], t = L[lang];
  const pg = and ? p2 : p1, W = and ? 412 : 1440, H = and ? 915 : 900;
  const f = figma.createFrame(); pg.appendChild(f);
  f.name = `${PFX}${and ? "Android" : "桌面"} · ${lang === "zh" ? "中文" : "English"} · ${label}`;
  f.fills = and ? BG_AND : BG_MAC; f.clipsContent = true;
  f.layoutMode = and ? "VERTICAL" : "HORIZONTAL"; f.primaryAxisSizingMode = "FIXED"; f.counterAxisSizingMode = "FIXED"; f.resize(W, H);
  let col = f, navW = 0;
  if (!and) {
    const nav = navComp ? navComp.createInstance() : AL(f, "侧边栏", "VERTICAL"); f.appendChild(nav);
    if (navComp) for (const r of nav.findAll(n => n.name.startsWith("选项卡 / "))) r.fills = /^选项卡 \/ .*聊天$/.test(r.name) ? [solid("#000000", 0.06)] : [];
    nav.layoutSizingVertical = "FILL"; navW = nav.width;
    col = AL(f, "主栏", "VERTICAL", { cross: "CENTER", pad: [28, 32, 20, 32] }); col.layoutSizingHorizontal = "FILL"; col.layoutSizingVertical = "FILL";
  } else await andTop(f);
  const sc = AL(col, and ? "滚动区" : "内容栏 760", "VERTICAL", { pad: [0, 0, 12, 0] });
  if (and) { fillW(sc); sc.layoutSizingVertical = "FILL"; sc.clipsContent = true; }
  else { sc.counterAxisSizingMode = "FIXED"; sc.resize(760, 10); sc.primaryAxisSizingMode = "AUTO"; }
  await chatBody(sc, lang, msgs, { padX: and ? 12 : 0, and, maxW: and ? 320 : 560 });
  const o = { ...co, and, padX: and ? 2 : 0, atts: (co.atts || []).map(k => A[lang === "en" && A[k + "En"] ? k + "En" : k]), text: co.text === "/" ? "/" : co.text ? t[co.text] : null };
  let comp;
  if (and) comp = await composer(f, lang, o);
  else { spacer(col, "V"); const w = AL(col, "输入栏 760", "VERTICAL"); w.counterAxisSizingMode = "FIXED"; w.resize(760, 10); w.primaryAxisSizingMode = "AUTO"; comp = await composer(w, lang, o); }
  const bar = and && barOf("聊天");
  if (bar) { const b = bar.createInstance(); f.appendChild(b); fillW(b); }
  const cx = and ? W / 2 : navW + (W - navW) / 2;
  if (ov === "menu") await plusMenu(f, lang, comp);
  else if (ov && ov.startsWith("toast:")) { const [, cy] = rel(comp, f); await toast(f, t[ov.slice(6)], cx, H - cy + 12); }
  return f;
}
// 幂等：删两页上本项的顶层节点
for (const pg of [p1, p2]) for (const n of [...pg.children]) if (n.name.startsWith(PFX)) n.remove();
const out = [];
for (const and of [true, false]) {
  const pg = and ? p2 : p1, W = and ? 412 : 1440, GAP = and ? 80 : 120;
  const bottom = Math.max(0, ...pg.children.map(n => n.y + n.height)), left = Math.min(...pg.children.map(n => n.x));
  const label = figma.createText(); pg.appendChild(label); label.fontName = BD; label.fontSize = 40; label.fills = [solid(INK)];
  label.characters = "输入框 · 各状态（规格 specs/chat-composer.md §2；F35 F24 F23 F14）"; label.name = PFX + "标题"; label.x = left; label.y = bottom + 240;
  let y = label.y + 120;
  for (const [lang, keys] of [["zh", and ? ZH_AND : ZH_MAC], ["en", and ? EN_AND : EN_MAC]]) {
    let x = left, rowH = 0;
    for (const k of keys) {
      const f = await screen(and, lang, k); f.x = x; f.y = y; x += W + GAP; rowH = Math.max(rowH, f.height);
      out.push({ id: f.id, name: f.name });
    }
    y += rowH + 200;
  }
}
return { bar: !!barSet, nav: !!navComp, avatar: !!avatarSrc, styles: Object.keys(ST).length, n: out.length, frames: out };
