#!/usr/bin/env bash
# worktree_sweep.sh — 本机 git worktree 巡检 / 清理（默认只报告；--apply 才会删，且先备份）
#
# 用法：
#   worktree_sweep.sh [--repo DIR] [--base REF] [--archive DIR] [--hours N] [--out FILE] [--resume] [--also 目录名,目录名] [--backup-only 目录名,目录名] [--only-also]   # 只报告，输出 TSV
#   worktree_sweep.sh --apply [同上]                                                          # 对「可安全清理」的 worktree 先备份再删
#
# 分类（输出列 class）：
#   MAIN    主检出（永不动）
#   PROTECT 受保护：名称在保护清单、.claude/worktrees 下、最近 N 小时有改动、有进程占用、merge/rebase 进行中
#   A       HEAD 已合并进 BASE 且没有真实未提交内容（只有 .xj-cursor 报告/模式噪声）→ --apply 备份后删除
#   B       HEAD 已合并进 BASE 但有真实未提交改动 → 只报告；--apply 仅当改动被证明为噪声时（等同 A）才删
#   C       HEAD 未合并且有真实未提交工作 → 只报告，永不自动删
#   D       HEAD 未合并但工作区干净（分支独有提交）→ 只报告，永不自动删（有可能是未合并的工作）
#
# 安全：不 rm -rf 带未提交内容的目录而不备份；备份 = diff.patch / untracked.tar / status.txt / HEAD.txt / xj-cursor.tar；
#       备份校验通过才 `git worktree remove`；删除用 `git worktree remove`（不带 --force 之前先确认备份），
#       本地分支只用 `git branch -d`（不用 -D），不碰任何远端分支，不强推。
set -u
# 巡检本身不能改动 worktree：git status 默认会顺手刷新 index（改 index mtime，污染“最近有改动”判断）
export GIT_OPTIONAL_LOCKS=0

REPO="${PAM_REPO:-$HOME/Documents/personal-ai-muse}"
BASE="${PAM_SWEEP_BASE:-gitee/release/0.3.9.3-next}"
ARCHIVE="${PAM_SWEEP_ARCHIVE:-$HOME/Documents/pam-archive/worktrees-$(date +%Y%m%d)}"
HOURS="${PAM_SWEEP_HOURS:-3}"
OUT=""
APPLY=0
RESUME=0
ONLY_ALSO=0      # 只盘点/处理 --also 指定的目录（人工复核后的精确清理）
BACKUP_ONLY=""   # 只备份(不删)指定目录名
ALSO=""   # 人工确认可删的 worktree 目录名（备份后删除，不要求分类为 A）
NOISE_RE='(^|/)(node_modules|__pycache__)(/|$)|\.tsbuildinfo$|\.DS_Store$|(^|/)\.xj-cursor(/|$)'
# 永远不动（正在运行的修复员/测试员；可用环境变量追加，空格分隔 glob，匹配目录名）
PROTECT_GLOBS="${PAM_SWEEP_PROTECT:-} pam-wt-next-merge pam-wt-config-table pam-wt-llm-mgr-1 pam-wt-runtime-1 pam-wt-cards-a pam-wt-cards-b pam-wt-backlog pam-wt-release-daheng pam-wt-fix-macweb-f46 pam-wt-fix-recon-* pam-wt-task-manager"

while [ $# -gt 0 ]; do
  case "$1" in
    --repo) REPO="$2"; shift 2;;
    --base) BASE="$2"; shift 2;;
    --archive) ARCHIVE="$2"; shift 2;;
    --hours) HOURS="$2"; shift 2;;
    --out) OUT="$2"; shift 2;;
    --apply) APPLY=1; shift;;
    --resume) RESUME=1; shift;;
    --backup-only) BACKUP_ONLY="$BACKUP_ONLY $(echo "$2" | tr ',' ' ')"; shift 2;;
    --only-also) ONLY_ALSO=1; shift;;
    --also) ALSO="$ALSO $(echo "$2" | tr ',' ' ')"; shift 2;;
    -h|--help) sed -n '2,22p' "$0"; exit 0;;
    *) echo "unknown arg: $1" >&2; exit 2;;
  esac
done

case "$OUT" in ""|/*) ;; *) OUT="$PWD/$OUT";; esac   # 相对路径按调用时的目录算（下面会 cd 到仓库）
case "$ARCHIVE" in /*) ;; *) ARCHIVE="$PWD/$ARCHIVE";; esac
cd "$REPO" || exit 1
git rev-parse --verify -q "$BASE" >/dev/null || { echo "base ref $BASE 不存在（先 git fetch gitee）" >&2; exit 1; }
MAIN_DIR="$(git rev-parse --show-toplevel)"

# 一次性取所有进程 cwd（比对每个目录跑 lsof +D 快得多）
CWD_LIST="$(mktemp)"; trap 'rm -f "$CWD_LIST"' EXIT
lsof -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | sort -u > "$CWD_LIST"

is_protected_name() {
  local n="$1" g
  for g in $PROTECT_GLOBS; do
    # shellcheck disable=SC2254
    case "$n" in $g) return 0;; esac
  done
  return 1
}

# 目录最近 N 小时有改动？（排除 .git / node_modules / build / .venv；另看该 worktree 的 gitdir 内 HEAD / logs/HEAD）
recent_change() {
  local dir="$1" gd="$2"
  [ -n "$(find "$dir" \( -name .git -o -name node_modules -o -name build -o -name .venv -o -name .gradle -o -name __pycache__ -o -name dist \) -prune -o -type f -mmin "-$((HOURS*60))" -print -quit 2>/dev/null)" ] && return 0
  # gitdir 内只看 HEAD / logs/HEAD（checkout、commit、merge 会动它们；index 会被只读的 git status 刷新，不用）
  [ -n "$(find "$gd" -maxdepth 1 -type f -name HEAD -mmin "-$((HOURS*60))" -print -quit 2>/dev/null)" ] && return 0
  [ -n "$(find "$gd/logs" -maxdepth 1 -type f -name HEAD -mmin "-$((HOURS*60))" -print -quit 2>/dev/null)" ] && return 0
  return 1
}

in_use() { # 有进程 cwd 在该目录内
  grep -qE "^$1(/|$)" "$CWD_LIST"
}

hdr="dir\tbranch\thead\tmerged\ttracked\tmode_only\tuntracked\txj_files\tlast_mod\tbusy\tinprogress\tclass\treason"
emit() { if [ -n "$OUT" ]; then printf '%b\n' "$1" >> "$OUT"; else printf '%b\n' "$1"; fi; }
if [ -n "$OUT" ] && [ "$RESUME" = 1 ] && [ -s "$OUT" ]; then :; else
  [ -n "$OUT" ] && : > "$OUT"
  emit "$hdr"
fi

ROWS="$(mktemp)"
git worktree list --porcelain | awk '/^worktree /{p=$2} /^branch /{b=$2} /^detached/{b="(detached)"} /^$/{if(p)print p"\t"b; p="";b=""} END{if(p)print p"\t"b}' > "$ROWS"

while IFS=$'\t' read -r dir br; do
  if [ "$RESUME" = 1 ] && [ -n "$OUT" ] && cut -f1 "$OUT" | grep -qxF "$dir"; then continue; fi
  if [ "$ONLY_ALSO" = 1 ]; then case " $ALSO " in *" $(basename "$dir") "*) ;; *) continue;; esac; fi
  [ -d "$dir" ] || { emit "$dir\t$br\t-\t-\t-\t-\t-\t-\t-\t-\t-\tMISSING\tprunable"; continue; }
  name="$(basename "$dir")"
  br="${br#refs/heads/}"
  head="$(git -C "$dir" rev-parse --short HEAD 2>/dev/null || echo '?')"
  gd="$(git -C "$dir" rev-parse --absolute-git-dir 2>/dev/null)"
  if git -C "$dir" merge-base --is-ancestor HEAD "$BASE" 2>/dev/null; then merged=1; else merged=0; fi
  # 跟踪文件改动（不含未跟踪）；mode_only = 把 fileMode 噪声去掉后实际内容无差异
  tracked="$(git -C "$dir" status --porcelain=v1 -uno 2>/dev/null | wc -l | tr -d ' ')"
  mode_only=0
  if [ "$tracked" -gt 0 ]; then
    real="$(git -C "$dir" -c core.fileMode=false -c core.autocrlf=false status --porcelain=v1 -uno 2>/dev/null | wc -l | tr -d ' ')"
    mode_only=$((tracked-real))
  fi
  # 未跟踪（不含 .xj-cursor）
  untracked="$(git -C "$dir" status --porcelain=v1 -unormal 2>/dev/null | grep '^??' | sed 's/^?? //' | grep -Evc "$NOISE_RE")"
  xj="$( [ -d "$dir/.xj-cursor" ] && find "$dir/.xj-cursor" -type f 2>/dev/null | wc -l | tr -d ' ' || echo 0)"
  lastmod="$(stat -f '%Sm' -t '%Y-%m-%d %H:%M' "$dir" 2>/dev/null)"
  busy=0; in_use "$dir" && busy=1
  inprog=""
  for f in MERGE_HEAD rebase-merge rebase-apply CHERRY_PICK_HEAD REVERT_HEAD BISECT_LOG; do [ -e "$gd/$f" ] && inprog="$inprog$f,"; done
  real_tracked=$((tracked-mode_only))
  # HEAD 已合并时，纯“文件被删”(工作区缺文件)能从 HEAD 原样取回，不算真实未提交工作
  if [ "$merged" = 1 ] && [ "$real_tracked" -gt 0 ]; then
    nondel="$(git -C "$dir" status --porcelain=v1 -uno 2>/dev/null | grep -vcE '^( D|D |DD)')"
    real_tracked=$nondel
  fi

  cls=""; reason=""
  if [ "$dir" = "$MAIN_DIR" ]; then cls=MAIN; reason="主检出"
  elif is_protected_name "$name"; then cls=PROTECT; reason="保护清单"
  elif case "$dir" in */.claude/worktrees/*) true;; *) false;; esac; then cls=PROTECT; reason="Claude Code 管理"
  elif [ "$busy" = 1 ]; then cls=PROTECT; reason="有进程占用"
  elif [ -n "$inprog" ]; then cls=PROTECT; reason="进行中:$inprog"
  elif recent_change "$dir" "$gd"; then cls=PROTECT; reason="${HOURS}h 内有改动"
  else
    if [ "$merged" = 1 ]; then
      if [ "$real_tracked" -eq 0 ] && [ "$untracked" -eq 0 ]; then cls=A; reason="已合并·仅报告/噪声"
      else cls=B; reason="已合并·有未提交改动"; fi
    else
      if [ "$real_tracked" -gt 0 ] || [ "$untracked" -gt 0 ]; then cls=C; reason="未合并·有未提交"
      else cls=D; reason="未合并·工作区干净"; fi
    fi
  fi
  emit "$dir\t${br:-?}\t$head\t$merged\t$tracked\t$mode_only\t$untracked\t$xj\t$lastmod\t$busy\t${inprog:--}\t$cls\t$reason"
done < "$ROWS"
rm -f "$ROWS"

[ "$APPLY" = 1 ] || [ -n "$BACKUP_ONLY" ] || exit 0
[ -n "$OUT" ] || { echo "--apply 需要 --out FILE（以便基于同一份快照执行）" >&2; exit 2; }

# ---------------- apply：仅处理 class=A（以及被证明纯噪声的 B 即 real_tracked==0 的情况已归 A） ----------------
backup_one() { # dir branch -> 0 ok
  local dir="$1" name dst
  name="$(basename "$dir")"; dst="$ARCHIVE/$name"
  mkdir -p "$dst" || return 1
  {
    echo "dir: $dir"; echo "branch: $(git -C "$dir" branch --show-current)"; date '+backup_at: %F %T'
    git -C "$dir" status --porcelain=v1 -unormal
  } > "$dst/status.txt"
  { git -C "$dir" rev-parse HEAD; git -C "$dir" log -1 --format='%H %an %ci %s'; } > "$dst/HEAD.txt"
  git -C "$dir" diff --binary HEAD > "$dst/diff.patch" 2>/dev/null
  # 合并/变基进行中的状态（备份后才允许删）
  local gd; gd="$(git -C "$dir" rev-parse --absolute-git-dir)"
  for f in MERGE_HEAD MERGE_MSG ORIG_HEAD; do [ -f "$gd/$f" ] && cp "$gd/$f" "$dst/gitdir-$f"; done
  git -C "$dir" ls-files -u > "$dst/unmerged-index.txt" 2>/dev/null
  [ -s "$dst/unmerged-index.txt" ] || rm -f "$dst/unmerged-index.txt"
  # 校验 diff.patch：有跟踪改动就必须非空
  if [ -n "$(git -C "$dir" status --porcelain=v1 -uno | head -1)" ] && [ ! -s "$dst/diff.patch" ]; then echo "diff.patch 为空但有跟踪改动: $name" >&2; return 1; fi
  # 未跟踪文件（含 .xj-cursor，不含被忽略的）
  # 未跟踪文件：排除 node_modules/tsbuildinfo 等可再生噪声，以及 >50MB 的单文件、.xj-cursor/tmp-* 里的整树拷贝（只记清单）
  git -C "$dir" ls-files --others --exclude-standard -z > "$dst/untracked.all0"
  : > "$dst/untracked.list0"; : > "$dst/skipped.txt"
  while IFS= read -r -d '' f; do
    if printf '%s' "$f" | grep -Eq '(^|/)(node_modules|__pycache__)/|\.tsbuildinfo$|\.DS_Store$|^\.xj-cursor/tmp-'; then echo "noise/tmp: $f" >> "$dst/skipped.txt"; continue; fi
    sz=$(stat -f %z "$dir/$f" 2>/dev/null || echo 0)
    if [ "$sz" -gt 52428800 ]; then echo "large($sz): $f" >> "$dst/skipped.txt"; echo "有 >50MB 的未跟踪文件，不自动备份，保留 worktree: $f" >&2; return 1; fi
    printf '%s\0' "$f" >> "$dst/untracked.list0"
  done < "$dst/untracked.all0"
  rm -f "$dst/untracked.all0"
  [ -s "$dst/skipped.txt" ] && sort "$dst/skipped.txt" | awk -F: '{print $1}' | sort | uniq -c > "$dst/skipped.summary.txt"
  if [ -s "$dst/untracked.list0" ]; then
    ( cd "$dir" && tar -cf "$dst/untracked.tar" --null -T "$dst/untracked.list0" 2>/dev/null ) || return 1
    tar -tf "$dst/untracked.tar" > "$dst/untracked.tar.list" 2>/dev/null || return 1
    # 校验：tar 中的文件数 == 未跟踪文件数
    local n_list n_tar
    n_list="$(tr -cd '\0' < "$dst/untracked.list0" | wc -c | tr -d ' ')"
    n_tar="$(grep -vc '/$' "$dst/untracked.tar.list")"
    [ "$n_list" = "$n_tar" ] || { echo "备份校验失败: $name list=$n_list tar=$n_tar" >&2; return 1; }
  fi
  rm -f "$dst/untracked.list0"
  git -C "$dir" status --porcelain=v1 -unormal | shasum | cut -d' ' -f1 > "$dst/.status.sha"
  [ -s "$dst/HEAD.txt" ] && [ -s "$dst/status.txt" ] || return 1
  return 0
}

if [ -n "$BACKUP_ONLY" ]; then
  for nm in $BACKUP_ONLY; do
    d="$(cut -f1 "$OUT" | awk -F/ -v n="$nm" '$NF==n{print; exit}')"
    [ -n "$d" ] || { echo "找不到 $nm"; continue; }
    if backup_one "$d"; then echo "BACKED-UP $nm -> $ARCHIVE/$nm"; else echo "BACKUP-FAIL $nm"; fi
  done
  [ "$APPLY" = 1 ] || exit 0
fi
total=0; ok=0; HELPER=""
while IFS=$'\t' read -r dir br head merged tracked mode_only untracked xj lastmod busy inprog cls reason; do
  nm="$(basename "$dir")"
  case " $ALSO " in *" $nm "*) cls=A;; esac
  [ "$cls" = A ] || continue
  # 保护类永不被 --also 覆盖
  case "$reason" in 保护清单*|"Claude Code 管理"|有进程占用*) continue;; esac
  total=$((total+1))
  # 二次确认（快照后状态可能变化）
  if in_use "$dir" || recent_change "$dir" "$(git -C "$dir" rev-parse --absolute-git-dir)"; then echo "SKIP(忙) $dir"; continue; fi
  if ! backup_one "$dir"; then echo "SKIP(备份失败) $dir"; continue; fi
  # 重新核对：备份期间工作区状态没变（否则备份可能不完整）
  if [ "$(git -C "$dir" status --porcelain=v1 -unormal | shasum | cut -d' ' -f1)" != "$(cat "$ARCHIVE/$nm/.status.sha")" ]; then echo "SKIP(备份期间状态变化) $dir"; continue; fi
  # 删除：工作区只有备份过的 .xj-cursor / 噪声 → 才允许 --force（普通 remove 会因未跟踪文件拒绝）
  if git worktree remove --force "$dir" 2>/dev/null; then
    echo "REMOVED $dir"
    ok=$((ok+1))
    # 本地分支：仅 -d（未合并会自动拒绝）；不碰远端
    if [ -n "$br" ] && [ "$br" != "(detached)" ] && [ "$br" != "?" ]; then
      # git branch -d 以“当前检出的 HEAD”判断是否已合并；用一个临时的、检出在 BASE 的 worktree 来跑，这样“已合并进发布线”才被认可
      if [ -z "${HELPER:-}" ]; then HELPER="$(mktemp -d)/sweep-helper"; git worktree add -q --detach "$HELPER" "$BASE" >/dev/null 2>&1 || HELPER="-"; fi
      if [ "$HELPER" != "-" ] && git -C "$HELPER" branch -d "$br" >/dev/null 2>&1; then echo "  branch -d ${br}"; else echo "  branch 保留 ${br}（-d 拒绝=未合并进发布线，或其它 worktree 正在用）"; fi
    fi
  else
    echo "FAIL remove $dir"
  fi
done < <(tail -n +2 "$OUT")
[ -n "${HELPER:-}" ] && [ "$HELPER" != "-" ] && git worktree remove --force "$HELPER" >/dev/null 2>&1
echo "apply 完成：候选 ${total}，已删 ${ok}；备份目录 ${ARCHIVE}"
