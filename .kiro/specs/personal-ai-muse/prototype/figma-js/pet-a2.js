// 干什么：「7 噗噗形象」页 第 2 节：12 种情绪
// 怎么跑：python3 pet-build.py && sh pet-run.sh pet-a2
// 需要：pet-lib.js、SVG（mood-*）
const S2 = section("噗噗 / 02 情绪（契约 12 个 mood）", 0, 1260, 1800, 10);
head(S2, "情绪", "名字和 proto/CONTRACT.md「soul 状态」一致，Core 的 soul 引擎不用改。前 5 个由系统按生命周期切，后 7 个由回复里的情绪标签或 avatar.set_state 触发。");
const MOODS = [
  ["idle", "闲着", "慢慢呼吸、东张西望、眼睛跟着指针；每 9–18 秒一个小动作"],
  ["listening", "在听", "用户在打字：耳朵竖直、歪头看输入框、心灯微亮"],
  ["thinking", "在想", "眼睛往右上看、一只爪子托腮、旁边三点依次亮"],
  ["working", "在干活", "低头、两只爪子轮流敲、心灯一闪一闪、光点绕身体转"],
  ["sleepy", "困了", "深夜没人理：眼睛半闭、耳朵垂、压扁、飘 z"],
  ["happy", "开心", "笑眼、张嘴、脸红、轻轻颠"],
  ["excited", "超开心", "大好事：举双爪蹦、周围亮星、心灯最亮"],
  ["surprised", "惊讶", "眼睛放大、圆口、头顶一个“!”"],
  ["concerned", "担心", "八字眉、耳朵半垂、爪子收在胸前，像慢呼吸"],
  ["sad", "难过", "眉更低、耳朵全垂、颜色变灰、掉一滴泪、心灯暗"],
  ["proud", "骄傲", "用户做成一件事：挺胸、仰头、耳朵往后、亮星"],
  ["playful", "调皮", "眨一只眼、歪头左右晃、飘音符"],
];
MOODS.forEach(([k, t, d], i) => card(S2, "mood-" + k, 56 + (i % 6) * 284, 160 + Math.floor(i / 6) * 360, 264, k + " · " + t, d, 200));
S2.resize(1800, 160 + 2 * 360 + 20);
return { ok: true, s2: S2.id, fur: furFx && furFx[0].type };
