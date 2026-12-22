// 干什么：画 avatar/actions 1/2、2/2：契约 8 个动作 + 扩展动作，每个起 / 峰 / 收三帧并标时长（type、sleep 是循环，画起点 / 中点 / 峰值）
// 怎么跑：sh soul-avatar-run.sh soul-avatar-actions@actions-a，再 soul-avatar-actions@actions-b
// 需要：out/soul-avatar-geom-actions-<a|b>.js（soul-avatar-gen.ts 生成）
const DESC = {
  nod: "两次下点，视线跟着往下", wave: "没有手：身体左右摆三下，卷毛同向大摆", bounce: "起跳前压扁、空中拉长、落地再压", tilt: "歪到 10°，停住，回正",
  look_away: "视线移到一侧，身体跟着偏，回正", sparkle: "头顶小星散开淡出，腮红加深", type: "每 0.35 s 一次 1px 顿点，视线看右下", sleep: "眼闭到 0.06，慢浮动，z",
  hop: "小跳（压、起、落）", wink: "左眼眨一下", startle: "先压扁再拉长，眼放大、圆口", shake: "左右摇晃", sigh: "先吸气拉长再下沉，眼半闭",
  yawn: "眼闭、圆口张大", puff: "拉长后回落", glance: "快速看一眼你", hearts: "三颗爱心往上飘", dizzy: "头顶两颗小星绕圈，再点就延长", glint: "一颗小星闪一下",
};
const first = SOUL.part[0] === SOUL.contract[0];
const f = await top(`avatar/actions ${first ? 1 : 2}/2`, 0, first ? 4800 : 6700, 1600, 140 + SOUL.part.length * 170);
T(f, `avatar/actions ${first ? 1 : 2}/2 · ${first ? "契约动作（含部分扩展）" : "扩展动作"}（每行：起 / 峰 / 收）`, 40, 32, 20, INK, BD);
T(f, "一次性动作作用在身体，绕底边中点；时长取 policies/avatar.toml [action.ms]。type、sleep 是循环动作，跟着带它来的那一层停。", 40, 66, 13, GREY);
SOUL.part.forEach((a, i) => {
  const y = 116 + i * 170;
  const loop = a === "type" || a === "sleep";
  const tag = SOUL.contract.includes(a) ? "契约" : "扩展";
  T(f, ACT_ZH[a] || a, 40, y + 16, 16, INK, BD);
  T(f, `${a} · ${tag} · ${loop ? "循环" : (SOUL.ms[a] / 1000).toFixed(1) + " s"}`, 40, y + 42, 12, GREY);
  T(f, DESC[a] || "", 40, y + 64, 12, GREY, R, { w: 260 });
  const L = loop ? ["起点", "中点", "峰值"] : ["起", "峰", "收"];
  SOUL.actions[a].forEach((svg, j) => cell(f, svg, 360 + j * 180, y, 120, L[j]));
  if (i) rect(f, 40, y - 10, 1520, 1, LINE, 0, "分隔线");
});
await styled();
return { ok: true, frame: f.id, name: f.name, actions: SOUL.part, shots: shotList() };
