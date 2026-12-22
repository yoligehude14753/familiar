#!/usr/bin/env bash
# 用途：把 Core/diary 源、uv.lock、uv 和启动入口装进 .app 的 Core；不包含开发 venv 或凭证。
# 用法：macos/scripts/package_core.sh /path/Familiar.app/Contents/Resources/Core ["<变体 Core 开关>" | --dry-run] [--group 0|1] [--seed <path>]
#   双模式（D4）：
#   - 默认轻量 OTA：包只带源码 + uv.lock，首装由本机核联网按 deps-mirror 装依赖（升级包也小）；
#   - --seed <path> 离线全量首装：把预装好的 runtime（core_env.py seed-pack 产的 runtime-seed.tar.gz，或一个装好的
#     runtime 目录）打进 Core/runtime-seed.tar.gz，首装 0 网络原子落位（run-core 透传 core_env.py ensure --seed）。
#   --group 0（D6 无 Group 版）：拷 web/dist(-en)-nogroup、强断言产物 version.json.group 与它一致、写 Core/group
#   （install_core.py 读它写进 launchd 的 PAM_GROUP，Core 据此在装配层整组不登记团队五个模块）。
# 依赖：uv（可用 PAM_UV_BIN 指定）、rsync；这里只组装文件，不安装或启动服务。
set -euo pipefail

# 把前端静态文件装进 Core/web（run-core.sh 用 Core/web 托管本机核的网页）。按包的语言与 Group 变体选源目录：
# 中文用 web/dist（npm run build:zh），英文用 web/dist-en（npm run build:en）——和 core/scripts/deploy_core.sh 的选法一致；
# 无 Group 版在后面加 -nogroup（web/vite.config.ts 的 OUT_DIR），两种构建互不覆盖。
# 英文包缺 dist-en 就直接失败：宁可打包报错，也不能把中文 Web 塞进英文包（那时壳是英文、网页是中文）。
# 中文包没有 dist 时保持原样跳过（开发机可能还没构建前端）。
# 用法：copy_web <仓库根> <Core 输出目录> [zh|en] [0|1]
copy_web() {
  local repo="$1" out="$2" locale="${3:-zh}" group="${4:-1}" dist
  dist="$repo/web/dist"
  [[ "$locale" != en ]] || dist+="-en"
  [[ "$group" == 1 ]] || dist+="-nogroup"
  if [[ "$locale" == en ]]; then
    [[ -d "$dist" ]] || { echo "缺少英文前端构建 ${dist}（先在 web/ 跑 VITE_GROUP=${group} npm run build:en）；英文包里不能带中文 Web" >&2; exit 2; }
  else
    [[ -d "$dist" ]] || return 0
  fi
  mkdir -p "$out/web"
  rsync -a --delete "$dist/" "$out/web/"
}

# 前端产物的 Group 变体必须和这一份包一致（web/vite.config.ts 的 versionFile 写 version.json 的 group 布尔）。
# 拿错目录（无 Group 版包里放了带团队页面的 dist）不会自己报错，只会变成「壳说没有团队功能、网页上还有入口」，
# 所以这里强断言、对不上 exit 2。
assert_web_group() {  # <Core 输出目录> <0|1>
  [[ -f "$1/web/version.json" ]] || return 0  # 中文包没构建前端时 copy_web 已经跳过，无产物可断言
  python3 -I - "$1/web/version.json" "$2" <<'PY'
import json, sys
path, want = sys.argv[1], sys.argv[2] == "1"
with open(path, encoding="utf-8") as f:
    doc = json.load(f)
got = doc.get("group")
if not isinstance(got, bool):
    raise SystemExit(f"{path} 里没有 group 布尔（旧产物，重跑 web 构建）：{got!r}")
if got != want:
    raise SystemExit(f"前端产物的 group={got}，这一份包要 PAM_GROUP={sys.argv[2]}：拿错了 dist 目录（见 web/vite.config.ts 的 OUT_DIR）")
print(f"前端 group 一致：version.json.group={str(got).lower()}")
PY
}

# 运行期副产物不进包（FIX-PYCACHE-SEAL）：开发机上跑过一次 Core / 跑过一次 pytest，源码树里就会留下
# __pycache__/、*.pyc、*.pyo、.pytest_cache/；它们是运行期产物（字节码里还编进了打包机的绝对源码路径），
# 一进 .app 就是「签名封印里多出来的文件」——跟运行期往包内写字节码是同一个病（见 macos/scripts/run_core.sh 的
# PYTHONPYCACHEPREFIX）。拷 Core 树的每一处都用这一份排除表，别各写一套。
# rsync 的 --exclude '__pycache__' 已经连目录带内容一起跳过；*.pyc 单独列是为了拷到别人机器上、树上只有 .pyc 的情况。
CORE_TREE_EXCLUDES=(--exclude '__pycache__' --exclude '*.pyc' --exclude '*.pyo' --exclude '.pytest_cache')

# 被 source 时（测试）只定义函数，不打包
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then return 0; fi

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="${1:?需要 Core 输出目录}"
shift
# 老调用形状是 `package_core.sh <Core 目录> "<变体开关>"`；新形状在此之后接 --dry-run / --group / --seed，两种都认。
SWITCHES=""; SEED=""; GROUP="${PAM_GROUP:-1}"; DRY_RUN=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --seed) SEED="${2:-}"; shift 2 ;;
    --seed=*) SEED="${1#--seed=}"; shift ;;
    --group) GROUP="${2:-}"; shift 2 ;;
    --group=*) GROUP="${1#--group=}"; shift ;;
    *) SWITCHES="$1"; shift ;;  # 变体的 Core 开关（build_app.sh 按配置档给）
  esac
done
[[ "$GROUP" == 0 || "$GROUP" == 1 ]] || { echo "PAM_GROUP / --group 只能是 0 或 1，收到「${GROUP}」" >&2; exit 2; }
# P8 同源：没显式给 --seed 时，看这台机器的 runtime 目录里有没有已经做好的种子（core_env.py seed-pack 的产物）。
# 打包机和运行机用同一个 PAM_RUNTIME_DIR 口径（run_core.sh / install-core / build_app.sh 都认它），
# 「打完种子忘传 --seed、打出一个轻量 OTA 包」这种事故就少一条路。
if [[ -z "$SEED" && -n "${PAM_RUNTIME_DIR:-}" ]]; then
  for candidate in "$PAM_RUNTIME_DIR/seed/runtime-seed.tar.gz" "$PAM_RUNTIME_DIR/runtime-seed.tar.gz"; do
    [[ ! -f "$candidate" ]] || { SEED="$candidate"; echo "用 PAM_RUNTIME_DIR 里的现成种子：$SEED" >&2; break; }
  done
fi
if [[ -n "$SEED" && ! -e "$SEED" ]]; then echo "缺少离线种子 ${SEED}（core_env.py seed-pack 的 runtime-seed.tar.gz，或一个装好的 runtime 目录）" >&2; exit 2; fi
UV_BIN="${PAM_UV_BIN:-$(command -v uv || true)}"
[[ -x "$UV_BIN" ]] || { echo "缺少 uv：设置 PAM_UV_BIN 或安装 uv 后构建" >&2; exit 2; }
[[ -f "$REPO/core/uv.lock" && -f "$REPO/diary/pyproject.toml" ]] || { echo "缺少锁文件或 diary 源" >&2; exit 2; }
[[ "${OUT##*/}" == Core ]] || { echo "输出目录必须名为 Core" >&2; exit 2; }
if [[ "$DRY_RUN" == 1 ]]; then
  printf 'Core: %s\n包含 core/src、core/familiar.env（默认配置）、diary/src、core/scripts 里的装引擎 / 探引擎两个脚本与 lib/launchd_agent.sh（写登录项的唯一原文）、pyproject.toml、uv.lock、uv、run-core、install-core、renew-core、group（无 Group 版写 0）、runtime-seed.tar.gz（--seed 的离线全量首装，默认不带）、前端 web/（按 PAM_LOCALE + PAM_GROUP 取 web/dist(-en)(-nogroup)，英文包缺对应目录直接失败）、PAM_BUNDLE_WHEELS=1 时另带 wheels；不访问用户数据。\n' "$OUT"
  printf '模式：%s；PAM_GROUP=%s\n' "$([[ -n "$SEED" ]] && echo "离线全量首装（--seed ${SEED}）" || echo "轻量 OTA（首装联网装依赖）")" "$GROUP"
  exit 0
fi
mkdir -p "$OUT/core/src" "$OUT/core/scripts" "$OUT/diary/src" "$OUT/bin"
cp "$REPO/core/pyproject.toml" "$REPO/core/uv.lock" "$OUT/core/"
cp "$REPO/diary/pyproject.toml" "$OUT/diary/"
# diary 的 pyproject 声明了 license-files = ["LICENSE"]，漏拷会在首启 uv sync 直接失败（同 Windows 侧实测的那个报错）
for f in LICENSE README.md; do [[ -f "$REPO/diary/$f" ]] && cp "$REPO/diary/$f" "$OUT/diary/"; done
# 拷 Core 树（core/src、diary/src、core/scripts/lib）一律带 CORE_TREE_EXCLUDES：运行期产物不进包
rsync -a --delete ${CORE_TREE_EXCLUDES[@]+"${CORE_TREE_EXCLUDES[@]}"} "$REPO/core/src/" "$OUT/core/src/"
rsync -a --delete ${CORE_TREE_EXCLUDES[@]+"${CORE_TREE_EXCLUDES[@]}"} "$REPO/diary/src/" "$OUT/diary/src/"
# 本机核（Mac）自己装 Strata 要用：engines.py 按 core/scripts/ 找 install_engine.sh（装）和 detect_engines.sh（探机器）
cp "$REPO/core/scripts/install_engine.sh" "$REPO/core/scripts/detect_engines.sh" "$OUT/core/scripts/"
# install_engine.sh 写 launchd 登录项的原文（lib/launchd_agent.sh，FIX-MAC-AGENT）：写 plist 之前要先校验路径、
# 原子写、只动自家 label。缺了这份，install_engine.sh 宁可不写 plist 也不手拼（会 STEP:fail:unit 说清原因）。
mkdir -p "$OUT/core/scripts/lib"
rsync -a --delete ${CORE_TREE_EXCLUDES[@]+"${CORE_TREE_EXCLUDES[@]}"} "$REPO/core/scripts/lib/" "$OUT/core/scripts/lib/"
cp -L "$UV_BIN" "$OUT/bin/uv"
cp "$REPO/macos/scripts/run_core.sh" "$OUT/run-core"
cp "$REPO/core/scripts/deploy_mac_local.sh" "$OUT/install-core"
cp "$REPO/macos/scripts/install_core.py" "$OUT/install_core.py"
cp "$REPO/macos/scripts/renew_core.sh" "$OUT/renew-core"
printf '%s\n' "${PAM_LOCALE:-zh}" > "$OUT/locale"
# 无 Group 版标记：install_core.py 读它写 launchd 的 PAM_GROUP，run-core 手工起时也照它 export（Core 装配层据此整组不登记
# team/project/iteration/review/share_sync）。默认有团队功能，写 1 也让「这份包是哪种变体」在包里始终有据可查。
printf '%s\n' "$GROUP" > "$OUT/group"
# 变体的 Core 开关（build_app.sh 按配置档给；open 档的 zh/en 没有）：run-core 每次启动照它改写 config.toml 的 [engines] autosetup / [gateway] relay_auto
rm -f "$OUT/switches"
[[ -z "$SWITCHES" ]] || printf '%s\n' "$SWITCHES" > "$OUT/switches"
# 默认 familiar.env（地址与口令的默认内容，配置表 docs/config-table.md）：由构建配置文件（FAMILIAR_ENV_FILE > 覆盖层 secrets/familiar.env > profiles/out/<档>.env，都没有就全是配置表默认值）生成，
# 放在 core/ 旁（core/familiar.env）；本机核第一次启动时拷到数据目录 ~/.pam-solo/familiar.env，之后只读数据目录里那份（Core 的 pam.familiar_env.seed，App 的 Endpoints.swift 在拷之前也读这份）。
# 旧的 relay-suggest / relay-join-token 文件和 run-core 里对应的 config.toml 写入已删除。
rm -f "$OUT/relay-suggest" "$OUT/relay-join-token" "$OUT/core/familiar.env"
# shellcheck source=../../scripts/lib/build_env.sh
source "$REPO/scripts/lib/build_env.sh"
( umask 077; familiar_build_default_env > "$OUT/core/familiar.env" ) || { echo "构建配置文件不合格，停止打包" >&2; exit 2; }
chmod 755 "$OUT/bin/uv" "$OUT/run-core" "$OUT/install-core" "$OUT/renew-core"
# 构建选项 PAM_BUNDLE_WHEELS=1（默认关，发版不带：包会从约 24 MB 变成约 92 MB，每次自动更新都要多下）：把这一版依赖的 wheel 打进包，
# 完全离线也能升级（core_env.py 有就先用）。不带时本机核按 PyPI → 清华 → 阿里云下，都不通用上一版环境起、联网后后台补装。下不全只告警、不带 wheels/
if [[ "${PAM_BUNDLE_WHEELS:-0}" == 1 ]]; then
  "$UV_BIN" run --no-project --python 3.12 python -I "$REPO/core/src/pam/core_env.py" bundle --uv "$UV_BIN" --project "$REPO/core" \
    --out "$OUT/wheels" --platform "${PAM_WHEEL_PLATFORM:-macosx_14_0_arm64}" \
    || { rm -rf "$OUT/wheels"; echo "警告：没能把依赖 wheel 打进 App，本机核升级后要联网装依赖" >&2; }
else
  rm -rf "$OUT/wheels"
fi
# ── 双模式：默认轻量 OTA / --seed 离线全量首装 ──────────────────────────────────
# 轻量 OTA（默认）：包只带源码与 uv.lock（约 24 MB），首装时本机核联网按 deps-mirror 的测速换源装依赖，
#   包不通网也能用上一版环境起、联网后后台补装。发版链走这一档：一天多发几版时不重复下 68 MB 的依赖。
# 离线全量（--seed <path>）：把预装好的 runtime（cpython-3.12 + site-packages，core_env.py seed-pack 的产物）
#   打成 Core/runtime-seed.tar.gz；首装 0 网络原子落位（run-core 透传 core_env.py ensure --seed），
#   没有种子或 uv.lock 对不上时 core_env.py 自己回退 deps-mirror。
rm -f "$OUT/runtime-seed.tar.gz"
if [[ -n "$SEED" ]]; then
  if [[ -d "$SEED" ]]; then
    tar -czf "$OUT/runtime-seed.tar.gz" -C "$SEED" .
  else
    cp "$SEED" "$OUT/runtime-seed.tar.gz"
  fi
  chmod 644 "$OUT/runtime-seed.tar.gz"
  printf '离线全量首装：已打入 %s（%s）\n' "$OUT/runtime-seed.tar.gz" "$(du -h "$OUT/runtime-seed.tar.gz" | awk '{ print $1 }')"
else
  printf '轻量 OTA：不带 runtime-seed.tar.gz，首装由本机核联网装依赖\n'
fi
# ── 契约 5（W05 + W06 + W11）：seed-manifest.json 与 runtime-seed.tar.gz 同级 ─────────────────
# 为什么要它：Windows 的 local-core.ts 靠它做 1 ms 的 lock_hash/platform/arch 校验（不用先解 100 MB 才知道种子
# 能不能用），Mac 的 install-core / run-core 与 W11 的 10 秒断网自证同样先读它。内容是 **tar 里那份
# manifest.json 的原字节**（直接抽出来，不重新生成），所以两份不可能不一致。
rm -f "$OUT/seed-manifest.json" "$OUT/.seed-manifest.json.tmp"
if [[ -n "$SEED" && -f "$OUT/runtime-seed.tar.gz" ]]; then
  for member in manifest.json ./manifest.json; do
    tar -xzOf "$OUT/runtime-seed.tar.gz" "$member" > "$OUT/.seed-manifest.json.tmp" 2>/dev/null || true
    [[ -s "$OUT/.seed-manifest.json.tmp" ]] && break
  done
  if [[ -s "$OUT/.seed-manifest.json.tmp" ]]; then
    mv "$OUT/.seed-manifest.json.tmp" "$OUT/seed-manifest.json"
    chmod 644 "$OUT/seed-manifest.json"
    printf '种子清单：%s（%s，与 tar 内 manifest.json 一致）\n' "$OUT/seed-manifest.json" "$(du -h "$OUT/seed-manifest.json" | awk '{ print $1 }')"
  else
    rm -f "$OUT/.seed-manifest.json.tmp"
    echo "警告：${OUT}/runtime-seed.tar.gz 里没有 manifest.json，这次没有产出 seed-manifest.json（旧种子，装包时仍按老路走）" >&2
  fi
fi
# 后端默认 web_dir 是仓库相对路径；打包产物必须带自己的前端，不能指回开发仓库。语言按 PAM_LOCALE 选 dist / dist-en（见 copy_web）
copy_web "$REPO" "$OUT" "${PAM_LOCALE:-zh}" "$GROUP"
assert_web_group "$OUT" "$GROUP"
# 兜底断言（FIX-PYCACHE-SEAL）：包里的 Core 树不许有运行期产物。有就是排除表漏了一处——宁可打包报错，
# 也不要打出一个「签名封印里带着 __pycache__」的包：那正是运行期写字节码进 bundle 的另一个入口，
# 发出去之后用户机器上 codesign --verify --deep --strict 与更新校验都会红。
leaked="$(cd "$OUT" && find . \( -name '__pycache__' -o -name '*.pyc' -o -name '*.pyo' -o -name '.pytest_cache' \) -print | head -20)"
[[ -z "$leaked" ]] || { echo "包里混进了运行期字节码缓存（排除表漏了一处，见 CORE_TREE_EXCLUDES）：" >&2; printf '%s\n' "$leaked" >&2; exit 2; }
printf '已打包 Core：%s\n' "$OUT"
