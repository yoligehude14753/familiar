#!/usr/bin/env python3
"""将与已核验的 dl.json 完全同 SHA-256 的中文渠道包挂上国内魔搭 OTA 镜像（兼容 v0.6.3–v0.6.4.3+ 全端）：

- 只信已发布/已核验的 dl.json（与 Worker /v1/app/cn/ 共用同一真源，绝不采信未完成上传的 dist-manifest.json）；
- 仅当 ota-manifest.json 与 dl.json 中对应条目的 64 位 sha256 严格一致、且 cn_url 是对应渠道合法魔搭 API 直链时才写入，
  避免轻量 OTA 包（与首装包 SHA 不同）误挂魔搭；
- 无论 dl.json 中对应渠道是缺失、null、格式异常还是 SHA 不一致，均先清除旧 mirror / cn_url，绝不残留过期镜像；
- macos-zh / android-cn：mirror 直接写魔搭 API 直链（v0.6.3+ Mac/Android 原生直连，零跳转且不撞 Noise 隧道）；
- windows-zh：mirror 写 <site>/v1/app/cn/<sha16>/windows-zh.exe（兼容 v0.6.3–v0.6.4.3 Windows 的 .exe 路径校验，
  Worker 与 Core 均对 /v1/app/cn/<sha16>/<file> 核对 sha16 后 302 跳魔搭），并同步记录 cn_url 供 Core 直连兜底；
- 英文渠道（macos-en / windows-en / android-global）与 core-src 不挂国内镜像，海外继续走主链。
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_TABLE = REPO_ROOT / "core" / "src" / "pam" / "data" / "config_table.json"

CN_KEYS: dict[str, tuple[str, str, bool]] = {
    # manifest key -> (dl.json group, dl.json channel, use_cn_redirect_for_legacy_win)
    "macos-zh": ("mac", "zh", False),
    "android-cn": ("android", "cn", False),
    "windows-zh": ("windows", "zh", True),
}
# 同一中文渠道在 dl.json / publish_public.sh 中可能使用首装别名（与 OTA 同 64 位 SHA-256 时合法，绝不跨渠道匹配英文/海外名）
CN_FILE_ALIASES: dict[str, tuple[str, ...]] = {
    "android-cn.apk": ("android-cn.apk", "familiar-android.apk"),
    "macos-zh.zip": ("macos-zh.zip", "familiar-mac.zip"),
    "windows-zh.exe": ("windows-zh.exe", "familiar-windows-zh.exe"),
}
_MS_RAW_PREFIX_RE = re.compile(
    r"^https://(?:www\.)?modelscope\.cn/api/v1/datasets/(?!\.\.?(?:/|$))[\w.-]+/(?!\.\.?(?:/|$))[\w.-]+/repo\?"
)
_MS_PATH_RE = re.compile(r"^/api/v1/datasets/(?!\.\.?(?:/|$))[\w.-]+/(?!\.\.?(?:/|$))[\w.-]+/repo$")
_OTA_FILE_RE = re.compile(r"^[A-Za-z0-9._-]+\.(?:apk|zip|exe|ipa|deb|AppImage)$")


def default_site_url() -> str:
    """从 PAM_SITE_URL 环境变量或全仓配置表 config_table.json 读取默认站点，不在此脚本硬编码官方域名。"""
    env_site = os.environ.get("PAM_SITE_URL", "").strip().rstrip("/")
    if env_site:
        return env_site
    try:
        table = json.loads(CONFIG_TABLE.read_text(encoding="utf-8"))
        for group in table.get("groups", []):
            for var in group.get("vars", []):
                if var.get("name") == "PAM_SITE_URL" and isinstance(var.get("default"), str):
                    return var["default"].strip().rstrip("/")
    except (OSError, ValueError):
        pass
    return ""


def _valid_ms_cn_url(raw: object, expected_name: str) -> str:
    if (not isinstance(raw, str) or not raw
            or not all(0x21 <= ord(c) <= 0x7e for c in raw)
            or "\\" in raw or "/file/master/" in raw
            or not _MS_RAW_PREFIX_RE.match(raw)):
        return ""
    if not expected_name or not _OTA_FILE_RE.fullmatch(expected_name):
        return ""
    try:
        p = urlsplit(raw)
        _ = p.port
    except ValueError:
        return ""
    if p.scheme != "https" or not p.hostname or p.username is not None or p.password is not None or p.fragment:
        return ""
    if ":" in p.netloc or p.hostname.lower() not in ("www.modelscope.cn", "modelscope.cn"):
        return ""
    if not _MS_PATH_RE.fullmatch(p.path):
        return ""
    qs = parse_qs(p.query, keep_blank_values=True)
    if any(k.lower() == "auth_key" for k in qs):
        return ""
    fps = qs.get("FilePath") or []
    if len(fps) != 1 or not fps[0] or ".." in fps[0] or "\\" in fps[0]:
        return ""
    allowed = CN_FILE_ALIASES.get(expected_name, (expected_name,))
    return raw if fps[0].rsplit("/", 1)[-1] in allowed else ""


def _valid_site_base(raw: str) -> str:
    base = (raw or "").strip().rstrip("/")
    if not base or not all(0x21 <= ord(c) <= 0x7e for c in base) or "\\" in base:
        return ""
    try:
        p = urlsplit(base)
        _ = p.port
    except ValueError:
        return ""
    if p.scheme != "https" or not p.hostname or p.username is not None or p.password is not None or p.query or p.fragment:
        return ""
    return base


def attach_cn_mirrors(manifest: dict, dl_doc: dict | None, site_base: str | None = None) -> dict:
    base = _valid_site_base(default_site_url() if site_base is None else site_base)
    out = json.loads(json.dumps(manifest))
    for key, (group, chan, use_redirect) in CN_KEYS.items():
        ent = out.get(key)
        if not isinstance(ent, dict):
            continue
        # 无论 dl_doc 中该渠道是否缺失/为 null/SHA 不符，先清掉旧 mirror/cn_url，绝不残留旧版镜像
        ent.pop("mirror", None)
        ent.pop("cn_url", None)
        grp = dl_doc.get(group) if isinstance(dl_doc, dict) else None
        dl_ent = grp.get(chan) if isinstance(grp, dict) else None
        if not isinstance(dl_ent, dict):
            continue
        sha = str(ent.get("sha256", "")).lower()
        dl_sha = str(dl_ent.get("sha256", "")).lower()
        if not re.fullmatch(r"[0-9a-f]{64}", sha) or sha != dl_sha:
            continue
        raw_file = str(ent.get("file", ""))
        try:
            fname = urlsplit(raw_file).path.rsplit("/", 1)[-1] if "://" in raw_file else raw_file
        except ValueError:
            continue
        cn_url = _valid_ms_cn_url(dl_ent.get("cn_url"), fname)
        if not cn_url:
            continue
        if use_redirect:
            if not base:
                continue
            ent["mirror"] = f"{base}/v1/app/cn/{sha[:16]}/{fname}"
            ent["cn_url"] = cn_url
        else:
            ent["mirror"] = cn_url
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="为 ota-manifest.json 的中文渠道挂接同 SHA 魔搭镜像")
    ap.add_argument("--manifest", required=True, type=Path)
    ap.add_argument("--dl-json", required=True, type=Path)
    ap.add_argument("--site", default=None, help="公开站点基址（默认取 PAM_SITE_URL 或 config_table.json）")
    ap.add_argument("--write", action="store_true", help="原地写回 --manifest（不传只打印）")
    args = ap.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    dl_doc = json.loads(args.dl_json.read_text(encoding="utf-8")) if args.dl_json.is_file() else {}
    updated = attach_cn_mirrors(manifest, dl_doc, args.site)
    text = json.dumps(updated, ensure_ascii=False, indent=1) + "\n"
    if args.write:
        tmp = args.manifest.with_suffix(args.manifest.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(args.manifest)
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
