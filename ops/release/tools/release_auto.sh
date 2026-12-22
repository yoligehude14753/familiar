#!/bin/bash
# 干什么：自动发版入口——origin/main 有新提交就把更新说明写到 ~/.pam/logs/release-notes/，再调 release_now.sh 构建+部署+换本机 Familiar.app。
# 怎么跑：由 LaunchAgent dev.yoli.familiar-release 每小时 :17 跑（cron 拿不到钥匙串里的 gh 凭证和 Developer ID 证书，不要再用 cron）；
#         手动：bash ~/Documents/pam-muse-ref/tools/release_auto.sh；DRY_RUN=1 只构建+过闸门，停在部署上传之前；FORCE=1 不管有无新提交都跑。
# 需要：与 release_now.sh 相同（gh 已登录、Developer ID 证书、~/.android/debug.keystore、ssh heyi-lan）。版本号只读 main 的 VERSION（由 scripts/release.sh 维护），本脚本不改 VERSION、不往 main 推任何东西。
set -euo pipefail

# ---- 参数 ----
TOOLS="$HOME/Documents/pam-muse-ref/tools"

# ---- 环境：cron/launchd 只有 /usr/bin:/bin，这里显式补齐 ----
source "$TOOLS/release_env.sh"
release_load_config
WT="${WT:-$HOME/Documents/pam-wt-release}"
NOTES_DIR="${NOTES_DIR:-$HOME/.pam/logs/release-notes}"
LOCK="${LOCK:-/tmp/pam-release-auto.lock}"
if [[ "$PAM_RELEASE_TARGETS" == daheng && -z "$RELEASE_REF" ]]; then
  echo "RELEASE_WAITING_FINAL_SHA：未收到本批最终过闸 RELEASE_REF，未构建、未部署"
  exit 0
fi

# 同一时间只跑一个（上一轮构建超过一小时时，本轮直接跳过）；release_now.sh 手动运行也拿这把锁
if [[ -z "${PAM_RELEASE_LOCKED:-}" ]]; then
  export PAM_RELEASE_LOCKED=1
  rc=0; lockf -s -t 0 "$LOCK" bash "$0" "$@" || rc=$?
  [[ $rc == 75 ]] && echo "$(date '+%F %T') SKIP 上一轮发版还在跑"
  [[ $rc == 75 ]] && exit 0
  exit $rc
fi

export PAM_RELEASE_T0="$(date +%s)"   # release_now.sh 的 RELEASED 行用它算总耗时
echo "==== $(date '+%F %T') release_auto start DRY_RUN=${DRY_RUN:-0}"
release_preflight
# F108：上一轮部署后、探针通过前被杀，后台回滚也没做完（标记还在）→ 先回滚再发新版
MARKER="$RELEASE_MARKER"
if [[ -f "$MARKER" ]]; then read -r m_host m_prev m_head < "$MARKER"
  echo "发现未验证的部署标记（${m_head:0:8}，上一版 ${m_prev:0:8}），先回滚"
  bash "$TOOLS/release_rollback.sh" "$m_host" "$m_prev" "$m_head" "上一轮部署后未验证就中断" || first_error "上一轮未验证部署的回滚失败，需人工看 ${m_host}"
fi
cd "$WT"

SRC_REPO="${SRC_REPO:-$HOME/Documents/personal-ai-muse}"
[[ -f "$HOME/.pam/gate.env" ]] && GATE_BASE="${GATE_BASE:-$(sed -n 's/^GATE_BASE=//p' "$HOME/.pam/gate.env" | tail -1)}"
if [[ "${GATE_BASE:-origin}" == local ]]; then
  BASE_REF="${RELEASE_REF:-refs/heads/main}"   # 与 release_now 使用同一过闸提交，不连 GitHub
else
BASE_REF="${RELEASE_REF:-origin/main}"
# GitHub 不稳：fetch 最多 2 次；都失败就用主仓库里已经拉到的 origin/main，不在这里干等
if ! { "$TOOLS/with_idle_timeout.sh" 300 git fetch -q origin || { sleep 5; "$TOOLS/with_idle_timeout.sh" 300 git fetch -q origin; }; }; then
  echo "fetch github 失败，改用本机 $SRC_REPO 的 origin/main"
  git fetch -q "$SRC_REPO" "+refs/remotes/origin/main:refs/remotes/origin/main" || first_error "github 与本机 $SRC_REPO 都拿不到 origin/main"
fi
fi
HEAD_SHA="$(git rev-parse "$BASE_REF")"
LAST_SHA="$(cat "$STAMP" 2>/dev/null || true)"
if [[ "${FORCE:-}" != 1 && -n "$LAST_SHA" && "$HEAD_SHA" == "$LAST_SHA" ]]; then
  echo "NO_NEW_COMMITS $HEAD_SHA"; exit 0
fi

git checkout -q --detach "$HEAD_SHA"
VERSION="$(tr -d '[:space:]' < VERSION)"

# 更新说明写到工作区外（不再改仓库里的 CHANGELOG.md）
mkdir -p "$NOTES_DIR"
NOTES_FILE="$NOTES_DIR/$(date '+%Y%m%d-%H%M')-${HEAD_SHA:0:8}.md"
{
  echo "# Familiar ${VERSION} ($(date '+%Y-%m-%d %H:%M')) ${HEAD_SHA:0:8}"
  echo
  if [[ -n "$LAST_SHA" ]] && git cat-file -e "$LAST_SHA^{commit}" 2>/dev/null; then
    git log --no-merges -n 40 --format="- %s" "$LAST_SHA..HEAD"   # 不用 | head：pipefail 下 SIGPIPE 会被当成失败
  else
    git log --no-merges --format="- %s" -10
  fi
} > "$NOTES_FILE"
echo "更新说明: ${NOTES_FILE}（$(($(wc -l < "$NOTES_FILE") - 2)) 条）"

# build 号交给 release_ota.sh 默认值（2026-01-01 起的分钟数，单调递增，必大于线上已发的号）
unset PAM_BUILD
echo "开始发版流程 ${VERSION} ..."
exec bash "$TOOLS/release_now.sh"
