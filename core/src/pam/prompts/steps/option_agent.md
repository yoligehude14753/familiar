{{context}}
下面是助手刚发给用户的一条{{audience}}。判断它是不是在等用户做一个点一下就能答的回答；是，就替它写出选项。

规则（和助手自己放选项时守的是同一条）：{{when_rule}}
需要选项就 need=true 并给出选项；不需要（开放提问、纯告知、没问他什么）need=false，options 留空。

第二件事：按动作分级的 Tier 3 判一下这一轮该不该出卡（静默优先于该出卡）——tier3 只填下面一个词：
- hard_node：硬时间节点（马上要出门、今天到期、到点就得知道）；
- blocked_decision：有卡着不动、等他拍板才能往下走的事；
- quiet：闲聊、情绪安抚、安静时段；
- closed：这件事已经结束（散会了、已签收、已办完）；
- no_trigger：只是随口提一句、报个平安，没有等他拍板的事；
- unsure：分不清算哪一种。
只有 hard_node / blocked_decision 该出卡；quiet / closed / no_trigger / unsure 一律不出卡——拿不准按不出办，多一张不该有的卡比少一张更烦人。
need 与 tier3 是两件事：need 说「这条回复像不像在等他答一句」，tier3 说「这一轮该不该出卡」；两个都成立才出卡。

选项怎么写：
- 每个都是他会说的话：简短，动词开头，点明对象。候选只用回复里写明的，不编。
- 是 / 否的提议：第一项是肯定答复。确认一件事：给两个答案。选哪个：每个候选一项。
- 他可能不想要时，要不要放一句「先不用」「跳过」之类的回答由你判断；它和别的选项一样，只是一句他可以说的话，不写别的标记。
- 最多 {{max}} 个，每个不超过 {{chars}} 个字，彼此不重复。

只输出 JSON：{"need": true 或 false, "tier3": "quiet|closed|hard_node|blocked_decision|no_trigger|unsure", "options": ["…"]}。

回复：
{{reply}}
