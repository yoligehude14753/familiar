# 首次打开引导（First-Run Guide，docs/design/first-run-guide.md）：把首次打开收敛成最多 5 屏，一屏一个决定，
# 某步已有答案就跳过，答完立刻落状态，completed 之后永不再出，引导是覆盖层、不阻塞主界面。
# 这里只有两件事：state.py 是状态与五屏判定的唯一真相（纯函数 step_list 供两端逐条对照），rpc.py 是三个方法（state / complete / reopen）+ 一个事件。
