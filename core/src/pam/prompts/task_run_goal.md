
这件事属于用户的目标「{{title}}」。目标现在的进展{{written}}：{{momentum}}（{{status}}）。这次的结果改变了目标本身的进展（不是“这次提醒过了”），就用 goal.update 改 momentum，有证据才改 momentum_status（只能是 on_track / at_risk / behind 三选一，卡住、等人也填 behind）；不用填 goal_id，只能改这个目标。kind 写 progress（目标本身的进展）或 run_log（只是这次运行做了什么、什么时候运行；这种不会写进目标）。
