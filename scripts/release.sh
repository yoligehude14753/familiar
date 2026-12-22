#!/bin/bash
# 发版（两段，幂等）：① main 上 VERSION/CHANGELOG 还不是 <version> → 在发版分支写 VERSION、把 CHANGELOG 的 [Unreleased] 下补 [<version>] - 今天，提交并 push，走 PR 合并；
#   ② 合并后在基线分支（默认 main）上再跑同一命令 → 打 tag v<version> 并 push tag。
# 推送目标只有一个：${RELEASE_REMOTE}（默认 origin，和原来一致，见 ops/lib/release_remote.sh）。改推别的 remote 时 GitHub 的 release.yml 不会触发（不建 GitHub Release、不产 7 个附件）。
# 用法：scripts/release.sh <version> [--apply]；不带 --apply 只打印。需要：git、${RELEASE_REMOTE} 这个 remote、工作区干净；第①段的 PR 在该 remote 所在平台上开。
set -euo pipefail

BRANCH_PREFIX="${RELEASE_BRANCH_PREFIX:-claude/release-v}"   # 发版分支前缀（main 受保护，版本提交走 PR）
VERSION="${1:-}"; APPLY="${2:-}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
[ -f "$ROOT/ops/lib/variant_version.py" ] || { echo "缺少 $ROOT/ops/lib/variant_version.py（版本号格式校验依赖它，脚本须在完整仓库里运行）" >&2; exit 3; }
python3 -I "$ROOT/ops/lib/variant_version.py" --check-tag "$VERSION" 2>/dev/null || { echo "用法：$0 <x.y.z[.n][-预发布]> [--apply]（格式权威 ops/lib/variant_version.py）" >&2; exit 2; }
[ -z "$APPLY" ] || [ "$APPLY" = "--apply" ] || { echo "第二个参数只能是 --apply" >&2; exit 2; }
cd "$ROOT"
. "$ROOT/ops/lib/release_remote.sh"
release_remote_require || exit 1
TAG="v$VERSION"; TODAY="$(date +%Y-%m-%d)"; BR="$BRANCH_PREFIX$VERSION"

run() { if [ "$APPLY" = "--apply" ]; then echo "+ $*"; eval "$@"; else echo "[dry-run] $*"; fi; }

[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "工作区有未提交的改动，先处理" >&2; exit 1; }
if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then echo "tag $TAG 已存在，无事可做"; exit 0; fi

ready=1
[ "$(tr -d '[:space:]' < VERSION)" = "$VERSION" ] || ready=0
grep -q "^## \[$VERSION\]" CHANGELOG.md || ready=0

if [ "$ready" = 0 ]; then
  echo "== 第①段：在 $BR 上更新 VERSION 与 CHANGELOG"
  run "git switch -c '$BR' 2>/dev/null || git switch '$BR'"
  run "printf '%s\n' '$VERSION' > VERSION"
  grep -q "^## \[$VERSION\]" CHANGELOG.md || \
    run "perl -0pi -e 's/^## \[Unreleased\]\n/## [Unreleased]\n\n## [$VERSION] - $TODAY\n/m' CHANGELOG.md"
  run "git add VERSION CHANGELOG.md && git commit -m 'chore(release): $TAG'"
  run "git push -u '${RELEASE_REMOTE}' '$BR'"
  echo "下一步：在 ${RELEASE_REMOTE} 上从 '$BR' 向 ${RELEASE_BASE_BRANCH} 开 PR（标题 chore(release): ${TAG}）；合并后在 ${RELEASE_BASE_BRANCH} 上重跑：$0 $VERSION --apply"
  exit 0
fi

echo "== 第②段：打 tag $TAG"
[ "$(git rev-parse --abbrev-ref HEAD)" = "${RELEASE_BASE_BRANCH}" ] || { echo "须在 ${RELEASE_BASE_BRANCH} 上打 tag（先 git switch ${RELEASE_BASE_BRANCH} && git pull）" >&2; exit 1; }
# tag 要打在 PR 合进去的那个提交上：本地基线分支落后或超前远端时，从 tag 构建的就不是合并结果
git fetch -q "${RELEASE_REMOTE}" "${RELEASE_BASE_BRANCH}" || { echo "git fetch ${RELEASE_REMOTE} ${RELEASE_BASE_BRANCH} 失败，不打 tag" >&2; exit 1; }
[ "$(git rev-parse HEAD)" = "$(git rev-parse "${RELEASE_REMOTE}/${RELEASE_BASE_BRANCH}")" ] || { echo "本地 ${RELEASE_BASE_BRANCH}（$(git rev-parse --short HEAD)）和 ${RELEASE_REMOTE}/${RELEASE_BASE_BRANCH}（$(git rev-parse --short "${RELEASE_REMOTE}/${RELEASE_BASE_BRANCH}")）不一致，先 git pull --ff-only" >&2; exit 1; }
run "git tag -a '$TAG' -m 'Release $TAG'"
run "git push '${RELEASE_REMOTE}' '$TAG'"
[ "${RELEASE_REMOTE}" = origin ] || echo "提醒：tag 只推到了 ${RELEASE_REMOTE}，GitHub 的 release.yml 不会触发；GitHub Release 与 7 个附件不会生成（产物走 ops/release/README.md 的链路）"
