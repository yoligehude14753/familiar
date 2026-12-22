#!/bin/bash
# 发版推送目标的唯一出口：所有「推发版分支 / 推 tag / 取基线分支」的脚本 source 本文件，只通过下面的变量和函数碰远端。
#   RELEASE_REMOTE       推送与比对用的 git remote 名，默认 origin（Familiar147 克隆里 origin 就是 gitee 上的 Familiar147；不会触发任何 CI）。要换目标只改这个环境变量，不改脚本。
#   RELEASE_BASE_BRANCH  tag 必须打在它的最新提交上，默认 main。
# 用法：. ops/lib/release_remote.sh; release_remote_require; git push "${RELEASE_REMOTE}" "$TAG"
# 注意：无论推到哪个 remote 都不会生成 GitHub Release（旧 GitHub 仓已归档）；实际上线走 daheng 链路，见 ops/RELEASE_HOWTO.md。
RELEASE_REMOTE="${RELEASE_REMOTE:-origin}"
RELEASE_BASE_BRANCH="${RELEASE_BASE_BRANCH:-main}"

release_remote_require() {
  git remote get-url "${RELEASE_REMOTE}" >/dev/null 2>&1 || { echo "没有名为 ${RELEASE_REMOTE} 的 git remote（RELEASE_REMOTE 可改），不发版" >&2; return 1; }
}
