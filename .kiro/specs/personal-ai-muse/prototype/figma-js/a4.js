// 干什么：重建 `A4 点子`（61:99），照 android/screenshots/v2/19-idea-scores.png
// 怎么跑：sh build.sh a4 生成 out/a4.js，作为 use_figma code 执行
// 需要：lib.js
const { root, barInst, a1 } = await resetScreen("61:99");
const headerCount = cloneHeader(root, a1);
pageTitle(root, "点子");
const list = content(root, 170);

function idea(emoji, title, why, action, score, tag, dims) {
  const c = card(list, "点子卡 · " + title, { gap: 10 });
  const top = AL(c, "头部", "HORIZONTAL", { gap: 12 }); fillW(top);
  T(top, emoji, 28, INK, R, { lh: 110 });
  const col = AL(top, "文字", "VERTICAL", { gap: 4 }); fillW(col);
  T(col, title, 17, INK, MD, { fill: true });
  T(col, why, 14, GREY, R, { fill: true });
  T(col, "→ " + action, 13, INK, R, { fill: true });
  // 契合行：标签 28 + 条 196 + 分数 26 + 胶囊（剩余）
  const fit = AL(c, "契合", "HORIZONTAL", { gap: 8, cross: "CENTER" }); fillW(fit);
  T(fit, "契合", 12.5, GREY, R, { w: 28 });
  bar(fit, 196, score / 100, grad(), 6);
  T(fit, String(score), 12.5, GREY, R, { w: 26 });
  spacer(fit);
  chip(fit, tag, "#F1F2F4", GREY);
  if (dims) {
    const d = AL(c, "四维", "VERTICAL", { gap: 6 }); fillW(d);
    for (const [k, v] of dims) {
      const row = AL(d, k, "HORIZONTAL", { gap: 8, cross: "CENTER" }); fillW(row);
      T(row, k, 12.5, GREY, R, { w: 38 });
      bar(row, 270, v / 100, grad(), 4);
      T(row, String(v), 12.5, GREY, R, { w: 26 });
    }
  }
  const btns = AL(c, "按钮", "HORIZONTAL", { gap: 8, cross: "CENTER", pad: [4, 0, 0, 0] }); fillW(btns);
  const doB = box(btns, "做", 46, 54, grad(), 27); T(doB, "做", 14, "#FFFFFF", MD);
  const ig = box(btns, "忽略", 60, 54, solid("#F1F2F4"), 27); T(ig, "忽略", 14, INK, R);
  spacer(btns);
  const up = box(btns, "赞", 50, 42, solid("#F1F2F4"), 21); T(up, "👍", 16);
  const dn = box(btns, "踩", 50, 42, solid("#F1F2F4"), 21); T(dn, "👎", 16);
  return c;
}
idea("🎯", "我可以帮你跟进机票退款", "邮件里有 10 月 14 日航班取消确认，但还没看到退款。", "起草跟进邮件并追踪到账", 86, "稳妥",
  [["贴合你", 100], ["价值", 75], ["可行", 100], ["新意", 25]]);
idea("🧭", "把每日简报改成语音版", "你通勤时常听播客，简报目前只有文字。", "每天 8:30 生成 3 分钟音频", 71, "探索", null);
idea("🚀", "整理 Android 端的崩溃日志", "最近两次冒烟测试都有 ANR 记录。", "汇总堆栈并按频次排序", 58, "探索", null);
finish(root, barInst);
return { frame: root.id, headerCount, children: root.children.map(c => c.name + "@" + Math.round(c.y)) };
