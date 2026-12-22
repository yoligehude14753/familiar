# 主动触发在登记表与触发表两边共用的常量（原先在 proactive_triggers，低层的 jobs 为它们向上取；M44：原 flags.py 的开关全部删掉后，只剩这几个常量）
from __future__ import annotations

WAIT_COMPUTE = "等算力："  # 触发 reason 的前缀：算力暂时用不了，等下一次判
STRONG_KINDS = ("event", "calendar", "reaction")  # 有人直接对他说 / 订单变了、日程临近、他自己的反应：只管排队先后和走哪一档（他的回合在跑时也照判），不管能做到哪一步（P-27）
QUIET = "[quiet] "  # 触发 reason 的前缀：判了不出声
