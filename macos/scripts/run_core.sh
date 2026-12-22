#!/usr/bin/env bash
# 用途：从 App 内的 Core 运行锁定依赖的本机核（情况 D「在这台 Mac 上运行」，节点 mac-solo）；环境与 Python 缓存放机器本地的 runtime 目录。
#   PAM_HOME=~/.pam-solo、端口 18820，自己就是唯一主核。以前的 HA 本地核 mac-local（~/.pam-core + ha.toml）随主备层一起删了，不带 PAM_STANDALONE=1 直接退出。
# 用法：PAM_STANDALONE=1 Core/run-core.sh [--prepare | serve …]
# 依赖：同目录 bin/uv、core/uv.lock，可选 wheels/（这一版依赖的 wheel）、runtime-seed.tar.gz（离线全量首装种子）。不读取开发仓库 .venv。
#   runtime 目录（Python 3.12 + 依赖环境 + uv 缓存 + deps-status.json）跟机器走，不跟数据目录走（D4）：默认
#   ~/Library/Application Support/Familiar/runtime/，可用 PAM_RUNTIME_DIR 覆盖（install_core.py 把同一个值写进 launchd 的
#   EnvironmentVariables）。老版本放在 $CORE_HOME/runtime 的 envs / python / uv-cache 第一次启动搬过来：数据目录会被备份、
#   同步、换机器搬走，里面的 venv 跟绝对路径绑死，搬过去就是一堆废目录。
#   Python 3.12 先找已经能用的，全程不碰 uv、不联网：① <runtime>/envs/<锁的哈希> 上一轮装好了（.ready + 解释器在）就直接用；
#   ② 否则包里带了 runtime-seed.tar.gz（package_core.sh --seed 打的离线全量首装种子）：读同目录的 seed-manifest.json 判
#   lock_hash / platform / arch，系统 tar **只解一次**到 <runtime>/envs/<锁哈希>.stage，拿 <stage>/<python_rel> 当 bootstrap
#   交给 core_env.py ensure --seed-dir 原地落位（0 网络，连 uv 都不调，也不解第二遍 tar）。
#   ③ 两样都没有 / 种子不是这台机器或这一版 uv.lock 的，才轮到 uv 去装 Python 3.12：policy deps.toml 的 python_mirrors
#   并发测速、快的先用；一次下载每 slow_window_s 秒涨不到 slow_min_kbps KB/s 就停掉换下一个源（最后一个源不因为慢被停，
#   总得有一个装完的）。顺序不能反：干净机器断网首装时 uv python install 一定全灭 → exit 5，包里那份种子就永远轮不到。
#   依赖：core/src/pam/core_env.py 装进 <runtime>/envs/<锁的哈希>；种子用不上或 uv.lock 对不上时由 core_env.py 按实测速度
#   排 PyPI / 清华 / 阿里云、装得太慢换下一个；都装不上就用上一版装好的环境起，<runtime>/deps-status.json 记下来，
#   Core 在端上提示一句（PAM_DEPS_STATUS 指向它；docs/design/deps-mirror.md）。
set -euo pipefail
MODE="${1:-}"
# 明显配置错误（拿错了包 / Core 目录不在了 / 包里没有 uv）：重试一万次也不会好，所以分成两种身份处理——
#   - launchd 拉起来的（plist 里 PAM_UNDER_LAUNCHD=1，install_core.py 写）：exit 0。plist 是 KeepAlive={SuccessfulExit:false}，
#     launchd 认为这一轮结束了、不再拉起（以前 exit 4/78 → launchd 每 ThrottleInterval 再拉一次，用户机上实测 runs=2276）；
#   - 安装器 / 人跑的（--prepare、手工执行）：仍然非零退出，install() 的 check=True 才能看见失败。
soft_fail() { [[ "${PAM_UNDER_LAUNCHD:-0}" == 1 && "$MODE" != --prepare ]]; }
config_fail() {
  printf '配置不对，这一版启动不了：%s\n' "$*" >&2
  if soft_fail; then exit 0; fi
  exit 4
}
RUNTIME="$(cd "$(dirname "$0")" 2>/dev/null && pwd)" || config_fail "找不到 run-core 所在的 Core 目录（App 被移动或删掉了）"
[[ "${PAM_STANDALONE:-0}" == 1 ]] || config_fail "HA 本地核（mac-local）已移除：Core 不再做主备。在这台 Mac 上运行请用 PAM_STANDALONE=1（mac-solo，~/.pam-solo）。"
CORE_HOME="${PAM_HOME:-$HOME/.pam-solo}"
NODE_ID="mac-solo"
PORT="${PAM_PORT:-18820}"
[[ "$CORE_HOME" != "$HOME/.pam" ]] || config_fail "拒绝使用旧 ~/.pam；旧数据请保留，另用 ~/.pam-solo。"
UV="${PAM_UV:-$RUNTIME/bin/uv}"
[[ -d "$RUNTIME/core" ]] || config_fail "Core 目录不在了：$RUNTIME/core（App 被移动 / 删掉了，重新装一次 Familiar）"
[[ -x "$UV" ]] || config_fail "包里没有 uv：${UV}（Core 打包不完整，请重新构建 App）"
[[ -s "$RUNTIME/core/uv.lock" ]] || config_fail "包里没有 core/uv.lock：${RUNTIME}/core（Core 打包不完整，请重新构建 App）"
umask 077
# runtime 跟机器走，不跟数据目录走（D4）；PAM_RUNTIME_DIR 覆盖，默认 <用户库>/Application Support/Familiar/runtime。
RUNTIME_DIR="${PAM_RUNTIME_DIR:-$HOME/Library/Application Support/Familiar/runtime}"
mkdir -p "$RUNTIME_DIR"
RUNTIME_DIR_PHYS="$(cd "$RUNTIME_DIR" && pwd -P)"
export PAM_HOME="$CORE_HOME" PAM_NODE_ID="$NODE_ID" PAM_RUNTIME_DIR="$RUNTIME_DIR"
export UV_CACHE_DIR="$RUNTIME_DIR/uv-cache" UV_PYTHON_INSTALL_DIR="$RUNTIME_DIR/python"
# 字节码缓存绝不能落进 .app（FIX-PYCACHE-SEAL）：PYTHONPATH 指着包内 core/src、diary/src，Core 一跑就在
#   Contents/Resources/Core/**/__pycache__ 下写 .pyc，而那是签名封印范围 → codesign --verify 立刻
#   「a sealed resource is missing or invalid」（主控机器实测 504 个 .pyc / 72 个 __pycache__），
#   自动更新校验（Updater 的 --deep --strict）、包完整性自检全红。
# PYTHONPYCACHEPREFIX 保留字节码缓存（二次导入照样快），只是按源码绝对路径镜像到机器本地 runtime 下——
#   跟 UV_CACHE_DIR 同一个根（不进数据目录：数据目录会被备份 / 随机器搬走），照样不进包。
# 唯一真源：壳（LocalCore.swift / install_core.py 的 plist / renew-core / 手工执行）全部经这个脚本 exec Core，
#   所以只写这一处。Windows / Linux 的拉起处（windows/src/local-core.ts、core/scripts/install_core.sh）同口径同变量名。
export PYTHONPYCACHEPREFIX="${PYTHONPYCACHEPREFIX:-$RUNTIME_DIR/pycache}"
unset UV_PROJECT_ENVIRONMENT VIRTUAL_ENV
# 老版本把 runtime 放在数据目录里（$CORE_HOME/runtime/{envs,python,uv-cache}）：第一次启动搬过来，别让用户重装一遍依赖。
# 只搬这三样重东西；deps-status.json 每次 ensure 都会重写，不搬；老目录里用户自己放的东西一律不动。
if [[ -d "$CORE_HOME/runtime" && "$(cd "$CORE_HOME/runtime" && pwd -P 2>/dev/null)" != "$RUNTIME_DIR_PHYS" ]]; then
  for old in envs python uv-cache; do
    [[ -e "$CORE_HOME/runtime/$old" && ! -e "$RUNTIME_DIR/$old" ]] || continue
    mv "$CORE_HOME/runtime/$old" "$RUNTIME_DIR/$old"
    echo "runtime/$old 已从 $CORE_HOME/runtime 迁到 $RUNTIME_DIR" >&2
  done
fi
# 无 Group 版（package_core.sh 写的 Core/group）：Core 按 PAM_GROUP=0 在装配层整组不登记 team/project/iteration/review/share_sync。
# launchd 里 install_core.py 把同一个值写进 EnvironmentVariables；手工跑也照这里读，免得同一份包两种行为。
[[ ! -f "$RUNTIME/group" ]] || export PAM_GROUP="$(tr -d '[:space:]' < "$RUNTIME/group")"
POLICY="$RUNTIME/core/src/pam/prompts/policies/deps.toml"
OVERRIDE="$CORE_HOME/design/policies/deps.toml"

find_python() { "$UV" python find --managed-python --no-python-downloads 3.12 2>/dev/null; }
# python_mirrors = ["", "https://…"]：覆盖文件里写了就用它的；空串 = uv 默认源
python_mirrors() {
  local f
  for f in "$OVERRIDE" "$POLICY"; do
    if [[ -f "$f" ]] && grep -q '^python_mirrors *=' "$f"; then
      grep -m1 '^python_mirrors *=' "$f" | grep -o '"[^"]*"' | tr -d '"'
      return
    fi
  done
  echo ""
}
# 单值键（字符串或数字）：覆盖文件写了用它的
policy_val() {
  local f
  for f in "$OVERRIDE" "$POLICY"; do
    if [[ -f "$f" ]] && grep -q "^$1 *=" "$f"; then
      grep -m1 "^$1 *=" "$f" | sed -E 's/^[^=]*= *//; s/ *#.*$//; s/^"(.*)"$/\1/'
      return
    fi
  done
}
# python_mirrors 按实测速度排（同 core_env.py 给依赖选源）：各取 <源>/<python_speed_probe> 的前 speed_probe_bytes 字节，快的先下；
# 取不到的排最后（curl 和 uv 走代理的方式可能不一样，不直接扔掉）。没写 python_speed_probe 就按原顺序。
# 并发测速：每个源各起一个 curl（以前一个个来，四个源最坏要等 4×probe_timeout_s 才开始下载 Python）
python_ranked() {
  local probe def n t m dir i=0
  probe="$(policy_val python_speed_probe)"; def="$(policy_val python_default)"
  n="$(policy_val speed_probe_bytes)"; t="$(policy_val probe_timeout_s)"
  if [[ -z "$probe" || -z "$def" ]]; then python_mirrors; return; fi
  dir="$(mktemp -d "${TMPDIR:-/tmp}/pam-python-rank.XXXXXX")"
  trap 'rm -rf "${dir:-}"' EXIT  # 中途被杀也清掉测速目录（不做固定路径）
  while IFS= read -r m; do
    (
      got=0; speed=-1
      read -r got speed < <(curl -sL -o /dev/null -r "0-$(( ${n:-262144} - 1 ))" -m "${t:-5}" -w '%{size_download} %{speed_download}\n' "${m:-$def}/$probe" 2>/dev/null || true)
      [[ "${got:-0}" -gt 0 && -n "${speed:-}" ]] 2>/dev/null || speed=-1
      echo "Python 源 ${m:-默认} 测速 ${speed%.*} B/s" >&2
      printf '%s\t%d\t%s\n' "${speed%.*}" "$i" "$m" > "$dir/$i"
    ) &
    i=$((i + 1))
  done < <(python_mirrors)
  wait
  if (( i > 0 )); then sort -t$'\t' -k1,1nr -k2,2n "$dir"/* | cut -f3-; fi
  rm -rf "$dir"
}

# 装 Python 3.12 时盯卡顿：每 slow_window_s 秒看 $RUNTIME_DIR 涨了多少 KB，涨不到 slow_min_kbps KB/s 就停掉这次、换下一个源
# （uv 把下载的包和 Python 都放在 $RUNTIME_DIR 下，判定口径同 core_env.py 给依赖换源）。最后一个源不因为慢被停。
download_kb() { du -sk "$RUNTIME_DIR" 2>/dev/null | awk '{ print $1 + 0 }'; }
python_install() {  # <镜像地址，空 = uv 默认源> <是不是最后一个源（0|1）>
  local mirror="$1" keep_slow="${2:-0}" window kbps step=1 waited=0 pid mark size
  window="$(awk -v v="$(policy_val slow_window_s)" 'BEGIN { printf "%d", (v == "" ? 60 : v) }')"
  kbps="$(awk -v v="$(policy_val slow_min_kbps)" 'BEGIN { printf "%d", (v == "" ? 30 : v) }')"
  if [[ -n "$mirror" ]]; then export UV_PYTHON_INSTALL_MIRROR="$mirror"; else unset UV_PYTHON_INSTALL_MIRROR; fi
  if [[ "$keep_slow" == 1 || "$window" -le 0 || "$kbps" -le 0 ]]; then "$UV" python install --no-bin 3.12 >&2; return $?; fi
  "$UV" python install --no-bin 3.12 >&2 &
  pid=$!
  mark="$(download_kb)"
  while kill -0 "$pid" 2>/dev/null; do
    sleep "$step"
    waited=$((waited + step))
    if (( waited >= window )); then
      size="$(download_kb)"; waited=0
      if (( size - mark < kbps * window )); then
        echo "从 ${mirror:-默认源} 下 Python 3.12 太慢（${window} 秒涨不到 ${kbps} KB/s），换下一个源" >&2
        kill "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
        return 1
      fi
      mark="$size"
    fi
  done
  wait "$pid"
}
# 干净机器首装：先埋头找「已经能用的解释器」，一段都不联网。顺序反过来就是鸡生蛋——以前先 find_python、失败就按镜像
#   uv python install，断网时那一路全灭 exit 5，包里那份 0 网络的种子永远没机会用上。
# ① 上一轮已经装好的环境：锁的哈希 + .ready + 能执行的解释器（判定口径同 core_env.py 的 ready_envs），直接拿来用。
PY=""
LOCK_HASH="$(shasum -a 256 "$RUNTIME/core/uv.lock" 2>/dev/null | cut -c1-12 || true)"
if [[ -n "$LOCK_HASH" && -f "$RUNTIME_DIR/envs/$LOCK_HASH/.ready" && -x "$RUNTIME_DIR/envs/$LOCK_HASH/bin/python" ]]; then
  PY="$RUNTIME_DIR/envs/$LOCK_HASH/bin/python"
fi
# ② 包里带了 runtime-seed.tar.gz（package_core.sh --seed 打的离线全量首装种子）：单遍落位，口径同 windows/src/local-core.ts。
#   以前是「先解临时目录拿 manifest.json + python/ 当 bootstrap，再把 --seed <tar> 交给 ensure，ensure 里把整包再解一遍」：
#   同一份几百兆的种子被解两遍，P2 的 187s 里最贵的那一遍是白解的。现在是：
#     1) 1ms 读同目录的 seed-manifest.json（打包脚本与 tar 同步写出的 400 B 旁证），判 lock_hash / platform / arch——
#        不必为了看 manifest 先解一遍包；老包里没这份旁证，才从 tar 里解一次那一个小文件（兼容旧包，慢也只慢这一下）；
#     2) 系统 tar **一次**把整包解到 <runtime>/envs/<锁哈希>.stage；
#     3) 拿 <stage>/<python_rel> 当 bootstrap 跑 core_env.py ensure --seed-dir <stage>：那边只把解好的树搬进环境
#        （同一块盘上是 rename），**不再碰 tar**。
#   stage 与 core_env.py 自己的 .stage 同名同位置：它看见 --seed-dir 指的就是这块地方，原地搬、不复制几百兆。
#   manifest 只用 grep/sed 读：这一段存在的意义就是这台机器上还没有 Python，不能指望现场有 JSON 解析器。
#   种子是打包机那台的：platform 不是 darwin、arch 与 uname -m 不符、lock_hash 与包里 uv.lock 不同，都当没有种子。
SEED_FILE=""
[[ ! -f "$RUNTIME/runtime-seed.tar.gz" ]] || SEED_FILE="$RUNTIME/runtime-seed.tar.gz"
STAGE=""     # 单遍解压的解压目录（envs/<锁哈希>.stage）：用 --seed-dir 时就是它
SEED_TMP=""  # 老包没有 seed-manifest.json 时，只为读 manifest.json 解一次的小临时目录
# manifest 是 json.dumps(indent=1) 写的，字段独占一行；取不到就留空，留空即「用不上」
man_val() { grep -m1 "\"$2\"" "$1" 2>/dev/null | sed -E 's/.*: *"([^"]*)".*/\1/'; }
# ②-0 包内种子里的 python 已经被 install-core（core/scripts/deploy_mac_local.sh）解到 runtime 缓存里了（P8 同源）：
#   安装那一步为了让纯标准库的 install_core.py 在 0 网络下跑起来，会把 manifest.json + python/ 解到
#   $RUNTIME_DIR/seed-python 并写 .lock-hash。这里直接复用，不再为了同一个 uv.lock 把 60 MB 的 python 树再解一遍。
if [[ -z "$PY" && -n "$SEED_FILE" && -n "$LOCK_HASH" && -f "$RUNTIME_DIR/seed-python/.lock-hash" ]]; then
  if [[ "$(cat "$RUNTIME_DIR/seed-python/.lock-hash" 2>/dev/null)" == "$LOCK_HASH" ]]; then
    CACHED_REL="$(man_val "$RUNTIME_DIR/seed-python/manifest.json" python_rel || true)"
    if [[ -n "$CACHED_REL" && -x "$RUNTIME_DIR/seed-python/$CACHED_REL" ]]; then
      PY="$RUNTIME_DIR/seed-python/$CACHED_REL"
      echo "用 install-core 已解出的离线种子 python 起（0 网络）：$PY" >&2
    fi
  fi
fi
# ②-1 单遍落位：判版本（1ms 读旁证）→ 系统 tar 解一次整包到 .stage → 用解出来的解释器跑 ensure --seed-dir
if [[ -z "$PY" && -n "$SEED_FILE" && -n "$LOCK_HASH" ]]; then
  SEED_MAN="$RUNTIME/seed-manifest.json"
  SEED_LOCK=""; SEED_PLATFORM=""; SEED_ARCH=""; SEED_REL=""
  if [[ -s "$SEED_MAN" ]]; then
    MAN="$SEED_MAN"
  else
    # 兼容老包（打包时还没写旁证）：只解 tar 里那一个小文件，不展开 python/ 树
    MAN=""
    SEED_TMP="$(mktemp -d "${TMPDIR:-/tmp}/pam-seed-manifest.XXXXXX")" || SEED_TMP=""
    if [[ -n "$SEED_TMP" ]] && tar -xzf "$SEED_FILE" -C "$SEED_TMP" manifest.json 2>/dev/null; then
      MAN="$SEED_TMP/manifest.json"
      echo "包里没有 seed-manifest.json（老种子包）：从 tar 里读了一次 manifest.json" >&2
    fi
  fi
  if [[ -n "$MAN" && -s "$MAN" ]]; then
    SEED_LOCK="$(man_val "$MAN" lock_hash || true)"; SEED_PLATFORM="$(man_val "$MAN" platform || true)"
    SEED_ARCH="$(man_val "$MAN" arch || true)"; SEED_REL="$(man_val "$MAN" python_rel || true)"
  fi
  # 只解这一个文件的临时目录：判完就删，下面不再需要它
  [[ -z "$SEED_TMP" ]] || { rm -rf "$SEED_TMP"; SEED_TMP=""; }
  # python_rel 是 tar 里的相对路径（python/bin/python3.12）：绝对路径 / 带 .. 一律当读不出来，别让它变成一段路径
  case "$SEED_REL" in
    /*|*..*) SEED_REL="" ;;
    python/*) ;;
    *) SEED_REL="" ;;
  esac
  if [[ "$SEED_PLATFORM" == darwin && "$SEED_ARCH" == "$(uname -m)" && "$SEED_LOCK" == "$LOCK_HASH" && -n "$SEED_REL" ]]; then
    STAGE="$RUNTIME_DIR/envs/$LOCK_HASH.stage"
    trap 'rm -rf "${STAGE:-}"' EXIT  # 解压之前就装好：ensure 失败 / 中途被杀也清掉，不留半棵树
    rm -rf "$STAGE"
    if mkdir -p "$STAGE" && tar -xzf "$SEED_FILE" -C "$STAGE"; then
      if [[ -x "$STAGE/$SEED_REL" ]]; then
        PY="$STAGE/$SEED_REL"
        echo "用包里的离线种子起（0 网络，单遍解压）：$SEED_FILE → $STAGE" >&2
      fi
    fi
    if [[ -z "$PY" ]]; then
      echo "离线种子解不开 / 解出来的解释器起不来：${SEED_FILE}，改走 --seed / 在线安装" >&2
      rm -rf "$STAGE"; STAGE=""
    fi
  else
    echo "包里的离线种子不是这一版 / 不是这台机器的（platform=${SEED_PLATFORM:-空} arch=${SEED_ARCH:-空} lock=${SEED_LOCK:-空}，这台是 darwin/$(uname -m)/${LOCK_HASH}）：改走 --seed / 在线安装" >&2
  fi
fi
# ③ 既没有装好的环境、也没有能用的种子：才回到 uv 联网装 Python 3.12。报错文案与 exit 5 语义不变。
if [[ -z "$PY" ]] && ! PY="$(find_python)"; then
  PY_MIRROR_LIST=(); mirror_total=0
  while IFS= read -r mirror; do PY_MIRROR_LIST+=("$mirror"); mirror_total=$((mirror_total + 1)); done < <(python_ranked)
  i=0
  # ${arr[@]+"${arr[@]}"}：bash 3.2 上 set -u 里展开空数组会报 unbound variable（macOS 自带的就是 3.2）
  for mirror in ${PY_MIRROR_LIST[@]+"${PY_MIRROR_LIST[@]}"}; do
    i=$((i + 1))
    keep_slow=0
    if (( i == mirror_total )); then keep_slow=1; fi
    if python_install "$mirror" "$keep_slow"; then
      if PY="$(find_python)"; then break; fi
    fi
    echo "从 ${mirror:-默认源} 下载 Python 3.12 失败，换下一个" >&2
  done
  PY="$(find_python)" || { echo "下载不了 Python 3.12（网络不通），联网后再启动一次。" >&2; exit 5; }
fi
WHEELS=()
[[ ! -d "$RUNTIME/wheels" ]] || WHEELS=(--wheels "$RUNTIME/wheels")
# 离线全量首装包（package_core.sh --seed 打的 Core/runtime-seed.tar.gz）：
#   · 上面单遍落位成了 → --seed-dir <stage>：core_env.py 只把解好的树搬进环境，0 网络、且**不再解第二遍 tar**；
#   · 种子用不上（没有 / 不是这一版 uv.lock / 不是这台机器和架构）→ 照旧 --seed <tar>，判断权仍留在 core_env.py，
#     它跳过种子后由 deps-mirror 增量补装（端上感受不变）。
SEED=()
if [[ -n "$STAGE" ]]; then SEED=(--seed-dir "$STAGE"); elif [[ -n "$SEED_FILE" ]]; then SEED=(--seed "$SEED_FILE"); fi
# -I：脚本在 pam/ 目录里，不能让它把同目录的 locale.py 等当成标准库
ENV_PY="$("$PY" -I "$RUNTIME/core/src/pam/core_env.py" ensure --uv "$UV" --project "$RUNTIME/core" --runtime "$RUNTIME_DIR" \
  --policy-override "$OVERRIDE" ${WHEELS[@]+"${WHEELS[@]}"} ${SEED[@]+"${SEED[@]}"})" || exit 5
# 种子里的解释器只用来跑这一次 ensure：环境已原子落位到 envs/<哈希>，这根 stage 树跟着删（core_env.py 落位时已经搬空它）。
# 下面 exec 之后进程被换掉，EXIT trap 不会再跑，所以这里显式清（ensure 失败时 exit 5 走 trap，两条路都不留垃圾）。
[[ -z "$STAGE" ]] || { rm -rf "$STAGE"; STAGE=""; }
export PAM_DEPS_STATUS="$RUNTIME_DIR/deps-status.json"
export PYTHONPATH="$RUNTIME/core/src:$RUNTIME/diary/src"
CFG=("$NODE_ID" --config "$CORE_HOME/config.toml" --port "$PORT")
[[ ! -d "$RUNTIME/web" ]] || CFG+=(--web-dir "$RUNTIME/web")
[[ ! -f "$RUNTIME/locale" ]] || CFG+=(--locale "$(<"$RUNTIME/locale")")
if [[ -f "$RUNTIME/switches" ]]; then
  while IFS='=' read -r k v; do
    case "$k" in engine_autosetup) CFG+=(--engine-autosetup "$v") ;; relay_auto) CFG+=(--relay-auto "$v") ;; esac
  done < "$RUNTIME/switches"
fi
[[ -z "${PAM_GROK_SEARCH_SCRIPT:-}" ]] || CFG+=(--search-script "$PAM_GROK_SEARCH_SCRIPT")
"$ENV_PY" -m pam.conf.deploy_config "${CFG[@]}"
[[ "${1:-}" != --prepare ]] || exit 0
# 不带 --host：监听哪些地址由上面 deploy_config 写的 config.toml（[gateway] hosts + lan_auto）决定。
# 这里写死 --host 会盖掉配置（cli.py cmd_serve：hosts = a.host or app.cfg.gw_hosts），局域网自动监听就没有了。
# 壳（SoloRemoval / LocalCore / AppState）只探 127.0.0.1:$PORT，hosts 里始终有 127.0.0.1，探活不受影响。
if [[ $# -eq 0 ]]; then set -- serve --port "$PORT"; fi
# 记下起这个 Core 的是哪个 build 的包：Familiar 更新后壳据此把旧代码的 Core 换掉（renew_core.sh）
[[ "$1" != serve || ! -s "$RUNTIME/build" ]] || cp "$RUNTIME/build" "$CORE_HOME/core-build"
# 这台 Mac 在跑本机核：不让系统空闲睡眠，屏幕照常熄灭（caffeinate -i，不带 -d）。持有者跟着本机核走——-w 等的是下面 exec 之后的
# Core 进程（同一个 pid $$），Core 退了它就退；退出 Familiar 不影响。开关：设置 › 设备「保持这台电脑常开」，关掉时 Familiar 在数据目录写
# keep-awake-off（KeepAwake.swift），这里每 5 秒看一次，有就结束 caffeinate、删掉就重起。launchd 停服务时整个进程组一起收掉。
keep_awake() {
  local core=$1 off="$CORE_HOME/keep-awake-off" hold=""
  while kill -0 "$core" 2>/dev/null; do
    if [[ -e "$off" ]]; then
      [[ -z "$hold" ]] || { kill "$hold" 2>/dev/null || true; hold=""; }
    elif [[ -z "$hold" ]] || ! kill -0 "$hold" 2>/dev/null; then
      "${PAM_CAFFEINATE:-/usr/bin/caffeinate}" -i -w "$core" & hold=$!
    fi
    sleep "${PAM_KEEP_AWAKE_POLL_S:-5}"
  done
  [[ -z "$hold" ]] || kill "$hold" 2>/dev/null || true
}
if [[ "$1" == serve && -x "${PAM_CAFFEINATE:-/usr/bin/caffeinate}" ]]; then
  keep_awake $$ </dev/null >/dev/null 2>&1 &
fi
exec "$ENV_PY" -m pam.cli "$@"
