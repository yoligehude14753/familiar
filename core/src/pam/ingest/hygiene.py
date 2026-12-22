# 观察记录的入库卫生（0.3.9 C1 / C4）：
# 1. mac.fs 记什么：和 Mac 端 IngestFileRules（macos/Sources/PamMac/IngestDeny.swift）同一份规则——只记文档类文件；点目录、~/Library、
#    依赖 / 构建 / 缓存 / 临时目录、应用包不记；目录级只留 zone=repo（代码仓库根）、bulk（文件太多只记了最近的）和 media（图片 / 音视频太多只记一条）。
#    删除（file.removed）逐个文件一条，或目录级一条（zone=dir 整个目录没了 / bulk 一批删了很多）。
#    fs_filter 在 put_observations 入口用（丢从没入过库的东西的删除、单目录超过 MEDIA_DIR_CAP 的图片音视频）。
#    三份清单两边要一致，tests/test_ingest_hygiene.py 逐项比对 Swift 源码。
# 2. browser.visit 同一网址一天一条：新版 Mac 发来的条目 raw_ref = <浏览器>:<profile>:day:<日期>:<网址指纹>，put_observations 按它原地更新；
#    merge_visits 把已入库的「每次访问一条」（raw_ref = <浏览器>:<profile>:visit:<id>）按（来源, 浏览器配置, 网址, 天）并成同样形状的一条，
#    记访问次数 visits 和最近访问时间（observed_at）。可重复跑：没有可并的就什么都不改。
# 只动 source = mac.fs 的 file.* 和 kind = browser.visit 且 raw_ref 是上面两种形状的行，其它源、其它 kind 不碰。
from __future__ import annotations

import bisect
import hashlib
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..store.db import DB

FS_SOURCE = "mac.fs"
FS_SOURCES = (FS_SOURCE, "win.fs")  # Windows 壳的文件源（windows/src/ingest-files.ts）同一份规则，入口一样过 fs_filter
HOME_SKIP = ("Library", "AppData")  # 只在家目录那一层不进：Mac 的 ~/Library、Windows 的 AppData
FS_KINDS = ("file.meta", "file.dir_meta", "file.removed")
KEEP_ZONES = ("repo", "bulk", "media")
REMOVED_ZONES = ("dir", "bulk")  # 目录级的删除：整个目录没了 / 目录还在、一批删了很多
VISIT = "browser.visit"

# 不记的目录名（比较时不分大小写）
SKIP_DIRS = frozenset({
    "node_modules", "bower_components", "jspm_packages", "build", "dist", "target", "deriveddata", "pods", "carthage",
    "venv", "virtualenv", "site-packages", "__pycache__", "__macosx", "cache", "caches", "tmp", "temp", "logs", "pkg",
    "_actions", "_temp", "_tool", "_diag",
})
# 应用包及其它不往里看的 bundle（目录扩展名）
PACKAGE_EXTS = frozenset({
    "app", "photoslibrary", "photolibrary", "migratedphotolibrary", "aplibrary", "musiclibrary", "tvlibrary", "imovielibrary",
    "theater", "bundle", "framework", "xcarchive", "xcodeproj", "xcworkspace", "xcassets", "playground", "dsym", "kext",
    "plugin", "appex", "lproj", "nib", "storyboardc", "mlmodelc", "docset", "prefpane", "saver", "qlgenerator", "sparsebundle",
})
# 记的扩展名：文档 / 表格 / 演示 / PDF 与电子书 / 文本与笔记 / 网页存档与邮件 / 图片 / 音频 / 视频 / 压缩包与镜像 / 设计、三维与剪辑工程
DOC_EXTS = frozenset({
    "doc", "docx", "docm", "dot", "dotx", "odt", "rtf", "rtfd", "pages", "wps", "tex",
    "xls", "xlsx", "xlsm", "xlsb", "ods", "numbers", "csv", "tsv", "et",
    "ppt", "pptx", "pptm", "pps", "ppsx", "odp", "key", "dps",
    "pdf", "epub", "mobi", "azw3",
    "txt", "text", "md", "markdown", "mdx", "rst", "org", "ipynb", "srt", "xmind", "opml", "drawio",
    "html", "htm", "mhtml", "webarchive", "eml", "msg",
    "jpg", "jpeg", "png", "gif", "heic", "heif", "webp", "tif", "tiff", "bmp", "svg", "dng", "cr2", "cr3", "nef", "arw",
    "mp3", "m4a", "wav", "aac", "flac", "ogg", "opus", "aiff", "amr",
    "mp4", "mov", "m4v", "mkv", "avi", "webm", "wmv", "flv", "mpg", "mpeg",
    "zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst", "dmg", "iso",
    "psd", "psb", "ai", "sketch", "fig", "xd", "indd", "afdesign", "afphoto", "blend", "c4d", "fbx", "stl", "step", "stp",
    "dwg", "dxf", "3mf", "glb", "gltf", "usdz", "prproj", "aep", "drp", "fcpxml", "fcpbundle", "logicx", "band",
})

# DOC_EXTS 里的图片 / 音频 / 视频：一个目录多于 MEDIA_DIR_CAP 个，新版 Mac 只记一条 zone=media；旧版逐个报的入口最多收 MEDIA_DIR_CAP 个
MEDIA_EXTS = frozenset({
    "jpg", "jpeg", "png", "gif", "heic", "heif", "webp", "tif", "tiff", "bmp", "svg", "dng", "cr2", "cr3", "nef", "arw",
    "mp3", "m4a", "wav", "aac", "flac", "ogg", "opus", "aiff", "amr",
    "mp4", "mov", "m4v", "mkv", "avi", "webm", "wmv", "flv", "mpg", "mpeg",
})
MEDIA_DIR_CAP = 20
MIN_KEYNOTE_BYTES = 32 * 1024  # .key 普通文件小于这个字节数的当私钥，不记（同 IngestFileRules.minKeynoteBytes）
_ZONE = re.compile(r"(?:^|; )zone=(\w+)")
_SIZE = re.compile(r"(?:^|; )size=(\d+)(?:;|$)")
_VISITS = re.compile(r"(?:^|; )visits=(\d+)(?:;|$)")
DAY_REF = re.compile(r"^(?P<bp>.+):day:(?P<day>\d{4}-\d{2}-\d{2}):(?P<h>[0-9a-f]{16})$")
OLD_REF = re.compile(r"^(?P<bp>.+):visit:\d+$")


# ---------- mac.fs ----------
def ext(name: str) -> str:
    i = name.rfind(".")
    return name[i + 1:].lower() if i > 0 and i < len(name) - 1 else ""


def hidden(name: str) -> bool:
    return name.startswith(".") or name.startswith("~$")


def skip_dir(name: str, at_home: bool) -> bool:
    if hidden(name) or (at_home and name in HOME_SKIP):
        return True
    return name.lower() in SKIP_DIRS or ext(name) in PACKAGE_EXTS


def _meta(text: str) -> str:
    """Mac 端折在正文末尾的 `[meta] k=v; …` 行（没有就是空串）。"""
    i = text.rfind("\n[meta] ")
    return text[i + 8:] if i >= 0 else ""


def fs_keep(kind: str, text: str) -> bool:
    """mac.fs 的一条该不该留。text 第一行是路径（家目录下的写成 ~/…）；不是 file.* 的 kind 一律留。"""
    if kind not in FS_KINDS:
        return True
    comps = [c for c in text.split("\n", 1)[0].split("/") if c]
    at_home = bool(comps) and comps[0] == "~"
    if at_home:
        comps = comps[1:]
    if not comps:
        return False
    *dirs, name = comps
    for i, d in enumerate(dirs):
        if skip_dir(d, at_home and i == 0) or ext(d) in DOC_EXTS:  # 文档包（.pages / .key 目录）整个算一个文件，里面的不记
            return False
    if hidden(name):
        return False
    if kind == "file.dir_meta":
        m = _ZONE.search(_meta(text))
        return bool(m) and m.group(1) in KEEP_ZONES and not skip_dir(name, at_home and not dirs)
    if kind == "file.removed" and (m := _ZONE.search(_meta(text))):
        return m.group(1) in REMOVED_ZONES and not skip_dir(name, at_home and not dirs)
    if ext(name) == "key" and kind == "file.meta":
        m = _SIZE.search(_meta(text))
        if m and 0 < int(m.group(1)) < MIN_KEYNOTE_BYTES:  # 文档包形式的 Keynote 记的 size 是 0
            return False
    return ext(name) in DOC_EXTS


def _under(path: str, roots: set[str]) -> bool:
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        if path in roots:
            return True
    return False


def _live(db: "DB", source: str = FS_SOURCE) -> list[str]:
    """已入库的文件源（mac.fs / win.fs）文件 / 目录条目的 raw_ref（file://路径），排好序，供 _known 按前缀查。"""
    return sorted(r["raw_ref"] for r in db.all("SELECT raw_ref FROM observations WHERE source=? AND kind IN ('file.meta','file.dir_meta')"
                                              " AND raw_ref IS NOT NULL", (source,)))


def _known(refs: list[str], ref: str) -> bool:
    """ref 自己，或它下面有任何一条入过库。"""
    i = bisect.bisect_left(refs, ref)
    if i < len(refs) and refs[i] == ref:
        return True
    i = bisect.bisect_left(refs, ref + "/")
    return i < len(refs) and refs[i].startswith(ref + "/")


def _media_dir(kind: str, ref: str | None) -> str | None:
    """逐个记的图片 / 音视频所在目录的 raw_ref；别的条目是 None。"""
    if kind != "file.meta" or not ref or "/" not in ref:
        return None
    d, name = ref.rsplit("/", 1)
    return d if ext(name) in MEDIA_EXTS else None


def fs_filter(db: "DB", items: list[dict], source: str = FS_SOURCE) -> list[dict]:
    """put_observations 入口对文件源（mac.fs / win.fs）一批的过滤（挡还没升级的客户端）：fs_keep 之外，
    从没入过库的文件 / 目录的删除不收（删掉的临时 worktree、CI 检出每个文件一条，bugs-0.3.9.1 M2）；
    一个目录已经有 MEDIA_DIR_CAP 条逐个记的图片 / 音视频，再来的不收。"""
    out = [i for i in items if fs_keep(i["kind"], i["text"])]
    if not any(i["kind"] == "file.removed" or _media_dir(i["kind"], i.get("raw_ref")) for i in out):
        return out
    refs = _live(db, source)
    media: dict[str, int] = {}
    for r in refs:
        if d := _media_dir("file.meta", r):
            media[d] = media.get(d, 0) + 1
    keep = []
    for i in out:
        ref = i.get("raw_ref")
        if i["kind"] == "file.removed" and ref and not _known(refs, ref):
            continue
        if d := _media_dir(i["kind"], ref):
            if media.get(d, 0) >= MEDIA_DIR_CAP:
                continue
            media[d] = media.get(d, 0) + 1
        if i["kind"] != "file.removed" and ref:
            bisect.insort(refs, ref)
        keep.append(i)
    return keep


def is_day_visit(item: dict) -> bool:
    return item.get("kind") == VISIT and bool(item.get("raw_ref")) and bool(DAY_REF.match(item["raw_ref"]))


def _url(text: str) -> str:
    """正文是「标题\\n网址」或只有网址，后面可能跟 [meta] 行。"""
    i = text.rfind("\n[meta] ")
    body = text[:i] if i >= 0 else text
    return body.rsplit("\n", 1)[-1].strip()


def _visits(text: str) -> int:
    m = _VISITS.search(_meta(text))
    return int(m.group(1)) if m else 1


def _with_count(text: str, day: str, n: int) -> str:
    """把 day / visits 加进 [meta] 行，键的顺序和 Mac 端一致（按字母：browser, day, domain, …, url, visits）。"""
    i = text.rfind("\n[meta] ")
    if i < 0:
        return f"{text}\n[meta] day={day}; visits={n}"
    body, meta = text[:i], text[i + 8:]
    m = re.match(r"browser=[^;]*; ", meta)
    meta = f"{meta[:m.end()]}day={day}; {meta[m.end():]}" if m else f"day={day}; {meta}"
    return f"{body}\n[meta] {meta}; visits={n}"


def day_hash(source: str, ref: str, visits: int, last: float) -> str:
    """和 Mac 端同一个算法（BrowserObs.visit 的 hashKey → dedup_key → content_hash）：Mac 之后重发同一天同样的次数时不会再插一条。"""
    dedup = hashlib.sha256(f"{ref}|{visits}|{int(last)}".encode()).hexdigest()
    return hashlib.sha256(f"{source}\0{dedup}".encode()).hexdigest()


def merge_visits(db: "DB", tz: Any = None) -> dict:
    """已入库的 browser.visit 按（来源, 浏览器配置, 网址, 天）并成一条。天按 tz（用户时区）算；已经是按天形状的行以它的 raw_ref 为准。"""
    out = {"scanned": 0, "merged": 0, "deleted": 0}
    for src in [r["source"] for r in db.all("SELECT DISTINCT source FROM observations WHERE kind=?", (VISIT,))]:
        rows = db.all("SELECT o.id, o.observed_at, b.text, o.raw_ref FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.source=? AND o.kind=? ORDER BY o.observed_at, o.created_at", (src, VISIT))
        groups: dict[tuple[str, str, str], list[dict]] = {}
        for r in rows:
            ref = r["raw_ref"] or ""
            if m := DAY_REF.match(ref):
                r["day_ref"] = True
                key = (m["bp"], m["day"], m["h"])
            elif m := OLD_REF.match(ref):
                url = _url(r["text"])
                if not url.startswith(("http://", "https://")):
                    continue
                r["day_ref"] = False
                key = (m["bp"], datetime.fromtimestamp(r["observed_at"], tz).strftime("%Y-%m-%d"), hashlib.sha256(url.encode()).hexdigest()[:16])
            else:
                continue  # 不是 Mac 浏览历史的形状：不碰
            groups.setdefault(key, []).append(r)
            out["scanned"] += 1
        drop: list[tuple[str]] = []
        fix: list[tuple[str, str, str, str]] = []
        for (bp, day, h), g in groups.items():
            done = [r for r in g if r["day_ref"]]
            if done:
                if len(g) == 1:
                    continue
                # 已有按天的一条（次数是 Mac 数的当天绝对值，已经包含零散的那些）：留次数最多、最新的，其余删
                keep = max(done, key=lambda r: (_visits(r["text"]), r["observed_at"]))
            else:
                keep = g[-1]  # 最近一次访问那条：observed_at 就是最近访问时间，标题也是最新的
                ref = f"{bp}:day:{day}:{h}"
                fix.append((_with_count(keep["text"], day, len(g)), ref, day_hash(src, ref, len(g), keep["observed_at"]), keep["id"]))
            drop += [(r["id"],) for r in g if r is not keep]
            out["merged"] += 1 if len(g) > 1 else 0
        for i in range(0, max(len(drop), len(fix)), 2000):
            with db.write() as c:
                c.executemany("DELETE FROM observations WHERE id=?", drop[i:i + 2000])
                c.executemany("DELETE FROM observation_bodies WHERE obs_id=?", drop[i:i + 2000])
                for text, ref, digest, oid in fix[i:i + 2000]:
                    if c.execute("UPDATE OR IGNORE observations SET raw_ref=?, content_hash=? WHERE id=?", (ref, digest, oid)).rowcount:
                        c.execute("UPDATE observation_bodies SET text=? WHERE obs_id=?", (text, oid))
        out["deleted"] += len(drop)
    return out
