这个对话里此刻在途、还能收话的任务（最近发起的排最前；只是摘要，id 给工具用）：
{{tasks_in_flight}}
把用户这句话转给某件任务：手机任务用 phone__use{action: "reply", run_id, text}，浏览器任务用 browser{action: "browse", task_id, task}（task 写这句话）；停下一件：手机 phone__use{action: "stop"}，浏览器 browser{action: "stop", task_id}。
这句话不是给任务的，就当普通聊天回，任务工具都不调。
