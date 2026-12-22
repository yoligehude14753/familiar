#!/bin/bash
# Familiar「用自己的机器当 Core」集成分支：把下面 BRANCHES 里的分支按顺序 merge 进 claude/own-machine-integration（基于 origin/main）。
# 怎么跑：bash e2e/own_machine/integrate.sh [--reset]   （在集成分支的 worktree 里；--reset 先把分支重置到 origin/main 再全部重合）
# 遇到冲突立刻 merge --abort 停下，打印冲突文件；重复运行结果一致：已合入的分支（提交已是 HEAD 祖先）跳过，钉死的提交变了才会再合。

set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
# --reset 会把本文件换掉，bash 边读边执行会读乱：先拷到临时文件再跑
if [[ -z "${INTEGRATE_COPY:-}" ]]; then
  tmp="$(mktemp -t integrate)"; cp "$0" "$tmp"
  INTEGRATE_COPY=1 INTEGRATE_ROOT="$ROOT" exec bash "$tmp" "$@"
fi
ROOT="${INTEGRATE_ROOT:-$ROOT}"
cd "$ROOT"
# 集成分支自己维护的文件：--reset 后从重置前的 HEAD 带回来，不随各分支覆盖
TOOLING=(e2e/own_machine/integrate.sh e2e/own_machine/run.sh e2e/own_machine/client.py e2e/own_machine/macos_tests.sh e2e/own_machine/macos_typecheck.sh relay/.gitignore)
INTEGRATION="claude/own-machine-integration"
BASE="origin/main"

# 要合入的分支：<分支名> <钉住的提交>。新分支做完加在末尾。
BRANCHES=(
  "claude/own-machine-relay                 da5806a0"  # relay /join /register /wait + core_pub + CORS + 清理
  "claude/own-machine-ssh-6276b7            a2a5e596"  # Mac 代用户 ssh 连接层
  "claude/own-machine-model-src-70419d      8068280f"  # 无 key 本地模型来源（提交已在 main 里；测试改动在该 worktree 未提交）
  "claude/own-machine-e2e-d45613            97b740b5"  # e2e/own_machine（带着合入的 claim 501bd58b、core 318b41d8）
  "claude/own-machine-claim-23a4da          501bd58b"  # 一次性 owner claim（已随 e2e 进来，列出来便于核对）
  "claude/own-machine-core                  d1a30711"  # install_core.sh 新协议 + detect（93a7e8f5）；已合 origin/main 6a32bf3d，deploy_config 两边参数都保留
  "claude/own-machine-detect-875e9a         93a7e8f5"  # 已在 core 里；单列便于核对
  "claude/own-machine-e2e-engines-79427f    c6417bf0"  # detect_engines 的 e2e 用例（A 情况口径）
  "claude/own-machine-browser-check-02b741  faeb72bb"  # GET /v1/browser/selfcheck 云电脑就绪自检
  # macOS：native 已合 ssh、relay-client、progress-parser，以及 6 个原生 SwiftUI 分支
  #   （entry c47b4fe8、claim-native 40ad107a、view-form 156a3f2d、view-progress 7a246fa4、view-engines e87b470b、view-ready 2e64f133）并接好线，
  #   这些不再单列，免得重复合并
  "claude/own-machine-native-ef4439         3916dd8e"  # OwnMachineInstaller + OwnMachineModel + 原生安装流程；已合 firstrun-mac 694589cb
  "claude/own-machine-firstrun-mac-0bb3f2   694589cb"  # 已在 native 里；单列便于核对
  # Web 端不做了（11-06）：web-ui-422b31 和 web-* 分支不再合入
)

say() { echo "$*"; }
cur="$(git rev-parse --abbrev-ref HEAD)"
[[ "$cur" == "$INTEGRATION" ]] || { say "错误：当前在 ${cur}，要在 ${INTEGRATION} 上跑"; exit 2; }
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { say "错误：工作区有未提交改动，先处理"; git status --short; exit 2; }
git fetch origin -q

RESET=0
if [[ "${1:-}" == "--reset" ]]; then
  RESET=1
  OLD_HEAD="$(git rev-parse HEAD)"
  say "重置 ${INTEGRATION} 到 ${BASE}（$(git rev-parse --short "$BASE")）；原 HEAD $(git rev-parse --short "$OLD_HEAD") 可用 git reflog 找回"
  git reset -q --hard "$BASE"
fi
git merge-base --is-ancestor "$BASE" HEAD || say "提示：${BASE} 有新提交还没进集成分支（要跟上就 --reset 重合）"

ok=0; skip=0
for line in "${BRANCHES[@]}"; do
  read -r br want _ <<<"$line"
  # 本地分支优先（多数分支没推到 origin），没有再找 origin/
  if git rev-parse -q --verify "refs/heads/$br" >/dev/null; then ref="$br"
  elif git rev-parse -q --verify "refs/remotes/origin/$br" >/dev/null; then ref="origin/$br"
  else say "✗ ${br}：本地和 origin 都没有这个分支"; exit 1; fi
  sha="$(git rev-parse "$ref")"
  if [[ "$sha" != "$want"* ]]; then
    say "⚠ $br 当前是 $(git rev-parse --short "$sha")，钉的是 ${want}：按钉的提交合（要用新提交就改 BRANCHES）"
    sha="$(git rev-parse "$want^{commit}")"
  fi
  short="$(git rev-parse --short "$sha")"
  if git merge-base --is-ancestor "$sha" HEAD; then
    say "· $br@$short 已在集成分支里，跳过"; skip=$((skip + 1)); continue
  fi
  if git merge --no-ff --no-edit -q -m "integrate: merge $br@$short" "$sha" >/tmp/integrate_merge.log 2>&1; then
    say "✓ $br@$short 合入（$(git diff --shortstat HEAD^1 HEAD | sed 's/^ *//')）"; ok=$((ok + 1))
    continue
  fi
  # 唯一自动处理的冲突：HEAD 这边的文件和该分支历史上某个版本一字不差（同一段改动从两条路进来，常见于提前进了 main 的早期版本），
  # 这时分支这边是它的后续，取分支的不丢任何东西。其他冲突一律停下。
  unresolved=()
  # 在 <范围> 的历史里找一个提交，它的 <文件> 内容等于 <blob>
  _seen_in() { local blob="$1" range="$2" file="$3" c
    [[ -n "$blob" ]] || return 1
    for c in $(git rev-list "$range" -- "$file"); do
      [[ "$(git rev-parse -q --verify "$c:$file" || true)" == "$blob" ]] && { echo "$c"; return 0; }
    done
    return 1
  }
  for f in $(git diff --name-only --diff-filter=U); do
    ours="$(git rev-parse -q --verify "HEAD:$f" || true)"
    theirs="$(git rev-parse -q --verify "$sha:$f" || true)"
    if hit="$(_seen_in "$ours" "$sha" "$f")"; then
      git checkout -q --theirs -- "$f" && git add -- "$f"
      say "  ↳ ${f}：集成分支上的版本等于 $br 历史里的 $(git rev-parse --short "$hit")，取分支版本（更新）"
    elif hit="$(_seen_in "$theirs" "HEAD" "$f")"; then
      git checkout -q --ours -- "$f" && git add -- "$f"
      say "  ↳ ${f}：$br 带来的版本等于集成分支历史里的 $(git rev-parse --short "$hit")，保留集成分支版本（更新）"
    else
      unresolved+=("$f")
    fi
  done
  if [[ ${#unresolved[@]} -eq 0 ]]; then
    git commit -q --no-edit
    say "✓ $br@$short 合入（自动解决了上面的冲突；$(git diff --shortstat HEAD^1 HEAD | sed 's/^ *//')）"; ok=$((ok + 1))
  else
    say "✗ $br@$short 冲突，已 merge --abort。要人工处理的文件："
    printf '    %s\n' "${unresolved[@]}"
    git merge --abort
    say "停在这里；前面合入的 ${ok} 个保留。让该分支先合 ${BASE} 或前面的分支，或在这里手动解决后再跑"
    exit 1
  fi
done
if [[ $RESET -eq 1 ]]; then
  # 集成分支自己的工具文件：取重置前的版本（集成分支上改过的、比各分支里的新）
  for f in "${TOOLING[@]}"; do
    if git cat-file -e "$OLD_HEAD:$f" 2>/dev/null; then git checkout -q "$OLD_HEAD" -- "$f"; fi
  done
  if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
    git commit -q -m "integrate: 集成工具（integrate.sh / run.sh / client.py）取自 $(git rev-parse --short "$OLD_HEAD")"
    say "✓ 集成工具文件已从 $(git rev-parse --short "$OLD_HEAD") 带回"
  fi
fi
say "完成：新合入 ${ok}，跳过 ${skip}；HEAD=$(git rev-parse --short HEAD)"
