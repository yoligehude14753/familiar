# 过验证指南：每种验证一节，二级标题是指南名（bot_challenge.assess 的 guide、bot_challenge.guide 按它取，标题是结构契约，别改）；Muse 的指南正文没取到，这里按 i_challenges.md 的列表和 browser.act / browser.observe 的能力自写。

## verification-checkbox
1. 一个勾选框或按钮（“我不是机器人”“验证你是真人”）：有 ref 就 browser.act kind=click 点 ref；在 iframe 里没 ref 就 look 描述框的位置，within 给组件的 ref。
2. 点完用 kind=wait 等勾变成对勾或出现通过文字（condition=visible，text 写通过文字），不要连点。
3. 点完弹出图片题，按弹出来的题型读对应指南（image-grid、image-click 等）。
4. 勾上又被清空、转圈后回到原样：等几秒再点一次；连续两次通过又重置，按系统提示里的恢复规则 report。

## automatic-check
1. 页面写着“请稍候”“正在检查浏览器”，没有要你点的东西：不要点、不要刷。
2. browser.act 一个 wait：对检查组件的 ref 用 condition=hidden，或对目标页面会出现的文字用 condition=visible，timeout_ms 给到 30000–60000。
3. 读 wait 返回的 view：放行了就 bot_challenge.assess status=clear；变成勾选框或谜题就按那一类读指南。
4. 等过一轮仍卡住：再 wait 一次；还不动再 bot_challenge.recover reload_page。

## block-page
1. “拒绝访问”“请求已被拦截”（外文页面照原文认），带参考号、什么都不能点：记下参考号和原文，bot_challenge.assess status=bot_wall。
2. 先 browser.cooldown 等 10–30 秒（它等完会再看一次 tab），看是否自己放行。
3. 仍是拦截页：bot_challenge.recover reload_page 一次。
4. 刷新后还是：report blocked，写清参考号、原文和试过的办法。

## slider-puzzle
1. 先 browser.observe 带 image.crop 放大拼图区（scale=2），看清缺口相对轨道起点的位置。
2. 拖把手到端点的：kind=drag，from_look 描述把手、to_look 描述轨道的另一端，from_within / to_within 给组件 ref。
3. 拼缺口的：mouse_down 按住把手（look），mouse_move 按估算的 dx 移动，看返回的截图里拼块和缺口是否对齐，差多少再 mouse_move 微调，对齐后 mouse_up。
4. 被拒多是没对准或拖得太匀太快：分两三段 mouse_move，最后一段小幅修正；仍不行用组件的刷新按钮换一题。

## network-block
1. 页面明说是网络地址或“你的网络有自动化活动”（如 Cloudflare Error 1005）：记下原文和编号，bot_challenge.assess status=ip_blocked。
2. 这类拦截不靠解题或刷新能过，这里也换不了网络：直接 report blocked，写清网站原话和编号。

## soft-block
1. 页面加载了，却是空白、结果为空、一直转圈、按钮点了没反应：先确认不是任务条件本来就没结果（换个宽一点的查询对照）。
2. browser.act kind=wait 等主要内容出现（text=应出现的字），再 observe。
3. 仍无内容：bot_challenge.recover reload_page；之后回首页，从站内导航或站内搜索走到同一页，不用深链接。
4. 都不行，bot_challenge.assess status=bot_wall，再 report blocked，写清试过的办法。

## page-load-failure
1. 浏览器自己的错误页（“无法访问此网站”）或导航一直不结束：bot_challenge.assess status=environment_error。
2. bot_challenge.recover reload_page 一次；还是不行，用 browser.act kind=navigate 打开站点首页再走过去。
3. 首页也打不开：report blocked，写清浏览器给的错误原文；这不是验证，别当成被拦截。

## press-and-hold
1. 先 observe 看按钮和进度条，题面写了秒数就照着算。
2. browser.act kind=hold，look 描述“写着按住的按钮”，within 给组件 ref，duration_ms 给到题面要求再多 1–2 秒（没写就先 5000–8000，最多 15000）。
3. 进度没填满就松了：下一次加长 duration_ms；返回 pointer_hold_unsupported 时，不要缩短按住时间，换组件提供的别的形式。
4. 填满后用 wait 等通过文字出现，再 bot_challenge.assess。

## image-grid
1. 先 observe 带 image.crop 放大整个网格（scale=2），逐格核对题面规则；注意“所有”“不含”“直到没有为止”这类词。
2. browser.act kind=click，look 照题面的规则一次写全所有要选的格，within 给网格 ref。
3. 点完再看一次：选过的格子可能换成新图，新图符合规则就接着点，直到不再出现。
4. 确认无误再点“验证”或“下一步”的 ref；提示还要再选、或换了一轮，按新截图重新判断。
5. 某一轮看不准，用组件的刷新按钮换一题，不要瞎猜交。

## image-click
1. 题面要你在一张图里点一个点或一个物体（找不同、镜像、和参考图一样的）：先 observe 带 image.crop 放大，必要时 image.annotations 标出候选点核对。
2. browser.act kind=click，look 写清物体的样子和它在图里的相对位置，within 给图片 ref；不要只点图片的 ref，那是整张图。
3. 要依次点几个的，在一次 click 里按顺序写全，或分几次各点一个、每次看返回的截图。
4. 点完找确认按钮的 ref 提交；被拒就换一题。

## start-gate
1. 只有一个“开始”“继续”按钮（外文页面照原文认）：click 它的 ref（没 ref 就 look + within）。
2. 点完看返回的 view：直接放行就 bot_challenge.assess status=clear；打开了谜题就按题型读对应指南。

## rotation-puzzle
1. 先 observe 带 image.crop 放大图片，判断要转多少度才正（看地平线、文字、人物头朝上）或和参考图一致。
2. 滑条控制的：mouse_down 按住滑块，mouse_move 一段，看截图里图片转到哪了，再微调，对了 mouse_up。
3. 箭头按钮控制的：click 箭头的 ref，每点一次看一下角度，按步长算出还要点几次。
4. 直接拖图片转的：drag 或 mouse_down / mouse_move / mouse_up 沿圆弧移动，边移边看。

## text-captcha
1. observe 带 image.crop 放大验证码图（scale=2 或 3），逐个字符辨认；注意大小写、0/O、1/l/I。
2. browser.act kind=fill，ref 给输入框，text 写辨认出的字符，再 click 提交按钮的 ref。
3. 看不清就点“换一张”或刷新图标拿新图，别硬猜；有音频版可读 audio-challenge。

## sign-in-check
1. 页面要你登录才能证明是人、或不登录只给受限视图：这是登录，不是验证。
2. 不要自己去登录：report blocked，写明需要登录、卡在哪一步、登录页地址；登录归调用者（会交给登录专家）。

## arithmetic-and-counting
1. 求和、数物体、骰子点数：observe 带 image.crop 放大，逐个数，必要时 image.annotations 在每个物体上打点，用返回的点数核对。
2. 读清题面：数的是哪一类、要不要排除某种、答案填数字还是选项。
3. fill 答案到输入框 ref，或 click 正确选项，再提交。

## icon-order
1. observe 带 image.crop 放大，先认出题面要的顺序（通常在提示条里）和每个图标在图里的位置。
2. browser.act 一次 click，look 按题面的顺序把要点的图标写全，within 给图片 ref；或分几次点，每次看结果。
3. 点错一个通常整轮作废：用刷新换一题重来。

## audio-challenge
1. 查看是否能切换为文字题或无障碍题。
2. 这里听不到音频；没有页面提供的文字内容就不能猜答案。
3. 不要打开邮箱、下载或转交音频；说明受限并按实际结果汇报。

## waiting-room
1. 排队页（“您正在排队”“预计等待 N 分钟”）：不刷新、不开新 tab，刷新会丢掉位置。
2. browser.act wait 等目标页面文字出现，timeout_ms 用 60000；返回后再看排队进度，继续 wait。
3. 页面写明等待时间很长：bot_challenge.assess status=rate_limited，retry_after 照写，report 写清预计等待，让调用者决定等不等。

## game-puzzle
1. 用箭头、选项或别的控件把图片、物体或摆放调到和目标一样：先 observe 放大对比目标图和当前图。
2. 每点一次控件（click 箭头的 ref）就看返回的截图，记下每一步的变化规律，再算出还要几步。
3. 对上后点提交按钮的 ref；被拒就换一题。

## path-drawing
1. 要按顺序穿过几个物体画一条不交叉的线：先 observe 放大，用 image.annotations 标出各物体中心，排好顺序。
2. 一笔画完：mouse_down 在起点，按顺序连续 mouse_move（dx、dy 按截图像素算），最后 mouse_up；中途别松开。
3. 路线复杂时用一个 kind=program：在 frame 上算出各点坐标，返回一串按住、移动、松开的步骤；坐标按 program 自己 frame 的尺寸算，不照抄放大图上的坐标。

## maze
1. 问哪个出口连着起点：observe 带 image.crop 放大迷宫，沿通道顺着找，必要时 image.annotations 标出路线核对，再 click 对应出口或选项。
2. 要拖着走过迷宫的：mouse_down 在起点，沿通道分段 mouse_move，每段看截图确认没碰墙，到终点 mouse_up。
3. 要用方向键操控的：press ArrowUp/Down/Left/Right，每几步看一下位置。

## moving-target
1. 跟踪移动物体、掐时机点击或松开、躲开移动障碍：先 observe 一两次看清运动的方向和速度。
2. 掐时机的：用 kind=program 在 frame 里读像素找目标位置，到位时返回点击或松开步骤。
3. 跟随或躲避的：整段交给一个 program，从按下、按每帧位置移动到松开都由它返回；不要拆成多次 drag，那会断开笔画。
4. 被拒就看是早了还是晚了，调整时机再来，或换一题。
