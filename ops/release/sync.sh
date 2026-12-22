#!/bin/bash
# 干什么：让仓库 ops/release/ 里的发版工具副本与"正在用的那份"保持一致，两个方向：
#   --pull（外→仓库）：把正在用的发版工具、连续发版守候、合并员脚本拷进仓库，之后照常提交。
#   --push / --to-live（仓库→外）：把仓库里已合并的版本放回正在用的位置。默认只比较；加 --apply 才写，
#       写前把每个将被覆盖的文件备份到目标所在目录的 .bak-<日期>/<文件名>.<时分秒>，先拷临时名再 mv 原子替换。
#   来源/目标：发版工具 $PAM_TOOLS_DIR（默认 ~/Documents/pam-muse-ref/tools）、守候 ~/.cache/rel-{loop,one,wait}.sh、
#         合并员本机脚本 $PAM_MERGER_TMP（默认 /tmp）下 {mg,pushd}.sh、{clboth,cldedup}.py、记录目录的 cl0393.py / ready0393.sh / watch0393.sh、
#         合并员 daheng 脚本 $PAM_MERGE_HOST:~/pam-merge0393/{run_core,run_android,run_web,run_win,chain-full}.sh。
# 怎么跑：ops/release/sync.sh --check（默认：列出不一致的文件，退出码 1 = 有差异）
#         ops/release/sync.sh --pull（拷进仓库）
#         ops/release/sync.sh --push（只列差异）；ops/release/sync.sh --push --apply（备份后写回）
#   push 时仓库里没有的文件、目标目录不存在的组、外面还没有的守候/合并员脚本（只有 tools/ 下的会新建）跳过并列出，不删外面的任何文件；--check/--pull 同理，来源缺的跳过，不删仓库副本。
# 需要：bash、shasum；合并员那几份要 ssh 免密（PAM_MERGE_HOST，默认取主机 profile 的 PAM_BUILD_HOST，PAM_MERGE_HOST= 空串跳过）。
set -uo pipefail
# 合并员脚本所在主机默认走主机 profile（PAM_BUILD_PROFILE，见 tools/release_env.sh）；只拿 profile，不改本进程 PATH / ERR trap
PAM_ENV_PROFILE_ONLY=1 source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/tools/release_env.sh"
HERE="$(cd "$(dirname "$0")" && pwd)"
MODE=--check; APPLY=0
for a in "$@"; do
  case "$a" in
    --check|--pull) MODE="$a" ;;
    --push|--to-live) MODE=--push ;;
    --apply) APPLY=1 ;;
    *) echo "未知参数 ${a}（用 --check | --pull | --push [--apply]）" >&2; exit 2 ;;
  esac
done
[ "$APPLY" = 1 ] && [ "$MODE" != --push ] && { echo "--apply 只配合 --push 使用" >&2; exit 2; }
STAMP="$(date +%Y%m%d)"; TS="$(date +%H%M%S)"
MERGER_TMP="${PAM_MERGER_TMP:-/tmp}"
TOOLS="${PAM_TOOLS_DIR:-$HOME/Documents/pam-muse-ref/tools}"
RECORD="${PAM_RECORD_DIR:-$HOME/Documents/pam-muse-ref/status/batch-release}"
HOST="${PAM_MERGE_HOST-$PAM_BUILD_HOST}"
TOOL_FILES="release_now.sh release_daheng_build.sh mirror_check_bg.sh release_env.sh release_guard.sh release_rollback.sh release_kick.sh release_auto.sh post_release_checks.sh
  deploy_stage.sh deploy_pull.sh release_ota.remote.sh release_ota.win-remote.sh full_pytest.sh remote_test.sh known_flaky.txt
  merge_gate.sh merge_queue.sh enqueue.sh gitee_pr.sh daheng_test.sh daheng_android.sh test_release_guard.sh test_release_config.py
  dev_event.sh with_timeout.sh with_idle_timeout.sh check_bash32_vars.sh check_dup_routes.sh android_launch_check.sh cloudpc_probe.sh
  main_sync.sh worktree_sweep.sh test_changelog_notes.py
  watch_release_ready.sh install_agent.sh install_release_agent.sh bin/rsync
  launchd/dev.yoli.familiar-main-sync.plist launchd/dev.yoli.familiar-merge-queue.plist launchd/dev.yoli.familiar-release-kick.plist launchd/dev.yoli.familiar-release.plist"
DAHENG_FILES="run_core.sh run_android.sh run_web.sh run_win.sh chain-full.sh"

# 来源 → 仓库里的位置
pairs() {
  for f in $TOOL_FILES; do echo "$TOOLS/$f tools/$f"; done
  for f in rel-loop.sh rel-one.sh rel-wait.sh; do echo "$HOME/.cache/$f chain/$f"; done
  for f in mg.sh pushd.sh clboth.py cldedup.py; do echo "$MERGER_TMP/$f merger/$f"; done
  for f in cl0393.py ready0393.sh watch0393.sh; do echo "$RECORD/$f merger/$f"; done
}

TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
if [ -n "$HOST" ]; then
  for f in $DAHENG_FILES; do
    ssh -o BatchMode=yes -o ConnectTimeout=15 -o ControlPath=none "$HOST" "cat ~/pam-merge0393/$f" > "$TMP/$f" 2>/dev/null </dev/null || rm -f "$TMP/$f"
  done
fi

diff=0; missing=(); skipped=()
backup_local() {  # $1 目标文件：存在则先备份到同目录 .bak-<日期>/
  local dst="$1" bd; [ -f "$dst" ] || return 0
  bd="$(dirname "$dst")/.bak-$STAMP"; mkdir -p "$bd" && cp -p "$dst" "$bd/$(basename "$dst").$TS" && echo "  备份 → $bd/$(basename "$dst").$TS"
}
check() {  # $1 来源（pull 时是外面，其余是外面当目标）$2 仓库相对路径 $3 push 时的外面路径
  local src="$1" rel="$2" live="$3" dst="$HERE/$2"
  if [ "$MODE" = --push ]; then
    [ -f "$dst" ] || { missing+=("$rel"); return; }
    [ -d "$(dirname "$live")" ] || { skipped+=("$rel"); return; }
    case "$rel" in tools/*) ;; *) [ -f "$live" ] || { skipped+=("$rel"); return; } ;; esac  # 守候/合并员脚本只覆盖已有的，不凭空新建
    cmp -s "$dst" "$live" 2>/dev/null && return
    if [ "$APPLY" = 1 ]; then
      backup_local "$live" && cp -p "$dst" "$live.new" && mv "$live.new" "$live" && echo "写回 $rel"
    else echo "不一致 $rel"; diff=1; fi
    return
  fi
  [ -f "$src" ] || { missing+=("$rel"); return; }
  if [ "$MODE" = --pull ]; then
    mkdir -p "$(dirname "$dst")"
    cmp -s "$src" "$dst" || { cp -p "$src" "$dst.tmp" && mv "$dst.tmp" "$dst" && echo "更新 $rel"; }
  elif ! cmp -s "$src" "$dst" 2>/dev/null; then
    echo "不一致 $rel"; diff=1
  fi
}
if [ "$MODE" = --push ]; then
  while read -r live rel; do check "" "$rel" "$live"; done < <(pairs)
  if [ -n "$HOST" ]; then
    for f in $DAHENG_FILES; do
      src="$HERE/merger/daheng/$f"; [ -f "$src" ] || { missing+=("merger/daheng/$f"); continue; }
      cmp -s "$src" "$TMP/$f" 2>/dev/null && continue
      if [ "$APPLY" = 1 ]; then
        ssh -o BatchMode=yes -o ConnectTimeout=15 -o ControlPath=none "$HOST" "mkdir -p ~/pam-merge0393/.bak-$STAMP && { [ ! -f ~/pam-merge0393/$f ] || cp -p ~/pam-merge0393/$f ~/pam-merge0393/.bak-$STAMP/$f.$TS; } && cat > ~/pam-merge0393/$f.new && chmod +x ~/pam-merge0393/$f.new && mv ~/pam-merge0393/$f.new ~/pam-merge0393/$f" < "$src" \
          && echo "写回 daheng:${f}（备份在 ~/pam-merge0393/.bak-$STAMP/）" || { echo "daheng:${f} 写回失败" >&2; diff=1; }
      else echo "不一致 merger/daheng/$f"; diff=1; fi
    done
  fi
  [ ${#missing[@]} = 0 ] || echo "仓库里没有（跳过）：${missing[*]}"
  [ ${#skipped[@]} = 0 ] || echo "目标不存在（跳过）：${skipped[*]}"
  [ "$APPLY" = 1 ] && exit $diff
  [ $diff = 0 ] && echo "一致" || exit 1
  exit 0
fi
while read -r src dst; do check "$src" "$dst" ""; done < <(pairs)
for f in $DAHENG_FILES; do check "$TMP/$f" "merger/daheng/$f" ""; done
[ ${#missing[@]} = 0 ] || echo "来源里没有（跳过）：${missing[*]}"
[ "$MODE" = --pull ] && exit 0
[ $diff = 0 ] && echo "一致" || exit 1
