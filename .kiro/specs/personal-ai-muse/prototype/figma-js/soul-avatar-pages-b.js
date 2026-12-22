// 干什么：画 avatar/bubble（五个尺寸下 emoji 气泡位置、进出关键帧、和名字胶囊避让）、avatar/tiers（full / lite / static / compact）；顶部栏挂载与连接状态在 2 Android、1 macOS 各一套（中英）
// 怎么跑：sh soul-avatar-run.sh soul-avatar-pages-b@pages-b
// 需要：out/soul-avatar-geom-pages-b.js（soul-avatar-gen.ts 生成）
const SIZES = [24, 28, 40, 56, 100];
function pill(parent, name, cx, y, dark = false, status) {
  const t = T(parent, name, 0, 0, 15, dark ? "#F2F3F5" : INK, MD);
  const u = status ? T(parent, status, 0, 0, 12, dark ? "#A6ABB5" : GREY, R) : null;
  const w = Math.max(t.width, u ? u.width : 0) + 24, h = u ? 44 : 28;
  const r = rect(parent, cx - w / 2, y, w, h, dark ? "#2C2F36" : "#FFFFFF", h / 2, "名字胶囊");
  r.effects = [{ type: "DROP_SHADOW", color: { r: 0, g: 0, b: 0, a: 0.08 }, offset: { x: 0, y: 1 }, radius: 4, spread: 0, visible: true, blendMode: "NORMAL" }];
  for (const n of u ? [t, u] : [t]) { parent.appendChild(n); n.x = cx - n.width / 2; }
  t.y = y + 4; if (u) u.y = y + 24;
}
// ---- avatar/bubble
{
  const f = await top("avatar/bubble", 1700, 620, 1500, 760);
  T(f, "avatar/bubble · emoji 气泡", 40, 32, 20, INK, BD);
  T(f, `圆形气泡叠在形象右上（中心 ${SOUL.bubble.center[0]}% / ${SOUL.bubble.center[1]}%），可越出形象；直径 = max(${SOUL.bubble.min_px}, 尺寸 × ${SOUL.bubble.size_ratio})；形象小于 ${SOUL.bubble.min_avatar} 不出气泡。补推、过期事件、离线时不出。`, 40, 66, 13, GREY, R, { w: 1400 });
  let x = 60;
  SIZES.forEach(s => { A(f, SOUL.model.light, x, 230 - s / 2, s, `${s}px`); if (s >= SOUL.bubble.min_avatar) bubble(f, x, 230 - s / 2, s, "👍"); T(f, `${s}`, x, 300, 12, INK, MD); x += s + 120; });
  T(f, "进出关键帧（56 px）", 40, 360, 15, INK, BD);
  const K = [["进 0 ms", 0.0, 0.6], [`进 ${SOUL.bubble.in_ms} ms`, 1, 1], ["停留", 1, 1], [`换 emoji 交叉淡入 ${SOUL.bubble.swap_ms} ms`, 1, 1], [`出 ${SOUL.bubble.out_ms} ms`, 0.3, 0.8]];
  K.forEach(([l, op, sc], i) => { const x0 = 60 + i * 270; A(f, SOUL.model.light, x0, 420, 56, l); bubble(f, x0, 420, 56, i === 3 ? "🎉" : "👍", op || 0.05, sc); T(f, l, x0, 500, 12, INK, MD); });
  T(f, "停留时长 = ttl 夹到 1.2–4 s（没有 ttl 时 2.4 s）；进场先去抖 0.7 s。", 60, 526, 12, GREY);
  T(f, "和名字胶囊避让：胶囊压在头像下沿居中，气泡在右上，两者不重叠（72 dp / 56 px 实测位置）", 40, 580, 15, INK, BD);
  [[72, 60, "Android 72 dp"], [56, 420, "web 56 px"]].forEach(([s, x0, l]) => { A(f, SOUL.model.light, x0, 620, s, l); bubble(f, x0, 620, s, "❤️"); pill(f, "Puse", x0 + s / 2, 620 + s - 10); T(f, l, x0 + s + 60, 640, 12, GREY); });
}
// ---- avatar/tiers
{
  const f = await top("avatar/tiers", 1700, 1440, 1500, 420);
  T(f, "avatar/tiers · 降级档", 40, 32, 20, INK, BD);
  const items = [["full", "full · 30 fps", "全部循环、旁挂和粒子"], ["lite", "lite · 20 fps，幅度 ×0.6", "低端设备；兴奋的星星换成一颗闪光"], ["static", "static · 不跑帧", "省电、减弱动态效果；只留表情和静态标记，动作改成短暂停住的姿态"], ["compact", "compact · 小于 40", "不画旁挂粒子（三点只留一点）；点击的爱心、星星保留"]];
  items.forEach(([k, a, b], i) => cell(f, SOUL.tiers[k], 40 + i * 360, 100, 140, a, b));
  T(f, "web：设备内存 ≤ 2 GB 或 ≤ 2 核 → lite；Android：内存 < 3 GB 或帧间隔 p90 > 34 ms 连续两个窗口 → 降一档；省电、低内存、关动画 → static。阈值未在真机量过。", 40, 340, 12, GREY, R, { w: 1400 });
}
// ---- avatar/mount：手机（2 Android）、桌面（1 macOS）各一套，中英文各一张；每行一个连接 / 活动状态
{
  const L = {
    zh: { t: "顶部栏形象 · 各状态", d: "形象只在顶部栏是活的；其他位置只画静态姿态。点形象先播反应，再交给顶部栏。", work: "努力工作中",
      rows: [["已连接 · 空闲", "开心循环；有 emoji 时气泡叠在右上"], ["回复进行中", "工作中：眼看右下，小点绕身体；胶囊第二行写活动状态"], ["连接中 / 重连中", "照常眨眼和扫视，不变淡；不播动作和气泡"], ["连不上", `停成静帧，不透明度 ${SOUL.offline_alpha}；点击不播反应`]], dark: "深色" },
    en: { t: "Top bar avatar · States", d: "The avatar is only live in the top bar; everywhere else it shows a still pose. Tapping plays a reaction, then hands off to the top bar.", work: "Working hard",
      rows: [["Connected · Idle", "Happy loop; an emoji bubble sits at the top right"], ["Replying", "Working: eyes look down-right, a dot circles the body; the pill's second line shows the activity"], ["Connecting / Reconnecting", "Keeps blinking and glancing, no fade; no actions or bubbles"], ["Can't connect", `Freezes on a still frame at ${SOUL.offline_alpha} opacity; taps don't react`]], dark: "Dark" },
  };
  const states = [[SOUL.mount.happy, 1, "❤️", 0], [SOUL.mount.working, 1, null, 1], [SOUL.mount.idle, 1, null, 0], [SOUL.mount.offline, SOUL.offline_alpha, null, 0]];
  const hamb = (f, x, y, dark) => { const b = figma.createEllipse(); b.name = "菜单按钮"; b.resize(40, 40); b.x = x; b.y = y; b.fills = [solid(dark ? "#2C2F36" : "#FFFFFF")]; b.strokes = [solid("#000000", 0.08)]; f.appendChild(b); [0, 1, 2].forEach(i => rect(f, x + 12, y + 14 + i * 5, 16, 1.6, dark ? "#E8EAF0" : INK, 1, "菜单线")); };
  const dots = (f, x, y, dark) => [0, 1, 2].forEach(i => { const d = figma.createEllipse(); d.name = "更多"; d.resize(4, 4); d.x = x + i * 7; d.y = y; d.fills = [solid(dark ? "#E8EAF0" : INK)]; f.appendChild(d); });
  const plat = [
    { k: "2", and: true, W: 412, s: 72, barH: 120, name: "Android", x0: 0 },
    { k: "1", and: false, W: 1440, s: 56, barH: 104, name: "桌面", x0: 0 },
  ];
  for (const P of plat) {
    let y0 = 0;
    for (const lang of ["zh", "en"]) {
      const t = L[lang], rows = P.and ? [...states.map((s, i) => [s, i, false])] : [...states.map((s, i) => [s, i, false]), [[SOUL.mount.idle_dark, 1, null, 0], 0, true]];
      const side = P.and ? 0 : 260, cw = P.W - side, rowH = P.barH + (P.and ? 96 : 64);
      const f = await top(`${P.name} · ${lang === "zh" ? "中文" : "English"} · 顶部栏形象`, P.x0, y0, P.W, 120 + rows.length * rowH, "#F6F7FA", P.k);
      T(f, t.t, 24, 24, 20, INK, BD); T(f, t.d, 24, 58, 12, GREY, R, { w: P.W - 48 });
      rows.forEach(([[svg, op, emo, busy], i, dark], r) => {
        const y = 120 + r * rowH, bg = dark ? DARK : "#FFFFFF";
        if (side) { rect(f, 0, y, side, P.barH, dark ? "#1E2026" : "#F0F1F4", 0, "侧栏"); }
        rect(f, side, y, cw, P.barH, bg, 0, "顶部栏").strokes = [solid(dark ? "#2C2F36" : LINE)];
        hamb(f, side + 16, y + 8, dark); dots(f, side + cw - 40, y + 26, dark);
        const cx = side + cw / 2;
        A(f, svg, cx - P.s / 2, y + 4, P.s, `形象 ${P.s}`, op);
        if (emo) bubble(f, cx - P.s / 2, y + 4, P.s, emo, 1, 1, dark);
        pill(f, "Puse", cx, y + 4 + P.s - 10, dark, busy ? t.work : undefined);
        const lab = dark ? `${t.dark} · ${t.rows[0][0]}` : t.rows[i][0];
        T(f, lab, 24, y + P.barH + 12, 13, INK, MD); T(f, t.rows[i][1], 24, y + P.barH + 32, 12, GREY, R, { w: P.W - 48 });
      });
      y0 += 120 + rows.length * rowH + 120;
    }
  }
  // 旧版放在设计稿页的 avatar/mount 已拆成上面两套，删掉
  for (const n of PG["0"].children.filter(n => n.name === PFX + "avatar/mount" || n.name === "avatar/mount")) n.remove();
}
await styled();
return { ok: true, shots: shotList() };
