#!/usr/bin/env python3
"""干什么：Android App Links 的验签文件与站点拉起 App 用的 scheme 都由配置档生成，仓库里不再有第二份手写副本。

三份生成物，内容只由 profiles/<档>.toml 的 identity 段 + proto/android_signing.json 决定：
  site/public/.well-known/assetlinks.json   站点 Worker 在 familiar.yoliyoli.uk 上直接吐这份（Android 验签读它）
  web/public/.well-known/assetlinks.json    同一份内容，随 web 构建进 dist：Core 自己托管该主机名、没有 Worker 时读它
  site/public/_site/identity.js             window.FAMILIAR_IDENTITY：站点页面拉起 App 用的 scheme（站点里不写 scheme 字面量）

为什么 assetlinks 是「并集」而不是按档 / 按 host 拆文件：Android 的 Asset Links 协议对每个 host 只有一个
/.well-known/assetlinks.json，一条 statement = 一个包名，系统只取自己那个包名的条目，别的条目一律不影响它。
所以同一台手机上并存的几个包、指向同一个 host（familiar.yoliyoli.uk：站点 Worker 与 Core 共用这个主机名），
只能写在同一份文件里；拆开反而会让「谁的文件生效」取决于谁最后部署。指纹对所有渠道相同（同一把签名），
重复列出同一指纹不构成冲突。internal / parallel 是内部渠道，不进公开文件。

指纹只有一处：proto/android_signing.json。schema 1 里当前签名在 sha256_cert_fingerprints，
换签前的历史签名在 previous_sha256_cert_fingerprints；App Links 的每个包名都要同时带这两组，
新旧版 APK 才能同时验证站点关联。覆盖升级另由 APK 内的轮换证明授权。两个数组各自校验格式并去重，再按
「当前在前、历史在后」合并；任一组缺失 / 为空 / 格式不对都算不变量坏了，退出码 2（不拿空数组兜底）。
换签名改那个文件、重跑本脚本，两份 assetlinks.json 一起变。

怎么跑：python3 ops/ci/gen_site_assets.py            重新生成三份
        python3 ops/ci/gen_site_assets.py --check    和仓库里的生成物不一致就退出码 1（--check 不写文件）
档集合 = profiles/*.toml 的 stem 排序（新增一档自动进集合）；公开文件只列白名单里的档，白名单外的档给一行告警。
公开档（open / official-cn / official-global）的 identity 与 android 段都是字面量，所以 --check 在没有覆盖层的机器上照样能跑：
调用 compile.py 时固定带 --allow-missing-inject 且只传白名单环境变量（PATH / HOME / LANG / TMPDIR，不继承 $FAMILIAR_OVERLAY_DIR
与 $FAMILIAR_INJECT_*），只读 identity / android 两段，其余缺的 @inject 与这里无关。
契约不合规（指纹格式不对、公开档的 android 包名还是 @inject、某档缺 android 段）一律退出码 2，且不写任何文件。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SIGNING = ROOT / "proto/android_signing.json"
OUT_SITE_AL = "site/public/.well-known/assetlinks.json"
OUT_WEB_AL = "web/public/.well-known/assetlinks.json"
OUT_IDENTITY_JS = "site/public/_site/identity.js"
NOTE = "由 ops/ci/gen_site_assets.py 从 profiles/<档>.toml 的 identity 段 + proto/android_signing.json 生成，不要手改"

# 进公开文件的档：identity.js 里的键 → 档名。键是页面能用的短名，档名是 profiles/ 里的文件名。
# 这是一份白名单（公开文件只列对外的档），不是档集合：档集合是 profiles/*.toml 的 stem 排序，
# 白名单里的档必须在那个集合里，白名单外的档（internal / parallel / 以后新加的）一行告警、不进公开文件。
PUBLIC_PROFILES = (("open", "open"), ("official", "official-cn"), ("officialGlobal", "official-global"))
PROFILES = tuple(sorted(p.stem for p in (ROOT / "profiles").glob("*.toml")))
PUBLIC_IDS = tuple(pid for _, pid in PUBLIC_PROFILES)
# 调 compile.py 时只传这些环境变量：$FAMILIAR_OVERLAY_DIR / $FAMILIAR_INJECT_* 一律不继承，
# 公开档的身份本来就是字面量，生成物不该随机器上的私有覆盖层变。
CHILD_ENV_KEYS = ("PATH", "HOME", "LANG", "TMPDIR")
RELATION = "delegate_permission/common.handle_all_urls"
FINGERPRINT = re.compile(r"^[0-9A-F]{2}(?::[0-9A-F]{2}){31}$")
# 当前签名在前、历史签名在后：保持生成结果稳定。
FINGERPRINT_KEYS = ("sha256_cert_fingerprints", "previous_sha256_cert_fingerprints")
INJECT = "@inject:"


def die(msg: str) -> None:
    print(f"ops/ci/gen_site_assets.py：{msg}", file=sys.stderr)
    sys.exit(2)


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        die(f"{path.relative_to(ROOT)} 读不出来：{e}")


def fingerprints() -> list[str]:
    """签名事实：proto/android_signing.json 的当前 + 历史指纹，合并成 App Links 的指纹列表。

    两个数组分别校验（非空、每项是 XX:…:XX 形式的 SHA-256）并去重，再按当前在前、历史在后的顺序合并；
    合并时同样去重。缺字段 / 空数组 / 格式错就是不变量坏了，直接退出 2，不拿空数组或只取当前兜底。
    """
    doc = read_json(SIGNING)
    if doc.get("schema") != 1:
        die(f"{SIGNING.relative_to(ROOT)}: schema 只认 1，现在是 {doc.get('schema')!r}")
    merged: list[str] = []
    seen: set[str] = set()  # 跨两个数组也去重：同一个指纹既在当前又在历史里只输出一次
    for key in FINGERPRINT_KEYS:
        fps = doc.get(key)
        if not isinstance(fps, list) or not fps:
            die(f"{SIGNING.relative_to(ROOT)}: {key} 要是非空数组")
        for f in fps:
            if not isinstance(f, str) or not FINGERPRINT.match(f):
                die(f"{SIGNING.relative_to(ROOT)}: {key} 里的指纹 {f!r} 不是 XX:…:XX 形式的 SHA-256")
            if f not in seen:
                seen.add(f)
                merged.append(f)
    return merged


def profile_json(profile: str) -> dict:
    """跑一遍 compile.py 拿整份结果：identity 段与 android.<变体>.app_id 都在里面。

    用 --out 落成文件再读，不走 --get（--get 打印的是 Python 的 repr，不是 JSON，读回来就没有单一来源可言）。
    --allow-missing-inject：本脚本只读 identity / android 段，公开档的这些字段是字面量；其余 @inject 缺不缺跟 assetlinks 无关。
    """
    with tempfile.TemporaryDirectory(prefix="site-assets-") as td:
        r = subprocess.run(
            [sys.executable, str(ROOT / "profiles/compile.py"), "--profile", profile,
             "--allow-missing-inject", "--out", td, "--quiet"],
            capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=str(ROOT),
            env={k: os.environ[k] for k in CHILD_ENV_KEYS if k in os.environ})
        if r.returncode != 0:
            die(f"compile.py --profile {profile} 失败：{(r.stderr or r.stdout).strip()}")
        return json.loads((Path(td) / f"{profile}.json").read_text(encoding="utf-8"))


def warn_outside_whitelist() -> None:
    """白名单外的档给一行告警：档集合来自 profiles/*.toml（新档自动进集合），但公开文件只列白名单里的档。"""
    for pid in PROFILES:
        if pid not in PUBLIC_IDS:
            print(f"告警：档 {pid} 不在公开白名单（{'/'.join(PUBLIC_IDS)}）里，assetlinks / identity.js 不列它", file=sys.stderr)


def collect() -> tuple[list[str], dict]:
    """公开档 → (assetlinks 的包名列表, identity.js 的内容)。两个生成物读同一遍档，不会各读一次各错一次。"""
    packages: list[str] = []
    schemes: dict[str, str] = {}
    for key, profile in PUBLIC_PROFILES:
        data = profile_json(profile)
        ident = data.get("identity") or {}
        scheme = ident.get("url_scheme")
        if not isinstance(scheme, str) or not scheme:
            die(f"档 {profile}: identity.url_scheme 是空的，页面就拉不起这一档的包")
        if INJECT in scheme:
            die(f"档 {profile}: identity.url_scheme 还是 {scheme}，没有真实值就不能生成站点 scheme")
        schemes[key] = scheme
        variants = (ident.get("variants") or {}).get("android") or []
        if not variants:
            die(f"档 {profile}: identity.variants.android 是空的，公开档必须有 Android 变体（没有就不该列进公开文件）")
        android = data.get("android") or {}
        for v in variants:
            app_id = (android.get(v) or {}).get("app_id")
            if not isinstance(app_id, str) or not app_id:
                die(f"档 {profile} 的 android.{v}.app_id 是空的")
            if INJECT in app_id:
                die(f"档 {profile} 的 android.{v}.app_id 还是 {app_id}：没补全就不能写进公开的 assetlinks")
            if app_id not in packages:
                packages.append(app_id)
    if not packages:
        die("一条包名都没收集到")
    identity = {"schemes": schemes, "default": schemes[[k for k, _ in PUBLIC_PROFILES][0]]}
    return packages, identity


def render(packages: list[str], identity: dict) -> dict[str, str]:
    fps = fingerprints()
    statements = [{"relation": [RELATION],
                   "target": {"namespace": "android_app", "package_name": pkg, "sha256_cert_fingerprints": fps}}
                  for pkg in packages]
    assetlinks = json.dumps(statements, ensure_ascii=False, indent=2) + "\n"
    identity_js = f"// {NOTE}\nwindow.FAMILIAR_IDENTITY = {json.dumps(identity, ensure_ascii=False, indent=2)}\n"
    return {OUT_SITE_AL: assetlinks, OUT_WEB_AL: assetlinks, OUT_IDENTITY_JS: identity_js}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成 / 校验 Android App Links 验签文件与站点深链 scheme。")
    ap.add_argument("--check", action="store_true", help="只比对仓库里的生成物，不一致退出码 1（不写文件）")
    a = ap.parse_args(argv)
    missing = [pid for pid in PUBLIC_IDS if pid not in PROFILES]
    if missing:
        die(f"公开白名单里的档在 profiles/ 里找不到：{missing}")
    warn_outside_whitelist()
    packages, identity = collect()
    files = render(packages, identity)
    if a.check:
        stale = [rel for rel, text in files.items()
                 if not (ROOT / rel).is_file() or (ROOT / rel).read_text(encoding="utf-8") != text]
        if stale:
            print("和配置档 / 签名不一致，运行 python3 ops/ci/gen_site_assets.py：\n  " + "\n  ".join(stale), file=sys.stderr)
            return 1
        print(f"站点资产：一致（assetlinks {len(packages)} 个包名：{', '.join(packages)}；"
              f"scheme {'/'.join(identity['schemes'].values())}）")
        return 0
    for rel, text in files.items():
        (ROOT / rel).write_text(text, encoding="utf-8")
    print(f"站点资产：已生成 {len(files)} 份（assetlinks {len(packages)} 个包名：{', '.join(packages)}；"
          f"默认 scheme {identity['default']}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
