"""官方地址守卫：开源后别人要能把中继 / 共享算力 / 站点换成自己的，所以官方域名（yoliyoli）不能再随手写进代码，登记口令不能写在仓库里。
- 全仓扫一遍（不含 .md 文档、docs/、以及 .gitignore 命中的构建产物）：出现 yoliyoli 的文件必须在下面白名单里，并写明为什么可以留；
  哪些路径算源码不在这个文件里点名：交给 core/tests/source_tree.py（口径 = 仓库自己的 .gitignore），所以做过一次构建的树
  （web-dist-v1*/、windows/resources/Core/、out-*/）不会假红，而真源码里写地址照旧红（见文件末尾两条对照用例）；
  新增命中会失败，提示「改成读配置表 / familiar.env」或到这里补一条带理由的白名单。白名单只放行文件，不是放行任意新写法。
- npm 作用域不算地址：判命中之前先把 `@<scope>/` 归一化成 `@scope/`（`official_hit`），所以 `@yoliyoli/familiar` 这种包名
  不会被当成「写了官方地址」——要换的是域名 / 中继 / 口令，不是发布者。真正的地址泄漏因此不再被十几条 ALLOW 淹掉。
- 配置表（core/src/pam/data/config_table.json）的默认值与地址引用在这里核对；各端默认值的一致性需要端侧运行校验。
- 登记口令（PAM_RELAY_JOIN_TOKEN）：历史固定值 familiar-join-v1 现在登记为「兼容口令」——旧客户端一直带它、官方中继一直放行它，没有 familiar.env / 没写时各端默认发它，
  中继在 ALLOW_DEFAULT_JOIN_TOKEN=1 时也认它。它只允许出现在下面 COMPAT_TOKEN_FILES 列的源码（以及测试与文档）里，别处新写一律失败；用 sha256 扫全仓，不在测试里写出值本身。
不连网。uv run pytest tests/test_endpoint_guard.py"""
import hashlib
import json
import os
import re
import subprocess
from fnmatch import fnmatch
from pathlib import Path

import source_tree

ROOT = Path(__file__).resolve().parents[2]
OFFICIAL = re.compile(r"yoliyoli")  # 官方域名家族（familiar. / dl. / relay. / share. 都是它）；旧的 sslip.io 备用线路（Oracle edge1，IP 内嵌在域名里）已下线，不再是官方地址
# npm 作用域：`@yoliyoli/familiar` 说的是「这个包谁发布的」，不是「连到哪」。开源后要换的是域名 / 中继 / 口令，
# 不是发布者，所以判命中之前先把作用域统一抹成 `@scope/`——否则每一个印了安装命令的文件都会被算成
# 「写了官方地址」，只好靠十几条 ALLOW 换一次失败，而真正的地址泄漏反而淹没在里面。
NPM_SCOPE = re.compile(r"@[a-z0-9][a-z0-9-]*/")
# 这里只剩两类：docs/（官方地址在文档里是正常内容：开源说明得写清楚地址，策略上不扫）与
# source_tree.NEVER_SOURCE（版本库元数据 / 依赖安装目录 / 缓存：既不是源码也不是产物）。
# 构建产物（dist / dist-en / resources / release / out-* / web-dist-* / macos/build …）不再在这里一个个点名——
# 是否算源码由仓库自己的 .gitignore 说了算（D-ENV-3：名单漏一个就假红一次，加一个又可能把真目录整片放过）。
SKIP_DIRS = {"docs", *source_tree.NEVER_SOURCE}
TEXT_SUFFIX = {".py", ".sh", ".ts", ".tsx", ".js", ".mjs", ".json", ".jsonc", ".kt", ".kts", ".swift", ".xml", ".toml", ".html", ".plist", ".yml", ".yaml", ".cfg", ".txt", ".gradle", ".properties", ".example"}

# (路径通配, 理由)。顺序无关；一个文件命中任意一条即放行。
ALLOW = [
    # —— 内置默认（每层只在这一处写，其余地方读它）——
    ("core/src/pam/data/config_table.json", "配置表：全仓唯一的官方默认地址清单，各端的内置默认都是它的副本"),
            ("core/scripts/install_core.sh", "安装脚本内置默认（DEF_*，和配置表一致）；familiar.env 里写了就用写的"),
    ("web/src/lib/endpoints.ts", "网页端内置默认（只有构建时注入这一个来源，和配置表一致）"),
    ("android/app/src/main/java/dev/yoli/pam/Endpoints.kt", "Android 内置默认（只有构建时注入这一个来源，和配置表一致）"),
        ("macos/Sources/PamMac/Endpoints.swift", "Mac 内置默认（familiar.env 里写了就用写的，没写用它；和配置表一致）"),
    ("windows/src/share-check.ts", "Windows 外壳内置默认共享算力通道（familiar.env 里写了就用写的，和配置表一致）"),
    ("windows/src/familiar-env.ts", "Windows 外壳内置默认站点与备用下载站（familiar.env 的 PAM_SITE_URL / PAM_UPDATE_SITES 没写时用，和配置表一致）"),
    # —— 安装包直链（dl.<站点域>，R2 内容寻址）：写的是「包从哪下」这个地址本身，不是可换的入口 ——
    ("ops/mirror_probe.py", "分发地址真源：R2_BASE 默认 dl.familiar.yoliyoli.uk，PAM_R2_BASE 可换"),
    ("ops/publish_dist.py", "发布会话：R2（dl.familiar.yoliyoli.uk）是本脚本要写的目标桶，域名是它的输入"),
    ("ops/release_ota.sh", "发版说明：manifest 主 url 就是 R2 的 dl.familiar.yoliyoli.uk 直链"),
    ("macos/Sources/PamMac/Updater.swift", "注释里的绝对直链样例：清单里的包地址可以是 R2 的 dl.familiar.yoliyoli.uk/v1/app/i/<sha16>/…"),
    ("android/app/src/main/java/dev/yoli/pam/ota/Updater.kt", "注释里的绝对直链样例（R2 的 dl.familiar.yoliyoli.uk、魔搭、GitHub Releases）"),
    ("windows/scripts/build_linux.mjs", "deb 包的 Maintainer 邮箱 familiar@yoliyoli.uk（PAM_DEB_MAINTAINER 可换），是联系地址不是网络地址"),
    ("windows/src/login-item.ts", "注释里的 .desktop 文件名 com.yoliyoli.familiar.core.desktop：应用标识，不是网络地址"),
    ("macos/Sources/PamMac/SoloRemoval.swift", "launchd 服务标识 uk.yoliyoli.pam-solo（注释里提到，只是标识符，不是网络地址）"),
    ("macos/Sources/PamMac/LocalBinding.swift", "launchd 服务标识 uk.yoliyoli.pam-solo / pam-core（只是标识符，不是网络地址）"),
    ("ops/bootstrap_seed.sh", "PAM_SITE_URL 的内置默认：官方下载页站点，仅用来识别「只有官方站点的条目不是服务器条目」，不是服务地址"),
    ("site/render_site.py", "站点渲染：DEFAULT_SITE 是被替换的官方地址"),
    ("site/agent-prompt/gen.py", "文案生成：DEFAULT_SITE 是被替换的官方地址，构建配置文件里的 PAM_SITE_URL 换成自己的"),
        # —— 站点与文案（生成物 / 页面里的官方地址，换站点时由 site/render_site.py、gen.py 统一替换）——
    ("site/public/*", "站点页面与说明文档里的官方地址；自建站点用 site/render_site.py 渲染（构建配置文件里的 PAM_SITE_URL）"),
    ("site/public/**", "同上（子目录）"),
    ("web/src/lib/agentPromptText.ts", "gen.py 生成物（官方版本）；运行时再按注入的站点换（rebaseText）"),
    ("macos/Sources/PamMac/AgentPromptText.swift", "gen.py 生成物；运行时 Endpoints.rebaseText"),
    ("android/app/src/main/java/dev/yoli/pam/ui/AgentPromptText.kt", "gen.py 生成物；运行时 Endpoints.rebaseText"),
    ("site/wrangler.jsonc", "官方站点的路由与账号；自建站点改成自己的（docs/self-host-relay.md「站点」）"),
    # —— 带官方地址的文案 / 资源：用的时候经 rebaseSite 换成注入的站点 ——
    ("web/src/components/FirstOpen.tsx", "托管购买页链接字面量，经 rebaseSite 换站点（web/test/hostingLink.test.ts 断言这个字面量）"),
    ("web/src/i18n/en.ts", "界面文案里的示例地址「relay.yoliyoli.uk/h/xxx」（只是例子，不参与连接）"),
    # —— 注释 / 说明 ——
    ("android/app/src/main/java/dev/yoli/pam/MainActivity.kt", "注释里的口令链接示例"),
    ("macos/Sources/PamMac/DevOverride.swift", "注释里的历史事故说明"),
    ("web/src/lib/agentPrompt.ts", "注释"),
    ("android/app/src/main/java/dev/yoli/pam/ui/ShareScreens.kt", "注释里的口令链接示例（SHARE_PAGE_URL 走 Endpoints）"),
    ("core/src/pam/entry/release_http.py", "注释里的安装命令示例（h_install_script 的说明与路由行）"),
    ("relay/e2e_local.sh", "注释：RELAY= 指向线上时的写法"),
    # —— 标识符（不是可连接的地址）——
    ("windows/package.json", "appId com.yoliyoli.familiar：应用标识"),
    ("macos/Sources/PamMac/Variant.swift", "launchd 服务标识 uk.yoliyoli.pam-solo 的默认值（只是标识符，不是网络地址）"),
    ("windows/src/variant.ts", "应用标识 com.yoliyoli.familiar 的默认值（只是标识符，不是网络地址）"),
    # —— npx @yoliyoli/familiar install / uninstall CLI（cli/）：默认站点与服务标识，和 core 的对应文件同源（cli/scripts/sync-data.mjs 同步）——
    ("cli/data/install_core.sh", "CLI 随包的安装脚本副本（同 core/scripts/install_core.sh 的内置默认，PAM_* 环境变量 / --relay 可换）"),
    ("cli/data/uninstall-manifest.json", "CLI 随包的卸载清单副本：默认中继与 launchd / 应用标识（同 core/src/pam/data/uninstall_manifest.json）"),
    ("core/src/pam/data/uninstall_manifest.json", "卸载清单：默认中继与 launchd / 应用标识，CLI 与 Core 共用同一份"),
    ("cli/lib/install.mjs", "CLI 的 DEFAULT_SITES 内置默认下载站；PAM_SITE_URL / --site 可换"),
    ("ops/ci/rename_ledger.json", "改名账目生成物（ops/ci/rename_ledger.py 出）：launchd label 清单是它的数据，标识符不是网络地址；每个数字都要能逐条核对，所以清单必须留在里面"),
    ("ops/rename_rollback.sh", "改名回滚入口：它要写的就是「回滚到官方旧域名」这件事本身（DNS 记录名、旧 Worker 名），把域名换成占位符等于把回滚步骤写成假的"),
    # —— 生成器与历史数据表：旧名/官方名是它们的输入，不是运行时可换的默认值 ——
    ("ops/ci/gen_site_assets.py", "站点资产生成器：DEFAULT_SITE / 官方站点主机名是它生成 assetlinks 与 identity.js 的输入，换站点时改这里"),
    ("ops/ci/gen_identity_assets.py", "身份资产生成器：EXTRA_LAUNCHD_LABELS 是 launchd 服务标识（uk.yoliyoli.pam-core），标识符不是地址"),
    ("core/src/pam/data/pre_rename_identity.json", "改名前的历史标识符表：旧 launchd label / bundle id / scheme 只有写在这里才迁移得动，逻辑里不许出现"),
    # —— 运维健康检查（ops/monitor）：探测官方入口 / 下载口本身，地址只作探测目标 ——
    ("ops/monitor/health-check.sh", "运维健康检查的探测目标（官方入口 / 下载口）；自建部署要改成自己的地址"),
    ("ops/monitor/test_monitor_scripts.sh", "上面脚本的自测，里面是同样的探测目标样例"),
    # —— 构建产物（gitignored）：打包 Windows 时把 core / web 拷进 windows/resources/Core，内容已由上面各条把关 ——
    ("windows/resources/Core/**", "Windows 打包时从 core / web 拷入的构建产物（gitignored）"),
    ("core/scripts/install_engine.sh", "launchd 标签 uk.yoliyoli.pam-engine：推理引擎的服务标识"),
    ("core/src/pam/model/engines.py", "launchd 标签 uk.yoliyoli.pam-engine：推理引擎的服务标识（注释与标签表）"),
    ("core/src/pam/model/engine_win.py", "登录项名 com.yoliyoli.familiar.engine：推理引擎的应用标识"),
    ("macos/Sources/PamMac/LocalCore.swift", "launchd 标签 uk.yoliyoli.pam-*：服务标识"),
    ("macos/Sources/PamMac/LaunchAgent.swift", "注释里的 launchd 登录项标识 uk.yoliyoli.pam-solo（只是标识符，不是网络地址）"),
    ("core/scripts/lib/launchd_agent.sh", "注释里的 launchd 标识 uk.yoliyoli.pam-solo / pam-engine：写 plist 原语的说明（只是标识符，不是网络地址）"),
    ("profiles/open.toml", "开源档的 launchd_label uk.yoliyoli.pam-solo 与 app_id com.yoliyoli.familiar：沿用既有应用 / 服务标识（只是标识符，不是网络地址）"),
    ("macos/scripts/install_core.py", "launchd 标签：服务标识"),
    ("macos/scripts/renew_core.sh", "launchd 标签：服务标识"),
    ("ops/heyi_model_tunnel.sh", "launchd 标签：服务标识"),
    # —— 运维脚本：官方默认值，都能用环境变量换 ——
    ("ops/publish_public.sh", "站点与安装包前缀取构建配置文件（配置表 PAM_SITE_URL / PAM_PUBLIC_BASE）；这里的官方地址只是「是不是官方」的比较值"),
    ("ops/probe_relay_keepalive.py", "RELAY_URL / PAM_RELAY_URL / --relay 可换"),
    ("ops/probe_share_link.py", "注释里的用法示例；--relay 传入"),
    ("ops/smoke_entries.py", "注释里的用法示例；SMOKE_ENTRIES 传入"),
    ("ops/release/tools/release_env.sh", "官方发版的烟测入口默认；SMOKE_ENTRIES 可换"),
    ("ops/release/tools/release_daheng_build.sh", "官方发版的烟测入口默认；SMOKE_URLS 可换"),
    ("e2e/*", "端到端脚本默认指向官方；各自带环境变量 / 参数可换（e2e 不进发行包）"),
    ("e2e/**", "同上"),
    # —— 测试：断言官方默认值本身，不是运行时来源 ——
    ("*/test/*", "测试里的官方默认值与样例"),
    ("*/tests/*", "同上"),
    ("*/Tests/*", "同上"),
    ("*/test/**", "同上"),
    ("*/tests/**", "同上"),
    ("*/Tests/**", "同上"),
    ("*/src/test/*", "Android 单测"),
    ("*/src/test/**", "Android 单测"),
    ("android/scripts/test_*.sh", "脚本测试"),
    ("macos/scripts/test_*.sh", "脚本测试"),
    ("web/mock/*", "网页端 mock 与端到端截图脚本里的样例"),
    # —— 已知未改的范围外 ——
    ("ios/*", "iOS 端不在本次范围（见报告「未覆盖」）；仍写死官方站点"),
    ("ios/**", "同上"),
    ("ops/iphone/*", "iOS 磁盘镜像准备脚本，同上"),
]


def _files(root: Path = ROOT):
    """root 下的文本源码文件（跳过 .md、docs/ 与 .gitignore 掉的构建产物）。判据见 core/tests/source_tree.py。"""
    for rel in source_tree.source_files(root):
        p = root / rel
        if not p.is_file() or p.suffix not in TEXT_SUFFIX and p.name not in {"ha_group.env.example"}:
            continue
        if SKIP_DIRS & set(Path(rel).parts[:-1]) or rel.endswith(".md"):
            continue
        yield p, rel


def _scan(root: Path = ROOT) -> list[str]:
    """root 下没登记的官方地址命中（"路径:行: 内容"），空表示干净。"""
    bad = []
    for p, rel in _files(root):
        if _allowed(rel):
            continue
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            continue
        bad += [f"{rel}:{i}: {ln.strip()[:100]}" for i, ln in enumerate(lines, 1) if official_hit(ln)]
    return bad


def _allowed(rel: str) -> bool:
    return any(fnmatch(rel, pat) for pat, _ in ALLOW)


def official_hit(line: str) -> bool:
    """一行里有没有「官方地址」：先把 npm 作用域归一化掉，再判 OFFICIAL。全仓只有这一个判据。"""
    return bool(OFFICIAL.search(NPM_SCOPE.sub("@scope/", line)))


def test_allow_list_entries_carry_reasons():
    assert all(pat and reason.strip() for pat, reason in ALLOW)


def test_no_new_hardcoded_official_address():
    bad = _scan()
    assert not bad, (
        "出现了没登记的官方域名（yoliyoli）。开源后用户要能换成自己的：请改成读 Endpoints / 配置（环境变量 > 用户设置 > config.toml > 内置默认），"
        "确实只是标识符或测试样例时，到 core/tests/test_endpoint_guard.py 的 ALLOW 里加一条并写明理由：\n  " + "\n  ".join(bad))


def test_allow_list_has_no_dead_entries_for_source_files():
    """白名单里点名的（不带通配符的）文件必须真的存在且真的含官方地址（按 official_hit 判），否则就是过期条目（改完忘了删）"""
    # 开源仓导出时不带 ops/、site/、ios/ …：白名单里点名到这些目录的条目在那份树里必然「文件不存在」，
    # 那是「这一端没导出」而不是「过期该删」。放宽的只是这些前缀，私有树里这个元组是空的 →
    # 判据与以前一字不差（真删了文件照样红）。
    private_ends = tuple(f"{d}/" for d in ("ops", "site", "ios", "tools", "design", "eval", "plan", "prototype",
                                           "status", "_verify_evidence", ".kiro", ".claude")
                         if not (ROOT / d).exists())
    stale = []
    for pat, _ in ALLOW:
        if any(c in pat for c in "*?[") or pat.startswith(private_ends):
            continue
        p = ROOT / pat
        if not p.exists():
            stale.append(f"{pat}（文件不存在）")
        elif not any(official_hit(ln) for ln in p.read_text(encoding="utf-8").splitlines()):
            stale.append(f"{pat}（已不含官方域名）")
    assert not stale, "白名单里有过期条目，删掉：\n  " + "\n  ".join(stale)


def _table_defaults() -> dict[str, str]:
    t = json.loads((ROOT / "core/src/pam/data/config_table.json").read_text(encoding="utf-8"))
    return {v["name"]: v.get("default", "") for g in t["groups"] for v in g["vars"]}


def test_config_table_defaults_are_consistent():
    """配置表的站点、共享通道与下载地址引用相互一致；跨端源码不在这里解析。
    （2026-12：备用下载站 sslip.io 那条已下线，PAM_UPDATE_SITES / PAM_DIST_URL 只剩站点一条引用；安装包直链另走 dl.<站点域>。）"""
    d = _table_defaults()
    site, relay, share = d["PAM_SITE_URL"], d["PAM_RELAY_URL"], d["PAM_SHARE_RELAY_URL"]
    assert (site, relay, share) == ("https://familiar.yoliyoli.uk", "https://relay.yoliyoli.uk", "https://share.yoliyoli.uk")
    assert d["PAM_UPDATE_SITES"] == "${PAM_SITE_URL}" and d["PAM_DIST_URL"] == "${PAM_SITE_URL}/v1/app"
    assert re.search(r"https?://", d["PAM_UPDATE_SITES"]) is None, "更新站默认不再钉死第二条（备用线路下线后只剩站点引用）"
    assert d["PAM_FREE_COMPUTE_RELAY_URL"] == share and d["PAM_PUBLIC_BASE"] == "${PAM_SITE_URL}/v1/app"
    assert d["PAM_RELAY_JOIN_TOKEN"] == "familiar-join-v1", "登记口令默认是兼容口令（旧客户端 / 旧中继都认），不是空"


COMPAT_TOKEN_SHA256 = "bdd75286b0fa313506df0dad90ca2e61c2ef74efd113339be3c15eb01219769f"  # sha256("familiar-join-v1")，兼容口令；不在测试里写值本身
COMPAT_TOKEN_FILES = {  # 兼容口令允许出现在哪些源码里：每个文件一个理由；其余源码新写一律失败（测试 / 文档 / 说明文件另算，见下）
    "core/src/pam/data/config_table.json": "配置表默认值：Core、Android / 网页 / Windows 的构建、ops 脚本都从这里取",
    "relay/worker.js": "ALLOW_DEFAULT_JOIN_TOKEN=1 时中继除 PLATFORM_TOKEN 外也认它",
    "macos/Sources/PamMac/Endpoints.swift": "Mac 读不到配置表，没写口令时的内置默认",
    "android/app/src/main/java/dev/yoli/pam/Endpoints.kt": "BuildConfig 口令为空时的兜底，同 DEFAULT_SITE_URL",
    "web/src/lib/endpoints.ts": "构建没注入口令时的兜底，同 DEFAULT_SITE_URL",
    "core/scripts/install_core.sh": "安装脚本在 Core 之前运行，没写口令时的内置默认（DEF_JOIN_TOKEN）",
    "cli/data/install_core.sh": "npx @yoliyoli/familiar 随包带的同一份安装脚本",
}


def _is_doc_or_test(rel: Path) -> bool:
    parts = rel.parts
    return rel.suffix == ".md" or "docs" in parts or "tests" in parts or "Tests" in parts or "test" in parts or rel.name.startswith(("test_", "e2e_")) or rel.name.endswith((".test.ts", ".test.mjs", "Test.kt"))


def test_compat_join_token_only_where_registered():
    """历史口令 familiar-join-v1 是兼容口令：登记过的源码里必须有（保证各端真的默认发它），别的源码里不能新出现；测试和文档里提它是为了验证兼容。
    「哪些文件算源码」同样是 source_tree 的口径（.gitignore 命中不算）：打包产物里的副本本来就是登记过的那几个文件抄出去的，
    它们算进来只会让这条用例在做过构建的树上假红（windows/resources/Core/…、macos/build/…、web/dist/…）。"""
    word = re.compile(r"[A-Za-z0-9._-]{6,}")
    hits = set()
    for rel in source_tree.source_files(ROOT):
        p = ROOT / rel
        if not p.is_file() or p.stat().st_size > 3_000_000:
            continue
        if p.suffix in {".png", ".jpg", ".ico", ".icns", ".zip", ".apk", ".jar", ".gz", ".woff", ".woff2", ".pdf", ".svg", ".lock"}:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if any(hashlib.sha256(w.encode()).hexdigest() == COMPAT_TOKEN_SHA256 for w in set(word.findall(text))):
            hits.add(rel)
    stray = sorted(h for h in hits if h not in COMPAT_TOKEN_FILES and not _is_doc_or_test(Path(h)))
    assert not stray, "兼容口令出现在没登记的源码里（要么改读配置表，要么到 COMPAT_TOKEN_FILES 补一条带理由的登记）：" + "、".join(stray)
    missing = sorted(set(COMPAT_TOKEN_FILES) - hits)
    assert not missing, "登记了兼容口令的源码里找不到它（各端默认发的口令不一致了？）：" + "、".join(missing)


def test_relay_worker_has_no_fixed_official_address_or_default_token():
    w = (ROOT / "relay/worker.js").read_text(encoding="utf-8")
    assert "yoliyoli" not in w, "relay/worker.js 不能写死官方域名（register 返回的 relay_url 来自请求的主机）"
    assert "PLATFORM_TOKEN" in w and "ALLOW_DEFAULT_JOIN_TOKEN" in w, "口令来自 PLATFORM_TOKEN 密钥；兼容口令只在 ALLOW_DEFAULT_JOIN_TOKEN=1 时额外放行"
    for jsonc in ("relay/wrangler.jsonc", "relay/share/wrangler.jsonc"):
        t = (ROOT / jsonc).read_text(encoding="utf-8")
        assert "yoliyoli" not in t and "account_id" not in t.replace("// account_id", ""), f"{jsonc} 不写账号和域名"


def test_clients_have_no_runtime_address_layer_left():
    """各端没有「谁覆盖谁」的另一层：网页没有 localStorage 地址 / setRelayOverride，Android 没有运行时设置，Mac 不读环境变量 / UserDefaults / Info.plist 的地址键，Windows 壳不读旧环境变量名"""
    def code(rel: str) -> str:  # 不含整行注释（注释里会写「没有 xx 那一层」）
        return "\n".join(ln for ln in (ROOT / rel).read_text(encoding="utf-8").splitlines() if not ln.strip().startswith(("//", "#", "*", "/*")))

    web = code("web/src/lib/endpoints.ts")
    assert "localStorage" not in web and "setRelayOverride" not in web and "ALLOW_DEFAULT_JOIN_TOKEN" not in web
    kt = code("android/app/src/main/java/dev/yoli/pam/Endpoints.kt")
    assert "SharedPreferences" not in kt and "setUserRelay" not in kt and "ALLOW_DEFAULT_JOIN_TOKEN" not in kt
    sw = code("macos/Sources/PamMac/Endpoints.swift")
    assert "UserDefaults" not in sw and "ProcessInfo" not in sw and "forInfoDictionaryKey" not in sw and "ALLOW_DEFAULT_JOIN_TOKEN" not in sw
    win = code("windows/src/share-check.ts") + code("windows/src/main.ts")
    assert "SHARE_RELAY_ENV" not in win and "buildInfo.siteUrl" not in win and "process.env.PAM_UPDATE_SITES" not in win and "process.env.PAM_SITE_URL" not in win
    sr = code("core/src/pam/mesh/self_relay.py")
    assert "PLATFORM_TOKEN" not in sr and "os.environ" not in sr and "getenv" not in sr
    for rel in ("core/src/pam/mesh/self_relay.py", "core/src/pam/model/share_relay.py", "core/src/pam/model/share_receive.py"):
        t = code(rel)
        assert "os.environ" not in t and "os.getenv" not in t, f"{rel} 不能再从环境变量取地址"


# —— 「扫树根」两处对照：构建产物不算源码，真源码照旧算（D-ENV-3 / D-ENV-5）——
# 临时树用的是真仓库的 .gitignore（source_tree.copy_gitignores）：口径就那一份，测试不另写一份目录名单，
# 否则又回到「名单漏一项假红一次」的老路。
LEAK = 'RELAY = "https://relay.yoliyoli.uk"\n'  # 一行没登记过的官方地址
BUILD_OUTPUTS = ("web-dist-v1/assets", "web-dist-v1-en/assets", "windows/resources/Core/core/src", "out-linux/pkg", "macos/build/open")


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    source_tree.copy_gitignores(tmp_path, ROOT)
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return tmp_path


def test_build_outputs_in_tree_are_not_scanned(tmp_path):
    """树里做过一次构建（web 产物 rsync 成 web-dist-v1*/、windows 打包拷 Core、linux 打包落 out-*）不算命中：
    这些目录在 .gitignore 里，不是源码。没有 .git 的树（RC 归档）走同一套匹配器，所以分片机不再要人工排除。"""
    root = _tree(tmp_path, {f"{d}/bundle.js": LEAK for d in BUILD_OUTPUTS})
    assert _scan(root) == []


def test_real_source_with_official_address_is_still_caught(tmp_path):
    """没放松：同一棵树里构建产物被排除，真源码里新写官方地址照样红，并且指到具体那一行。"""
    root = _tree(tmp_path, {"web-dist-v1/assets/bundle.js": LEAK, "core/src/pam/api/leak.ts": LEAK})
    bad = _scan(root)
    assert len(bad) == 1 and bad[0].startswith("core/src/pam/api/leak.ts:1:"), bad


def test_git_work_tree_excludes_ignored_but_not_new_source(tmp_path):
    """有 .git 的开发机走 git 的判据：.gitignore 掉的产物不进（连 git add 都不用），工作区里新写、还没 add 的源码进。"""
    root = _tree(tmp_path, {"web-dist-v1/assets/bundle.js": LEAK, "core/src/pam/api/fresh.ts": LEAK})
    env = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "PATH": os.environ.get("PATH", "")}
    subprocess.run(["git", "init", "-q", "."], cwd=root, env=env, check=True, capture_output=True)
    bad = _scan(root)
    assert len(bad) == 1 and bad[0].startswith("core/src/pam/api/fresh.ts:1:"), bad
