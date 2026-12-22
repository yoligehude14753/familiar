# 压缩包内容（media-file-packages MF-04）：只读 .zip，列条目、流式取单个成员，不落盘、不解压到工作区。
# 用法：entries(path) -> {entries, total, truncated}；open_member(path, member) -> (ZipFile, ZipInfo)，调用方读完关掉 ZipFile。
# 约束（C12-08）：本模块永不把成员解压落盘；_unsafe 只用来给条目打 unsafe 标记，调用方若要落盘必须自己再做路径落点校验（resolve 后在目标目录内）。
# 依赖：只用标准库 zipfile。错误：BadArchive（不是 zip / 损坏）、MemberError(code)（not_found / unsafe / encrypted / too_large）。
from __future__ import annotations

import zipfile
from pathlib import Path, PurePosixPath

MAX_ENTRIES = 2000  # 列表上限，多了 truncated
MAX_MEMBER = 200 * 1024 * 1024  # 单个成员解压后上限
MAX_RATIO = 100  # 压缩比上限（只对解压后 >1 MiB 的成员检查，小文本压缩比高是正常的）
RATIO_FLOOR = 1 << 20
ARCHIVE_EXT = {".zip"}


class BadArchive(Exception):
    pass


class MemberError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def is_zip(name: str) -> bool:
    return Path(name).suffix.lower() in ARCHIVE_EXT


def _name(info: zipfile.ZipInfo) -> str:
    """UTF-8 标志位有就用 zipfile 已解好的名字；没有时 zipfile 按 cp437 解，还原字节后先试 UTF-8 再试 gbk（Windows 中文压缩包）。"""
    if info.flag_bits & 0x800:
        return info.filename
    try:
        raw = info.filename.encode("cp437")
    except UnicodeEncodeError:
        return info.filename
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return info.filename


def _unsafe(name: str) -> bool:
    n = name.replace("\\", "/")
    return n.startswith("/") or ".." in PurePosixPath(n).parts or (len(n) > 1 and n[1] == ":") or "\x00" in n


def _open(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError, ValueError) as e:
        raise BadArchive(str(e)) from None


def too_large(size: int, csize: int) -> bool:
    """成员读不读得：解压后超上限，或解压后 >1 MiB 且压缩比超限（疑似压缩炸弹）。open_member 拒绝用它、列表里的 too_large 标志也用它，口径只此一处。"""
    return size > MAX_MEMBER or (size > RATIO_FLOOR and size > MAX_RATIO * max(csize, 1))


def entries(path: Path) -> dict:
    """条目列表：path（解码后的名字）、size（解压后）、csize、dir、encrypted、unsafe、too_large（/member 会回 too_large，页面据此灰显）、ext。"""
    with _open(path) as z:
        infos = z.infolist()
        out = []
        for info in infos[:MAX_ENTRIES]:
            name = _name(info)
            is_dir = info.is_dir()
            out.append({"path": name.rstrip("/") if is_dir else name, "size": info.file_size, "csize": info.compress_size, "dir": is_dir,
                        "encrypted": bool(info.flag_bits & 0x1), "unsafe": _unsafe(name), "too_large": not is_dir and too_large(info.file_size, info.compress_size),
                        "ext": "" if is_dir else PurePosixPath(name).suffix.lower().lstrip(".")})
        return {"entries": out, "total": len(infos), "truncated": len(infos) > MAX_ENTRIES}


def count(path: Path) -> int | None:
    """文件条目数（不含目录）；不是 zip 返回 None。"""
    try:
        with _open(path) as z:
            return sum(1 for i in z.infolist() if not i.is_dir())
    except BadArchive:
        return None


def open_member(path: Path, member: str) -> tuple[zipfile.ZipFile, zipfile.ZipInfo]:
    """按解码后的名字找成员并做安全检查；返回打开的 ZipFile（调用方负责关）和 ZipInfo。"""
    z = _open(path)
    try:
        info = next((i for i in z.infolist() if _name(i) == member and not i.is_dir()), None)
        if info is None:
            raise MemberError("not_found")
        if _unsafe(member):
            raise MemberError("unsafe")
        if info.flag_bits & 0x1:
            raise MemberError("encrypted")
        if too_large(info.file_size, info.compress_size):
            raise MemberError("too_large")
        return z, info
    except BaseException:
        z.close()
        raise
