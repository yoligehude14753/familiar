# 图片文件头里的宽高（media-images M3）：PNG/GIF/JPEG/WebP，不引图像库；JPEG 读 EXIF Orientation，5–8 交换宽高（按显示方向给）。
# 用法：image_size(path) -> (w, h) | None；CHAT_IMAGE_EXT 是 widget.create_image 收的后缀（两端聊天里都能直接画的）。
from __future__ import annotations

import struct

CHAT_IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp"}
_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def _exif_orientation(seg: bytes) -> int:
    """APP1 段内容（不含长度）里的 Orientation（0x0112），没有返回 1。"""
    if seg[:6] != b"Exif\x00\x00" or len(seg) < 14:
        return 1
    t = seg[6:]
    e = "<" if t[:2] == b"II" else ">" if t[:2] == b"MM" else None
    if not e:
        return 1
    try:
        off = struct.unpack(e + "I", t[4:8])[0]
        n = struct.unpack(e + "H", t[off:off + 2])[0]
        for k in range(n):
            p = off + 2 + 12 * k
            tag, typ = struct.unpack(e + "HH", t[p:p + 4])
            if tag == 0x0112 and typ == 3:
                return struct.unpack(e + "H", t[p + 8:p + 10])[0]
    except struct.error:
        pass
    return 1


def image_size(path) -> tuple[int, int] | None:
    """读文件头 64 KB 得宽高；认不出返回 None，端上先按 4:3 占位、加载后按真实比例重排。"""
    try:
        with open(path, "rb") as f:
            h = f.read(64 * 1024)
    except OSError:
        return None
    if h[:8] == b"\x89PNG\r\n\x1a\n" and len(h) >= 24:
        return struct.unpack(">II", h[16:24])
    if h[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", h[6:10])
    if h[:4] == b"RIFF" and h[8:12] == b"WEBP":
        if h[12:16] == b"VP8X":
            return 1 + int.from_bytes(h[24:27], "little"), 1 + int.from_bytes(h[27:30], "little")
        if h[12:16] == b"VP8 ":
            w, hh = struct.unpack("<HH", h[26:30])
            return w & 0x3FFF, hh & 0x3FFF
        if h[12:16] == b"VP8L":
            b = int.from_bytes(h[21:25], "little")
            return (b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1
    if h[:2] == b"\xff\xd8":
        i, ori = 2, 1
        while i + 9 < len(h):
            if h[i] != 0xFF:
                i += 1
                continue
            m = h[i + 1]
            ln = struct.unpack(">H", h[i + 2:i + 4])[0]
            if m == 0xE1 and ori == 1:
                ori = _exif_orientation(h[i + 4:i + 2 + ln])
            if m in _SOF:
                hh, w = struct.unpack(">HH", h[i + 5:i + 9])
                return (hh, w) if ori in (5, 6, 7, 8) else (w, hh)
            i += 2 + ln
    return None
