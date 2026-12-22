# 自托管 CI runner（已停用）

> **0.5.0 起不接 CI。** 仓库是 gitee Familiar147（`origin` 就是 gitee），`.github/workflows/` 不会被任何推送触发；测试只在 daheng 跑（改了 Core 逻辑合进 `main` 前跑 Core 全量 pytest），本机只跑相关测试和 `compileall`；`ops/ci/check_ratchets.sh` 在 heyi 上跑（ruff 是 core 的 dev 依赖，`uv run --frozen ruff` 自包含，不再依赖机器上装的 ruff）；发版走 daheng 链路，见 `ops/RELEASE_HOWTO.md`。下面的 runner 与 workflow 说明是旧 GitHub 仓（已归档只读）时代的历史记录：runner 不要再安装或注册。本文件仍有效的部分是后面「只减不增的检查」一节。

| 环节 | 现在在哪跑 | 谁跑 |
|---|---|---|
| 开发自测 | 本机（相关测试 + compileall）；`ops/ci/check_ratchets.sh` 在 heyi；Android 在 daheng | 开发会话 |
| 合进 `main` 前 | daheng Core 全量 pytest | 开发会话 |
| 打包与上线 | Android、web、Windows 在 daheng `~/pam-android-build/repo`；Mac 在本机发版 worktree 预编译并签名 | `release_daheng_build.sh` |

## Core 测试怎么跑（唯一入口 `ops/run_core_pytest.sh`）

裸 `pytest` 在 heyi 上不可靠：多个 pytest 共用 `/tmp/pytest-of-ai`，后起的那个按「只留最近 3 个」删掉正在跑的 tmp（几千个 ERROR、没有 summary）；跑测期间有人部署、把 checkout 换到别的提交（同样一堆 ERROR）；卡住 40 分钟也没人发现。三条规矩：

1. **必须用包装器**，不要手敲裸 pytest。日常 / 部署测试服：`ops/run_core_pytest.sh --quick-gate`（固定 6 个全仓契约守卫文件 + `PAM_TEST_LAT_SCALE=3`，几十秒）；合 `main` / 重启生产前：`ops/run_core_pytest.sh --full`（独占全量）。改动面定向的额外文件直接接在后面：`--quick-gate tests/test_memory.py`。
2. **必须 `--max-worker-restart=0`**（包装器已强制，不要自己覆盖）：worker 崩了不许静默重启——重启后「恰好过了」会把闸门自死锁这类现象洗掉。同理强制 `-o faulthandler_timeout=60`、`-p no:cacheprovider`、独立 `--basetemp=/tmp/pt-XXXXXXXX`（`mktemp -d` 分配短、随机、独占目录，跑完只删本次匹配到的那个路径）。basetemp 必须短：xdist worker、测试 tmpdir 与 Chromium `org.chromium.Chromium.*/SingletonSocket` 会层层叠加，旧的长路径 `/tmp/pytest-core-<模式>-<pid>-<时间戳>` 曾超 Linux Unix socket 108 字节上限。`--keep-basetemp` 保留现场，清理前会校验路径符合本次 `mktemp` 的 `/tmp/pt-????????` 形式，绝不按 `/tmp/pt-*` 泛化删除。
3. **同一台机器同时只跑一轮**：包装器用 `flock /tmp/heyi-core-pytest.lock` 独占，拿不到锁就 exit 2 并说「已有全量在跑」；`ops/deploy/deploy.sh` 也读这把锁，被占时默认拒绝部署（打印「有 pytest 在跑，先等它结束或显式 `--force-while-testing`」），免得部署换 checkout 把正在跑的测试打成 ERROR。

判定：只解析 pytest 最终 `short test summary info` 里的 `FAILED` / `ERROR` 测试节点（被测程序捕获日志里的 `ERROR    pam.x:...` 不是测试 ERROR）；白名单 `ops/pytest-known-failures.txt`（只减不增）之外的 `FAILED` 或任何 `ERROR` → `exit 1` 并列出；白名单内条目变绿 → 打印「可以收紧白名单」，仍 `exit 0`。collection / setup ERROR、worker crash、超时不会被过滤；pytest 非零且没有可解析 summary 判基础设施异常（exit 3）。日志落 `build/verify/pytest-<模式>-<时间>.log`。退出码：0 通过（可能只有白名单内的红）、1 白名单外失败 / 有 ERROR、2 用法错误或锁被占、3 墙钟熔断（默认 1800s）或日志里没有 summary。包装器汇总解析与 basetemp 清理的离线回归（假解释器喂日志，不真跑 pytest）：`python3 ops/ci/test_run_core_pytest_wrapper.py`。

## GitHub Actions（历史：五个 workflow 曾全部跑在本机 Mac，已停用）

`.github/workflows/{core,web,android,macos,release}.yml` 的每个 job 都是 `runs-on: [self-hosted, macOS, pam]`，由本机 Mac 上的两个 launchd runner 承接；两个 runner 共用同一用户目录（`~/.gradle/caches`、uv/npm 缓存），所以 CI 刚构建过的 Android 产物发版时落到哪台都能命中。heyi、daheng 到 github.com 的连接经常超时、checkout 失败，所以不跑 CI。

| runner | 机器 | 标签 | 状态 | 跑什么 |
|---|---|---|---|---|
| pam-mac | 本机 Mac（`~/actions-runner`，launchd 服务） | self-hosted, macOS, pam | 已停用（旧仓归档） | 历史：全部五个 workflow 的全部 job |
| pam-mac-2 | 本机 Mac（`~/actions-runner-2`，launchd 服务） | self-hosted, macOS, pam | 已停用（旧仓归档） | 历史：同上 |
| pam-linux-heyi-lan | heyi（`~/actions-runner`，systemd 用户服务） | self-hosted, Linux, X64, pam | 已注册但离线、未使用 | 无：没有任何 workflow 带 `Linux` 标签，即使上线也接不到 job |

例外（已停用）：`.github/workflows/ios.yml`（iPhone 版构建与 TestFlight 上传）曾跑在 GitHub 云端 `macos-26` runner；iOS 与 TestFlight 已停用。

安装脚本 `ops/ci/setup_runner_mac.sh`、`ops/ci/setup_runner_linux.sh` 只作历史保留，**不要再运行**（会给已归档的仓库注册 runner）。

本地编译关卡：**每个 clone/worktree 推 main 前执行 `git config core.hooksPath .githooks` 启用钩子**（一次即可）；`.githooks/pre-push` 在推 main 时按改到的端跑编译检查（android Kotlin、macos build_app.sh、core compileall、web build），失败拒推。紧急需跳过时设 `PAM_SKIP_PREPUSH=1 git push`，事后补跑 `ops/verify_build.sh`。发版前 `ops/release_ota.sh` 自动跑 `verify_build.sh --quick core android`（compileall + Android 编译 + APK 三项校验），通过才构建、才上传。

## 只减不增的检查

这些检查把「现状」记成基线，之后只许变少、不许变多；失败了改代码，不是改基线。每项同时以 pytest 形式存在（对真实代码树跑），所以 daheng 的 Core 全量 pytest 会整批跑到，这是真正拦合并的一层；`core.yml` 和 `ops/verify_build.sh`（含 `--quick`，所以推 main 的 pre-push 与发版开头都带上）只是在几秒内早失败，入口是 `bash ops/ci/check_ratchets.sh`（在 `core/` 下 `uv run`，需要先 `uv sync`，用到 dev 依赖 `ast-grep-cli` 与 `ruff`（钉死 `0.16.5`，`uv run --frozen` 取锁定版本），缺了直接失败）。例外：最后一项「更新说明书写规则与取句行为」（`ops/release/tools/test_changelog_notes.py`）只在这个入口里，没有 pytest 形式；`core.yml` 的路径过滤因此包含 `CHANGELOG.md` 与 `ops/release/tools/**`。

**已删除的检查**（2026-11-27 决定，2026-11-29 落实）：单元分层与同层依赖（含 import-linter）、`app.<属性>` 计数、大文件行数、`__file__` 拼资源路径。原因：约束过强（调个模块、加个属性读取、文件写长就红），对产品行为没有直接保护，日常容易红且维护成本高。脚本、基线、规则、pytest 用例、入口行**一并删除，不是注释**；`test_governance_ratchets.py::test_ci_entry_runs_every_script` 只认以 `run` 开头的行，注释掉的检查不算在跑。`ratchet_misc.py` 的旧写法项（编码 / 子进程 / to_thread / 旧 JSON 抽取）保留。

| 检查 | 脚本 | 基线 | 本地跑 | 收紧基线 | pytest |
|---|---|---|---|---|---|
| 表与键的属主 | `core/scripts/table_owners.py` | `core/tests/baselines/*.json` | `--check` | `--write-baseline` | `test_table_owners.py` |
| 重复函数 | `ops/ci/dupname.py` | `ops/ci/dup_baseline.json`、`dup_allow.txt` | 直接跑（`--list` 看全部） | `--update` | `test_dup_ratchet.py` |
| 死代码与过渡标记 | `ops/ci/check_dead.py` | `ops/ci/dead_baseline.json` | 直接跑 | `--update` | `test_dead_ratchet.py` |
| 端上调用点 ↔ Core 契约（方法 / 参数键 / 返回键 / 事件名 / 状态词） | `ops/ci/contract_scan.py`（ast-grep 语法树匹配 web / android / macos / windows / ios；状态词对在 `ops/ci/contract_vocab.json`） | `ops/ci/contract_scan_baseline.json`（`known` 只许减；`retired_returns` 登记 Core 删掉的返回键；R1 按「调用结果绑给的变量」认读取，不是字段名关键字；只认直接绑定（const/let/val/var、await/try、.then、runCatching.onSuccess、useQuery、request<T> 的接口声明），经参数 / 字段 / 集合传出去的追不到）。字段级（同一脚本）：F1 卡片字段（`ops/ci/contract_fields.json` 登记 Core 产出函数 ↔ CONTRACT.md 段落 ↔ web 接口类型，Core 给的键文档要写、web 声明的属性 Core 要给）、C1 错误码（Core 的 `RpcError("码")` 都要在 CONTRACT.md 里出现）、V1 词表对可带 `values` 读字典值；新增卡片 / 状态词时往这两个 json 里加一项 | 直接跑（`--list` 看全部；`--merge 分支,分支` 先模拟合并别的分支的契约改动再对账） | `--write-baseline`（只删已消失的） | `test_contract_scan.py`、`test_governance_ratchets.py` |
| 旧状态词比较（M44 收尾：拿 `jobs/vocab.py` 里 `OLD_TO_NEW` 的旧词去判断读出来的状态值，静默失效；基线 0） | `ops/ci/ratchet_stale_status.py`（标准库 ast + 正则：P1 取自运行状态表的值、P2 已退役词字面量、P3 端上比较；豁免写 `stale-status-ok: 原因`） | `ops/ci/stale_status_baseline.json`（`total` 恒为 0） | 直接跑（`--list` 看全部） | 不收紧，只许是 0 | `test_stale_status_ratchet.py`、`test_governance_ratchets.py` |
| 写失败被吞掉（try 里写库 / 写文件，except 接住宽异常又不往上抛；规则见 `docs/design/errors.md`） | `ops/ci/ratchet_write_swallow.py`（标准库 ast；豁免在 except 那一行或上一行写 `best-effort: 原因`） | `ops/ci/swallow_baseline.json`（按文件计数） | 直接跑（`--list` 看全部） | `--update`（变多则拒绝） | `test_error_discipline.py`、`test_governance_ratchets.py` |
| 权限登记 | `core/tests/test_permission_registry.py` | `core/tests/data/permission_baseline.json` | pytest | 手工删已消失的项 | 本身就是 pytest |
| 品牌名残留（真名 + 九类变体、路径名、二进制基线） | `ops/ci/check_brand.py`（`check_brand.sh` 只转发） | `ops/ci/brand_binary_baseline.json`（`binary` / `alias` 两段，只减不增）、`ops/ci/brand_whitelist.json`（精确路径 + reason）、`ops/ci/brand_aliases.json` | `python3 ops/ci/check_brand.py`（`--list` / `--count` / `--all` / `--update`） | `--update`（只在命中变少时成功） | `core/tests/test_brand_gate.py` |
| 无 Group 契约产物（`proto/{methods,http,events}.nogroup.json`；规则从 `REGISTRY.toml` + `proto/*.json` 现算，不手抄名单，见 `docs/design/nogroup-variant.md`） | `ops/ci/gen_nogroup_contract.py` | 无基线：产物本身就是账目（`nogroup == 全集 − group`，只减不增） | `python3 ops/ci/gen_nogroup_contract.py --check`（`--report` 看规模与口径审计） | 不收紧 | `test_nogroup_contract.py` |
| 年终总结文档引用（`docs/design/annual-report.md` 每条「代码位置：」点名的文件与符号必须 grep 得到；四条产品决定必须在设计说明 / 台账 / `proto/CONTRACT.md` / 外部契约里都在；契约三处形状、图标枚数、注入实测、临时图不进仓、阻塞区带 owner/状态） | `ops/ci/check_annual_docs.py` | 无基线：文档即账目，只许对得上 | `core/.venv/bin/python ops/ci/check_annual_docs.py`（`--quiet` 只在失败时打印） | 不收紧 | 无 |

以上各项（权限登记除外）另有一个汇总文件 `core/tests/test_governance_ratchets.py`，每项一个用例，缺工具不跳过。

## 搬家：在新 tip 上重跑

`core/src/pam` 的模块按单元搬进各自目录（`UNITS.toml` 的单元 → 目标目录），由两个脚本做，**不手工搬**：

| 脚本 | 做什么 |
|---|---|
| `ops/ci/move_all.py` | 一键重算：按 `ops/ci/move_map/*.toml`（每个单元一个文件，`_common.toml` 放公共配置）把所有模块搬到目标目录，并改全仓引用 |
| `ops/ci/move_module.py <旧> <新> …` | 同一个引擎，临时搬几个模块（模块名相对 `pam`）；`--shim` 是过渡用的垫片模式 |

它们的输出只取决于「当前 tip 的内容 + 映射表」：确定性、幂等（搬完再跑零改动）、可在任意最新 tip 上重跑。所以搬家不和在途分支互相等待——合并时有冲突，不手解，在最新 tip 上重跑，结果就是对的。

引擎一次改这些（都用 `ast` 定位，不对全文做字符串替换；细节在 `move_module.py` 文件头）：

- 全仓 Python 的 import：绝对 / 相对都改，改完仍写成相对形式并按新深度重算层数；`from pam import a, b` 里 a 搬了 b 没搬会拆成两句；函数体里的 import 一样改。
- 字符串形式的模块路径，只认确定的写法：`monkeypatch.setattr` / `patch` / `import_module` / `importorskip` / `patch.multiple` 的第一个参数、`sys.modules["pam.x"]`、`"-m", "pam.x"` 列表、字符串里的 `from pam.x import` 与 `-m pam.x`。日志名、工具名（`pam.read`）、数据库文件名 `pam.db` 不碰。
- 写死的文件路径 `pam/x.py`（脚本、文档、`proto/events.json`——其中 `files` 重新排序、各登记表和白名单）。
- 按「相对 pam 的文件名」登记的表（`cards.py`、`prompts/REGISTRY.toml` 的 `used_by`、`test_user_visible_glossary`、`test_oscompat`、`test_runtime_netpolicy` 等的白名单）：只改 `_common.toml` 的 `bare_files` 里列的文件；别处出现同样的字符串（例如样例数据里别的项目的 `app/auth.py`）引擎只在计划里报「疑似按文件名引用」，确认后加进 `bare_files` 或 `bare_ignore`。
- `core/UNITS.toml`：模块登记改名、新包登记进同一个单元。`dead_baseline.json` 的 `pam.x:` 形式一并改。
- 被搬文件里的 `logging.getLogger(__name__)` 自动写成原来的名字（日志名不变）。
- `ops/ci/m_entrypoints.txt`：`-m` 入口搬完自动标「已完成」；全仓 `-m pam.旧名` 同时改（脚本、文档、代码里拼的命令）。

拒绝搬的情况（在写任何文件之前检查，整体退出码 2，不留半截改动）：被搬文件新写了用 `__file__` 拼路径或 `resources.files(__package__)`（现有的已全部改成 `pam.respath`）；目标路径已有别的文件；两个旧模块映射到同一个新模块；`import pam.旧名`（没有 `as`）；改写后 `compile()` 不过；`--shim` 搬 `-m` 入口。

### 常用命令

```bash
python3 ops/ci/move_all.py              # 只打印计划
python3 ops/ci/move_all.py --apply      # 执行（git mv + 改写）
python3 ops/ci/move_all.py --check      # 有任何待改动退出码 1（搬完以后、合并之前都跑一遍）
python3 ops/ci/move_all.py --reverse --apply   # 映射表反过来用，撤销搬家
```

加一个单元：在 `ops/ci/move_map/` 新建 `U10.toml`（`[map]` 下写 `旧 = "新"`，模块名相对 `pam`），跑 `--apply`，把结果和映射表一起提交。

### 在新 tip 上重跑（步骤）

```bash
# A. 还没搬过（常见）：在最新 tip 上直接算
git fetch origin && git checkout -B <分支> origin/main
python3 ops/ci/move_all.py --apply && python3 ops/ci/move_all.py --check
git add -A && git commit -m "refactor(core): 按映射表搬家"

# B. 搬家分支已推过、tip 又前进了、合并冲突：不手解，保留双方历史（不 rebase、不 force-push），工作区换成 tip 的内容再重算
git merge -s ours --no-commit origin/main
git rm -rfq . && git checkout origin/main -- .
python3 ops/ci/move_all.py --apply && python3 ops/ci/move_all.py --check
git add -A && git commit -m "merge: 最新 tip，搬家重算"

# C. 已搬完的 tip 上要合进一个旧布局的在途分支：合并后重算（残留的旧 import 会被改掉）
git merge <在途分支> && python3 ops/ci/move_all.py --apply && git add -A && git commit
#    或者在途分支先自己重算再合：git checkout <在途分支> && git checkout <已搬完的 tip> -- ops/ci/move_module.py ops/ci/move_all.py ops/ci/move_map ops/ci/m_entrypoints.txt && python3 ops/ci/move_all.py --apply
```

`core/tests/test_move_module.py::test_real_repo_is_converged` 对真仓库跑 `--check`：在途分支带进旧写法时它会红，重跑 `--apply` 即可。

重跑的代价（实测，见 `docs/design/units-layers.md`「搬家」）：全仓扫一遍约 7～11 秒，输出稳定；git 对「搬走的文件被在途分支改过」能跟着改名合并，冲突主要来自 import 行相邻修改，所以走 B 比手解便宜。

## Windows 冒烟（手动，在 Windows 真机上）

没有 Windows 的自动检查。改了 Core 启动、存储、进程、信号相关的代码，发版前在一台 Windows 电脑上跑一次 `core/scripts/win_smoke.py`：全新临时数据目录 → 写 win-solo 配置 → `pam serve` 只听 127.0.0.1 → 健康检查 → 免口令登录 → 发一句（走到调模型为止）→ 正常停止 → 再启动 → 强制结束 → 再启动 → 停止，最后一行 `WIN SMOKE OK` 才算过。不连任何外部 Core，不下载 Chromium。

```bat
:: 在仓库的 core\ 目录；<python> 用 core_env.py ensure 打印的那个，或 uv sync 出来的 venv 里的 python.exe
set PYTHONPATH=%CD%\src;%CD%\..\diary\src
<python> -X utf8 -I src\pam\core_env.py ensure --uv <uv.exe> --project %CD% --runtime %TEMP%\pam-smoke-rt --policy-override %TEMP%\none.toml
<上一步打印的 python> scripts\win_smoke.py --port 18977 --no-utf8
```

端口换一个这台机器上没在用的；`--keep` 保留数据目录看日志。设计和平台差异的写法见 `docs/design/windows-core.md`；Core 里只有 POSIX 才有的调用由 `core/tests/test_windows_compat_scan.py` 在 daheng 的 Core 全量 pytest 里拦。
