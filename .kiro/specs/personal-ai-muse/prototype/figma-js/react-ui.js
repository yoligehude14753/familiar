// 干什么：react-ui 原型画面：桌面（`1 macOS` 页）悬停栏 / 心情选择器 / 右键菜单 / 窄屏 ⋯ / 两侧心情徽标 / 引用回复 / 跳回原消息；
//         Android（`2 Android` 页）长按浮层贴着被按的气泡（Puse、自己、长气泡翻面）/ 底部弹层选择器 / 徽标与引用。中文全套，关键页补 English
// 怎么跑：sh react-ui-run.sh react-ui（拼 react-ui-lib.js + 本文件）；幂等：只删再建名字以 "react-ui/" 开头的顶层节点，不碰其他帧
// 需要：文件 UmuhRkGShhFgNfXJaKD1ag；规格 specs/agent-react-ui.md RU-W1–W4 RU-A1 RU-M3 RU-M4 RU-E1–E5 RU-Q1–Q5 RU-C1 §9
// 拆 emoji：变体选择符 FE0F 并入前一个字符
const emojis = s => Array.from(s).reduce((a, ch) => (ch === "\uFE0F" && a.length ? (a[a.length - 1] += ch) : a.push(ch), a), []);
const QUICK = ["👍", "❤️", "😂", "😮", "😢", "🙏"];
const CATS = [["😀", "笑脸和人物", "Smileys & People", "😀😃😄😁😆😅🤣😂🙂🙃😉😊😇🥰😍🤩😘😗😚😙😋😛😜🤪😝🤑🤗🤭🤫🤔🤐🤨😐😑"],
  ["👍", "手势", "Hand Gestures", "👋🤚✋🖖👌🤌🤏🤞🤟🤘🤙👈👉👆👇👍👎✊👊🤛🤜👏🙌👐🤲🤝🙏💅🤳💪"],
  ["❤️", "爱心", "Hearts", "❤️🧡💛💚💙💜🖤🤍🤎💔💕💞💓💗💖💘"], ["🐶", "动物与自然", "", ""], ["🍎", "美食饮品", "", ""],
  ["⚽", "活动", "", ""], ["✈️", "旅行与地点", "", ""], ["💯", "符号", "", ""]].map(c => [c[0], c[1], c[2], emojis(c[3])]);
const TX = {
  zh: { time: "今天 14:05", react: "留下心情", reply: "回复", copy: "复制", del: "删除", select: "选择文本", more: "更多选项", dismiss: "忽略引用", placeholder: "消息",
    replying: w => `正在回复 ${w === "self" ? "你自己" : "Puse"}`, youTo: "你回复了 Puse", youSelf: "你回复了你自己", puseTo: "Puse 回复了你", gone: "消息已删除",
    u1: "周六天气怎么样？想出去走走", a1: "周六晴，最高 22°C，下午风小，适合去江边散步。要不要顺便找家咖啡馆歇脚？",
    u2: "好啊，找一家能看书、安静点的", a2: "推荐两家：「慢读」在江边步行 5 分钟，下午人少；「一页」有长桌和插座，适合待久一点。",
    u3: "第一家几点开门？", a3: "「慢读」10 点开门，周末 9 点半。", u4: "那我周六十点过去", a4: "好，周五晚上我提醒你带书。",
    long: "整理好了，下周的安排如下：\n\n周一上午交季度报告初稿，下午和设计组对一下首页改版。\n周二全天在外面拜访客户，记得带样品和报价单。\n周三上午例会，下午空出来写方案。\n周四晚上和朋友吃饭，七点在老地方。\n周五下午体检，前一晚十点后不要吃东西。\n周末没有安排，天气好的话可以去江边走走。",
    title: "react-ui：消息操作只留 心情 / 回复 / 复制；心情两侧都显示；引用回复带预览、引用块和跳回" },
  en: { time: "Today at 2:05 PM", react: "React", reply: "Reply", copy: "Copy", del: "Delete", select: "Select text", more: "More options", dismiss: "Dismiss quote", placeholder: "Message",
    replying: w => `Replying to ${w === "self" ? "yourself" : "Puse"}`, youTo: "You replied to Puse", youSelf: "You replied to yourself", puseTo: "Puse replied to you", gone: "Message deleted",
    u1: "What's the weather like on Saturday? I want to get out", a1: "Sunny on Saturday, up to 22°C with light wind in the afternoon. Good for a walk by the river. Want a café to rest at, too?",
    u2: "Sure, somewhere quiet where I can read", a2: "Two picks: Slow Read is a 5-minute walk from the river and quiet in the afternoon; One Page has long tables and outlets if you want to stay a while.",
    u3: "When does the first one open?", a3: "Slow Read opens at 10, and 9:30 on weekends.", u4: "I'll head over at ten on Saturday", a4: "Got it. I'll remind you Friday night to bring a book.",
    long: "Here's next week:\n\nMonday morning, send the quarterly report draft; afternoon, sync with design on the home page.\nTuesday, client visits all day. Bring samples and the quote.\nWednesday morning standup, afternoon kept free for the proposal.\nThursday dinner with friends at seven.\nFriday afternoon checkup, nothing to eat after ten the night before.\nThe weekend is open.",
    title: "" },
};
const pages = figma.root.children; for (const p of pages) await p.loadAsync();
const PG = k => pages.find(p => p.name.startsWith(k + " "));
const out = { frames: [], skipped: [] };
const label = async (page, s, x, y) => { const t = await TS(page, s, "type-caption", SEC, { w: 400 }); t.name = PFX + "说明"; t.x = x; t.y = y; return t; };
function screen(page, name, W, H, x, y) {
  const f = figma.createFrame(); f.name = PFX + name; f.resize(W, H); f.x = x; f.y = y; f.fills = [solid(PAGE)]; f.clipsContent = true; page.appendChild(f);
  out.frames.push({ id: f.id, name: f.name, page: page.name }); return f;
}
const at = (n, x, y) => { n.x = x; n.y = y; return n; };

// ---------- 桌面（web / macOS WKWebView）：720×520 聊天区，气泡最大宽 min(85%, 100% − 148)，栏在气泡旁 8px、垂直居中 ----------
const DW = 720, DH = 520, DMAX = 480;
async function desk(page, L, x0, y0, which) {
  const X = TX[L], made = [];
  let x = x0;
  const next = async (name, note, fn, W = DW, H = DH) => {
    const f = screen(page, `桌面 · ${L === "zh" ? "中文" : "English"} · ${name}`, W, H, x, y0); await fn(f, W, H);
    await label(page, note, x, y0 + H + 16); x += W + 80; made.push(f);
  };
  // D1 Puse 消息悬停：栏在右侧 8px，心情 / 回复 / 复制，悬停键下方 tooltip
  if (which.includes(1)) await next("悬停栏（Puse 消息）", "RU-W1 鼠标在 Puse 消息上：栏在气泡右侧 8px、垂直居中；心情 · 回复 · 复制；tooltip 在下方、0 延迟", async f => {
    const u = at(await bubble(f, "user", X.u1, DMAX), 0, 64); u.x = DW - 40 - u.width;
    const a = at(await bubble(f, "agent", X.a1, DMAX), 40, 140);
    const r = rail(f, ["emoji", "reply", "copy"], "reply"); r.x = a.x + a.width + 8; r.y = a.y + (a.height - 28) / 2;
    const tt = await tooltip(f, X.reply); tt.x = r.x + 30 + 14 - tt.width / 2; tt.y = r.y + 34;
  });
  // D2 用户消息悬停：栏在气泡左侧，从左到右 复制 · 回复；没有心情入口
  if (which.includes(2)) await next("悬停栏（自己的消息）", "RU-W1 鼠标在自己的消息上：栏在气泡左侧，复制 · 回复；自己的消息没有心情入口", async f => {
    const a = at(await bubble(f, "agent", X.a1, DMAX), 40, 64);
    const u = at(await bubble(f, "user", X.u2, DMAX), 0, a.y + a.height + 24); u.x = DW - 40 - u.width;
    const r = rail(f, ["copy", "reply"], "copy"); r.x = u.x - 8 - r.width; r.y = u.y + (u.height - 28) / 2;
    const tt = await tooltip(f, X.copy); tt.x = r.x + 14 - tt.width / 2; tt.y = r.y + 34;
  });
  // D3 点栏上的笑脸 → 快捷心情胶囊；点「+」→ 完整选择器（340×360，8 类页签，无搜索）
  if (which.includes(3)) await next("心情胶囊与完整选择器", "RU-E1 快捷 6 个 👍❤️😂😮😢🙏 + 「+」；RU-E2 点「+」在上方弹出 340×360 选择器，8 类页签、8 列、已选加内圈和 ✓；Esc 回到「+」", async (f, W, H) => {
    const a = at(await bubble(f, "agent", X.a3, DMAX), 40, H - 120);
    const r = rail(f, ["emoji", "reply", "copy"], "emoji"); r.x = a.x + a.width + 8; r.y = a.y + (a.height - 28) / 2;
    const c = capsule(f, "👍"); c.x = 40; c.y = a.y - c.height - 8;
    const p = await picker(f, L, 340, 36, "👍", false); p.x = Math.min(c.x + c.width - 38, DW - 356); p.y = c.y - 8 - 360;
  }, DW, 600);
  // D4 右键菜单：锚在鼠标点，时间行 → 快捷心情行 → 分隔线 → 回复 → 复制 → 删除（红）
  if (which.includes(4)) await next("右键菜单", "RU-W3 RU-M4 右键 / ContextMenu 键 / Shift+F10：时间行 → 快捷心情 → 分隔线 → 回复 · 复制 · 删除；有选中文字时不拦截系统菜单", async f => {
    const u = at(await bubble(f, "user", X.u2, DMAX), 0, 48); u.x = DW - 40 - u.width;
    const a = at(await bubble(f, "agent", X.a2, DMAX), 40, u.y + u.height + 16);
    const m = await menu(f, L, [["reply", X.reply], ["copy", X.copy], ["trash", X.del, true]], { quick: true, hot: "reply", w: 248 }); m.x = a.x + 180; m.y = a.y + 30;
  });
  // D5 窄屏（聊天区 ≤480）：栏收成一个 ⋯，下拉内容同右键菜单
  if (which.includes(5)) await next("窄屏 ⋯ 菜单", "RU-W2 聊天区 ≤480 进入窄屏、≥496 退出：栏只有 ⋯（更多选项），下拉同右键菜单", async (f, W) => {
    const a = at(await bubble(f, "agent", X.a2, W - 44 - 32 - 8), 16, 48);
    const r = rail(f, ["more"], "more"); r.x = a.x + a.width + 6; r.y = a.y + (a.height - 28) / 2;
    const m = await menu(f, L, [["reply", X.reply], ["copy", X.copy], ["trash", X.del, true]], { quick: true, w: 248 }); m.x = W - 16 - 248; m.y = r.y + 34;
  }, 420, DH);
  // D6 两侧心情徽标：Puse 回给我的（只读，用户气泡右下）+ 我点给 Puse 的（点击撤销）
  if (which.includes(6)) await next("两侧心情徽标", "RU-E4 我点给 Puse 的心情挂在 Puse 气泡右下，点它撤销；RU-E5 Puse 回给我的心情挂在我的气泡右下，只读（F28）", async f => {
    const u = at(await bubble(f, "user", X.u1, DMAX), 0, 48); u.x = DW - 40 - u.width; badge(f, u, "👍");
    const a = at(await bubble(f, "agent", X.a1, DMAX), 40, u.y + u.height + 32); badge(f, a, "❤️");
    const u2 = at(await bubble(f, "user", X.u4, DMAX), 0, a.y + a.height + 32); u2.x = DW - 40 - u2.width; badge(f, u2, "🙏");
    const a2 = at(await bubble(f, "agent", X.a4, DMAX), 40, u2.y + u2.height + 32);
  });
  // D7 引用回复：气泡外眉标 + 压在气泡下的引用条（两侧）+ 被删的占位 + 输入框上方预览卡
  if (which.includes(7)) await next("引用回复", "RU-Q1 输入框上方「正在回复」预览卡，✕ / Esc 取消；RU-Q3 眉标 + 引用条压在气泡下 16；RU-Q5 Puse 的引用回复同样显示（F28）；被删的写「消息已删除」、不可点", async f => {
    const q1 = await quoted(f, "user", X.youTo, X.a2, X.u3, DMAX); q1.g.x = DW - 40 - q1.g.width; q1.g.y = 24;
    const q2 = await quoted(f, "agent", X.puseTo, X.u3, X.a3, DMAX); q2.g.x = 40; q2.g.y = q1.g.y + q1.g.height + 20;
    const q3 = await quoted(f, "user", X.youTo, X.gone, X.u4, DMAX, { gone: true }); q3.g.x = DW - 40 - q3.g.width; q3.g.y = q2.g.y + q2.g.height + 20;
    const c = await composer(f, L, "self", X.u4, DW - 80, true); c.x = 40; c.y = DH - c.height - 16;
  }, DW, 600);
  // D8 点引用条跳回原消息：滚到居中，整条闪 2 秒（accent 12% 底、圆角 12）
  if (which.includes(8)) await next("点引用跳回原消息", "RU-Q4 点引用条：滚到原消息居中，整条闪 2 秒（accent 12%，10%–60% 保持后淡出，圆角 12）；不在已加载范围先往前翻页", async f => {
    const hl = figma.createRectangle(); hl.name = "定位高亮"; f.appendChild(hl);
    const a = at(await bubble(f, "agent", X.a2, DMAX), 40, 150);
    hl.resize(DW - 32, a.height + 16); hl.x = 16; hl.y = a.y - 8; hl.cornerRadius = 12; hl.fills = [solid(ACC, 0.12)];
    const u = at(await bubble(f, "user", X.u2, DMAX), 0, 80); u.x = DW - 40 - u.width;
    const q = await quoted(f, "user", X.youTo, X.a2, X.u3, DMAX); q.g.x = DW - 40 - q.g.width; q.g.y = a.y + a.height + 60;
  });
  return made;
}

// ---------- Android：412×915；顶栏 0–104，消息列表可见区 104 → 输入框上沿；长按浮层只贴消息列表可见区 ----------
const AW = 412, AH = 915, AMAX = 320, TOP = 104;
async function header(f) {
  const h = figma.createFrame(); h.name = "状态栏与顶栏"; h.resize(AW, TOP); h.fills = [solid(PAGE)]; f.appendChild(h); h.x = 0; h.y = 0;
  at(await TS(h, "9:41", "type-caption", INK, { md: true }), 24, 14);
  const m = box(h, "菜单", 40, 40, null, 20); at(m, 8, 52); icon(m, "menu", INK, 22);
  at(await TS(h, "Puse", "type-card-title", INK), 56, 60);
  return h;
}
async function plainComposer(f, L) {
  const c = AL(f, "输入区", "HORIZONTAL", { gap: 8, pad: [10, 10, 10, 16], fill: WHITE, r: 26, cross: "CENTER" }); c.strokes = [solid(LINE)]; c.strokeWeight = 1;
  c.primaryAxisSizingMode = "FIXED"; c.resize(AW - 24, 52);
  const ph = await TS(c, TX[L].placeholder, "type-body", TER); ph.layoutGrow = 1; const s = box(c, "发送", 32, 32, ACC, 16); icon(s, "send", WHITE, 18);
  return at(c, 12, AH - 16 - 52);
}
async function android(page, L, x0, y0, which) {
  const X = TX[L], made = []; let x = x0;
  const next = async (name, note, fn) => {
    const f = screen(page, `Android · ${L === "zh" ? "中文" : "English"} · ${name}`, AW, AH, x, y0); await fn(f);
    await label(page, note, x, y0 + AH + 16); x += AW + 80; made.push(f);
  };
  const LB = AH - 16 - 52 - 8; // 列表可见区下沿（输入框上方）
  const items = [["reply", X.reply], ["copy", X.copy], ["select", X.select], ["trash", X.del, true]];
  // A1 长按 Puse 的气泡：压暗只露这条气泡；上方心情胶囊、下方菜单卡，都与气泡左缘对齐
  if (which.includes(1)) await next("长按 Puse 的消息", "RU-A1 长按：全屏压暗、只露被按的气泡（不移动不放大）；上方 12dp 心情胶囊（40dp 按钮），下方 8dp 菜单卡：时间 · 回复 · 复制 · 选择文本 · 删除；与气泡同侧对齐（F27：不再跑到左上角）", async f => {
    await header(f);
    const u = at(await bubble(f, "user", X.u1, AMAX), 0, 132); u.x = AW - 16 - u.width;
    const a = at(await bubble(f, "agent", X.a1, AMAX), 16, u.y + u.height + 260);
    const u2 = at(await bubble(f, "user", X.u2, AMAX), 0, a.y + a.height + 16); u2.x = AW - 16 - u2.width;
    await plainComposer(f, L);
    scrim(f, rel(a, f), 20);
    const c = capsule(f, null, 40, 24); c.x = Math.max(8, a.x); c.y = a.y - 12 - c.height;
    const m = await menu(f, L, items, { rowH: 48 }); m.x = a.x; m.y = a.y + a.height + 8;
  });
  // A2 长按自己的气泡：没有心情胶囊，菜单卡右对齐
  if (which.includes(2)) await next("长按自己的消息", "RU-A1 RU-M3 长按自己的消息：只有菜单卡，右对齐气泡；时间 · 回复 · 复制 · 选择文本 · 删除；没有心情", async f => {
    await header(f);
    const a = at(await bubble(f, "agent", X.a1, AMAX), 16, 132);
    const u = at(await bubble(f, "user", X.u2, AMAX), 0, a.y + a.height + 180); u.x = AW - 16 - u.width;
    await plainComposer(f, L);
    scrim(f, rel(u, f), 20);
    const m = await menu(f, L, items, { rowH: 48 }); m.x = u.x + u.width - m.width; m.y = u.y + u.height + 8;
  });
  // A3 长气泡顶部滚出可见区：只露可见部分（上沿圆角 0），上方放不下 → 胶囊和菜单翻到下方
  if (which.includes(3)) await next("长按长消息（上方放不下）", "RU-A1-2/4/5 气泡顶部在顶栏下面：可见框 = 气泡 ∩ 消息列表可见区，截断一侧圆角 0；上方放不下就把胶囊和菜单翻到下方，不压顶栏和输入框", async f => {
    const a = await bubble(f, "agent", X.long, AMAX); at(a, 16, 0); a.y = 400 - a.height;
    const u = at(await bubble(f, "user", X.u4, AMAX), 0, 416); u.x = AW - 16 - u.width;
    await header(f); await plainComposer(f, L);
    const v = rel(a, f), top = Math.max(v.y, TOP); scrim(f, { x: v.x, y: top, w: v.w, h: v.y + v.h - top }, 20, v.y < TOP ? "top" : null);
    const c = capsule(f, null, 40, 24); c.x = a.x; c.y = v.y + v.h + 12;
    const m = await menu(f, L, items, { rowH: 48 }); m.x = a.x; m.y = c.y + c.height + 8;
    if (m.y + m.height > LB) out.skipped.push("A3 菜单超出可见区");
  });
  // A4 点「+」：底部弹层完整选择器（屏高 60%，8 列，格 48dp），遮罩保留
  if (which.includes(4)) await next("完整心情选择器", "RU-E2 胶囊上点「+」：底部弹层，高 60%，分类页签 + 8 列网格、无搜索；选中即生效并关闭弹层和浮层", async f => {
    await header(f);
    const a = at(await bubble(f, "agent", X.a1, AMAX), 16, 140);
    await plainComposer(f, L);
    const d = figma.createRectangle(); d.name = "压暗"; d.resize(AW, AH); d.fills = [{ type: "SOLID", color: { r: 0, g: 0, b: 0 }, opacity: 0.32 }]; f.appendChild(d);
    const p = await picker(f, L, AW, 48, "👍", true); p.primaryAxisSizingMode = "FIXED"; p.resize(AW, Math.round(AH * 0.6)); p.clipsContent = true;
    p.bottomLeftRadius = 0; p.bottomRightRadius = 0; p.x = 0; p.y = AH - p.height;
  });
  // A5 两侧心情徽标 + 引用块 + 输入框上方预览卡
  if (which.includes(5)) await next("心情徽标与引用回复", "RU-E4/E5 两侧心情徽标（Puse 回给我的只读，F28）；RU-Q3/Q5 眉标 + 引用条，点击跳回原消息；RU-Q1 输入框上方「正在回复」预览卡，点回复后弹键盘", async f => {
    await header(f);
    const u = at(await bubble(f, "user", X.u1, AMAX), 0, 124); u.x = AW - 16 - u.width; badge(f, u, "👍");
    const a = at(await bubble(f, "agent", X.a1, AMAX), 16, u.y + u.height + 32); badge(f, a, "❤️");
    const q1 = await quoted(f, "user", X.youTo, X.a1, X.u2, AMAX); q1.g.x = AW - 16 - q1.g.width; q1.g.y = a.y + a.height + 32;
    const q2 = await quoted(f, "agent", X.puseTo, X.u2, X.a2, AMAX); q2.g.x = 16; q2.g.y = q1.g.y + q1.g.height + 16;
    const c = await composer(f, L, "agent", X.a2, AW - 24, false); c.x = 12; c.y = AH - 16 - c.height;
    if (q2.g.y + q2.g.height > c.y - 8) out.skipped.push("A5 内容压到输入框");
  });
  return made;
}

// ---------- 放置：每页先删本脚本旧节点，再放到页底下方 200；中文一行、English 一行 ----------
for (const [k, fn, zh, en] of [["1", desk, [1, 2, 3, 4, 5, 6, 7, 8], [1, 3, 4, 6, 7]], ["2", android, [1, 2, 3, 4, 5], [1, 5]]]) {
  const page = PG(k); if (!page) { out.skipped.push("没有页 " + k); continue; }
  for (const n of page.children.filter(n => n.name.startsWith(PFX))) n.remove();
  const y0 = Math.max(0, ...page.children.map(n => n.y + n.height)) + 200;
  const t = await TS(page, TX.zh.title, "type-section", INK); t.name = PFX + "标题"; t.x = 0; t.y = y0;
  const r1 = await fn(page, "zh", 0, y0 + 80, zh);
  const y1 = Math.max(...r1.map(f => f.y + f.height)) + 160;
  await fn(page, "en", 0, y1, en);
}
return out;
