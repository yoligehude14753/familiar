#!/usr/bin/env python3
"""写 core/BUILD_INFO.json：{version, sha, url_scheme?, launchd_label?, app_name?, profile_id?, seed?, core_update_channel?}。
profile_id、seed 与 core_update_channel 取自编译好的配置档（profiles/out/<档>.json 的 id、core_seed 与 core.ota_channel）：Core 在新建 config.toml 时据 seed 写新装默认值（core/src/pam/conf/profile_seed.py）。
core_update_channel 是该档 Core 安装包的 manifest 渠道（端上 /v1/app/manifest 与每天一次的更新检查都按它取包）：空串 = 停用该档的 Core 更新渠道；非 open 档不得为 src（见 profiles/compile.py 的空串语义与这条校验）。
launchd_label / app_name / url_scheme 也取自同一个 identity 段（字段名固定：Core 的运行判定按 launchd_label / app_name 认「自己是哪个档的服务、装在哪个 app 里」）：
给了 --profile-json 就自动取，调用方不用再抄一遍；--url-scheme / --launchd-label / --app-name 显式给了就以显式值为准
（macOS 构建按变体传：open 档的 en 变体 app 名与档代表变体不同，identity 只代表 zh）。
identity 里还是 "@inject:<键>" 的值不写（真值未知，写占位符等于编身份），只往 stderr 提一句；构建包时该带覆盖层。
不给 --profile-json = 不写这几项（Core 按包内默认，即 open 档的值）。
用法：write_build_info.py <输出文件> --version V --sha S [--url-scheme X] [--profile-json profiles/out/<档>.json] [--launchd-label L] [--app-name N]"""
import argparse
import json
import sys
from pathlib import Path

INJECT_PREFIX = "@inject:"
IDENTITY_KEYS = ("url_scheme", "launchd_label", "app_name")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--version", required=True)
    ap.add_argument("--sha", default="")
    ap.add_argument("--url-scheme", default="")
    ap.add_argument("--profile-json", default="")
    ap.add_argument("--launchd-label", default="", help="macOS launchd label（默认取 identity.launchd_label）")
    ap.add_argument("--app-name", default="", help="配置档声明的 app 名（默认取 identity.app_name）")
    a = ap.parse_args(argv)
    explicit = {"url_scheme": a.url_scheme, "launchd_label": a.launchd_label, "app_name": a.app_name}
    info: dict = {k: v for k, v in explicit.items() if v}
    if a.profile_json:
        prof = json.loads(Path(a.profile_json).read_text(encoding="utf-8"))
        if not isinstance(prof.get("core_seed"), dict) or not prof.get("id"):
            print(f"{a.profile_json}：不是编译好的配置档（缺 id / core_seed）", file=sys.stderr)
            return 2
        core = prof.get("core")  # 本提交之前编译出来的档没有这一节
        if not isinstance(core, dict) or not isinstance(core.get("ota_channel"), str):
            print(f"{a.profile_json}：不是编译好的配置档（缺 core.ota_channel）", file=sys.stderr)
            return 2
        info["profile_id"] = prof["id"]
        info["seed"] = prof["core_seed"]
        info["core_update_channel"] = core["ota_channel"]
        identity = prof.get("identity") if isinstance(prof.get("identity"), dict) else {}
        for key in IDENTITY_KEYS:
            if explicit[key]:
                continue
            value = identity.get(key)
            if not isinstance(value, str) or not value:
                continue
            if value.startswith(INJECT_PREFIX):
                print(f"{a.profile_json}：identity.{key} 还是 {value}（构建时没补覆盖层），不写进 BUILD_INFO", file=sys.stderr)
                continue
            info[key] = value
    info = {"version": a.version, "sha": a.sha, **info}
    Path(a.out).write_text(json.dumps(info, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
