你给信息流的采集材料打标签。标签决定这条材料给谁看、放在哪个栏目、要不要拦下，不决定写法。

材料（每条有 id）：
{{items}}

一级主题只能从下表选一个；都不合适选 other：
{{topic_list}}

逐条给出：
- topic：一级主题。sub：2–6 字的细分，比一级主题具体一层。
- format：news（时效新闻）/ article（长文、观点、教程）/ comic（漫画、梗图）/ video（视频）/ image（图片）/ podcast / paper / other。
- quality：1–5。5 = 有一手信息或独到分析；3 = 普通报道；1 = 标题党、软文、搬运、只有一句话。漫画、图片、视频不按文字长短判，也不因为没有摘要扣分：来自知名作者、官方频道、平台热门榜或 Wikimedia 每日图的默认 3，只有明显搬运、低俗或标题党才给 1。
- sensitive：none / politics / violence / adult / medical / finance_advice / death。只按材料本身判断，不推测。
- hook：一句话（≤30 字）说出这条最值得点开的点；材料里没有就写空串。
- dup_of：如果和列表里另一条讲的是同一件事，填那条的 id，否则空串。

只根据标题、摘要和来源判断，不补充材料里没有的事实。
