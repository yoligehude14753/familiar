#!/usr/bin/env python3
# 干什么：生成安装包自带的灵感目录 core/src/pam/data/inspiration-seed/（同外置站点格式的小站点：index.json + 图标 + 小包），新装的 Familiar 没联网也能看到灵感库、添加小包。
# 内容：公开条目（showcase / published）的完整目录项（catalog.json、卡片文案、媒体 sha256），卡片图（图标，没有图标的用海报），以及压缩后不超过 --max-package-kb 的包；
#   大包和 gif / 海报 / 视频不带，联网同步后从站点按 sha256 取（docs/design/inspiration-external.md）。
# 怎么跑：cd core && uv run python scripts/build_inspiration_seed.py [--catalog catalog/inspiration] [--out src/pam/data/inspiration-seed] [--max-package-kb 100]
#   内置目录 core/catalog/inspiration 有变化（或将来目录只在内容仓库时，用 --catalog 指向导出的包目录）后重跑一遍，提交生成的文件；同一份输入逐字节相同（--generated-at 固定时间）。
# 依赖：pam 包（本仓库 core/src）。
# 站点模式（--site）：生成官方站点上的完整目录（同一份 index 契约），给 ${PAM_SITE_URL}/v1/app/inspiration/ 用——全部公开条目的完整包（不设大小上限）、全部媒体
#   （gif / 海报 / 图标 / 视频），媒体地址带内容哈希 media/<id>/<sha16>-<文件名>（和包一样内容寻址，边缘可以 immutable 长期缓存）；
#   生成时先脱敏（inspiration_publish_rules.py：工作机路径、内部主机名 / 内网地址、账户名、个人邮箱换成通用占位，包里记的文件哈希同步改），再扫一遍输出：任何命中都失败（--report 写统计）。
#   默认模式（自带目录）同样脱敏。部署流程见 docs/design/inspiration-site-deploy.md、ops/inspiration_site.sh。
#   cd core && uv run python scripts/build_inspiration_seed.py --site --out ../site/public/v1/app/inspiration [--report /tmp/report.json]
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import shutil
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pam.base import yamlish  # noqa: E402
from pam.feeds.inspiration_catalog import MEDIA_KEYS, Catalog  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inspiration_publish_rules as rules  # noqa: E402


def texts(files: dict[str, bytes], summary: str) -> dict:
    """卡片文案：同 Inspiration._texts（skill.yaml 的 ui_summary_zh / ui_summary_en，SKILL.md 首个正文段）。files = 脱敏后的包文件。"""
    out: dict[str, str] = {}
    try:
        descriptor = yamlish.loads(files["skill.yaml"].decode("utf-8"))
    except (KeyError, UnicodeError, ValueError, TypeError):
        descriptor = None
    if isinstance(descriptor, dict):
        for key in ("zh", "en"):
            value = str(descriptor.get(f"ui_summary_{key}") or "").strip()
            if value:
                out[f"intro_{key}"] = value
    try:
        markdown = files["SKILL.md"].decode("utf-8")
    except (KeyError, UnicodeError):
        markdown = ""
    for block in re.split(r"\n[ \t]*\n", markdown):
        block = block.strip()
        if block and not re.match(r"(#|[-*+][ \t]|\d+[.)][ \t]|\||```|~~~|>|---)", block):
            out["description"] = " ".join(line.strip() for line in block.splitlines())
            break
    return out or {"description": summary}


def package_files(package: Path, skip: set[str]) -> tuple[dict[str, bytes], set[str]]:
    """包目录（不含媒体）的全部文件：相对路径 → 内容；另返回带可执行位的路径。__pycache__ / *.pyc / *.pyo 是运行包内脚本的副产物（含工作机路径、每台机器不同），不进包。"""
    files, executable = {}, set()
    for path in sorted(p for p in package.rglob("*") if p.is_file()):
        rel = path.relative_to(package).as_posix()
        if rel in skip or "__pycache__" in path.relative_to(package).parts or path.suffix in (".pyc", ".pyo"):
            continue
        files[rel] = path.read_bytes()
        if path.stat().st_mode & 0o111:
            executable.add(rel)
    return files, executable


def tar_files(name: str, files: dict[str, bytes], executable: set[str]) -> bytes:
    """文件表 → 确定性 tar.gz：成员按路径排序，时间、属主清零，根目录就是 <id>/。"""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT, encoding="utf-8") as tar:
        for rel in sorted(files):
            data = files[rel]
            info = tarfile.TarInfo(f"{name}/{rel}")
            info.size, info.mtime, info.uid, info.gid, info.uname, info.gname = len(data), 0, 0, 0, "", ""
            info.mode = 0o755 if rel in executable else 0o644
            tar.addfile(info, io.BytesIO(data))
    blob = bytearray(gzip.compress(raw.getvalue(), compresslevel=9, mtime=0))
    blob[9] = 0x13  # gzip 头第 10 字节 OS 码由 zlib 编译平台决定（macOS=19、Linux=3），不钉死则同一份输入在 Mac 与 daheng 上包哈希不同；钉成已提交自带目录用的 19
    return bytes(blob)


def build(catalog_root: Path, out: Path, max_package_kb: int, generated_at: str, site: bool = False) -> dict:
    """生成目录。公开内容（站点和自带目录同一套）都先过 inspiration_publish_rules.sanitize_files：文本里的工作机路径、内部主机名 / 内网地址、账户名、个人邮箱
    换成通用占位，包里记着的文件哈希同步改；index 里的 document 取脱敏后包内的 catalog.json（Core 要求两者完全相同）。二进制和媒体不改。"""
    catalog = Catalog(catalog_root)
    rows, kept, dropped = [], 0, 0
    sanitized = {"files_changed": 0, "files_rehashed": 0, "packages_touched": 0}
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for catalog_id in catalog._ids():
        try:
            document = catalog.get(catalog_id)  # 只收通过校验的公开条目
        except KeyError:
            continue
        package = catalog.package_dir(catalog_id)
        media = document.get("media") or {}
        paths = [media[k] for k in MEDIA_KEYS if isinstance(media.get(k), str)]
        files = {}
        for rel in paths:
            data = (package / rel).read_bytes()
            digest_m = hashlib.sha256(data).hexdigest()
            # 站点模式：地址带内容哈希（同一路径内容永不变）；自带目录保持原样（逐字节可复现，测试核对它）
            url_m = f"media/{catalog_id}/{digest_m[:16]}-{Path(rel).name}" if site else f"media/{catalog_id}/{rel}"
            files[rel] = {"url": url_m, "sha256": digest_m, "bytes": len(data)}
        raw_files, executable = package_files(package, set(paths))
        pkg_files, stats = rules.sanitize_files(raw_files)
        if stats["changed"] or stats["rehashed"]:
            sanitized["packages_touched"] += 1
            sanitized["files_changed"] += len(stats["changed"])
            sanitized["files_rehashed"] += len(stats["rehashed"])
        document = json.loads(pkg_files["catalog.json"].decode("utf-8"))
        blob = tar_files(catalog_id, pkg_files, executable)
        digest = hashlib.sha256(blob).hexdigest()
        url = f"packages/{catalog_id}-{digest[:16]}.tar.gz"
        if site or len(blob) <= max_package_kb * 1024:
            (out / "packages").mkdir(exist_ok=True)
            (out / url).write_bytes(blob)
            kept += 1
        else:
            dropped += 1
        card = media.get("icon") or media.get("poster")  # 卡片上的图（和 Web / 手机一样：有图标用图标，没有用海报）随包带，其余媒体联网后取
        for rel in (paths if site else [card] if isinstance(card, str) else []):  # 站点：全部媒体都放；自带目录：只放卡片图
            target = out / files[rel]["url"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(package / rel, target)
        entry = document["entry"]
        rows.append({"id": catalog_id, "version": entry["version"], "publish_state": entry["publish_state"], "public": True,
                     "package": {"url": url, "sha256": digest, "bytes": len(blob)}, "files": files,
                     "texts": texts(pkg_files, entry["summary"]), "document": document})
    version = hashlib.sha256()
    for row in rows:
        version.update(row["id"].encode() + b"\0" + row["package"]["sha256"].encode() + b"\0"
                       + b"".join(v["sha256"].encode() for _, v in sorted(row["files"].items())) + b"\n")
    index = {"schema_version": 1, "variant": "full", "catalog_version": version.hexdigest(), "generated_at": generated_at, "packages": rows}
    (out / "index.json").write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")
    return {"entries": len(rows), "packages_bundled": kept, "packages_remote_only": dropped, "sanitized": sanitized,
            "bytes": sum(p.stat().st_size for p in out.rglob("*") if p.is_file())}


def main() -> int:
    core = Path(__file__).resolve().parents[1]
    ap = argparse.ArgumentParser(description="生成安装包自带的灵感目录")
    ap.add_argument("--catalog", type=Path, default=core / "catalog/inspiration")
    ap.add_argument("--out", type=Path, default=core / "src/pam/data/inspiration-seed")
    ap.add_argument("--max-package-kb", type=int, default=100)
    ap.add_argument("--generated-at", default=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    ap.add_argument("--site", action="store_true", help="站点模式：全部包（不限大小）+ 全部媒体（地址带内容哈希）+ 输出扫描；--max-package-kb 无效")
    ap.add_argument("--report", type=Path, help="站点模式：把统计和扫描结果写成 JSON")
    a = ap.parse_args()
    result = build(a.catalog, a.out, a.max_package_kb, a.generated_at, site=a.site)
    if a.site:
        result["scan"] = rules.scan_dir(a.out)
        result["files"] = sum(1 for p in a.out.rglob("*") if p.is_file())
        if a.report:
            a.report.parent.mkdir(parents=True, exist_ok=True)
            a.report.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    if a.site and not result["scan"]["ok"]:  # 脱敏后还有命中（疑似密钥 / 路径 / 内部主机 / 个人信息）：站点不能发
        print(f"✗ 脱敏后的站点目录仍有命中 {result['scan']['hits']}：{result['scan']['found'][:5]}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
