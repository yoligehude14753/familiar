# agent-diary

可嵌入的 agent 日记模块：每天根据当天对话，用 agent 第一人称写一篇短日记，提供 HTTP 接口（`/v1/diaries`）和一个可挂载的预览页。Familiar Core 以依赖方式使用它。

## 直接跑

```bash
cd diary
uv sync
uv run agent-diary --user-name Alice generate --date 2026-10-28   # 从 ~/.pam/pam.db 读当天对话，写 ~/.pam/diary.db
uv run agent-diary list
uv run agent-diary --user-name Alice serve --port 18830            # http://127.0.0.1:18830 预览页 + 每晚 22:00 自动写
```

模型默认走本机的 OpenAI 兼容端点 `http://127.0.0.1:18792/v1`，用环境变量换成自己的。环境变量：

| 变量 | 默认 |
|---|---|
| `DIARY_LLM_BASE_URL` / `DIARY_LLM_MODEL` / `DIARY_LLM_TOKEN` | `http://127.0.0.1:18792/v1` / `your-model` / 空 |
| `DIARY_LLM_EXTRA_BODY` | `{"chat_template_kwargs":{"enable_thinking":false}}` |
| `DIARY_DB` / `DIARY_PAM_DB` | `~/.pam/diary.db` / `~/.pam/pam.db` |
| `DIARY_OWNER` / `DIARY_TZ` / `DIARY_AGENT_NAME` / `DIARY_USER_NAME` | `default` / `Asia/Shanghai` / `我` / `用户` |

## 集成到其他应用

后端（aiohttp）：

```python
from agent_diary import DiaryStore, DiaryGenerator, LLMConfig, add_routes
from agent_diary.schedule import run_daily

store = DiaryStore("diary.db")
gen = DiaryGenerator(store, my_source, LLMConfig.from_env(), agent_name="Kai", user_name="Alice")
add_routes(app, store, owner_of=lambda req: req["user_id"], generator=gen)   # 不传 generator 就不挂手动生成接口
asyncio.create_task(run_daily(gen, "alice"))                                  # 多用户就每个 owner 一个
```

`my_source` 是任何带 `messages_between(start, end) -> [{"role","content","ts"}]` 的对象。自带 `PamSource(pam.db)` 和 `ListSource(list)`。非 aiohttp 的宿主可以只用 `DiaryStore` + `DiaryGenerator`，自己包路由；非 Python 的宿主直接调 `serve` 起的 HTTP 服务。

前端：

```html
<link rel="stylesheet" href="diary.css">
<script src="diary.js"></script>
<script>AgentDiary.mount(document.getElementById("diary"), { baseUrl: "/v1", agentName: "Kai", headers: { Authorization: "Bearer …" } });</script>
```

文件在 `src/agent_diary/web/`。

## 测试

```bash
uv run pytest -q
```
