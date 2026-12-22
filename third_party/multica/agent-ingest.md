# 从 Multica 拷来的部分

来源：https://github.com/multica-ai/multica ，commit 6ccbdd178ac7dcaf970acfc9a3836be2ca864c49，许可证原文见同目录 `LICENSE`（Apache-2.0 + 附加条款）。

| 我们的文件 | 拷的什么 | 原文件 |
|---|---|---|
| `core/src/pam/credentials.py` `SECRET_PATTERNS` 后半段 | AWS secret key、Slack xox*/xapp、GitLab PAT、Stripe live key、带密码的数据库连接串几条正则 | `server/pkg/redact/redact.go` |

各家会话的解析没有拷：Multica 解析的是它自己拉起的 agent 的实时输出（`server/pkg/agent/*.go`，Go），不是磁盘上的会话文件，
我们的 `agent_ingest/parse.py` 读的是后者。
