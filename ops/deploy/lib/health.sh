#!/usr/bin/env bash
# 唯一健康探针的调用点：远端 GET <CORE_HEALTH_PATH>（默认 /v1/health），再由 ops/deploy/health_probe.py 校验。
# 不设第二个端点、不回落 /health、不 `||` 兜底：探针不过就是部署失败（失败原因原样打出来）。
# 轮询只为等服务起来（重启后进程要时间），不改判据；每次轮询都是同一个端点、同一个校验。
# 用法：probe_health HOST PORT PATH EXPECT_SHA [TRIES] [INTERVAL]

probe_health() { # probe_health HOST PORT PATH EXPECT_SHA [TRIES] [INTERVAL]
  local host="$1" port="$2" path="$3" sha="$4" tries="${5:-30}" interval="${6:-2}"
  local i out tmp err=""
  command -v python3 >/dev/null 2>&1 || die "本机没有 python3：健康回执校验要它（ops/deploy/health_probe.py）"
  tmp="$(mktemp "${TMPDIR:-/tmp}/familiar-deploy-health.XXXXXX")"
  for i in $(seq 1 "$tries"); do
    if ssh_run "$host" "curl -fsS -m 5 --noproxy '*' 'http://127.0.0.1:${port}${path}'" >"$tmp" 2>/dev/null; then
      if out="$(python3 "$DEPLOY_ROOT/health_probe.py" --expect-sha "$sha" --file "$tmp" 2>&1)"; then
        rm -f "$tmp"
        log "== 健康探针通过：${out}"
        return 0
      fi
      err="$out"
    else
      err="取不到 http://127.0.0.1:${port}${path}（服务未起 / 端口未监听 / 网关 5xx）"
    fi
    [ "$i" -lt "$tries" ] || break
    sleep "$interval"
  done
  rm -f "$tmp"
  warn "健康探针失败（${tries} 次 × ${interval}s）：${err}"
  return 1
}
