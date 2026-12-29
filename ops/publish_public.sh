#!/usr/bin/env bash
# 干什么：发布 Familiar 公开版：构建不带任何服务器入口的安装包（Mac zh/en `--public`、Android cn/global `-PpamPublic=true`，两端都忽略 PAM_BOOTSTRAP），签名与装包校验，
#         用 ops/publish_dist.py 分发到 R2（内容寻址 443 直链）+ 魔搭（国内直链）+ 可选 GitHub Releases，
#         写 site/public/_site/dl.json（**只装离线首装包**：cn_url 魔搭 / url R2 / github_url / sha256 / size / version，
#         轻量 OTA 包走 /v1/app/manifest，绝不混进 dl.json），再把下载页 /download 和口令页 /s 发到 Cloudflare（Worker familiar-site）。
# 怎么跑：ops/publish_public.sh                 只构建 + 校验 + 写 dl.json，打印将要上传的内容
#         ops/publish_public.sh --apply         分发首装包（ops/publish_dist.py --apply）+ 部署站点
#         ops/publish_public.sh --site-only     不构建不上传，只部署站点：发版流程（ops/release_ota.sh --apply、release_now.sh）部署完 Core 后自动调它，
#                                              先按本轮 build/dist/dist-manifest.json（ops/publish_dist.py 落的离线首装包清单）把 dl.json 改成最新首装包（ready=true），
#                                              过种子闸门（见 seed_gate），再部署；改了页面文案时也用它。没有 dist-manifest 就保留现有 dl.json 并告警（不拿轻 OTA 包顶替）。
#         ops/publish_public.sh --dl-only       只按 build/dist/dist-manifest.json 重写 site/public/_site/dl.json（不构建、不部署）；仓库里那份是上一次发布时的快照
#         ops/publish_public.sh --check-site    只核对：下载线上 /download、/s 现在给出的每个包（dl.json + /v1/app/manifest），查里面有没有服务器入口，有或查不成就非零退出。
#         PAM_PUBLIC_READY=1 让下载页显示下载按钮（默认 0 = 「即将开放」：公开包首次打开的分流页（user journey 2.1–2.3）合入前别打开）。
#         地址真源是 ops/mirror_probe.py（R2_BASE / MS_REPO / GH_REPO），这里不拼地址；PAM_PUBLISH_GITHUB=1 时 --apply 顺带传 GitHub Releases。
# 需要：同 ops/release_ota.sh（JDK 17、Android SDK、Gradle 的 PAM_RELEASE_* 签名变量、钥匙串里的 Developer ID 证书）。
#   分发用 ops/publish_dist.py：R2 凭据读 R2_ENDPOINT/R2_ACCESS_KEY_ID/R2_SECRET_ACCESS_KEY/R2_BUCKET，魔搭 token 读 ops/secrets/modelscope.env。
#   站点部署用 wrangler：CLOUDFLARE_API_TOKEN 没设就读 ops/secrets/cf_api_token（worktree 里没有时回退主工作区那份），launchd 下的发版也能跑。
#   该 token 没有 zone「Workers 路由」权限：wrangler 上传完会在改路由那步报 "No access to the specified resource" 退出非零，路由本来就在、不用改，
#   所以这里不看 wrangler 的退出码，改为核对线上 /_site/site.js 的 SHA256 和本地一致才算部署成功。
# 幂等：R2 内容寻址路径（/v1/app/i/<sha16>/<file>）已就位就跳过，重跑同一版本不重复上传。
# 回滚站点也用本脚本 --site-only，保留 /site 路由；PAM_OFFICIAL_SITE_DIR 可指定独立官网目录（含 index.html 和全部资源）。
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
MODE="print"
for a in "$@"; do case "$a" in --apply) MODE="apply" ;; --site-only) MODE="site" ;; --dl-only) MODE="dl-only" ;; --check-site) MODE="check-site" ;; *) echo "未知参数 $a" >&2; exit 2 ;; esac; done
# 地址与口令只从构建配置文件取（ops/secrets/familiar.env，不入库；没写的用配置表默认值，见 ops/lib/build_env.sh、docs/config-table.md），不读环境变量
# shellcheck source=lib/build_env.sh
source "${REPO}/ops/lib/build_env.sh"
SITE_URL_CFG="$(familiar_build_get PAM_SITE_URL)"
SITE_BASE="${SITE_URL_CFG%/}"
READY="${PAM_PUBLIC_READY:-0}"
SITE="${REPO}/site"
DLJSON="${SITE}/public/_site/dl.json"
OUT="${REPO}/build/public"
DIST_MANIFEST="${PAM_DIST_MANIFEST:-${REPO}/build/dist/dist-manifest.json}"
# 种子闸门（bootstrap_seed.sh --absent）按组配置的公网入口查；worktree 里没有 ops/secrets 时用主工作区那份
if [[ -z "${PAM_HA_GROUP:-}" && ! -f "${REPO}/ops/secrets/ha_group.env" && -f "${HOME}/Documents/personal-ai-muse/ops/secrets/ha_group.env" ]]; then
  export PAM_HA_GROUP="${HOME}/Documents/personal-ai-muse/ops/secrets/ha_group.env"
fi

# 把 dl.json 改成最新**离线首装包**（ready=true）。数据只从 ops/publish_dist.py 落的 dist-manifest.json 取：
# 那里的每一条都带 cn_url(魔搭 API 直链) / url(R2 443 直链) / github_url / sha256 / size / version。
# 轻量 OTA 包（/v1/app/manifest 那一路）绝不写进 dl.json——下载页的首装按钮和客户端的日常 OTA 是两层东西，
# 混在一起会让用户从下载页拿到一个没有运行时种子的轻包（首启就得联网，国内直接卡死）。
refresh_dl_json() {
  [[ -s "${DIST_MANIFEST}" ]] || {
    echo "警告：没有 ${DIST_MANIFEST}（离线首装包清单，由 ops/publish_dist.py --manifest-out 落盘），dl.json 保持原样；先跑 ops/publish_dist.py --apply" >&2
    return 0
  }
  python3 - "${DIST_MANIFEST}" "${DLJSON}" "${DIST_MANIFEST%.json}" <<'EOF'
import json, sys, time
doc = json.load(open(sys.argv[1], encoding="utf-8"))
assets, ver, build = doc.get("assets", {}), str(doc.get("version", "")).split("+")[0], int(doc.get("build") or 0)
def ent(k):
    e = assets.get(k)
    if not e or e.get("role") not in ("seed", "both"):
        return None
    return {"file": e["file"], "url": e["url"], "cn_url": e["cn_url"], "github_url": e["github_url"],
            "sha256": e["sha256"], "size": e["size"], "version": ver, "build": build}
d = {"ready": True, "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "version": ver,
     "mac": {"zh": ent("macos-zh"), "en": ent("macos-en")},
     "android": {"cn": ent("android-cn"), "global": ent("android-global")},
     "windows": {"zh": ent("windows-zh"), "en": ent("windows-en")},
     "linux": {"deb": ent("linux-deb"), "appimage": ent("linux-appimage")}}
open(sys.argv[2], "w", encoding="utf-8").write(json.dumps(d, ensure_ascii=False, indent=1) + "\n")
slots = [(p, c) for p in ("mac", "android", "windows", "linux") for c in d[p]]
print(f"# dl.json ← {sys.argv[1]}：{ver}+{build}（离线首装包）" +
      "".join(f"  {p}/{c} {'有' if d[p][c] else '无'}" for p, c in slots) + "  ready=true")
EOF
}

deploy_site() (
  local want got i
  echo "# 部署站点 familiar-site（整个主机名：/site/、/download、/s、/hosting、/_site/*，Core 路径转源站，其余 404）"
  if [[ -z "${CLOUDFLARE_API_TOKEN:-}" ]]; then
    local tok; for tok in "${REPO}/ops/secrets/cf_api_token" "${HOME}/Documents/personal-ai-muse/ops/secrets/cf_api_token"; do
      [[ -s "${tok}" ]] && { CLOUDFLARE_API_TOKEN="$(tr -d '[:space:]' < "${tok}")"; export CLOUDFLARE_API_TOKEN; break; }
    done
    [[ -n "${CLOUDFLARE_API_TOKEN:-}" ]] || { echo "缺 CLOUDFLARE_API_TOKEN，也没有 ops/secrets/cf_api_token：站点没部署" >&2; return 1; }
  fi
  # 灵感库站点（docs/design/inspiration-site-deploy.md）：站点是整体替换式发布，每次部署都要把灵感目录（生成物，不入库）放回 site/public/v1/app/inspiration/，
  # 否则这次部署会把线上已有的抹掉。site/inspiration-site.enabled 存在或 PAM_INSPIRATION_SITE=1 时生成（=0 强制不放）；生成失败就不部署（部署了反而抹掉线上的）。
  if [[ "${PAM_INSPIRATION_SITE:-}" == 1 || ( "${PAM_INSPIRATION_SITE:-}" != 0 && -f "${SITE}/inspiration-site.enabled" ) ]]; then
    "${REPO}/ops/inspiration_site.sh" build || { echo "灵感站点目录生成失败：不部署站点（部署会把线上的灵感目录抹掉）。PAM_INSPIRATION_SITE=0 可跳过（线上的灵感目录会被抹掉）" >&2; return 1; }
  fi
  want="$(shasum -a 256 "${SITE}/public/_site/site.js" | awk '{print $1}')"
  # 外部官网只放进本次发布副本，整目录替换，避免回滚时混入旧文件或改写工作树。
  local assets=() site_root="${SITE}/public"
  if [[ -n "${PAM_OFFICIAL_SITE_DIR:-}" || "${SITE_BASE}" != "https://familiar.yoliyoli.uk" ]]; then
    local rendered; rendered="$(mktemp -d "${TMPDIR:-/tmp}/familiar-site.XXXXXX")" || return 1
    trap 'rm -rf "${rendered}"' EXIT
    if [[ -n "${PAM_OFFICIAL_SITE_DIR:-}" ]]; then
      cp -R "${site_root}" "${rendered}/src" || return 1
      site_root="${rendered}/src"
      if [[ -e "${site_root}/site" || -L "${site_root}/site" ]]; then
        mv "${site_root}/site" "${rendered}/old-site" || return 1
      fi
      cp -R "${PAM_OFFICIAL_SITE_DIR}/." "${site_root}/site" || return 1
    fi
    if [[ "${SITE_BASE}" != "https://familiar.yoliyoli.uk" ]]; then
      python3 "${SITE}/render_site.py" --src "${site_root}" --out "${rendered}/public" || return 1
      site_root="${rendered}/public"
    fi
    assets=(--assets "${site_root}")
  fi
  # Worker 整包替换静态资源。即使回滚版本里整个 site/ 目录都缺失，也必须检查最终上传目录。
  [[ -f "${site_root}/site/index.html" && -s "${site_root}/site/index.html" ]] || {
    echo "缺少非空的官网首页：不部署站点，以免抹掉 /site/。请补齐 site/public/site/ 或设置 PAM_OFFICIAL_SITE_DIR。" >&2; return 1; }
  # 口令页 /s 的闸门（ops/ci/check_site_codes_ref.py）：s.html 引的 /_site/codes.generated.js 必须在这次要发的这份目录里、
  # 而且真是生成物。缺了页面不会报错，只会把所有口令都说成「这个链接里没有口令」——用户以为口令失效，其实谁都没坏。
  python3 "${REPO}/ops/ci/check_site_codes_ref.py" --site "${site_root}" || {
    echo "✗ 口令页 /s 拿不到认口令的脚本：不部署站点（先跑 ops/ci/gen_codes.py 再重发）" >&2; return 1; }
  (cd "${SITE}" && npx --yes wrangler@4 deploy ${assets[@]+"${assets[@]}"}) || echo "# wrangler 退出非零（多半是没权限改路由；路由已在），下面按线上 site.js 核对" >&2
  # 国内到 Cloudflare 一次连接常要 3～17 s（见 ops/smoke_entries.py 头注释），单次给 40 s、最多 12 次
  for i in $(seq 12); do
    got="$(curl -fsS -m 40 "${SITE_BASE}/_site/site.js?v=${want:0:12}-${i}" 2>/dev/null | shasum -a 256 | awk '{print $1}')"
    if [[ "${got}" == "${want}" ]]; then
      echo "站点已上线（site.js ${want:0:12} 一致）：${SITE_BASE}/download"
      # 整个主机名要进 Worker（wrangler.jsonc 的 <主机>/* 路由）：随便一条不存在的路径应回站点的 404 页，回 200 说明还落在网页版的 SPA 回退上
      local code; code="$(curl -sS -o /dev/null -w '%{http_code}' -m 40 "${SITE_BASE}/__route-probe-${i}" 2>/dev/null || true)"
      [[ "${code}" == 404 ]] || echo "⚠ ${SITE_BASE}/__route-probe 回 ${code}（应为 404）：Worker 路由没切到整个主机名，用有「Workers 路由」权限的 token 重跑 wrangler deploy 或在面板里改路由" >&2
      return 0
    fi
    sleep 3
  done
  echo "站点部署后线上 /_site/site.js（${got:0:12}）仍不是本地的 ${want:0:12}，稍后再探或重跑 --site-only" >&2; return 1
)
# 种子闸门：dl.json 里给出去的每个包都不许带服务器入口（ops/bootstrap_seed.sh --absent）。分享页、下载页、给 AI 的安装说明给出的包会被转给任何人。
# 包按文件名 + sha256 先在本机找（本轮 OTA 目录、build/public、PAM_SEED_GATE_DIRS），找不到时 PAM_SITE_SEED_FETCH=1 或 --check-site 才从公网下载来查。
# PAM_SITE_SEED_GATE：block（默认，发版包已不写入口）查出入口就不部署站点、非零退出；不在本机又没下载的包只告警（部署主机上打的包由 release_ota 的 remote_check 核过）。
#   warn：查出入口也只告警照常部署（应急用）。
seed_gate() {  # seed_gate <warn|block> <是否允许下载 0|1>
  local mode="$1" fetch="$2" tmp list
  tmp="$(mktemp -d)"; list="${tmp}/files"
  python3 - "${DLJSON}" "${tmp}" "${fetch}" "$(dirname "${DIST_MANIFEST}")" "${OUT}" ${PAM_SEED_GATE_DIRS:-} > "${list}" <<'EOF' || { rm -rf "${tmp}"; return 2; }
import hashlib, json, os, subprocess, sys
dl, tmp, fetch, dirs = json.load(open(sys.argv[1], encoding="utf-8")), sys.argv[2], sys.argv[3] == "1", sys.argv[4:]
def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()
seen = set()
for plat in ("mac", "android", "windows", "linux"):
    for ch, e in (dl.get(plat) or {}).items():
        if not e or not e.get("url"):
            continue
        name = e.get("file") or e["url"].rsplit("/", 1)[-1]
        if (name, e.get("sha256")) in seen:
            continue
        seen.add((name, e.get("sha256")))
        hit = next((os.path.join(d, name) for d in dirs if os.path.isfile(os.path.join(d, name)) and sha(os.path.join(d, name)) == e.get("sha256")), None)
        if not hit and fetch:
            p = os.path.join(tmp, name)
            for _ in range(3):
                if subprocess.run(["curl", "-fsSL", "-m", "900", "-o", p, e.get("cn_url") or e["url"]]).returncode == 0 and sha(p) == e.get("sha256"):
                    hit = p
                    break
        print(hit or f"MISSING {plat}/{ch} {name}")
EOF
  local files=() missing=() rc=0 l
  while IFS= read -r l; do [[ "${l}" == MISSING* ]] && missing+=("${l#MISSING }") || files+=("${l}"); done < "${list}"
  [[ ${#files[@]} -eq 0 ]] || "${REPO}/ops/bootstrap_seed.sh" --absent "${files[@]}" || rc=$?
  rm -rf "${tmp}"
  [[ ${#missing[@]} -eq 0 ]] || { echo "# 种子闸门没查到（不在本机）：${missing[*]}" >&2; [[ ${rc} -ne 0 ]] || rc=3; }
  [[ ${rc} -eq 0 ]] && { echo "# 种子闸门：dl.json 里的包都不带服务器入口"; return 0; }
  if [[ "${mode}" == block && ( ${rc} -ne 3 || "${fetch}" == 1 ) ]]; then echo "✗ 种子闸门没过：给出去的包里有服务器入口或没查成（--site-only 时不部署站点）" >&2; return 2; fi
  [[ ${rc} -eq 3 ]] || echo "警告：种子闸门查出 dl.json 里的包带服务器入口（PAM_SITE_SEED_GATE=warn，照常部署）：朋友从分享页 / 下载页装上会先连这台服务器" >&2
  [[ ${rc} -ne 3 ]] || echo "警告：上面这些包不在本机、没查（PAM_SITE_SEED_FETCH=1 会从公网下载来查），照常部署" >&2
  return 0
}

case "${MODE}" in
  dl-only)  # 只按 build/dist/dist-manifest.json 重写 dl.json（不构建、不检查种子、不部署）：仓库里那份是上一次发布时的快照，会过期
    refresh_dl_json; exit 0 ;;
  site) refresh_dl_json; seed_gate "${PAM_SITE_SEED_GATE:-block}" "${PAM_SITE_SEED_FETCH:-0}" || exit 2; deploy_site; exit $? ;;
  check-site)  # 线上 /download、/s 现在实际给出的包：dl.json（离线首装包）加上 site.js 另外读的 /v1/app/manifest（轻量 OTA）
    live="$(mktemp)"; trap 'rm -f "${live}"' EXIT
    python3 - "${SITE_BASE}" > "${live}" <<'EOF' || { echo "读不到线上 dl.json / manifest" >&2; exit 2; }
import json, subprocess, sys
base = sys.argv[1]
def get(path):
    for _ in range(3):
        r = subprocess.run(["curl", "-fsS", "-m", "60", base + path], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return json.loads(r.stdout)
    return None
dl = get("/_site/dl.json") or sys.exit(1)
for plat, mplat, chans in (("mac", "macos", ("zh", "en")), ("android", "android", ("cn", "global")),
                           ("windows", "windows", ("zh", "en")), ("linux", "linux", ("deb", "appimage"))):
    for ch in chans:
        m = get(f"/v1/app/manifest?platform={mplat}&channel={ch}")
        if m and m.get("url"):
            dl.setdefault(plat, {})[f"{ch}-manifest"] = {"url": base + m["url"] if m["url"].startswith("/") else m["url"], "sha256": m.get("sha256")}
print(json.dumps(dl))
EOF
    DLJSON="${live}"; seed_gate block 1; exit $? ;;
esac

VERSION="${PAM_DISPLAY_VERSION:-$(tr -d '[:space:]' < "${REPO}/VERSION")}"
PAM_BUILD="${PAM_BUILD:-$(( ($(git -C "${REPO}" log -1 --format=%ct) - 1767225600) / 60 ))}"; [[ "${PAM_BUILD}" -gt 0 ]] || PAM_BUILD=1
NOTES="${PAM_OTA_NOTES:-$(git -C "${REPO}" log -1 --format=%s 2>/dev/null || true)}"
export PAM_DISPLAY_VERSION="${VERSION}" PAM_RELEASE_NOTES="${NOTES}"
export JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@17}"
[[ -f "${REPO}/android/local.properties" ]] || { echo "缺 android/local.properties（sdk.dir）" >&2; exit 2; }
SDK="$(sed -n 's/^sdk\.dir=//p' "${REPO}/android/local.properties")"
[[ -n "${SDK}" ]] || { echo "android/local.properties 缺 sdk.dir" >&2; exit 2; }
APK_BUILD_TOOLS="${APK_BUILD_TOOLS:-$(ls -d "${SDK}"/build-tools/*/apksigner | sort -V | tail -1)}"
export APK_BUILD_TOOLS="${APK_BUILD_TOOLS%/apksigner}"
unset PAM_SIGN_IDENTITY  # macOS 用 build_app.sh 头部的默认 Developer ID；没有证书就停（见下）

echo "# 公开包 ${VERSION}+${PAM_BUILD}"
GRADLE_SLOT="${HOME}/Documents/pam-muse-ref/tools/gradle_slot.sh"
(cd "${REPO}/android" && if [[ -x "${GRADLE_SLOT}" ]]; then "${GRADLE_SLOT}" -q -PpamBuild="${PAM_BUILD}" -PpamPublic=true -PpamDisplayVersion="${VERSION}" -PpamNotes="${NOTES}" assembleCnRelease assembleGlobalRelease
  else ./gradlew -q -PpamBuild="${PAM_BUILD}" -PpamPublic=true -PpamDisplayVersion="${VERSION}" -PpamNotes="${NOTES}" assembleCnRelease assembleGlobalRelease; fi)
PAM_BUILD="${PAM_BUILD}" "${REPO}/macos/scripts/build_app.sh" --locale zh --public
PAM_BUILD="${PAM_BUILD}" "${REPO}/macos/scripts/build_app.sh" --locale en --public

# APK 在复制到公开目录后由 apk_check 对照仓库固定指纹验签。先核对 .app 的签名和 PamBootstrap。
for app in "Familiar.app" "Familiar Global.app"; do
  dr="$(codesign -dr - "${REPO}/macos/build/open/${app}" 2>/dev/null | sed -n 's/^designated => //p')"
  [[ -n "${dr}" && "${dr}" != *cdhash* ]] || { echo "${app} 不是证书签名（DR: ${dr:-无}），公开包不发 ad-hoc；检查钥匙串里的 Developer ID 证书" >&2; exit 2; }
  n="$(plutil -extract PamBootstrap json -o - "${REPO}/macos/build/open/${app}/Contents/Info.plist")"
  [[ "${n}" == "[]" ]] || { echo "${app} 的 PamBootstrap 不为空：${n}" >&2; exit 2; }
done

rm -rf "${OUT}" && mkdir -p "${OUT}"
cp "${REPO}/android/app/build/outputs/apk/cn/release/app-cn-release.apk" "${OUT}/familiar-android.apk"
cp "${REPO}/android/app/build/outputs/apk/global/release/app-global-release.apk" "${OUT}/familiar-android-global.apk"
source "${REPO}/ops/apk_check.sh"
apk_check "${OUT}/familiar-android.apk" dev.yoli.pam "${PAM_BUILD}" || { echo "familiar-android.apk 装包校验失败" >&2; exit 2; }
apk_check "${OUT}/familiar-android-global.apk" dev.yoli.pam.global "${PAM_BUILD}" || { echo "familiar-android-global.apk 装包校验失败" >&2; exit 2; }
# 公开 APK 的 BuildConfig.BOOTSTRAP_URLS 必须为空：先看生成的 BuildConfig，再查 dex 里旧出厂入口的局域网 IP 和 edge1 主机名
# （口令页链接 ShareCode.SHARE_PAGE_URL 也含 familiar.yoliyoli.uk，所以不能拿这个域名判）
for flavor in cn global; do
  grep -q 'BOOTSTRAP_URLS = "";' "${REPO}/android/app/build/generated/source/buildConfig/${flavor}/release/dev/yoli/pam/BuildConfig.java" \
    || { echo "${flavor} 的 BuildConfig.BOOTSTRAP_URLS 不为空" >&2; exit 2; }
done
for apk in familiar-android.apk familiar-android-global.apk; do
  if unzip -p "${OUT}/${apk}" 'classes*.dex' 2>/dev/null | grep -aq "10\.10\.11\.198\|146\.235\.203\.240"; then echo "${apk} 里仍含 heyi 出厂入口地址" >&2; exit 2; fi
done
ditto -c -k --sequesterRsrc --keepParent "${REPO}/macos/build/open/Familiar.app" "${OUT}/familiar-mac.zip"
ditto -c -k --sequesterRsrc --keepParent "${REPO}/macos/build/open/Familiar Global.app" "${OUT}/familiar-mac-global.zip"
"${REPO}/ops/bootstrap_seed.sh" --absent "${OUT}"/familiar-* || { echo "公开包里有服务器入口，不发" >&2; exit 2; }

# dl.json 的地址全部按内容寻址算：url 走 R2（https://dl.familiar.yoliyoli.uk/v1/app/i/<sha16>/<file>）、
# cn_url 走魔搭 API 直链、github_url 走 Releases。地址真源是 ops/mirror_probe.py，不在这里拼。
python3 - "${OUT}" "${DLJSON}" "${VERSION}" "${PAM_BUILD}" "${READY}" "${REPO}/ops" <<'EOF'
import hashlib, json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[6])
import mirror_probe
out, dl, ver, build, ready = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), sys.argv[5] == "1"
tag = "v" + ver.split("+")[0]
def ent(key, name):
    f = out / name
    sha = hashlib.sha256(f.read_bytes()).hexdigest()
    return {"file": name, **mirror_probe.dist_urls(name, sha, tag, role="seed", key=key),
            "sha256": sha, "size": f.stat().st_size, "version": ver, "build": build}
# 本脚本只打 Mac / Android；Windows、Linux 首装包由 windows/scripts/build_win.mjs --seed / build_linux.mjs 产出后
# 用 ops/publish_dist.py --asset 推，再走 --site-only 用 dist-manifest.json 补进 dl.json（那时四个平台都齐）。
m = {"ready": ready, "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "version": ver,
     "mac": {"zh": ent("macos-zh", "familiar-mac.zip"), "en": ent("macos-en", "familiar-mac-global.zip")},
     "android": {"cn": ent("android-cn", "familiar-android.apk"), "global": ent("android-global", "familiar-android-global.apk")},
     "windows": {"zh": None, "en": None}, "linux": {"deb": None, "appimage": None}}
dl.write_text(json.dumps(m, ensure_ascii=False, indent=1) + "\n")
print(f"# dl.json ← {out}（离线首装包）：mac zh/en、android cn/global 就位；windows / linux 等 publish_dist --asset 推完再用 --site-only 补")
EOF
echo "# 产物：${OUT}；dl.json 已更新（ready=${READY}）"
[[ "${MODE}" == apply ]] || { echo "# 只构建。--apply 才分发首装包并部署站点"; exit 0; }

# 分发：R2（内容寻址 443 直链）+ 魔搭（国内直链），可选 GitHub Releases（PAM_PUBLISH_GITHUB=1）。
# 这里不再往 ECS 的 ~/.pam/dist rsync：开源版下载页只认 R2 / 魔搭 / GitHub 三个源，旧国内下载口（:28811）切流后停。
dist_args=(--seed-dir "${OUT}" --version "${VERSION}" --build "${PAM_BUILD}" --manifest-out "${DIST_MANIFEST}" --apply)
[[ "${PAM_PUBLISH_GITHUB:-0}" != 1 ]] || dist_args+=(--github)
python3 "${REPO}/ops/publish_dist.py" "${dist_args[@]}" || { echo "✗ 分发没过（R2 / 魔搭），站点不部署：修好凭据或网络后重跑 ops/publish_public.sh --apply" >&2; exit 1; }
echo "# 首装包已分发；dl.json 按 dist-manifest.json 复核一遍"
refresh_dl_json
deploy_site
