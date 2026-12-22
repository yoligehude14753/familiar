#!/usr/bin/env bash
# 用途：使用 App 内同一 installer 部署情况 D「在这台 Mac 上运行」的独立本机核（mac-solo，~/.pam-solo、18820）；旧 ~/.pam 原样保留。
#       以前的 HA 本地核 mac-local 随主备层一起删了：不带 PAM_STANDALONE=1 / --standalone，installer 直接停止。
# 用法：PAM_STANDALONE=1 PAM_CORE_RUNTIME=/Applications/Familiar.app/Contents/Resources/Core core/scripts/deploy_mac_local.sh [--apply]
# 依赖：dry run 用 Python 3.9+（install_core.py 只用标准库）；apply 也不再需要联网下载 Python（P8）。
#
# ── P8（每次首装多下 16.8 MiB cpython）───────────────────────────────────────────────
#   以前 apply 分支是：
#     exec "$RUNTIME/bin/uv" run --no-project --python 3.12 --managed-python python -I "$INSTALLER" …
#   `--managed-python` 的意思是「必须用 uv 自己管的 3.12」——**干净首装时这台机器上还没有**，于是 uv 先联网
#   下 16.8 MiB 的 cpython 才开始装本机核（离线 / 慢网 / 墙内第一个能感觉到的卡就是这里）。
#   而 install_core.py 是**纯标准库**的 480 行脚本（plistlib / subprocess / pathlib），3.9 就能跑，
#   根本不需要 3.12。真正需要 3.12 的是 Core 自己，那一步由 run-core → core_env.py ensure 负责（有种子就 0 网络）。
#   所以这里改成「先找现成的解释器，一个字节都不下」，顺序与 run_core.sh 同源（同一个 PAM_RUNTIME_DIR）：
#     ① $PAM_RUNTIME_DIR/envs/<uv.lock 哈希>/bin/python   上一轮 core_env.py ensure 落位的环境（最快路径）；
#     ② $PAM_RUNTIME_DIR/seed-python/<python_rel>         包内离线种子已解出的 python（与 run_core.sh 共用这份缓存）；
#     ③ uv python find --managed-python --no-python-downloads 3.12  只找**已经装好**的 managed python，不下；
#     ④ 包内种子里现解（0 网络，解到上面的 seed-python 缓存里，下一次直接用）；
#     ⑤ 系统 python3（3.9+ 够跑 install_core.py）；
#     ⑥ 以上都没有才退回 uv run --managed-python（可能联网下载；离线包正常走不到这里）。
#   全程 export PAM_RUNTIME_DIR：install_core.py 把同一个值写进 launchd 的 EnvironmentVariables，
#   run_core.sh 也照它放 Python / 依赖环境 —— 三处同源，不会出现「装在一个目录、跑在另一个目录」。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [[ -f "$SCRIPT_DIR/install_core.py" ]]; then
  RUNTIME="${PAM_CORE_RUNTIME:-$SCRIPT_DIR}"
  INSTALLER="$SCRIPT_DIR/install_core.py"
else
  RUNTIME="${PAM_CORE_RUNTIME:-/Applications/Familiar.app/Contents/Resources/Core}"
  INSTALLER="$SCRIPT_DIR/../../macos/scripts/install_core.py"
fi
ARGS=(--runtime "$RUNTIME")
APPLY=0
for arg in "$@"; do [[ "$arg" != --apply ]] || APPLY=1; done
if [[ $APPLY -eq 0 ]]; then
  exec "${PAM_DEPLOY_PYTHON:-python3}" -I "$INSTALLER" "${ARGS[@]}" "$@"
fi
[[ -x "$RUNTIME/bin/uv" ]] || { echo "缺少 App 内的 uv，请先构建完整 .app 并设置 PAM_CORE_RUNTIME。" >&2; exit 2; }

# runtime 目录跟机器走、不跟数据目录走（D4）：与 run_core.sh 同一个默认值 + 同一个覆盖变量（P8 同源）
RUNTIME_DIR="${PAM_RUNTIME_DIR:-$HOME/Library/Application Support/Familiar/runtime}"
mkdir -p "$RUNTIME_DIR"
export PAM_RUNTIME_DIR="$RUNTIME_DIR"
LOCK_HASH="$(shasum -a 256 "$RUNTIME/core/uv.lock" 2>/dev/null | cut -c1-12 || true)"

# 包内离线种子里解出来的 python：只解 manifest.json 与 python/（packages/ 留给 core_env.py ensure 自己原子落位）。
# 解到 $RUNTIME_DIR/seed-python 而不是临时目录：run_core.sh 读同一份缓存（.lock-hash 对得上就直接用），
# 于是整包只解这一次，install-core 与 run-core 都不会各解一遍 60 MB。
seed_python() {
  local seed="$RUNTIME/runtime-seed.tar.gz" dir="$RUNTIME_DIR/seed-python" rel=""
  [[ -f "$seed" && -n "$LOCK_HASH" ]] || return 0
  man_val() { grep -m1 "\"$1\"" "$dir/manifest.json" 2>/dev/null | sed -E 's/.*: *"([^"]*)".*/\1/'; }
  if [[ "$(cat "$dir/.lock-hash" 2>/dev/null || true)" == "$LOCK_HASH" ]]; then
    rel="$(man_val python_rel || true)"
    [[ -n "$rel" && -x "$dir/$rel" ]] && { printf '%s\n' "$dir/$rel"; return 0; }
  fi
  if [[ -d "$dir" ]]; then rm -rf "$dir"; fi
  mkdir -p "$dir" || return 0
  if tar -xzf "$seed" -C "$dir" manifest.json python 2>/dev/null; then
    rel="$(man_val python_rel || true)"
    if [[ -n "$rel" && -x "$dir/$rel" ]]; then
      printf '%s\n' "$LOCK_HASH" > "$dir/.lock-hash"
      echo "用包里的离线种子起 install-core（0 网络）：$dir/$rel" >&2
      printf '%s\n' "$dir/$rel"
      return 0
    fi
  fi
  rm -rf "$dir"   # 解不出来就当场清掉，别留半棵树骗下一次
  return 0
}

pick_python() {
  local p
  # ① 上一轮已经落位好的依赖环境（run_core.sh 用同一个 <锁哈希> 目录）
  if [[ -n "$LOCK_HASH" && -x "$RUNTIME_DIR/envs/$LOCK_HASH/bin/python" ]]; then
    printf '%s\n' "$RUNTIME_DIR/envs/$LOCK_HASH/bin/python"; return 0
  fi
  # ② 种子已解出的 python（install-core 与 run-core 共用）
  p="$(cat "$RUNTIME_DIR/seed-python/.lock-hash" 2>/dev/null || true)"
  if [[ -n "$p" && "$p" == "$LOCK_HASH" ]]; then
    p="$(sed -nE 's/.*"python_rel": *"([^"]*)".*/\1/p' "$RUNTIME_DIR/seed-python/manifest.json" 2>/dev/null | head -1)"
    [[ -z "$p" || ! -x "$RUNTIME_DIR/seed-python/$p" ]] || { printf '%s\n' "$RUNTIME_DIR/seed-python/$p"; return 0; }
  fi
  # ③ uv 已经装好的 managed python：--no-python-downloads 只找现成的，一个字节都不下
  p="$("$RUNTIME/bin/uv" python find --managed-python --no-python-downloads 3.12 2>/dev/null || true)"
  [[ -x "$p" ]] && { printf '%s\n' "$p"; return 0; }
  # ④ 现解包内种子
  p="$(seed_python || true)"
  [[ -x "$p" ]] && { printf '%s\n' "$p"; return 0; }
  # ⑤ 系统 python3：install_core.py 只用标准库，3.9+ 就够（不为了它去拉一整套 3.12）
  p="$(command -v python3 || true)"
  if [[ -x "$p" ]]; then printf '%s\n' "$p"; return 0; fi
  # ⑥ 最后才退回 uv（可能联网下载 cpython）
  return 0
}

PY="$(pick_python || true)"
if [[ -n "$PY" && -x "$PY" ]]; then
  echo "install-core 用现成解释器：${PY}（runtime 目录 ${RUNTIME_DIR}）" >&2
  exec "$PY" -I "$INSTALLER" "${ARGS[@]}" "$@"
fi
# ⑥（没有现成解释器）：仍然是原来的 uv 路径，只是这时才可能联网下 cpython
export UV_CACHE_DIR="$RUNTIME_DIR/uv-cache" UV_PYTHON_INSTALL_DIR="$RUNTIME_DIR/python"
exec "$RUNTIME/bin/uv" run --no-project --python 3.12 --managed-python python -I "$INSTALLER" "${ARGS[@]}" "$@"
