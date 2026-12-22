// 干什么：「7 噗噗形象」页 第 1 节：角色设定（大图 + 部件标注 + 设定文字 + 毛色）
// 怎么跑：python3 pet-build.py && sh pet-run.sh pet-a
// 需要：pet-lib.js、SVG（mood-idle、coat-*）
const S1 = section("噗噗 / 01 角色设定", 0, 0, 1800, 1180);
head(S1, "噗噗 · Puse 的默认形象", "巴掌大的圆毛团，住在你的设备里。名字跟产品叫 Puse，物种叫噗噗；用户可以改名、换毛色，物种不变。");
rect(S1, 56, 160, 640, 640, "#FFF4E6", 40, "舞台");
const H = 520, U = H / 120, HX = 116, HY = 180;
pet(S1, "mood-idle", HX, HY, H, "pet/hero");
const parts = [
  [24, 34, "圆耳朵", "主要的情绪部件：竖起=在听，耷拉=难过/困，压平=被摸头"],
  [50, 31, "呆毛", "三根，跟着身体晃；只有噗噗有"],
  [39, 60, "玻璃眼", "两颗高光；会变成笑眼、挤眼、蚊香眼"],
  [50, 71, "ω 嘴", "默认小猫嘴；张嘴笑、圆口惊讶"],
  [50, 79, "心灯", "肚子里的小灯：开心和干活时亮，难过、困时暗，离线时灭。24px 也看得出"],
  [32, 87, "短爪子", "托腮、敲键盘、挥手、捂脸"],
];
parts.forEach(([u, v, t, d], i) => {
  const px = HX + (u + 10) * U, py = HY + (v + 14) * U, ty = 200 + i * 96;
  const dot = figma.createEllipse(); dot.resize(12, 12); dot.x = px - 6; dot.y = py - 6; dot.fills = [solid(ACC)]; S1.appendChild(dot);
  const ln = figma.createVector(); S1.appendChild(ln);
  ln.vectorPaths = [{ windingRule: "NONE", data: `M ${px} ${py} L 740 ${ty + 14}` }];
  ln.strokes = [solid(ACC, 0.6)]; ln.strokeWeight = 1.5; ln.dashPattern = [4, 4];
  T(S1, t, 20, 760, ty, { f: BD });
  T(S1, d, 15, 760, ty + 32, { c: GREY, w: 420 });
});
const facts = [
  ["性格", "好奇、嘴快、靠谱；刚认识有点怕生，熟了黏人；被夸会不好意思"],
  ["喜欢", "暖和的地方、被摸头、整理好的东西"],
  ["不喜欢", "被晃、半夜被吵醒"],
  ["说话", "可爱来自反应和细节：闲聊时一轮最多一句小动物反应，干活时不演；不叠字、不说“人家”、不用颜文字"],
  ["参考", "芙崽的毛绒和玻璃眼、Muse 的顶栏位置、Grok Bot 的参数化表情、Today 的头像即主页"],
];
let fy = 200;
facts.forEach(([k, v]) => { T(S1, k, 15, 1260, fy, { c: GREY, f: MD }); const t = T(S1, v, 16, 1260, fy + 26, { w: 480 }); fy += 26 + t.height + 28; });
T(S1, "毛色（在小窝里换）", 20, 56, 840, { f: BD });
const coats = [["apricot", "杏子 · 默认"], ["mist", "雾蓝"], ["mint", "薄荷"], ["taro", "芋泥"], ["coal", "煤球"]];
coats.forEach(([k, n], i) => {
  rect(S1, 56 + i * 220, 884, 200, 240, BG, 24, "毛色底");
  pet(S1, "coat-" + k, 76 + i * 220, 896, 160);
  T(S1, n, 16, 56 + i * 220, 1080, { w: 200, align: "CENTER", f: MD });
});

return { ok: true, page: page.id, s1: S1.id, fur: furFx && furFx[0].type };
