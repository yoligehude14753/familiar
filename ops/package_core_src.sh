#!/usr/bin/env bash
# 干什么：打「装到自己的机器」用的 Core 安装包 core-src.zip（core/scripts/install_core.sh 下载它，不再 git clone 私有仓库）：
#   HEAD 里 git 跟踪的 core/（不含 tests、catalog）、diary/、VERSION、LICENSE，加 core/BUILD_INFO.json（版本 + 提交，/v1/health 显示）。
#   加 core/familiar.env：安装包默认配置（地址与口令的默认内容，由 ops/lib/build_env.sh 从构建配置文件 ops/secrets/familiar.env 生成，官方包里有 /join 登记口令；install_core.sh 装的时候补进数据目录的 familiar.env）。
#   只用提交里的内容，工作区没提交的改动、.venv、凭证都进不去；同一个提交打出来的包逐字节相同（zip 里的时间戳固定为提交时间）。
# 怎么跑：ops/package_core_src.sh <输出.zip> [版本号] [--worktree]
#   --worktree：打当前工作区（跟踪 + 未跟踪且未 ignore 的文件），给本地测试版用；发版永远不带它（发版必须等于某个提交的字节）
#   （版本号默认 VERSION；ops/release_ota.sh 发版时调，产物进 build/ota/，随 OTA 包传到服务器 ~/.pam/dist/）
# 装的一侧：<站点>/v1/app/manifest?platform=core&channel=src → ota-manifest.json 的「core-src」条目（url / sha256 / version）。
# 依赖：git、python3。
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:?用法：ops/package_core_src.sh <输出.zip> [版本号] [--worktree]}"
WORKTREE=0
for arg in "$@"; do [ "${arg}" = "--worktree" ] && WORKTREE=1; done
case "${2:-}" in ""|--worktree) VERSION="$(tr -d '[:space:]' < "${REPO}/VERSION")" ;; *) VERSION="${2}" ;; esac
SHA="$(git -C "${REPO}" rev-parse --short=8 HEAD)"
# shellcheck source=lib/build_env.sh
source "${REPO}/ops/lib/build_env.sh"
DEFAULT_ENV="$(mktemp)"; trap 'rm -f "${DEFAULT_ENV}"' EXIT
familiar_build_default_env > "${DEFAULT_ENV}"
BUILD_INFO="$(mktemp)"; trap 'rm -f "${DEFAULT_ENV}" "${BUILD_INFO}"' EXIT
# FAMILIAR_PROFILE_JSON（编译好的 profiles/out/<档>.json）给了就带 profile_id / seed / core_update_channel，同 Mac / Windows 包；不给 = 只写版本与提交（open 日常线照旧）
python3 "${REPO}/scripts/lib/write_build_info.py" "${BUILD_INFO}" --version "${VERSION}" --sha "${SHA}" \
  ${FAMILIAR_PROFILE_JSON:+--profile-json "${FAMILIAR_PROFILE_JSON}"}
mkdir -p "$(dirname "${OUT}")"
python3 - "${REPO}" "${OUT}" "${VERSION}" "${SHA}" "${DEFAULT_ENV}" "${BUILD_INFO}" "${WORKTREE}" <<'EOF'
import io, json, os, subprocess, sys, tarfile, time, zipfile
repo, out, version, sha, default_env, build_info, worktree = sys.argv[1:8]
git = lambda *a: subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True).stdout
ts = time.gmtime(int(git("log", "-1", "--format=%ct").strip()))[:6]
skip = ("core/tests/", "core/catalog/", "diary/tests/")
n = 0
if worktree == "1":
    # 本地测试版：跟踪 + 未跟踪且未 ignore（新模块在提交前也要进包），顺序固定、时间戳仍用 HEAD 提交时间
    names = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "core", "diary", "VERSION", "LICENSE").decode("utf-8").split("\0")
    members = []
    for name in names:
        if not name or name.startswith(skip):
            continue
        path = os.path.join(repo, name)
        if os.path.isfile(path):
            members.append((name, path, os.access(path, os.X_OK)))
else:
    tar = tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", "HEAD", "--", "core", "diary", "VERSION", "LICENSE")))
    members = [(m.name, None, bool(m.mode & 0o111), tar.extractfile(m).read()) for m in tar.getmembers() if m.isfile() and not m.name.startswith(skip)]
with zipfile.ZipFile(out + ".part", "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for entry in sorted(members, key=lambda e: e[0]):
        # 目录、符号链接不进包；工作区模式读磁盘，提交模式读 git 对象
        if len(entry) == 4:
            name, path, is_exec, data = entry
        else:
            name, path, is_exec = entry
            data = open(path, "rb").read()
        info = zipfile.ZipInfo(name, ts)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = (0o100755 if is_exec else 0o100644) << 16
        z.writestr(info, data)
        n += 1
    info = zipfile.ZipInfo("core/BUILD_INFO.json", ts)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    z.writestr(info, open(build_info, "rb").read())
    info = zipfile.ZipInfo("core/familiar.env", ts)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    z.writestr(info, open(default_env, "rb").read())
os.replace(out + ".part", out)
print(f"# {out}：{n + 2} 个文件，{os.path.getsize(out) / 1e6:.1f} MB（Core {version}，{sha}）")
EOF
