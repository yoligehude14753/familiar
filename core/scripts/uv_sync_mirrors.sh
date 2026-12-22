#!/usr/bin/env bash
# 用途：服务器上按 uv.lock 装 Core 依赖（uv sync --frozen），源按实测速度排（同 core_env.py：同时各下 policy deps.toml speed_probe
#   那个文件的前 speed_probe_bytes 字节，快的先用；取不到的退回探 /pip/，通就排在测到速度的后面，不通跳过），
#   装的时候每 slow_window_s 秒看一次 uv 缓存 + .venv 长了多少，不到 slow_min_kbps 就停掉换下一个（最后一个不停）（docs/design/deps-mirror.md）。
#   换镜像不重新解析：把锁文件里的 pypi.org/simple 和 files.pythonhosted.org/packages 换成镜像上的同一路径，版本和哈希都不变，uv 照样逐个校验。
#   下载失败时 uv 还没动已装的环境，原来的 .venv 照常能用。
# 用法：bash core/scripts/uv_sync_mirrors.sh <core 目录> [uv sync 的其它参数，如 --no-dev]
#   环境变量：UV（uv 路径，默认 PATH 里的 / ~/.local/bin/uv）PAM_DEPS_PREFER_MIRROR=1（测速一样时镜像在前、PyPI 放最后）
#            PAM_DEPS_POLICY_OVERRIDE（覆盖文件，如 <数据目录>/design/policies/deps.toml，写了 indexes 就整组用它的）
# 被 core/scripts/install_core.sh（自装服务器装 / 升级）和 core/scripts/deploy_core.sh（发版部署）调用。只用 bash、sed、curl。
set -uo pipefail
CORE="$(cd "${1:?需要 core 目录}" && pwd)"; shift
UV="${UV:-$(command -v uv || echo "$HOME/.local/bin/uv")}"
POLICY="$CORE/src/pam/prompts/policies/deps.toml"
LOCK="$CORE/uv.lock"; ORIG="$CORE/uv.lock.pypi"
PYPI_SIMPLE="https://pypi.org/simple"; PYPI_FILES="https://files.pythonhosted.org/packages"
[[ -s "$LOCK" ]] || { echo "缺 $LOCK" >&2; exit 2; }
# 上次换源中途被打断：先把原锁文件放回来
[[ ! -s "$ORIG" ]] || mv -f "$ORIG" "$LOCK"

# 每行一个索引：name<TAB>simple<TAB>files
indexes() {
  local f="${PAM_DEPS_POLICY_OVERRIDE:-}"
  [[ -n "$f" && -f "$f" ]] && grep -qE '^[[:space:]]*\{[[:space:]]*name[[:space:]]*=' "$f" || f="$POLICY"
  if [[ -f "$f" ]] && grep -qE '^[[:space:]]*\{[[:space:]]*name[[:space:]]*=' "$f"; then
    grep -E '^[[:space:]]*\{[[:space:]]*name[[:space:]]*=' "$f" \
      | sed -E 's/.*name *= *"([^"]*)".*simple *= *"([^"]*)".*files *= *"([^"]*)".*/\1	\2	\3/'
  else
    printf 'PyPI\t%s\t%s\n' "$PYPI_SIMPLE" "$PYPI_FILES"
  fi
}
# 单值键：覆盖文件写了用它的，否则用 policy；字符串去掉引号
val() {
  local f v
  for f in "${PAM_DEPS_POLICY_OVERRIDE:-}" "$POLICY"; do
    [[ -n "$f" && -f "$f" ]] || continue
    v="$(sed -nE "s/^$1 *= *\"?([^\"#]*[^\" #])\"?.*/\1/p" "$f" | head -1)"
    [[ -z "$v" ]] || { echo "$v"; return; }
  done
  echo "${2:-}"
}
PROBE="$(val probe_timeout_s 5)"; SPEED_PROBE="$(val speed_probe)"; PROBE_BYTES="$(val speed_probe_bytes 262144)"
WINDOW="$(val slow_window_s 60)"; MIN_KBPS="$(val slow_min_kbps 30)"
export UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT:-60}"
reach() { curl -fsS -o /dev/null -m "$PROBE" "$1/pip/" 2>/dev/null; }
# 一个源的速度（字节/秒）：取不到 speed_probe 就看 /pip/ 通不通（通 = 0，不通 = -1）
speed() {
  local out n v
  if [[ -n "$SPEED_PROBE" ]]; then
    out="$(curl -fsS -o /dev/null -r "0-$((PROBE_BYTES - 1))" -m "$PROBE" -w '%{size_download} %{speed_download}' "$2/$SPEED_PROBE" 2>/dev/null)"
    read -r n v <<<"$out"
    if [[ "${n:-0}" =~ ^[0-9]+$ && "${n:-0}" -gt 0 ]]; then printf '%.0f\n' "${v:-0}"; return; fi
  fi
  reach "$1" && echo 0 || echo -1
}
tree_kb() { du -sk "$@" 2>/dev/null | awk '{s += $1} END {print s + 0}'; }
# 装依赖（在本 shell 里跑，uv 是脚本的直接子进程：install_core.sh 换接入码时按进程树停旧的那次能停到）；guard=1 时每 WINDOW 秒看 uv 缓存 + .venv 长了多少，不到 MIN_KBPS*WINDOW 就停掉，返回 9（慢）
sync_guarded() {
  local guard="$1"; shift
  [[ "$guard" == 1 ]] || { "$@"; return; }
  local cache; cache="${UV_CACHE_DIR:-$("$UV" cache dir 2>/dev/null)}"
  local dirs=("$CORE/.venv"); [[ -z "$cache" ]] || dirs+=("$cache")
  "$@" & local pid=$! last start=$SECONDS now
  trap 'kill "$pid" 2>/dev/null; exit 143' TERM INT HUP
  last="$(tree_kb "${dirs[@]}")"
  while kill -0 "$pid" 2>/dev/null; do
    sleep 1
    (( SECONDS - start >= WINDOW )) || continue
    now="$(tree_kb "${dirs[@]}")"
    if (( now - last < MIN_KBPS * WINDOW )); then kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; trap - TERM INT HUP; return 9; fi
    last="$now"; start=$SECONDS
  done
  trap - TERM INT HUP
  wait "$pid"
}

list="$(indexes)"
if [[ "${PAM_DEPS_PREFER_MIRROR:-0}" == 1 ]]; then
  list="$(printf '%s\n' "$list" | grep -v "	$PYPI_SIMPLE	"; printf '%s\n' "$list" | grep "	$PYPI_SIMPLE	")"
fi
cd "$CORE" || exit 2
tried=""
# 同时测所有源；按速度从快到慢，一样快按上面的顺序；不通的跳过
tmp="$(mktemp -d)"; i=0
while IFS=$'\t' read -r name simple files; do
  [[ -n "$simple" ]] || continue
  i=$((i + 1)); ( speed "${simple%/}" "${files%/}" > "$tmp/$i" ) &
done <<<"$list"
wait
ranked="$(i=0; while IFS=$'\t' read -r name simple files; do
  [[ -n "$simple" ]] || continue
  i=$((i + 1)); printf '%s\t%s\t%s\t%s\t%s\n' "$(cat "$tmp/$i" 2>/dev/null || echo -1)" "$i" "$name" "${simple%/}" "${files%/}"
done <<<"$list" | sort -t$'\t' -k1,1nr -k2,2n)"
rm -rf "$tmp"
while IFS=$'\t' read -r bps _ name simple _; do
  [[ -n "$simple" ]] && (( bps < 0 )) || continue
  echo "连不上${name}（${simple}），跳过" >&2; tried+="；连不上${name}"
done <<<"$ranked"
ok="$(printf '%s\n' "$ranked" | awk -F'\t' '$1 >= 0 && $4 != ""' | wc -l | tr -d ' ')"; n=0
while IFS=$'\t' read -r bps _ name simple files; do
  [[ -n "$simple" ]] && (( bps >= 0 )) || continue
  n=$((n + 1)); guard=$(( n < ok ? 1 : 0 ))
  if (( bps > 0 )); then got="测速 $((bps / 1024)) KB/s"; else got="能连上，没测出速度"; fi
  echo "从${name}装依赖（${simple}，${got}）" >&2
  if [[ "$simple" == "$PYPI_SIMPLE" ]]; then
    sync_guarded "$guard" "$UV" sync --frozen "$@"; rc=$?
  else
    cp -f "$LOCK" "$ORIG"
    sed -e "s#${PYPI_FILES}/#${files}/#g" -e "s#${PYPI_SIMPLE}\"#${simple}\"#g" "$ORIG" > "$LOCK"
    UV_DEFAULT_INDEX="$simple" sync_guarded "$guard" "$UV" sync --frozen "$@"; rc=$?
    mv -f "$ORIG" "$LOCK"
  fi
  [[ $rc -ne 0 ]] || exit 0
  if [[ $rc -eq 9 ]]; then
    echo "从${name}下载太慢（${WINDOW} 秒不到 $((MIN_KBPS * WINDOW)) KB），换下一个" >&2; tried+="；从${name}下载太慢"
  else
    echo "从${name}下载失败，换下一个" >&2; tried+="；从${name}下载失败"
  fi
done <<<"$ranked"
echo "装不上依赖${tried}（已装的环境没动）" >&2
exit 1
