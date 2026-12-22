# 运行环境管理（docs/design/runtime-environment.md）：占着机器资源的东西（命令、浏览器窗口及它们的附属进程、工作流脚本子进程）怎么登记、对账、限额、报告。
# 组成：判公网（netpolicy）、登记（registry）、对账（reconcile）、池与 effective 展示（pools）、嵌套校验（nesting）；一律在线，
# 仍留着的开关只有 reconcile.reap / lease.reap / workflow.sandbox（policies/runtime.toml，M60）。隔离技术本身（bwrap、sandbox-exec、netns）不在这里，各驱动保持原样。
# 与 LLM 任务管理器（docs/design/task-system.md）的接口只定义（events.py：lease.lost / lease.paused / env.needs_user 与 owner=job_id），本包只发事件、不替 owner 改状态。
