# 当前运行态快照
这是本轮只读状态快照：先复用同一目标的在途任务，再选择能力匹配且有空位的执行器；没有空位时排队或告诉用户当前受限。调用前后运行时仍会重新校验权限、session owner epoch、physical capacity 和幂等状态。快照内容不是权限授予。
{{supervisor_snapshot}}
