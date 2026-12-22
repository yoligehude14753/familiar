// 干什么：画 avatar/model（正面造型，24/28/40/56/100 五个尺寸 × 浅深底）、avatar/params（几何参数与通道标注）、avatar/tap（点击反馈）
// 怎么跑：sh soul-avatar-run.sh soul-avatar-pages-a@pages-a
// 需要：out/soul-avatar-geom-pages-a.js（soul-avatar-gen.ts 生成）
const SIZES = [24, 28, 40, 56, 100];
// ---- avatar/model
{
  const f = await top("avatar/model", 0, 0, 1600, 560);
  T(f, "avatar/model · 云团（原创造型）", 40, 32, 20, INK, BD);
  T(f, "比高略宽的软团子，平底能坐稳；头顶一缕卷毛是主要表情部件；竖椭圆深靛色眼睛带高光；细线嘴；腮红只在开心类 mood 出现；没有手脚。", 40, 66, 13, GREY, R, { w: 1500 });
  rect(f, 40, 110, 740, 400, "#F6F7FA", 16, "浅色底");
  rect(f, 820, 110, 740, 400, DARK, 16, "深色底");
  [[SOUL.model.light, 40, INK], [SOUL.model.dark, 820, "#E8EAF0"]].forEach(([svg, x0, c]) => {
    let x = x0 + 40;
    SIZES.forEach(s => { A(f, svg, x, 300 - s / 2, s, `${s}px`); T(f, `${s}`, x, 300 + 60, 12, c, MD); x += s + 56; });
    T(f, x0 === 40 ? "浅色" : "深色", x0 + 40, 140, 14, c, BD);
    T(f, "24 · 28 · 40：compact（不画旁挂粒子）；56：web 顶部栏；100：大图", x0 + 40, 440, 12, x0 === 40 ? GREY : "#A6ABB5", R, { w: 660 });
  });
}
// ---- avatar/params
{
  const S = SOUL.shape, P = SOUL.palette.light;
  const f = await top("avatar/params", 0, 620, 1600, 1000);
  T(f, "avatar/params · 几何参数与表情通道（viewBox 100 × 100）", 40, 32, 20, INK, BD);
  rect(f, 40, 90, 520, 520, "#F6F7FA", 16, "大图底");
  A(f, SOUL.model.light, 60, 110, 480, "形象 480");
  const k = 4.8, ox = 60, oy = 110;
  const mark = (x, y, label) => { const d = figma.createEllipse(); d.resize(8, 8); d.x = ox + x * k - 4; d.y = oy + y * k - 4; d.fills = [solid("#FF5A5F")]; f.appendChild(d); T(f, label, ox + x * k + 8, oy + y * k - 9, 11, "#C2272D", MD); };
  mark(S.body_cx, S.body_base_y, "body_base_y");
  mark(S.body_cx - S.body_w / 2, S.body_base_y - S.body_h * 0.42, "body_w 左缘");
  mark(S.body_cx, S.body_base_y - S.body_h, "body_h 顶");
  mark(S.body_cx + S.eye_dx, S.eye_y, "eye_dx / eye_y");
  mark(S.body_cx, S.mouth_y, "mouth_y");
  mark(S.body_cx + S.blush_dx, S.blush_y, "blush");
  const rows = [
    ["身体", `body_w ${S.body_w} · body_h ${S.body_h} · body_base_y ${S.body_base_y} · 顶部圆度 ${S.body_top_round} · 底部压平 ${S.body_bottom_flat}`],
    ["卷毛", `curl_len ${S.curl_len} · curl_turns ${S.curl_turns} · curl_width ${S.curl_width}`],
    ["眼睛", `eye_dx ${S.eye_dx} · eye_y ${S.eye_y} · eye_rx ${S.eye_rx} · eye_ry ${S.eye_ry} · 高光 r ${S.eye_hi_r}`],
    ["嘴", `mouth_y ${S.mouth_y} · mouth_w ${S.mouth_w} · 线宽 ${S.mouth_stroke}`],
    ["腮红", `blush_dx ${S.blush_dx} · blush_y ${S.blush_y} · ${S.blush_rx} × ${S.blush_ry} · 透明度 ${S.blush_alpha}`],
    ["底盘与影子", `disc_r ${S.disc_r} · shadow_y ${S.shadow_y} · shadow_rx ${S.shadow_rx}`],
    ["配色（浅）", `身体 ${P.body_top} → ${P.body_bottom} · 卷毛 ${P.curl} · 眼 ${P.eye} · 腮红 ${P.blush} · 底盘 ${P.disc}`],
  ];
  T(f, "几何（policies/avatar.toml [shape]）", 600, 90, 15, INK, BD);
  rows.forEach(([a, b], i) => { T(f, a, 600, 124 + i * 40, 13, INK, MD); T(f, b, 720, 124 + i * 40, 13, GREY, R, { w: 840 }); });
  T(f, "表情通道（每个 mood 写目标值，强度 0–1 缩放）", 600, 430, 15, INK, BD);
  const ch = [
    ["eye_open · eye_smile · eye_scale", "眼睛开合、笑眼（下方弧遮挡）、放大"], ["lid · lid_l / lid_r · lid_tilt", "眼睑下垂与倾斜（担心内高外低）"],
    ["gaze · gaze_sweep", "视线偏移（±1.6 / ±1.2 px）与思考时的上扫"], ["mouth_curve · open · round · skew · w", "嘴弯度、张嘴、圆口、歪嘴、宽度"],
    ["blush · desat", "腮红、身体降饱和（难过）"], ["float · tilt · stretch · lean · hop · tick", "幅度类循环：浮动、摆、拉伸、晃、跳、顿点"],
    ["curl_droop · curl_wiggle", "卷毛耷拉与摆角"], ["fx", "旁挂：三点、绕行小点、星星、z、闪光、爱心、晕"],
  ];
  ch.forEach(([a, b], i) => { T(f, a, 600, 464 + i * 34, 12, INK, MD); T(f, b, 920, 464 + i * 34, 12, GREY); });
  T(f, "强度：幅度类 × lerp(0.35, 1, intensity)，表情类 × lerp(0.6, 1, intensity)，再乘降级档上限。造型数值是默认值，改 avatar.toml 后重新生成本页。", 40, 650, 12, GREY, R, { w: 1500 });
}
// ---- avatar/tap
{
  const f = await top("avatar/tap", 1700, 0, 1500, 560);
  T(f, "avatar/tap · 点击形象", 40, 32, 20, INK, BD);
  T(f, "先播反应，再交给宿主（顶部栏的点击）；3 s 内连点计数。点击只是本地反馈，不告诉模型。", 40, 66, 13, GREY, R, { w: 1400 });
  const items = [
    ["hop", "单击 · 小跳", "平静时随机三选一，相邻两次不同"], ["wink", "单击 · 眨单眼", ""], ["wave", "单击 · 挥动", ""],
    ["hearts", "第 3 次 · 冒爱心", "开心、腮红"], ["dizzy", "第 6 次起 · 晕", "再点延长，结束摇一下"],
    ["busy", "忙时 · 看一眼", "思考、工作中不打断"], ["calm", "担心 / 难过 · 点头", "安静的回应"], ["sleepy", "困 · 吓一跳", "醒 1.5 s"],
  ];
  items.forEach(([k, a, b], i) => cell(f, SOUL.tap[k], 40 + (i % 4) * 360, 120 + Math.floor(i / 4) * 220, 120, a, b));
}
await styled();
return { ok: true, shots: shotList() };
