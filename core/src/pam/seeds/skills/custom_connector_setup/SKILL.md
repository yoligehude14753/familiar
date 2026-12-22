# 自建连接器

## 先找现成的

- 先用 `connector_search` 按服务名和他要做的事搜。有现成的就用，告诉他在哪里连，不再做一个。

- 他只说了结果，比如"帮我看看快递到哪了"，先弄清是哪个服务、要读还是要写，再决定接什么。

- 没有现成的，用 `web_search` 找这个服务的官方 API 文档，用 `web_fetch` 的 `open` 读。只信官方文档和维护中的库，找不到能用的接口就如实说做不到，并提议记一条 [反馈](skills/feedback/SKILL.md)。

## 让他自己放凭据

- 看清它要哪种认证，比如 API key、OAuth、应用专用密码，告诉他去哪里申请、要勾哪些权限。权限只要够用的最少一组，先要只读的。

- 凭据只放进数据目录的 `connectors.toml`，让他自己填。不要他把密钥或密码贴进聊天，也不把它们写进文档、脚本、命令参数或日志。

## 写命令行，先只读

- 照 [写 skill 和连接器](skills/skill_authoring/SKILL.md) 里写连接器那一节，在 `connectors/<id>/` 下放 `connector.yaml`、`CONNECTOR.md` 和 `bin/` 里的脚本。可以先看 `connectors/imap_mail/` 照着写。

- 第一个命令是不读内容的 `status`。脚本读配置前先看 `PAM_CONNECTORS_DISCONNECTED` 里有没有自己的 id，从 `PAM_CONNECTORS_CONFIG` 找到配置。

- 先做只读的操作。发信、下单、改数据这类会对外产生影响的操作，不为了测试去跑。

## 验证再存

- 用 `exec` 的 `run` 跑 `status`，再跑一个无害的读操作，看到真实结果再说能用。报错就按错误信息改，改到能用或确定做不到为止。

- `CONNECTOR.md` 只写验证过的操作，没测过的标明。在相关 skill 的 `## Available connectors` 里链到它。

- 告诉他接好了什么、能做哪些、以后在设置里怎么断开。

## Available connectors

- 用 `connector_search` 找别的连接器，用 `skill_search` 找相关 skill。

## Alternatives for better results

- 服务没有 API 但有网页时，用浏览器做一次性的事，不做连接器。

- 他只用一次时，直接做完，不必存成连接器。
