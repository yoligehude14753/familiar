#!/usr/bin/env bash
# 品牌改名（Puse → Familiar）的回滚入口。默认只打印计划，加 --apply 才动手。
#
# 用法：
#   bash ops/rename_rollback.sh                # 看计划（不改任何东西）
#   bash ops/rename_rollback.sh --git --apply  # 代码回滚到 pre-rename
#   bash ops/rename_rollback.sh --servers --apply
#   bash ops/rename_rollback.sh --dns --apply
#   bash ops/rename_rollback.sh --all --apply
#
# 回滚不是"备份所有文件"，而是四层各自回到改名前的状态：
#   1) git：tag pre-rename（= 改名前的最后一个提交 eba9524）。分支 chore/rename-familiar 保留不删。
#   2) daheng：~/rename-backup-<时间>/ 里的旧单元与文件；旧单元文件当时没有删，disable 即可。
#   3) 阿里云：/root/rename-backup-<时间>/。
#   4) Cloudflare：DNS 记录 familiar.yoliyoli.uk 与 puse.yoliyoli.uk 的 301 worker。
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
REPO="$PWD"
APPLY=0
DO_GIT=0; DO_SRV=0; DO_DNS=0
for a in "$@"; do
  case "$a" in
    --apply) APPLY=1 ;;
    --git) DO_GIT=1 ;;
    --servers) DO_SRV=1 ;;
    --dns) DO_DNS=1 ;;
    --all) DO_GIT=1; DO_SRV=1; DO_DNS=1 ;;
    *) echo "未知参数 $a" >&2; exit 2 ;;
  esac
done
[ "$DO_GIT$DO_SRV$DO_DNS" = "000" ] && { DO_GIT=1; DO_SRV=1; DO_DNS=1; }

run() { if [ "$APPLY" = 1 ]; then echo "+ $*"; "$@"; else echo "  $*"; fi; }
say() { echo; echo "== $*"; }

if [ "$DO_GIT" = 1 ]; then
  say "git：回到 tag pre-rename"
  echo "  当前：$(git -C "$REPO" log --oneline -1)"
  echo "  基线：$(git -C "$REPO" log --oneline -1 pre-rename)"
  echo "  做法：另开分支回滚，不动 chore/rename-familiar（留作复查）"
  run git -C "$REPO" switch -c rollback/pre-rename pre-rename
  echo "  想整支丢弃改名提交：git branch -f main pre-rename"
fi

if [ "$DO_SRV" = 1 ]; then
  say "daheng：恢复 puse-* 单元与目录"
  run ssh -o BatchMode=yes ai@192.168.199.118 'bash -s' <<'EOS'
set -u
BK=$(ls -d ~/rename-backup-* 2>/dev/null | tail -1)
echo "backup: $BK"
systemctl --user stop 'familiar-*.timer' 'familiar-*.service' 2>/dev/null
for f in "$BK"/puse-*.service "$BK"/puse-*.timer; do [ -e "$f" ] && cp -a "$f" ~/.config/systemd/user/; done
[ -d ~/.local/share/familiar ] && [ ! -d ~/.local/share/puse ] && mv ~/.local/share/familiar ~/.local/share/puse
[ -e ~/.cloudflared/familiar-heyi.yml ] && [ ! -e ~/.cloudflared/puse-heyi.yml ] && cp -a ~/.cloudflared/familiar-heyi.yml ~/.cloudflared/puse-heyi.yml && sed -i 's/hostname: familiar.yoliyoli.uk/hostname: puse.yoliyoli.uk/' ~/.cloudflared/puse-heyi.yml
for f in ~/.ssh/familiar_*; do [ -e "$f" ] && [ ! -e "${f/familiar_/puse_}" ] && cp -a "$f" "${f/familiar_/puse_}"; done
systemctl --user daemon-reload
for f in ~/.config/systemd/user/puse-*.timer; do systemctl --user enable --now "$(basename "$f")" >/dev/null 2>&1; done
for s in puse-cn1 puse-edge1 puse-egress puse-tunnel; do systemctl --user enable --now "$s.service" >/dev/null 2>&1; done
systemctl --user list-units 'puse-*' --no-legend --plain | awk '{print $1,$3}'
EOS

  say "阿里云：恢复 puse-dl 单元与目录"
  run ssh -o BatchMode=yes root@59.110.42.197 'bash -s' <<'EOS'
set -u
BK=$(ls -d /root/rename-backup-* 2>/dev/null | tail -1); echo "backup: $BK"
systemctl stop 'familiar-*.service' 'familiar-*.timer' 'familiar-*.socket' 2>/dev/null
for d in /etc/familiar-dl /var/lib/familiar-dl /var/cache/familiar-dl /var/log/familiar-dl; do
  [ -e "$d" ] && [ ! -e "${d/familiar-/puse-}" ] && mv "$d" "${d/familiar-/puse-}"
done
[ -e /etc/default/familiar-cn-limit ] && [ ! -e /etc/default/puse-cn-limit ] && cp -a /etc/default/familiar-cn-limit /etc/default/puse-cn-limit
for f in /usr/local/sbin/familiar-*; do [ -e "$f" ] && [ ! -e "${f/familiar-/puse-}" ] && cp -a "$f" "${f/familiar-/puse-}"; done
for f in "$BK"/puse-*.service "$BK"/puse-*.timer "$BK"/puse-*.socket; do [ -e "$f" ] && cp -a "$f" /etc/systemd/system/; done
systemctl daemon-reload
for f in /etc/systemd/system/puse-*.service /etc/systemd/system/puse-*.timer /etc/systemd/system/puse-*.socket; do
  [ -e "$f" ] && systemctl enable --now "$(basename "$f")" >/dev/null 2>&1
done
systemctl list-units 'puse-*' --no-legend --plain | awk '{print $1,$3}'
EOS
fi

if [ "$DO_DNS" = 1 ]; then
  say "Cloudflare：撤掉 familiar 主机名与 301"
  echo "  1) 删除 DNS 记录 familiar.yoliyoli.uk（脚本不自动删，避免误删；在控制台或 API 删）"
  echo "  2) puse.yoliyoli.uk 的 301 worker 要撤，就在 puse-site 上重新部署旧站："
  echo "     cd site && CLOUDFLARE_API_TOKEN=... npx wrangler@4 deploy   # 但仓库里的 wrangler 已指向 familiar-site"
  echo "  3) 更简单：把 puse.yoliyoli.uk 的路由改回原 worker（控制台 Workers → 路由）"
fi

echo
echo "回滚完成度取决于执行了哪几段；git 与服务器两段可独立回滚，DNS 段建议最后做。"
