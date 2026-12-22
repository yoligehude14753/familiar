# Core 依赖：离线可起、国内镜像回落、装不上不拖垮 Core

2026-11-12，deps-mirror。涉及本机核（Mac `macos/scripts/run_core.sh`、Windows `windows/src/local-core.ts`）、自装服务器（`core/scripts/install_core.sh`、`self_host.sh` 调它）、发版部署（`core/scripts/deploy_core.sh`）。

## 以前的问题

- 本机核每次启动都是 `uv run --frozen --no-editable`：升级后第一次启动按新的 `uv.lock` 从 PyPI 下新依赖，还要从 PyPI 下构建后端（`uv_build`）把 pam / agent-diary 打成包。离线时下不了，`run-core` 退出，launchd 一直重启，整个 Core 起不来。
- `--frozen` 只认锁文件里的 `files.pythonhosted.org` 地址，设 `UV_DEFAULT_INDEX` 也没用（实测），所以国内用户没有镜像可走。第一次下 Python 3.12 走 GitHub，国内同样常下不动。
- 自装服务器：`install_core.sh` 只在探不通 google 时换一次镜像（不锁版本地重新解析）；升级时先把新代码换上去再装依赖，依赖装不上时旧代码已经删了。`deploy_core.sh` 只在组配置写了 `PAM_UV_INDEX_<node>` 时才走镜像。

## 现在的做法

### 下载源写在 policy

`core/src/pam/prompts/policies/deps.toml`：`indexes` 按顺序 PyPI → 清华 → 阿里云，每个给 `simple`（索引）和 `files`（`files.pythonhosted.org/packages` 在这个镜像上的同一路径）；`python_mirrors`（空串 = uv 默认，下一个是 npmmirror）；`probe_timeout_s`、`http_timeout_s`、`keep_envs`。覆盖文件 `<数据目录>/design/policies/deps.toml`，只写要改的键（写了 `indexes` 就整组换掉）。每个源先探 `simple/pip/`，探不通直接跳过，不在死源上等下载超时。

### 按测速选源、慢了换源（第 3 块）

以前「通就用」：国内办公网 PyPI 能通但只有约 80 KB/s，71 个包 12 分钟一个没装完也不会换（办公网测试机 实测，0.3.9.51）；Python 也一样，GitHub 能通就一直从 GitHub 下。现在：

- **装之前测速**：同时从每个源取同一个文件的前 `speed_probe_bytes`（256 KB）字节（`Range`），每个最多 `probe_timeout_s` 秒，按实测速度从快到慢用；一样快按 policy 的顺序。依赖用 `speed_probe`（pygments 的 wheel 在 `files` 下的路径，各镜像同路径），Python 用 `python_default` + `python_speed_probe`（GitHub 上的一个 cpython 包，npmmirror 同路径）。取不到的：依赖退回探 `/pip/`，通就排在测到速度的后面、不通跳过；Python 排最后（Node 的 fetch 不走系统代理，uv 可能走得通，不扔）。源列表和阈值都在 policy，不按语言或渠道写死；以后加源只改 `deps.toml`。
- **装的时候慢了换源**：每 `slow_window_s`（60）秒看一次 uv 缓存目录 + 目标环境目录长了多少，不到 `slow_min_kbps`（30 KB/s）× 窗口就停掉这次、换下一个源；uv 缓存里已经下完的包下一个源直接用，不重下。最后一个能用的源不因为慢被停（都慢也要装完）。
- 用在：`core_env.py`（Mac / Windows 本机核的依赖）、`run_core.sh`（Mac 的 Python）、`windows/src/local-core.ts`（Windows 的 Python）、`uv_sync_mirrors.sh`（自装服务器 / 发版部署的依赖，`PAM_DEPS_PREFER_MIRROR` 只在测速一样时决定先后）。
- 都连不上：和以前一样（「连不上X」原因，用上一版环境起或失败退出）。

本机（国内网络）实测 256 KB：依赖 PyPI 103–180 KB/s、清华 181–341 KB/s、阿里云 269–662 KB/s，三次都选阿里云 → 清华 → PyPI；Python GitHub 83–107 KB/s、npmmirror 495–514 KB/s。

**超时与续装**：Windows 壳「在这台电脑上运行」的准备运行环境（Python + 依赖）这一步本身没有总超时；120 秒只管「起来后等它就绪」。uv 单个文件的读超时是 `http_timeout_s`（60 秒，`UV_HTTP_TIMEOUT`）。中途失败或被关掉，再点一次就是重新跑 `ensure`：装了一半的环境目录删掉重建，但 uv 缓存里下完的包都在，只补没下完的。准备期间壳每 3 秒把 uv 缓存 + 依赖环境比开始时多出的字节数（`bytes`）和开始时间（`since`）放进进度，页面显示「已下载 X MB」，超过 5 分钟改说「网络较慢，还在下载：已下载 X MB · 已用 N 分钟」。

### 本机核（Mac / Windows）

1. **Python**：`uv python find --managed-python --no-python-downloads 3.12`，没有就 `uv python install --no-bin 3.12`，按 `python_mirrors` 依次换 `UV_PYTHON_INSTALL_MIRROR`。
2. **依赖**：`core/src/pam/core_env.py ensure`（只用标准库，用上一步的 Python 以 `-I` 按路径跑，不 import pam）：
   - 环境按锁文件哈希放 `<数据目录>/runtime/envs/<哈希>/`，装好才写 `.ready`；已经 `.ready` 就直接用，启动不做任何事。
   - 只装第三方包：`uv export --frozen --no-dev --no-emit-project --no-emit-local` 得到带哈希的清单，`uv pip sync --require-hashes`。pam 和 agent-diary 由 `PYTHONPATH` 指到安装包里的源码，不在用户机器上构建，所以不再需要构建后端。
   - 源的顺序：安装包里的 `wheels/`（打包时开了构建选项才有；`--offline --no-index --find-links`，不联网）→ policy 的索引（`--index-url`）。版本和哈希都来自锁文件，换哪个源装出来的都一样。
   - 都装不上：删掉装了一半的目录，用 `envs/` 里最新的 `.ready` 环境（没有就用旧版 `uv run` 留下的 `runtime/venv`）起 Core，`runtime/deps-status.json` 记 `{ok:false, env, wanted, reason, missing}`；连上一版都没有才失败（退出码 3，原因给到首次分流页 / 日志）。
   - 装好后留这一版 + 最近的上一版（`keep_envs = 2`），其余删掉。
   - 一台机器同时只有一个在装（`envs/.lock`）。
3. **起 Core**：`<环境>/bin/python -m pam.conf.deploy_config …`、`-m pam.cli serve …`，环境变量 `PAM_DEPS_STATUS` 指向状态文件。
4. **提示**：Core 的 `pam/datalife/deps_status.py` 读状态文件，放进 `hello_ok.deps` / `/v1/health.deps`（`proto/CONTRACT.md`）；网页（Mac、Windows 内嵌同一份）和 Android（手机连 Mac / Windows 本机核时）`ok:false` 时在连接条下面放一句「更新依赖没装上，部分功能暂不可用。」。
5. **后台补装**：用上一版环境起时，`deps-status.json` 还记下重装的命令行 `retry`（`core_env.py ensure` 原样的参数）。Core 里 `deps_status.retry_loop` 每 `retry_interval_s` 秒（policy，默认 300）照它跑一次：每次先探索引，不通就等下一次，所以断网时几乎不花什么。装上了（状态文件 `ok:true`）立刻发 `deps.status {ok:true}`，端上的提示收起；然后每 `idle_poll_s` 秒看一次 Core 闲不闲——`run_center.runs()` 为空（没有回合、定时任务、后台活、管线、手机 / 浏览器任务、后台命令）且 `background.not_idle()` 为 None（前台没在用、他刚才没说话、模型门没有靠前的请求）——闲了走和 SIGTERM 同一个关停（`shutdown.begin`：被打断的算重启、下次接着做；数据目录锁标 stopping）。
   - Mac：launchd（`KeepAlive`）重新跑 `run-core`，`ensure` 看到新环境已 `.ready`，直接用它起。
   - Windows：壳不看着 Core（关了壳 Core 照跑），所以壳给 Core 设 `PAM_SELF_RESTART=1`、`PAM_PID_FILE`、`PAM_CORE_LOG`：Core 关停前用新环境的 python、同样的参数起接班进程（它等这边退完再拿数据目录锁，`core_lock.WAIT_HOLDER_S`），pid 写回壳用来停 Core 的那个文件。
   - 下次启动（开机、重装）本来也会照常再装一次。

**新目录装好再切**：做到了——新环境装在新目录，装好之前一直用旧的，旧的至少留一版当退路。

**安装包带 wheel（构建选项，默认关）**：`PAM_BUNDLE_WHEELS=1 macos/scripts/package_core.sh …` / `node windows/scripts/package_core.mjs --wheels` 打包时调 `core_env.py bundle`（`pip download --only-binary=:all: --platform …`，按锁文件哈希校验）；下不全只告警、不带 `wheels/`。发版链（`build_app.sh`、`build_win.mjs`、`release_ota.sh`、`release.yml`）不开：Mac 包会从约 24 MB 变成约 92 MB，一天发多版时每次自动更新都多下 68 MB；升级本来就要联网，PyPI 不通有清华、阿里云和「用上一版环境起 + 后台补装」两层兜底，带 wheel 只在完全离线时有用。`core_env.py` 里「包里有 wheel 先用」的逻辑保留，包里没有就直接走索引。pip 按打包机算环境标记：只给某个系统的包在 Mac 上打 Windows 包时会漏，那时离线装失败，自动退回索引。

**Python 不打进安装包**：第一次装仍是先 uv 默认（GitHub），下不动换 npmmirror（`python_mirrors`）。

### 服务器（自装 / 发版部署）

`core/scripts/uv_sync_mirrors.sh <core 目录> --no-dev`：先 `uv sync --frozen`（PyPI，锁文件原样）；不通就把锁文件里的 `pypi.org/simple` 和 `files.pythonhosted.org/packages` 换成镜像上的同一路径（版本、哈希不变，uv 照样逐个校验），`UV_DEFAULT_INDEX` 设成镜像（构建后端也从镜像取），装完把锁文件换回去（中途被打断，下次开头先换回）。`PAM_DEPS_PREFER_MIRROR=1` 先试镜像、PyPI 放最后。下载失败时 uv 还没动已装的 `.venv`。

- `install_core.sh`：国内机器（探不通 google）先试镜像；升级时上一版代码留在 `<目录>.old` 直到依赖装好，装不上就把 `.venv` 挪回去换回上一版，`STEP:fail:install` 说「已退回上一版，Core 照常运行」，并清掉 `done:download`，重试时重新下这个安装包。
- `deploy_core.sh`：组配置写了 `PAM_UV_INDEX_<node>` 就先试镜像，其余照 PyPI → 清华 → 阿里云。

### 浏览器（本机核的 Chromium，第 4 块）

以前：Mac / Windows 本机核每次起来（`gateway.serve` → `browser/install.autoinstall`，云电脑模块开着、cast 模式）缺 Chromium 就跑 `playwright install chromium`。Playwright 每次把包下到一个新的临时目录、失败或被停就删掉，所以重开 Familiar 从头下；源只有它自己的 CDN（国内办公网实测约 70 KB/s，三个包约 310 MB，要一个多小时）。它在本机核起来之后才开始，首次装依赖那时已经装完，不抢那一段的带宽；问题是慢和每次重来。

现在（还是起来后在后台预装，不加开关；`core/src/pam/browser/install.py`）：

1. `playwright install --dry-run chromium`（`PLAYWRIGHT_DOWNLOAD_HOST` 设成一个假地址）问出要下的包和 Playwright 自己的路径（`builds/cft/<版本>/<平台>/…zip`、`builds/ffmpeg/…`，Windows 还有 `winldd`）；目录里已有 `INSTALLATION_COMPLETE` 的跳过。Chromium 在但有包没装完（解压到一半被停）也算没装好。
2. 自己下：`deps.toml` 的 `browser_mirrors`（Playwright CDN、npmmirror，同一棵目录树）拿第一个包同时测速，快的先用；每 `slow_window_s` 秒不到 `slow_min_kbps` 换下一个，最后一个不停。下到 `<数据目录>/runtime/browser-dl/<路径>.part`，断了、重开 Familiar 都用 `Range` 从已有字节接着下，下完改名，不重下。用户设了 `PLAYWRIGHT_DOWNLOAD_HOST` 就只用它。
3. 本机起一个只听 `127.0.0.1` 的文件服务，`PLAYWRIGHT_DOWNLOAD_HOST` 指过去再跑 `playwright install chromium`：解压、写标记都是 Playwright 自己做的，和以前装出来的一样；装好删掉下载目录。`--dry-run` 问不出来（旧版 Playwright）就照旧让它自己下。
4. 进度：`browser-install.status` 每 3 秒写 `installing:下载浏览器，已下载 X / Y MB`（就绪页自检显示），之后 `installing:解压浏览器`。
5. 没装好时用户让 Familiar 用浏览器：`BrowserManager.runtime` 不起浏览器，抛 `browser_preparing`（带「已下载 X / Y MB」）；Playwright 报浏览器没装而后台没在装（上次失败了）就这时开始装、接着下。交回给主 agent 的是「浏览器还在准备、不是坏了、告诉用户已下载多少，好了再叫一次」，卡片 / 电脑页写「正在准备浏览器（已下载 X / Y MB）。第一次用要先下载浏览器，下好了再叫我一次。」
6. 自装服务器不走这里（`install_browser_linux.sh`），没改。

Linux 测试机上用真 Playwright 1.64 实测：测速选了 npmmirror，下到 76 MB 停掉再起从 76 MB 接着下，313 MB 下完由 Playwright 从本机装好，再起是 `present`。

## 三类用户

- 只有云端 key、用 Mac / Windows 本机核：升级后离线用上一版环境起、顶部一句提示，联网后后台补装、闲了自动重启切过去；国内网络下第一次装 Python、依赖都能走镜像。
- 用朋友分享算力：同上，与模型来源无关。
- 自己有服务器：装和升级都有镜像回落；升级时依赖装不上退回上一版，Core 不停。

## 测试

- `core/tests/test_core_env.py`：假 uv、假探测，覆盖包内 wheel 不联网、包里没 wheel 按 PyPI → 清华 → 阿里云、发版链不开 wheel、网络不通、PyPI 不通（清华 / 阿里云）、PyPI 探得通但下载断、上一版环境兜底并列出缺的包、旧版 `runtime/venv` 兜底、清理、policy 覆盖、状态读出；后台补装（记下重装命令、重试到装上才发 `deps.status`、忙时不重启、闲了才重启、Core 停了不重启、Windows 起接班进程并写 pid、闲的判断）。`tests/test_gateway.py` 测 health / hello_ok 的 `deps`。
- `macos/scripts/test_run_core.sh`：真的 `run_core.sh` + 真的 `core_env.py`，uv 和 Core 是桩，「镜像」是本机临时 http.server、「PyPI」是连不上的地址；含联网恢复后照记下的命令补装、再起用新环境。
- `windows/test/local-core.test.mjs`：命令拼法、Python 换源、Python 源按测速排（假测速 + 本机 http 服务的真测速）、准备期间进度带字节数、依赖装不上时的原因。
- 测速 / 慢了换源：`test_core_env.py`（快 / 慢 / 不通三个源用最快的、所有源同一个文件同时测、装到一半变慢换下一个、最后一个不停、全不通不变、真测速只取前几字节、真 `_sync` 停掉下载卡住的进程）；`test_run_core.sh`（Python 默认源不通时先用能测到速度的镜像）；`test_install_retry.sh`（PyPI 通但慢时用阿里云）；`web/test/localInstall.test.ts`（已下载 / 网络较慢文案）。
- `e2e/own_machine/test_install_retry.sh`：真的 `install_core.sh` + `uv_sync_mirrors.sh`，覆盖 PyPI 下载断 / 探不通、清华也不通、国内先镜像、完全离线、升级装不上退回上一版。
- `core/tests/test_browser_install.py`：浏览器包快 / 慢 / 不通选最快、断点续传和下完不重下、中途变慢换源接着下、最后一个不停、全不通给原因、读 dry-run 路径、Playwright 从本机服务装、中途停下已下的留着、没装好时叫浏览器给进度不报错。
- `web/test/deps.test.ts`：提示只在 `ok:false` 时出，`deps.status {ok:true}` 收起。Android `DiskLevelTest`：`hello_ok.deps` / `deps.status` 读法。
