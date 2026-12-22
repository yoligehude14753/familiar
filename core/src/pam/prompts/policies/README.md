# policies：各领域的可调参数

每个领域一个 `<领域>.toml`（例如 `reactions.toml`、`soul.toml`、`proactive.toml`），**由对应领域的负责模块创建和维护**。领域和负责模块的对照见 `docs/design/README.md` 的「领域与负责模块」，参数含义写在 `docs/design/<领域>.md`。B:registry 只提供加载器，不在这里放任何领域的参数。

- 代码只能这样读：`pam.design.policy("<领域>").get("<键>", 默认值)`。点号可以取嵌套表，例如 `.get("quiet_hours.start", "23:00")`。不要在逻辑里写死这些值。
- 在用到参数的地方现取，不要在 `__init__` 里存下来。每次调用都会按 mtime 复查文件，这样改了下一轮就生效。
- 新建 `<领域>.toml` 时，在 `REGISTRY.toml` 对应领域分段里登记一条 `kind = "policy"`、`path = "policies/<领域>.toml"`，然后跑 `uv run pytest tests/test_design.py`。
- 键名用小写加下划线；时间统一用分钟或毫秒，在键名里写明单位（`ttl_ms`、`cooldown_min`）。
- 运行时覆盖：`<data_dir>/design/policies/<领域>.toml`（heyi 上是 `~/.pam/design/policies/`）只写要改的键，按键深合并到包内默认值上。语法错误时整份忽略，回退到默认值；某个键的类型和代码给的默认值不一致时，这个键回退到默认值。
