# 模型配置统一入口（model_config）

> 状态：第一步完成（只读门面 + 预设表搬家 + 模型层四个文件的读取点迁移）。基线 `f2828ec6d`，分支 `claude/cb-f-modelcfg`。
> 代码：`core/src/pam/model/model_config.py`、`core/src/pam/model/providers.json`；测试：`core/tests/test_model_config.py`。

## 1. 为什么要做

一个模型的属性散在 8 处（外加看图、思考开关两项），每处有自己的存放位置、写入方和定位方式（按角色、按模型别名、按后端名、按来源 id、按 kind）。
调用点各自去翻 `Config` / `Provider` / policies，同一个属性有好几种取法，改一处容易漏另一处。
目标：**各处只从 `model_config` 的接口取值**；`model_config` 自己不存状态、不重写判断，每个字段都转调现在的权威实现。

## 2. 现状表（属性 → 存在哪 → 谁写 → 谁读 → 用什么定位）

| # | 属性 | 存在哪 | 谁写 | 谁读（权威实现） | 定位 |
|---|---|---|---|---|---|
| 1 | 角色用哪个模型、兜底链 | `config.toml [models]` / `[models.role_fallback]` / `fallback` → `Config.models / role_fallback / fallback`；用户来源顺序 `Config.sources`（kv `models.sources`） | `load_config`；`ModelSources.sync` 写 `cfg.sources` | `Config.model_for / chain_for / base_model_for` | 角色名 |
| 2 | 按任务改模型与参数 | `policies/llm_kinds.toml` + `llm_kinds.BUILTIN` 登记 | 人工改 toml（按 mtime 热加载） | `llm_kinds.kind_cfg(app, kind)` | kind（`域.用途`） |
| 3 | 请求体附加字段 / 结构化输出方式 / 思考强度 | `[model_options."<模型>"]`、`[structured_output]`、`[models.effort]` → `Config.model_options / structured_output / effort` | `load_config`；`ModelSources` 测试后写 `cfg.model_options[src:<id>]` / `structured_output` | `Config.model_options.get`、`Config.structured_mode`、`Config.effort_for` | 模型别名（effort 按角色） |
| 4 | 并发名额、rpm / tpm | `Provider.concurrency / pref_concurrency / auto_concurrency / engine_gpus`；`policies/model_limits.toml` → `Provider.rpm / tpm` | `load_config` + `config_check.rate_limits`；`ModelSources.sync`（设置页、引擎自报） | `model_gate.capacity_source / capacity_of / best_estimate`、`Lane` 限流器 | 后端（provider 名 / 来源 id） |
| 5 | 服务商预设 | 原 `model_sources.PRESETS`（写死），现 `model/providers.json` | 人工改 json | `model_config.preset_catalogue()`（`model_sources.PRESETS` 取它） | 预设 id |
| 6 | 引擎自报窗口 | `Provider.engine_ctx` | `ModelSources` 同步时读引擎接口 | `model_profile.engine_window` | 后端，按模型取最小 |
| 7 | 撞超长学到的上限 | `LLMClient._ctx_learned`（基线：内存、按模型） | `LLMClient.chat` 撞 context 错误时 | 另一条线改成 `LLMClient.learned_ctx(model)`（token、后端×模型） | 模型（将来后端×模型） |
| 8 | 上下文阈值 | `familiar.env PAM_CONTEXT_TIER` + 6 + 7 | 用户 / 部署 | `model_profile.context_window / describe`、`context_budget` | 模型 |
| + | 看图能力 | `vision_pref`（设置页）、`tools.toml phone_vision.models_on/off`、本进程 `_LEARNED`、kv 测试结果、来源 `/models` 自报 | 设置页 / 测试 / 运行时 | `vision_route.Images.manual / auto / sees`、`vision_route.reported` | 模型别名 |
| + | 思考开关 | `thinking_pref`、`policies/trace.toml [[thinking.rule]]`、探到的 `model_options` | 设置页 / 测试 | `thinking.resolve / view / patch / off` | 模型别名（开关按来源） |
| + | 能力标记 capability | 尚无存放；预设表先登记 `capability` | — | `model_config.CHAT`（`embedding` 预留，未定义常量） | 预留：向量模型以后登记成 `embedding`（Strata 不支持 `/embeddings`） |

## 3. 统一入口的接口

```python
from pam.model import model_config

spec = model_config.spec_for(app, "src:abc")   # ModelSpec（frozen 快照）
model_config.chain_for(app, "chat")            # == app.cfg.chain_for("chat")
model_config.preset_catalogue()                # 服务商预设（每次新拷贝）
```

`ModelSpec` 字段与取值来源：

| 字段 | 取自 |
|---|---|
| `alias` / `upstream` | 入参 / `Config.upstream_of` |
| `source_id` / `source_kind` / `paid` | `ModelSources.source_info`（有来源管理时）；没有时按 Provider 推（`sign` → share，`is_paid(base_url)`） |
| `providers` | `Config.providers_for(model)` 的名字 |
| `capability` | 现在恒为 `chat` |
| `model_options` | `Config.model_options.get(model)` 的深拷贝 |
| `structured_mode` | `Config.structured_mode` |
| `effort_by_role` | `Config.effort` 的拷贝（思考强度按角色，不按模型；单项用 `effort_for(cfg, role)`） |
| `concurrency` / `rpm` / `tpm` | 按后端名的 dict：`model_gate.capacity_of(prov)`、`Provider.rpm / tpm` |
| `vision` | 不出网的判断：`Images.manual` → `Images.auto`；含 `/models` 自报的完整判断用 `await vision_sees(app, model)` |
| `thinking_available` | `thinking.view(cfg, model)["available"]` |
| `context` | `model_profile.describe(cfg, model, learned_ctx(app, model))`；`learned_ctx` 经 `getattr(app.llm, "learned_ctx", None)`，没有时 None |

按字段的细粒度函数（热路径用，不要在每次调用里拼整份 `spec_for`）：
`chain_of(cfg, role)`、`model_for(app, role)`、`base_model_for(app, role)`、`upstream_of(cfg, model)`、`model_options(cfg, model)`（原对象，只读）、
`structured_mode(cfg, model)`、`effort_for(cfg, role)`、`kind_for(app, kind)`、`configured_concurrency(prov)`、`engine_slots(prov)`、`engine_gpus(prov)`、
`rate_limits_of(prov)`、`concurrency_of(prov)`、`vision_manual(cfg, model)`、`vision_known(app, model)`、`vision_sees(app, model)`、`thinking_view(cfg, model)`、
`learned_ctx(app, model)`、`context_of(app, model)`、`source_of_model(app, model)`。

**防环约定**：`model_config` 顶层只 import `conf.config` 和 `base.respath`，对 `model_gate / thinking / vision_route / model_sources / model_profile / llm_kinds` 的依赖都在函数内延迟 import，
所以这些模块可以在顶层 `from . import model_config`。新模块登记在 `core/UNITS.toml` U05。

### 服务商预设为什么放 `providers.json`

- 预设是纯数据（id、名字、地址、默认模型、key 地址、能力、地区），不含逻辑；单独成文件后，端上 / 运维脚本以后要读也不用 import Python。
- 打包：`uv_build` 把 `src/pam` 下的非 `.py` 文件一起打进包（`data/mcp_catalog.json`、`data/config_table.json` 等同样做法），路径用 `respath.pkg_file("model", "providers.json")` 取。
- 字段补齐：`name_en`（原来只有百炼 / 自定义写了，其余补成与 `name` 相同，端上英文界面显示不变）、`capability`（全是 `chat`）、`region`（`cn` / `global`；自定义为空）。
  `models.list` 回给端上的 `presets` 多了这两个字段（只增不改，web `Preset` 类型和 Android 都按键取值，不受影响）。

## 4. 已迁移的读取点（行为不变）

| 文件 | 原来 | 现在 |
|---|---|---|
| `model/thinking.py` `resolve` | `cfg.model_options.get(model) or {}`、`cfg.upstream_of(model)` | `model_config.model_options`、`model_config.upstream_of` |
| `model/thinking.py` `patch` | `cfg.effort_for(role)` | `model_config.effort_for(cfg, role)` |
| `model/vision_route.py` `Images.manual` / `reported` / `free_source` | `(cfg.vision_pref or {}).get(pref_key(model))` | `model_config.vision_manual(cfg, model)` |
| `model/vision_route.py` `auto` / `describe` / `status` / `reported` | `cfg.upstream_of`、`cfg.chain_for("subagent" / "chat")` | `model_config.upstream_of`、`model_config.chain_of` |
| `model/vision_route.py` `describe` | `llm_kinds.kind_cfg(app, "phone.vision_look")` | `model_config.kind_for(app, "phone.vision_look")` |
| `model/kind_call.py` `_meets` / `plan` / `ask_json` | `conf.structured_mode(m)`、`conf.model_for(role)`、`app.cfg.chain_for(...)` | `model_config.structured_mode / model_for / chain_for` |
| `model/kind_call.py` `switch_target` | `conf.chain_for(role)` | `model_config.chain_of(conf, role)` |
| `model/model_gate.py` `best_estimate` / `capacity_source` / `Lane.__init__` | `getattr(prov, "auto_concurrency" / "engine_gpus" / "pref_concurrency" / "concurrency" / "rpm" / "tpm")` | `model_config.engine_slots / engine_gpus / configured_concurrency / rate_limits_of` |
| `model/model_sources.py` 预设表 | 写死的 `PRESETS` | `PRESETS = model_config.preset_catalogue()` |

没迁的（同在这四个文件里）：
- `model_gate.capacity_of / capacity_source / best_estimate` 本身：它就是「名额推导」的权威实现，门面反过来调它，不能再让它调门面取名额（会互相调用）。
- `model_gate.kind_of`（算力类别）：转调 `compute_kind.provider_kind`，属于来源分类，等来源类别统一后再迁。
- `thinking.wanted`（`thinking_pref`）、`thinking._host`（`cfg.providers`）：开关偏好与 API 域名，是 thinking 自己的权威判断；`pref_key` 仍定义在 thinking。
- `kind_call._meets` 的 `schema_degrade_pref`、`kind_call._tested`（kv 里的测试结果）、`switch_target` 的 `providers_for / is_disabled / role_fallback / fallback`：属于「来源可用性 / 测试结果」，门面还没有对应字段。
- `vision_route.reported` 的 `providers_for` 与 `/models` 探测：看图能力的权威实现本体。

## 5. 剩余未迁移的直接读取点（`rg` 结果，基于本分支）

命令：

```bash
cd core/src/pam && rg -n '\.model_options\b|\.structured_output\b|\.structured_mode\(|\.effort_for\(|pref_concurrency|auto_concurrency|rate_limits\(|\bPRESETS\b|PRESET_IDS|_ctx_learned|engine_ctx|\.chain_for\(|\.base_model_for\(|vision_pref|thinking_pref|capacity_of|capacity_source' \
  --glob '!model/model_config.py' --glob '!conf/config.py' --glob '!*.toml'
```

| 位置 | 读什么 | 迁移建议 |
|---|---|---|
| `model/llm.py:481,597,1010-1011` | `_ctx_learned` | 另一条线改成 `learned_ctx(model)`；合并后门面已经通过 `getattr` 接上，`llm.py` 内部读写保持私有 |
| `model/llm.py:610` | `cfg.chain_for(role)` / `role_fallback` / `fallback` | 换 `model_config.chain_of`；「无来源时的平台链」与下面四处同式，建议在门面加 `candidates(cfg, role)` 收成一处 |
| `model/llm.py:857` | `cfg.structured_mode(mdl)` | `model_config.structured_mode` |
| `model/llm.py:904,1290` | `cfg.model_options`、`cfg.effort_for(role)` | `model_config.model_options / effort_for`（llm.py 另有线在改，等合并后再迁） |
| `model/compute_kind.py:48`、`ingest/images.py:248`、`tasking/background.py:243`、`model/concurrency.py:37`、`jobs/admission.py:658` | `cfg.chain_for` + 无来源时手拼平台链 | 同上，收进门面一个函数，五处改调它 |
| `phone/phone_vision.py:75,166` | `app.cfg.chain_for("subagent")` | `model_config.chain_for(app, "subagent")` |
| `compute_share/__init__.py:122` | `cfg.base_model_for("chat")` | `model_config.base_model_for` |
| `compute_share/__init__.py:135`、`jobs/admission.py:140`、`model/concurrency.py:52-54`、`model/model_sources.py:892` | `model_gate.capacity_of(prov)` | `model_config.concurrency_of(prov)` |
| `conf/config_check.py:359` | `policies/model_limits.toml` | 保持：它是 rpm/tpm 的装载点（写入方）；读取一律经 `Provider.rpm/tpm` → `rate_limits_of` |
| `model/model_profile.py:41` | `Provider.engine_ctx` | 保持：上下文窗口的权威实现 |
| `model/engine_probe.py:247` | `engine_ctx`（报错附带的诊断字段） | 不是读属性，不迁（另有线在改） |
| `model/model_sources.py:249,303,360,725,768,1253,1443` 等 | 写 `thinking_pref / vision_pref / model_options / auto_concurrency / engine_ctx`、`PRESET_IDS` | 这些是**写入方**，留在来源管理；只读的地方等 model_sources 那条线合并后再迁 |
| `conf/config.py` | `Config` 自身字段与方法 | 权威存放，不迁 |
| `jobs/pipeline.py:361` | 注释里提到 `cfg.structured_output` | 只是文档，不迁 |

## 6. 风险与后续

- 治理：门面取 `app.cfg` 只经 `_config(app)` 一处；`kind_for` 由 `vision_route.describe` 使用，`check_dead.py` 不新增死代码。
- 门面是快照：`spec_for` 返回的值不随配置热更新，长期持有要重新取。
- `spec_for` 会读 kv、policies、`familiar.env`，不适合放在每次请求的热路径；热路径用细粒度函数。
- `paid` 在没有来源管理（测试替身）且不是用户来源时为 False，是 `src:` 但没有用户后端时为 None（不知道）。
- `capability` 现在没有存放处，恒为 `chat`；向量模型接入时在来源登记里加 `capability = embedding`，`spec_for` 改读它，链选择要按能力过滤。
- 下一步：给第 5 节「同式的平台链」加门面函数并替换五处；llm.py / model_sources.py 两条线合并后迁剩余读取点。
