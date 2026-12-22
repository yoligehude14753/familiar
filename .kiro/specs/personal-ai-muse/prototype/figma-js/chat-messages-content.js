// 干什么：chat-messages 原型的中英文案（§4）与各画面的示例消息（示例内容自定）
// 怎么跑：由 chat-messages-run.sh 拼在 chat-messages-lib.js 之后
// 需要：无
const TXT = {
  zh: {
    copied: "已复制", copyCode: "复制代码", reacted: e => `Puse 回应了 ${e}`, imgFail: "图片加载失败 · [[重试]]",
    jump: "跳到最新", jumpN: n => `跳到最新，${n} 条未读`, loadingOlder: "正在加载更早的消息", loadFail: "没加载出来", retry: "重试",
    stopped: "已停止", unfinished: "这条没回复完", resend: "重发", notSent: "没发出去", busy: "上一条还在回复，等它说完再发",
    close: "关闭", save: "保存图片", image: "图片", back: "返回", ph: "发消息", title: "Puse",
  },
  en: {
    copied: "Copied", copyCode: "Copy code", reacted: e => `Puse reacted ${e}`, imgFail: "Couldn't load image · [[Retry]]",
    jump: "Jump to latest", jumpN: n => `Jump to latest, ${n} unread`, loadingOlder: "Loading earlier messages", loadFail: "Couldn't load messages", retry: "Retry",
    stopped: "Stopped", unfinished: "This reply didn't finish", resend: "Resend", notSent: "Not sent", busy: "Still replying to your last message",
    close: "Close", save: "Save image", image: "Image", back: "Back", ph: "Message", title: "Puse",
  },
};
let LBL = TXT.zh;
const CODE = `import pandas as pd

df = pd.read_csv("activities.csv", parse_dates=["Date"])
weekly = df.resample("W", on="Date")["Distance"].sum()
print(weekly.tail(4).round(1))  # last 4 weeks, km`;
const SCN = {
  zh: {
    split: { label: "主聊天 · 一轮拆成多个气泡与卡片", items: [
      { t: "time", s: "昨天 21:40" },
      { t: "u", c: "帮我把下周去上海出差的行程整理一下" },
      { t: "a", c: "整理好了，周二早上 7:30 虹桥出发，周四晚上回。" },
      { t: "card", name: "上海出差行程 · 11月3日–5日", meta: "PDF · 240 KB" },
      { t: "a", c: "周三晚上空着，要不要顺便订个吃饭的地方？" },
      { t: "time", s: "14:05" },
      { t: "u", c: "订吧，找家安静点的本帮菜", badge: "✍️" },
      { t: "a", c: "订好了：周三 19:00，老吉士，两位。" },
      { t: "a", c: "确认短信发到你手机了，前一天下午我再提醒你。" },
      { t: "a", c: "要不要把同事老周也叫上？" },
    ] },
    md: { label: "助手消息排版 · 标题、列表、待办、表格", items: [
      { t: "time", s: "10月29日 08:12" },
      { t: "u", c: "按这周的情况帮我排一下跑步计划，顺便比一比那两双鞋" },
      { t: "a", c: [
        { h: "本周跑步计划", lv: 2 },
        "总量 **28 公里**，比上周多 4 公里。周四你常加班，间歇挪到周二。",
        { ul: [["周二：间歇 6 × 800 米", ["配速 5:10", "组间慢跑 2 分钟"]], "周三、周五：轻松跑 6 公里", "周日：长距离 12 公里"] },
        { h: "跑前准备", lv: 3 },
        { todo: [["周一晚上把跑鞋洗了", true], ["周六买两包能量胶", false]] },
      ] },
      { t: "a", c: [
        { table: [["", "Pegasus 41", "Novablast 5"], ["重量", "283 g", "**255 g**"], ["落差", "10 mm", "8 mm"], ["价格", "¥899", "¥1,099"]], al: ["l", "r", "r"] },
        "日常训练选 **Novablast 5**，轻一些，长距离更合适。",
      ] },
    ] },
    code: { label: "助手消息排版 · 代码块、引用、链接、分隔线", items: [
      { t: "u", c: "写个脚本，把 Garmin 导出的 csv 按周汇总跑量" },
      { t: "a", c: [
        "用 pandas 就行，`Date` 列按周聚合：",
        { code: CODE, lang: "python" },
        "导出路径在 Garmin Connect 的「活动 → 导出 CSV」。",
      ] },
      { t: "a", c: [
        { quote: "教练上周说的：长距离宁慢勿快，心率别过 150。" },
        { hr: 1 },
        "完整的训练表放在 [[garmin.com/…/training-plan]]，周日跑完我再更新。",
      ] },
    ] },
    image: { label: "图片消息 · 用户发图、四宫格 +N、单张、失败", items: [
      { t: "time", s: "13:20" },
      { t: "img", who: "user", n: 6 },
      { t: "u", c: "这几件哪件适合周六的婚礼？" },
      { t: "a", c: "第二件，藏青色正式但不抢新郎的风头。" },
      { t: "img", who: "agent", n: 1 },
      { t: "a", c: "这是配浅灰领带的效果，你看看。" },
      { t: "u", c: "再给我看看配酒红色的" },
      { t: "img", who: "agent", n: 1, state: "失败" },
    ] },
    long: { label: "长消息 · 跳到最新（2 条未读）", jump: 2, items: [
      { t: "a", c: [
        { h: "杭州三天怎么玩", lv: 2 },
        "**第一天**：上午从断桥沿北山街走到岳庙，中午在知味观吃片儿川，下午坐船去三潭印月。傍晚去宝石山看日落，人比雷峰塔少很多。",
        "**第二天**：早上去灵隐寺，八点前到能避开旅行团；从飞来峰后门出来走到法喜寺，再坐公交去龙井村喝茶。晚饭推荐新白鹿，排队一般半小时。",
        "**第三天**：上午逛中国美院象山校区，建筑很值得看；下午去河坊街买点伴手礼，傍晚五点前去东站，避开晚高峰。",
        "三天下来步数会很多，鞋子穿舒服的。下雨的话第一天和第三天可以对调。",
      ] },
    ] },
    states: { label: "流式与结束状态 · 已停止、没回复完、没发出去、会话忙", items: [
      { t: "u", c: "帮我给房东写一段话，说想提前一个月退租" },
      { t: "a", c: "王先生您好，我这边工作有调动，想跟您商量一下提前一个月退租的事" },
      { t: "note", s: LBL_ZH("stopped") },
      { t: "u", c: "语气再客气一点，再提一下押金" },
      { t: "a", c: "王先生您好，打扰了。我因为工作调动，可能需要在 12 月底前搬走" },
      { t: "note", s: LBL_ZH("unfinished"), act: LBL_ZH("retry") },
      { t: "u", c: "周三杭州天气怎么样" },
      { t: "a", c: "周三杭州多云转小雨，最高 17 度，出门带把", stream: true },
      { t: "u", c: "那周四呢" },
      { t: "note", s: LBL_ZH("busy"), red: true },
      { t: "u", c: "顺便查一下周四的高铁票" },
      { t: "note", s: LBL_ZH("notSent"), act: LBL_ZH("resend"), red: true },
    ] },
    loading: { label: "加载中（气泡骨架，无文字）", items: [{ t: "skel" }] },
    loadfail: { label: "加载失败（顶部左对齐一行）", items: [{ t: "loadfail" }] },
    paging: { label: "向上翻页（只有转圈）· 通知点进来的定位高亮", items: [
      { t: "spin" },
      { t: "a", c: "明早 8 点提醒你给王先生回电话。" },
      { t: "time", s: "昨天 08:00" },
      { t: "a", c: "该给王先生回电话了，退租的事他说今天上午有空。", hl: true },
      { t: "u", c: "好，我现在打" },
      { t: "a", c: "打完告诉我结果，我把押金的事记下来。" },
    ] },
    side: { label: "旁聊 · 同一套消息渲染", title: "周三订餐厅", items: [
      { t: "u", c: "周三晚上附近有什么安静的本帮菜" },
      { t: "a", c: "找到三家，都在你酒店 2 公里内：" },
      { t: "a", c: [{ ol: ["**老吉士**：评价最稳，人均 ¥260", "**夜上海**：环境安静，适合谈事，人均 ¥320", "**兰心餐厅**：小店，要提前一天订，人均 ¥150"] }] },
      { t: "a", c: "我推荐老吉士，要我直接订吗？" },
    ] },
  },
  en: {
    split: { label: "Main chat · one turn split into bubbles and a card", items: [
      { t: "time", s: "Yesterday 9:40 PM" },
      { t: "u", c: "Can you put together my Shanghai trip next week?" },
      { t: "a", c: "Done. You leave Hongqiao at 7:30 AM Tuesday and fly back Thursday night." },
      { t: "card", name: "Shanghai trip · Nov 3–5", meta: "PDF · 240 KB" },
      { t: "a", c: "Wednesday evening is free. Want me to book dinner?" },
      { t: "time", s: "2:05 PM" },
      { t: "u", c: "Sure, somewhere quiet with local food", badge: "✍️" },
      { t: "a", c: "Booked: Wednesday 7:00 PM at Lao Ji Shi, table for two." },
      { t: "a", c: "The confirmation is on your phone. I'll remind you the afternoon before." },
      { t: "a", c: "Want me to invite Zhou from work too?" },
    ] },
    md: { label: "Assistant formatting · headings, lists, to-dos, tables", items: [
      { t: "time", s: "Oct 29, 8:12 AM" },
      { t: "u", c: "Plan my runs for this week and compare those two shoes" },
      { t: "a", c: [
        { h: "This week's runs", lv: 2 },
        "**28 km** total, 4 km more than last week. You often work late on Thursdays, so intervals move to Tuesday.",
        { ul: [["Tue: intervals 6 × 800 m", ["Pace 5:10", "2 min easy jog between"]], "Wed, Fri: easy 6 km", "Sun: long run 12 km"] },
        { h: "Before you go", lv: 3 },
        { todo: [["Wash the running shoes Monday night", true], ["Buy two packs of gels Saturday", false]] },
      ] },
      { t: "a", c: [
        { table: [["", "Pegasus 41", "Novablast 5"], ["Weight", "283 g", "**255 g**"], ["Drop", "10 mm", "8 mm"], ["Price", "$140", "$150"]], al: ["l", "r", "r"] },
        "Go with the **Novablast 5** for daily training. It's lighter and better for long runs.",
      ] },
    ] },
    states: { label: "Streaming and end states", items: [
      { t: "u", c: "Help me write to my landlord about moving out a month early" },
      { t: "a", c: "Hi Mr. Wang, my job is relocating me, and I'd like to talk about ending the lease a month early" },
      { t: "note", s: "Stopped" },
      { t: "u", c: "Make it more polite and mention the deposit" },
      { t: "a", c: "Hi Mr. Wang, sorry to bother you. Because of a job move, I may need to leave before the end of December" },
      { t: "note", s: "This reply didn't finish", act: "Retry" },
      { t: "u", c: "What's the weather in Hangzhou on Wednesday?" },
      { t: "a", c: "Cloudy turning to light rain, high of 17°C. Bring an", stream: true },
      { t: "u", c: "And Thursday?" },
      { t: "note", s: "Still replying to your last message", red: true },
      { t: "u", c: "Also check train tickets for Thursday" },
      { t: "note", s: "Not sent", act: "Resend", red: true },
    ] },
  },
};
function LBL_ZH(k) { return TXT.zh[k]; }
