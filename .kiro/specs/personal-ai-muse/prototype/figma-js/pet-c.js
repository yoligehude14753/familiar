// 干什么：「7 噗噗形象」页第 5 节：放进界面（Android 聊天顶栏、一轮对话里形象怎么变、点头像进的小窝、各尺寸）
// 怎么跑：python3 pet-build.py && sh pet-run.sh pet-c
// 需要：pet-lib.js、SVG（mood-*、action-wave）；顶栏布局照 A1 聊天（45:2）：左菜单、中间头像 + 名字胶囊、右 ⋯
const S5 = section("噗噗 / 05 放进界面", 0, 4560, 1800, 1300);
head(S5, "放进界面", "顶栏中间 56px（Muse 的位置）；状态文字只在想和干活时出现（“努力工作中”）。点头像打开小窝（Today 的“头像即主页”）。");
function phone(x, y, name) {
  const f = figma.createFrame(); f.name = name; f.x = x; f.y = y; f.resize(412, 915);
  f.fills = [solid("#FFFFFF")]; f.cornerRadius = 40; f.clipsContent = true;
  f.strokes = [solid("#E8E3DC")]; f.strokeWeight = 1; S5.appendChild(f); return f;
}
function topbar(f, key, status) {
  const b = (x, s) => { const c = figma.createEllipse(); c.resize(42, 42); c.x = x; c.y = 44; c.fills = [solid(BG)]; f.appendChild(c); T(f, s, 18, x, 52, { w: 42, align: "CENTER", c: GREY }); };
  b(16, "☰"); b(354, "⋯");
  pet(f, key, 168, 18, 76);
  const pill = rect(f, 168, 88, 76, 26, "#FFFFFF", 13, "名字胶囊");
  pill.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.08 }, offset: { x: 0, y: 1 }, radius: 6, spread: 0, visible: true, blendMode: "NORMAL" }];
  T(f, "Puse", 15, 168, 90, { f: BD, w: 76, align: "CENTER" });
  if (status) T(f, status, 12, 106, 118, { c: GREY, w: 200, align: "CENTER" });
}
function bubble(f, s, me, y) {
  const t = figma.createText(); t.fontName = R; t.fontSize = 15; t.characters = s; t.lineHeight = { unit: "PERCENT", value: 150 };
  t.textAutoResize = "WIDTH_AND_HEIGHT"; f.appendChild(t);
  if (t.width > 270) { t.textAutoResize = "HEIGHT"; t.resize(270, t.height); }
  const w = t.width + 26, h = t.height + 18, x = me ? 412 - 16 - w : 16;
  const r = rect(f, x, y, w, h, me ? "#FFE3CC" : BG, 18, me ? "用户消息" : "回复");
  f.insertChild(f.children.indexOf(t), r); t.x = x + 13; t.y = y + 9; return y + h + 10;
}
// 手机 1：聊天中（超开心）
const P1 = phone(56, 160, "聊天 · 收到好消息");
topbar(P1, "mood-excited");
let y = bubble(P1, "嘿，我是 Puse，一只噗噗，刚在你的设备里住下。\n有事叫我，没事也可以戳戳我。", false, 150);
y = bubble(P1, "我拿到字节的 offer 了！！", true, y + 6);
bubble(P1, "啊啊啊恭喜！！面了一个多月终于落地了。\n薪资和入职时间定了吗？要不要我帮你把入职前要办的事列一下？", false, y + 6);
rect(P1, 14, 845, 384, 46, BG, 23, "输入框"); T(P1, "发消息", 15, 34, 857, { c: GREY });
// 一轮对话的顶栏变化
T(S5, "一轮对话里，顶栏的噗噗怎么变", 20, 520, 160, { f: BD });
const steps = [["mood-idle", "闲着", ""], ["mood-listening", "你在打字", ""], ["mood-thinking", "发出后", "努力工作中"], ["mood-working", "调工具 🌐", "努力工作中"], ["mood-excited", "回复带 excited", ""], ["mood-idle", "6 秒后回落", ""]];
steps.forEach(([k, t, s], i) => {
  const x = 520 + i * 200;
  const c = figma.createFrame(); c.name = "顶栏 " + t; c.x = x; c.y = 204; c.resize(184, 150); c.cornerRadius = 20; c.fills = [solid(BG)]; c.clipsContent = true; S5.appendChild(c);
  pet(c, k, 54, 4, 76);
  rect(c, 54, 76, 76, 24, "#FFFFFF", 12, "名字胶囊"); T(c, "Puse", 14, 54, 78, { f: BD, w: 76, align: "CENTER" });
  if (s) T(c, s, 12, 0, 108, { c: GREY, w: 184, align: "CENTER" });
  T(S5, t, 14, x, 362, { w: 184, align: "CENTER", c: GREY });
  if (i < 5) T(S5, "→", 18, x + 186, 268, { c: ACC });
});
// 手机 2：小窝
const P2 = phone(520, 420, "小窝 · 点顶栏头像打开");
P2.fills = [{ type: "GRADIENT_LINEAR", gradientTransform: [[0, 1, 0], [-1, 0, 1]], gradientStops: [{ position: 0, color: { r: 1, g: 0.965, b: 0.925, a: 1 } }, { position: 1, color: { r: 0.984, g: 0.906, b: 0.839, a: 1 } }] }];
T(P2, "⌄", 22, 28, 48, { c: GREY });
pet(P2, "action-wave", 86, 130, 240);
T(P2, "Puse · 噗噗", 24, 0, 400, { f: BD, w: 412, align: "CENTER" });
T(P2, "在你的设备里住下了", 15, 0, 438, { c: GREY, w: 412, align: "CENTER" });
const m = rect(P2, 20, 640, 372, 250, "#FFFFFF", 24, "信息卡");
T(P2, "熟悉度 · 刚认识，还有点怕生", 13, 40, 660, { c: GREY });
rect(P2, 40, 688, 332, 6, "#E8E3DC", 3, "进度底"); rect(P2, 40, 688, 60, 6, ACC, 3, "进度");
T(P2, "毛色", 13, 40, 712, { c: GREY });
[["#FFE3C2", "#F5B98A"], ["#E6EEFF", "#AFC0E8"], ["#E3F7EC", "#A9DEC0"], ["#F0E6FF", "#C7B2EA"], ["#5A5560", "#2E2B33"]].forEach(([a, b], i) => {
  const c = figma.createEllipse(); c.resize(30, 30); c.x = 40 + i * 42; c.y = 738; P2.appendChild(c);
  c.fills = [{ type: "GRADIENT_LINEAR", gradientTransform: [[0, 1, 0], [-1, 0, 1]], gradientStops: [{ position: 0, color: { ...rgb(a), a: 1 } }, { position: 1, color: { ...rgb(b), a: 1 } }] }];
  if (!i) { c.strokes = [solid(INK)]; c.strokeWeight = 2; }
});
T(P2, "轻点：换着花样回应 · 点肚子：怕痒 · 点耳朵：抖耳朵 · 来回摸：摸头 · 按住不动：拎起来 · 连点 6 下：会晕", 13, 40, 790, { c: GREY, w: 332 });
// 各尺寸
T(S5, "各尺寸", 20, 1000, 440, { f: BD });
[[220, "小窝 220"], [76, "顶栏 76"], [52, "侧栏 52"], [32, "通知 32"]].reduce((x, [s, t]) => {
  pet(S5, "mood-happy", x, 720 - s * 248 / 240, s);
  T(S5, t, 13, x, 736, { c: GREY });
  return x + Math.max(s, 60) + 40;
}, 1000);
T(S5, "小于 72px 时去掉毛边质感；24px 主要靠心灯亮度和耳朵剪影辨认状态。", 15, 1000, 780, { c: GREY, w: 700 });
S5.resize(1800, 1400);
return { ok: true, s5: S5.id };
