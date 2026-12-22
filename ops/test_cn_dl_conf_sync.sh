#!/usr/bin/env bash
# 干什么：守住「仓库生成的国内下载口 nginx 配置 = 线上实际在跑的配置」，免得有人 --apply 把线上改动覆盖掉（11-20 国内镜像 503 复盘）。
#         线上快照 ops/testdata/familiar-dl-nginx.live-20261120.conf（取自 59.110.42.197:/etc/familiar-dl/nginx.conf，不含密钥，证书只写路径）。
#         改了 public_cn_dl.sh 的配置模板而线上要变，就同时更新快照（并先对线上做备份再 --apply）。
# 怎么跑：bash ops/test_cn_dl_conf_sync.sh（不连云主机）
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
out="$(HA_CN_HOST=203.0.113.1 HA_CN_KEY=/dev/null HA_CN_PORT=28810 HA_CN_DL_DOMAIN=dl.example.com bash "$HERE/public_cn_dl.sh" --render-conf 2>&1)" || { echo "FAIL --render-conf 退出非 0：$out"; exit 1; }
if diff -u "$HERE/testdata/familiar-dl-nginx.live-20261120.conf" <(printf '%s\n' "$out"); then echo "ok   生成的 nginx 配置与线上快照一致"; else echo "FAIL 生成的配置与线上快照不一致（见上 diff）"; exit 1; fi
grep -q "root /var/lib/familiar-dl/static" <<<"$out" && grep -q "ssl_preread on" <<<"$out" && grep -q "real_ip_header proxy_protocol" <<<"$out" && echo "ok   含 static 优先、stream 分流、proxy_protocol" || { echo "FAIL 缺 static/stream/proxy_protocol"; exit 1; }
grep -q "Retry-After" <<<"$out" && ! grep -qE "limit_conn dl_(ip|all) [0-9]{1,2};" <<<"$out" && echo "ok   超限带 Retry-After；并发阀不再是个位数/两位数（NAT 友好）" || { echo "FAIL 并发阀太小或缺 Retry-After"; exit 1; }
bash -n "$HERE/cn_mirror_push.sh" && echo "ok   cn_mirror_push.sh 语法" || exit 1
echo "全部通过"
