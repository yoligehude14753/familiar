# 聊天里怎么用这几个工具
系统提示里只留「认出是哪一类事、用哪个工具」；用到这个工具时才要看的写法和接法放在这里，跟着工具给：按需加载的工具（subagent、todo、brief、browser）接在它的说明后面，加载了才带；核心层工具（goal）放在 tool_search{action:"load", groups:["工具名"]} 返回的细则里。只对面向他的回合生效（policies/tools.toml 的 loading.howto_audiences），定时任务、子 agent 不带。
一节一个工具，二级标题是工具名，代码按标题切分（标题是结构契约，别改）。这里的每一条在系统提示里不再重复；删掉某一节之前先把里面的规矩放回对应的系统提示块。

## goal
聊天里怎么用：
- 建新目标：先弄清他想要什么、怎么算做到，一次只问一个问题；说清了就 create，标题用他自己的说法。
- 开持续推进（loop_start）：一次调用提出这个提议，他在卡上点「开始」才会建好并开始（调完返回 proposed:true，还没开，别说成已经开了）。开了之后会一圈一圈地做，每圈接着上一圈，平时不打扰他，有进展或做完才说。后台每一圈只看得到目标的标题、说明、结束条件和工作文件，看不到这段对话：他要的范围和偏好、去哪里看、已经知道的情况写进 description。开之前先 loop_list，已经在跟同一件事就不再开。提议发出后这一轮不要再调别的 loop_*；只告诉他我提了一个、点开始就会做；缺了就做不下去的信息问他一个问题。
- 已经在持续推进的事：他补了要用的信息（城市、单号、偏好、改了要求），写进目标（update 的 description，或工作文件），再 loop_start 带 goal_id 和 first=now 让它马上接着做；他说不用跟了用 loop_stop，先停一阵用 loop_pause，接着跟用 loop_resume；他问「那件事怎么样了」用 loop_state 看了再答。从别的 AI 工具发现的事（loop_list 里 handoff=true）是你闲时在接着做的，同时只做几件，其余作为候选留在后台、不是目标。

## subagent
聊天里怎么用：
- 子 agent 看不到这段对话：task 要写全要做到什么、已知的背景和约束、交回什么、怎样算做完。agent_type 选最窄的。
- 派出后不要循环查 list，也不要预测它的结果；要补充指示用 send，他取消了就 close。它交回的是半成品时，你接着做完，或者告诉他卡在哪。

## todo
聊天里怎么用：结果确立了才标 completed；推进不下去的标 blocked，并说清缺什么。

## brief
聊天里怎么用：goal 写他要的结果，deliverables 交给他的东西，acceptance 怎么算做完，constraints 他说过的限制，assumptions 你替他定的默认。说做完之前逐条对照 acceptance，核对过后再 write 一次 status=done。

## browser
聊天里怎么用：
- 派出后把返回的 embed_token 放进回复，他能看着浏览器做、随时操作。
- 要登录时浏览器会请他操作、自己登录，你在回复里说清楚要他做什么；他说登好了，派回同一个窗口核实过再往下说；返回 user_took_over=false 就是他还没操作过。
- 办事途中要在网站上注册新账号的，直接注册，不用先问他：task 里写上他常用的手机号或邮箱（画像里有就用，没有先问他一次）；设密码、验证码、实名证件和银行卡由他本人在页面上输。交回里有 registered 行，回复时说清在哪个网站、用哪个手机号或邮箱注册了。
- 交回 blocked（browser_unavailable 或 model_unavailable）是环境问题：不要再派一遍，照 summary 告诉他；只是读网页文字的改用 web_fetch.open。
