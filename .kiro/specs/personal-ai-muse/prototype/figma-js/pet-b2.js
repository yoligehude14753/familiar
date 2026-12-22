// 干什么：「7 噗噗形象」页 第 4 节：动作与闲置小动作
// 怎么跑：python3 pet-build.py && sh pet-run.sh pet-b2
// 需要：pet-lib.js、SVG（action-*）
const S4 = section("噗噗 / 04 动作", 0, 3520, 1800, 10);
head(S4, "动作", "上排是契约里的一次性动作（Core 随情绪或工具发）；下排是闲置小动作，闲着时每 9–18 秒随机一个，40 秒没人理会更频繁，23 点后更常打哈欠。");
const A1 = [["action-wave", "wave · 挥爪", "打招呼、打开小窝"], ["action-bounce", "bounce · 蹦", "收到 ❤️、开心"], ["action-tilt", "tilt · 歪头", "等批准、惊讶、逗它"], ["action-look_away", "look_away · 扭头", "被夸、出错时不好意思"], ["action-ask", "ask · 举爪问", "需要你批准"], ["action-sleep", "sleep · 睡着", "进入困倦"]];
const A2 = [["action-yawn", "打哈欠", "深夜更常见"], ["action-stretch", "伸懒腰", "久坐、刚醒"], ["action-sneeze", "打喷嚏", "随机"], ["action-chase", "追心灯", "低头扒拉自己肚子上的光"]];
A1.forEach(([k, t, d], i) => card(S4, k, 56 + i * 284, 160, 264, t, d, 190));
A2.forEach(([k, t, d], i) => card(S4, k, 56 + i * 284, 500, 264, t, d, 190));
S4.resize(1800, 860);
return { ok: true, s4: S4.id, fur: furFx && furFx[0].type };
