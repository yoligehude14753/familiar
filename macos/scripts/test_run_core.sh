#!/usr/bin/env bash
# 用途：验证本机核启动脚本 run_core.sh 装依赖的几条路（docs/design/deps-mirror.md）：包里带 wheel 不联网；网络不通、PyPI 不通换镜像；
#       都装不上用上一版环境起并记 deps-status.json、联网后照记下的命令补装；没有 Python 时按 python_mirrors 换源下。
# 用法：bash macos/scripts/test_run_core.sh
# 依赖：bash、Python 3.12（uv 管的或 PATH 里的，跑 core_env.py 用）。uv 和 Core 都是桩；「镜像」是本机临时起的 http.server，「PyPI」是连不上的地址。不联网、不碰 ~/.pam-solo。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
REAL_PY="$(command -v python3.12 || uv python find 3.12)"
T="$(mktemp -d /tmp/pam-run-core-XXXXXX)"
MIRROR_PID=""
cleanup() { [[ -z "$MIRROR_PID" ]] || kill "$MIRROR_PID" 2>/dev/null || true; rm -rf "$T"; }
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

# 「镜像」：只要 /simple/pip/ 回 200
mkdir -p "$T/mirror/simple/pip" "$T/mirror/pbs/t"; echo ok > "$T/mirror/simple/pip/index.html"; head -c 4096 /dev/zero > "$T/mirror/pbs/t/py.tar.gz"
mkdir -p "$T/mirror/simple/packages/p"; head -c 4096 /dev/zero > "$T/mirror/simple/packages/p/probe.whl"  # 依赖源测速取的文件
PORT="$("$REAL_PY" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"
(cd "$T/mirror" && exec "$REAL_PY" -m http.server "$PORT" --bind 127.0.0.1 >/dev/null 2>&1) & MIRROR_PID=$!
for _ in $(seq 50); do curl -fsS -o /dev/null "http://127.0.0.1:$PORT/simple/pip/" 2>/dev/null && break; sleep 0.1; done
DEAD="http://127.0.0.1:9/simple"  # 连不上的「PyPI」

CORE="$T/Core"
mkdir -p "$CORE/bin" "$CORE/core" "$CORE/diary"
ln -s "$ROOT/core/src" "$CORE/core/src"; ln -s "$ROOT/diary/src" "$CORE/diary/src"
echo 'version = 1' > "$CORE/core/uv.lock"
cp "$ROOT/macos/scripts/run_core.sh" "$CORE/run-core"
# 起 Core 用的 python 桩：记下参数和 PAM_DEPS_STATUS；core_env.py 查「装了哪些包」时回空
cat > "$T/fake-python" <<EOF
#!/bin/bash
if [[ "\$1" == -c ]]; then echo '{}'; exit 0; fi
if [[ "\$1" == -I ]]; then exec "$REAL_PY" "\$@"; fi
echo "\$0 \$* DEPS=\$PAM_DEPS_STATUS" >> "$T/core.log"
EOF
chmod +x "$T/fake-python"
cat > "$CORE/bin/uv" <<EOF
#!/bin/bash
echo "uv \$* MIRROR=\${UV_PYTHON_INSTALL_MIRROR:-}" >> "$T/uv.log"
case "\$1 \$2" in
  "python find") [[ -f "$T/no-python" ]] && exit 2; echo "$REAL_PY" ;;
  "python install") [[ "\${UV_PYTHON_INSTALL_MIRROR:-}" == http://127.0.0.1:$PORT/pbs ]] && rm -f "$T/no-python" && exit 0; exit 1 ;;
  "export "*) out=""; while [[ \$# -gt 0 ]]; do [[ "\$1" == -o ]] && out="\$2"; shift; done
              printf 'mcp==1.2.0 \\\\\n    --hash=sha256:bb\n' > "\$out" ;;
  "venv "*) d="\${@: -1}"; mkdir -p "\$d/bin"; ln -sf "$T/fake-python" "\$d/bin/python" ;;
  "pip sync") [[ " \$* " == *" --offline "* && -f "$T/wheels-ok" ]] && exit 0
              [[ " \$* " == *" http://127.0.0.1:$PORT/simple "* ]] && exit 0
              echo "error: Failed to fetch (dns error)" >&2; exit 2 ;;
  *) echo "unexpected uv \$*" >&2; exit 9 ;;
esac
EOF
chmod +x "$CORE/bin/uv"

DATA="$T/home/.pam-solo"
# runtime（Python + 依赖环境 + deps-status.json）跟机器走、不跟数据目录走（D4）：默认 <用户库>/Application Support/Familiar/runtime。
# 以前这里读的是 $DATA/runtime，D4 之后就一直在找一个不存在的文件。
RT="$T/home/Library/Application Support/Familiar/runtime"
policy() {  # $@ = 索引地址
  mkdir -p "$DATA/design/policies"
  { echo 'indexes = ['; for u in "$@"; do echo "  { name = \"源$u\", simple = \"$u\", files = \"$u/packages\" },"; done; echo ']'
    echo "python_mirrors = [\"\", \"http://127.0.0.1:$PORT/pbs\"]"; echo 'python_default = "http://127.0.0.1:9/gh"'
    echo 'python_speed_probe = "t/py.tar.gz"'; echo 'speed_probe = "p/probe.whl"'; echo 'probe_timeout_s = 2'; } > "$DATA/design/policies/deps.toml"
}
run() { : > "$T/core.log"; NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost HOME="$T/home" PAM_HOME="$DATA" PAM_STANDALONE=1 bash "$CORE/run-core" "$@" 2> "$T/err.log"; }
st() { "$REAL_PY" -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$RT/deps-status.json" "$1"; }
reset() { rm -rf "$DATA" "$RT" "$CORE/wheels" "$T/wheels-ok" "$T/uv.log"; }

# 1. 网络不通、又没有上一版环境：起不来，说清原因
reset; policy "$DEAD"
if run --prepare; then fail "offline first install should fail"; fi
grep -q "也没有上一版的环境" "$T/err.log" || fail "no reason given: $(cat "$T/err.log")"
[[ "$(st ok)" == False ]] || fail "status should be ok=false"
! grep -q "pip sync" "$T/uv.log" || fail "an unreachable index must not be downloaded from"
echo "ok 1 网络不通、没有上一版：不起，说原因"

# 2. 包里带了 wheel：不联网装好，用新环境写 config、起 Core
reset; policy "$DEAD"; mkdir -p "$CORE/wheels"; touch "$CORE/wheels/mcp-1.2.0-py3-none-any.whl" "$T/wheels-ok"
run --prepare || fail "bundled wheels: $(cat "$T/err.log")"
grep -q -- "--offline --no-index --find-links $CORE/wheels" "$T/uv.log" || fail "bundled wheels not used offline"
grep -q "envs/[0-9a-f]\{12\}/bin/python -m pam.conf.deploy_config mac-solo .*DEPS=$RT/deps-status.json" "$T/core.log" || fail "config not written with the new env: $(cat "$T/core.log")"
[[ "$(st source)" == 安装包 ]] || fail "source should be the bundle"
run serve --port 1 || true
grep -q "envs/[0-9a-f]\{12\}/bin/python -m pam.cli serve --port 1" "$T/core.log" || fail "serve not started from the env"
echo "ok 2 包里带 wheel：不联网装好"

# 2b. 起 Core 时记下是哪个 build 的包起的（renew_core.sh 据此在更新后换掉旧代码）；--prepare 不记，开发包没有 build 不记
[[ ! -e "$DATA/core-build" ]] || fail "no build file in the package: nothing recorded"
echo 454600 > "$CORE/build"
run --prepare || fail "prepare: $(cat "$T/err.log")"
[[ ! -e "$DATA/core-build" ]] || fail "--prepare must not record a build"
run serve --port 1 || true
[[ "$(cat "$DATA/core-build")" == 454600 ]] || fail "serve should record the package build"
rm -f "$CORE/build" "$DATA/core-build"
echo "ok 2b 起 Core 时记下包的 build"

# 3. PyPI 连不上：换镜像装好
reset; policy "$DEAD" "http://127.0.0.1:$PORT/simple"
run --prepare || fail "mirror: $(cat "$T/err.log")"
grep -q "pip sync .*--index-url http://127.0.0.1:$PORT/simple" "$T/uv.log" || fail "mirror not used"
! grep -q -- "--index-url $DEAD" "$T/uv.log" || fail "dead PyPI should be skipped after the probe"
grep -q "连不上源$DEAD" "$T/err.log" || fail "skip not reported"
echo "ok 3 PyPI 不通：换镜像"

# 4. 升级后网络不通：用上一版的环境起，记下缺哪些包
mv "$RT/envs/$(ls "$RT/envs" | grep -v '\.' | head -1)" "$RT/envs/0ld0ld0ld0ld"
echo 'version = 2' > "$CORE/core/uv.lock"; policy "$DEAD"
run --prepare || fail "previous env should be used: $(cat "$T/err.log")"
grep -q "envs/0ld0ld0ld0ld/bin/python -m pam.conf.deploy_config" "$T/core.log" || fail "not started on the previous env: $(cat "$T/core.log")"
[[ "$(st ok)" == False && "$(st env)" == 0ld0ld0ld0ld ]] || fail "status should say ok=false on the old env"
[[ "$(st missing)" == "['mcp==1.2.0']" ]] || fail "missing should list mcp: $(st missing)"
echo "ok 4 升级后装不上：用上一版起并记下缺的包"

# 5. 联网恢复：Core 照 deps-status.json 记的命令行在后台重装（deps_status.retry_loop），装好后下次起（计划内重启）就用新环境
[[ "$(st retry)" == *core_env.py*ensure* ]] || fail "no retry command recorded: $(st retry)"
policy "$DEAD" "http://127.0.0.1:$PORT/simple"
NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost HOME="$T/home" "$REAL_PY" -c \
  'import json, subprocess, sys; sys.exit(subprocess.run(json.load(open(sys.argv[1]))["retry"], stdout=subprocess.DEVNULL).returncode)' \
  "$RT/deps-status.json" 2> "$T/err.log" || fail "retry failed: $(cat "$T/err.log")"
[[ "$(st ok)" == True && "$(st env)" != 0ld0ld0ld0ld ]] || fail "retry should install this version: ok=$(st ok) env=$(st env)"
run --prepare || fail "restart after retry: $(cat "$T/err.log")"
grep -q "envs/$(st env)/bin/python -m pam.conf.deploy_config" "$T/core.log" || fail "restart not on the repaired env: $(cat "$T/core.log")"
[[ -d "$RT/envs/0ld0ld0ld0ld" ]] || fail "the previous env stays as the fallback"
echo "ok 5 联网恢复：照记下的命令补装，重启后用新环境"
echo 'version = 1' > "$CORE/core/uv.lock"

# 6. 没有 Python：默认源下不动，换 python_mirrors 的下一个
reset; policy "$DEAD" "http://127.0.0.1:$PORT/simple"; touch "$T/no-python"
run --prepare || fail "python mirror: $(cat "$T/err.log")"
[[ "$(grep "uv python install" "$T/uv.log" | head -1)" == *"MIRROR=http://127.0.0.1:$PORT/pbs" ]] || fail "the reachable Python mirror should be tried first: $(cat "$T/uv.log")"
grep -q "Python 源 默认 测速 -1" "$T/err.log" || fail "dead default not measured: $(cat "$T/err.log")"
echo "ok 6 没有 Python：按测速先用下得动的源"
# 7. 变体的 Core 开关：包里有 switches 才给 deploy_config 带 --engine-autosetup / --relay-auto；没有（正式版）一个都不带
reset; policy "$DEAD"; mkdir -p "$CORE/wheels"; touch "$CORE/wheels/mcp-1.2.0-py3-none-any.whl" "$T/wheels-ok"
run --prepare || fail "no switches: $(cat "$T/err.log")"
! grep -q -- "--engine-autosetup\|--relay-auto" "$T/core.log" || fail "official variant must not pass switches: $(cat "$T/core.log")"
printf 'engine_autosetup=false\nrelay_auto=false\n' > "$CORE/switches"
run --prepare || fail "switches: $(cat "$T/err.log")"
grep -q -- "pam.conf.deploy_config mac-solo .*--engine-autosetup false --relay-auto false" "$T/core.log" || fail "switches not passed to deploy_config: $(cat "$T/core.log")"
rm -f "$CORE/switches"
echo "ok 7 变体开关：有 switches 才写进 config"
echo "PASS test_run_core.sh"
