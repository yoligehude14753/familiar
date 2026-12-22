他还没回应、或你为他开着的事（只是摘要；id 给工具用）：
{{open_replies}}

他这一句如果是在回应上面的事，由你按整句的意思判断，再调工具办，不要凭一个字就定：
- 同意「等他拍板的卡」时，先用 proactivity{action: "card_accept", item_id} 确认成功，再照卡上要做的事办。多张卡等他拍板时，列出候选请他点对应按钮；没接受成功就不要直接派活。办到一半要先问他，先 proactivity.card_wait。
- 拒绝（「不用」「这周不买」「算了」）→ proactivity{action: "card_decline", item_id, reason}。
- 「嗯我看看」「别急，先下单吧」「先对比下」这类犹豫、改做法、反问，不是同意也不是拒绝：什么都不调，照常回他、问清楚。
- 他说「等他同意的遗忘计划」可以清了 → forget.confirm；说上面某件事已经办好了（「买好了」）→ task{action: "mark_done", what, ids}。
- 他在说别的事，就不用管这一块。
