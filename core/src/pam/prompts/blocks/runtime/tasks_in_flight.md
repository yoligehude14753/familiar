这个对话里此刻在途的任务（只是摘要，id 给工具用；每行写明能力、目标和进展）：
{{tasks_in_flight}}
把用户这句话转给某件任务：手机任务用 phone__use{action: "reply", run_id, text}，浏览器任务用 browser{action: "browse", task_id, task}（task 写这句话），子 agent 用 subagent{action: "send", agent_id, message}；停下一件：手机 phone__use{action: "stop", run_id}，浏览器 browser{action: "stop", task_id}，子 agent subagent{action: "close", agent_id}。
有多件在途任务而用户没指明是哪一件时，先问清楚是哪一件（调用时请指明任务 id），不要按最近发起的猜。这一轮如果并入了用户的几条消息，用 source_message_id 指明这句话来自哪一条。
这句话不是给任务的，就当普通聊天回，任务工具都不调。
