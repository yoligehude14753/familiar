// 干什么：画 avatar/moods 1/2、2/2：每个 mood 一行，循环起点、中点、旁挂峰值三张关键帧 + 静态姿态（static 档 / 减弱动态效果）
// 怎么跑：sh soul-avatar-run.sh soul-avatar-moods@moods-a，再 soul-avatar-moods@moods-b（SOUL.part 决定画哪几个 mood）
// 需要：out/soul-avatar-geom-moods-<a|b>.js（soul-avatar-gen.ts 生成）
const DESC = {
  idle: "眼全开、随机扫视；嘴微笑；慢浮动，卷毛轻摆", listening: "视线看向输入框；卷毛竖起；轻拉伸", thinking: "视线上扫、右眼略垂；嘴收窄；三点依次亮",
  working: "眼略垂看右下；顿点节拍；小点绕身体", happy: "笑眼、腮红；浮动；入场小跳", excited: "大笑眼、张嘴；跳动；星星；入场弹跳",
  surprised: "眼放大、圆口；入场吓一跳", concerned: "眼睑内高外低、看着你；嘴下弯；卷毛耷拉", sad: "眼睑下垂、看下方；嘴下弯；降饱和；入场叹气",
  sleepy: "眼半闭打盹；卷毛耷拉；z；入场哈欠", proud: "笑眼、微抬头；挺胸；闪光；入场挺胸", playful: "左眼眯、嘴歪笑；左右晃；入场眨单眼",
};
const idx = SOUL.moodNames.indexOf(SOUL.part[0]) < 6 ? 1 : 2;
const f = await top(`avatar/moods ${idx}/2`, 0, idx === 1 ? 1920 : 3360, 1600, 140 + SOUL.part.length * 210);
T(f, `avatar/moods ${idx}/2 · 12 个 mood（每行：循环起点 / 中点 / 旁挂峰值 / 静态姿态）`, 40, 32, 20, INK, BD);
T(f, "几何和参数与产品同源（policies/avatar.toml → defaults.json），由 soul-avatar-gen.ts 生成；静态姿态用于 static 档和减弱动态效果。", 40, 66, 13, GREY);
SOUL.part.forEach((m, i) => {
  const y = 120 + i * 210;
  T(f, `${MOOD_ZH[m] || m}`, 40, y + 20, 16, INK, BD);
  T(f, m, 40, y + 46, 12, GREY);
  T(f, DESC[m] || "", 40, y + 68, 12, GREY, R, { w: 260 });
  const M = SOUL.moods[m];
  [["start", "循环起点"], ["mid", "中点"], ["peak", "旁挂峰值"], ["static", "静态姿态"]].forEach(([k, l], j) => cell(f, M[k], 360 + j * 200, y, 140, l));
  if (i) rect(f, 40, y - 12, 1520, 1, LINE, 0, "分隔线");
});
await styled();
return { ok: true, frame: f.id, name: f.name, moods: SOUL.part, shots: shotList() };
