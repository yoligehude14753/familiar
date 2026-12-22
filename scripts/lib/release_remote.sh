#!/bin/bash
# 发版推送目标的唯一出口：所有「推发版分支 / 推 tag / 取基线分支」的脚本 source 本文件，只通过下面的变量和函数碰远端。
#   RELEASE_REMOTE       推送与比对用的 git remote 名，默认 origin（和原来一致：GitHub 的 release.yml 由 v* tag 触发）。要换目标（例如 gitee）只改这个环境变量，不改脚本。
#   RELEASE_BASE_BRANCH  tag 必须打在它的最新提交上，默认 main。
# 用法：. scripts/lib/release_remote.sh; release_remote_require; git push "${RELEASE_REMOTE}" "$TAG"
# 注意：RELEASE_REMOTE 不是 origin 时，tag 不会推到 GitHub，release.yml 不会运行（不产出 6 个附件、不建 GitHub Release）；官方产物的上传与分发走私有覆盖层的发布链路。
RELEASE_REMOTE="${RELEASE_REMOTE:-origin}"
RELEASE_BASE_BRANCH="${RELEASE_BASE_BRANCH:-main}"

release_remote_require() {
  git remote get-url "${RELEASE_REMOTE}" >/dev/null 2>&1 || { echo "没有名为 ${RELEASE_REMOTE} 的 git remote（RELEASE_REMOTE 可改），不发版" >&2; return 1; }
}
