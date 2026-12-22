#!/usr/bin/env bash
# 干什么：在测试机（daheng）上起 / 停一个空库的临时 Core，给「首次打开」计时用；不碰线上 Core（18810）和线上库。
# 怎么跑：core_tmp.sh up <名字> <端口> [model|nomodel]    起（数据目录 $FR_ROOT/data-<名字>，已存在就先删成空库；公网口 = 端口+1，不免登录）
#         core_tmp.sh down <名字>                          停并删数据目录
#         core_tmp.sh build                                构建 web（zh）到 repo/web/dist
# 数据目录 / 假地址 familiar.env / 线上口避让 / 删前记 host_id / 只清自己登记的：core/tests/support/temp_core.py（运行环境管理步 8，线上端口黑名单只在那里写一遍）。
# 需要：$FR_ROOT（默认 ~/pam-first-run）下有 repo/（仓库副本，FR_REPO 可换一份）和 venv/（现成 venv，不 uv sync）；模型用本机 Strata 127.0.0.1:18099（FR_LLM 可换，例如换成记录请求的代理 llm_tap.py）。
set -euo pipefail
ROOT=${FR_ROOT:-$HOME/pam-first-run}
REPO=${FR_REPO:-$ROOT/repo}  # 仓库副本（A/B 时另一份）
MODEL=${FR_MODEL:-qwen3.8-flash-next-gyro-gyro-s}
NM=${FR_NM:-$HOME/pam-fix0392-visual-web/web/node_modules}
PY=$ROOT/venv/bin/python
TC=(python3 "$REPO/core/tests/support/temp_core.py")
export PYTHONPATH=$REPO/core/src:$REPO/diary/src
cmd=${1:?up|down|build}; name=${2:-}

stop() {
  local pidf=$ROOT/$1.pid
  [ -f "$pidf" ] || return 0
  local pid; pid=$(cat "$pidf")
  if kill -0 "$pid" 2>/dev/null; then kill "$pid"; for _ in $(seq 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done; kill -9 "$pid" 2>/dev/null || true; fi
  rm -f "$pidf"
}

case $cmd in
  build)
    export PATH=$HOME/pam-android-build/tools/node/bin:$PATH
    cd "$REPO/web" && ln -sfn "$NM" node_modules && npm run -s build:zh && ls -la dist | head -5
    ;;
  up)
    port=${3:?端口}; mode=${4:-model}; data=$ROOT/data-$name
    for p in "$port" "$((port + 1))"; do "${TC[@]}" is-online-port "$p" && { echo "不用线上端口 $p"; exit 2; }; done
    stop "$name"
    "${TC[@]}" new --home "$data" --fresh --adopt-legacy --port "$port" --shell >/dev/null  # 旧目录先记 host_id 再删，建新的（假地址 familiar.env、标记、登记）
    {
      if [ "$mode" = model ]; then
        printf '[[providers]]\nname = "local-qwen"\nbase_url = "%s"\ntoken_file = ""\nmodels = ["%s"]\n\n' "${FR_LLM:-http://127.0.0.1:18099/v1}" "$MODEL"
      fi
      printf '[locale]\nlanguage = "zh"\n\n[gateway]\nhosts = ["127.0.0.1"]\nport = %s\ncore_id = "first-run-%s"\ninternet_url = "http://127.0.0.1:%s"\ninternet_port = %s\nweb_dir = "web/dist"\n' "$port" "$name" "$((port + 1))" "$((port + 1))"
    } > "$data/config.toml"
    cd "$REPO/core"
    PAM_HOME=$data "$PY" -m pam.cli init >/dev/null
    "${TC[@]}" check "$data"
    PAM_HOME=$data nohup "$PY" -m pam.cli serve > "$ROOT/$name.log" 2>&1 &
    echo $! > "$ROOT/$name.pid"
    "${TC[@]}" proc "$data" "$(cat "$ROOT/$name.pid")" --owner  # 这个 Core 就是目录主人：它没了、reap 才会来清
    for _ in $(seq 60); do curl -fsS -m 2 "http://127.0.0.1:$port/v1/health" >/dev/null 2>&1 && { echo "UP $name :$port pid $(cat "$ROOT/$name.pid")"; exit 0; }; sleep 0.5; done
    echo "没起来，看 $ROOT/$name.log"; tail -20 "$ROOT/$name.log"; exit 1
    ;;
  down)
    stop "$name"; "${TC[@]}" down "$ROOT/data-$name" --adopt-legacy && rm -f "$ROOT/$name.log"; echo "DOWN $name"
    ;;
  *) echo "用法见文件头"; exit 2;;
esac
