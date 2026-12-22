# 送模型前把图片规整到这个模型安全的尺寸，并认出视觉服务端出错（设计 docs/design/vision-guard.md）。
# 尺寸能力表在 policies/vision.toml，config.toml [image_limits."<模型>"] 可按模型覆盖。LLMClient 发请求前调 fit_messages，
# 所以聊天附件、手机截图、看图、画像读截图、浏览器截图都走这一处；各路径原有的缩图照旧，这里只保证最后发出去的图对这个模型安全。
from __future__ import annotations

import base64
import fnmatch
import io
import logging
import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from . import design

log = logging.getLogger("pam.image_fit")
KEYS = ("patch", "max_pixels", "max_side", "min_side", "max_aspect")
DEFAULT = {"patch": 32, "max_pixels": 2_000_000, "max_side": 1568, "min_side": 64, "max_aspect": 8.0}
DEFAULT_PATTERNS = ("vision encoder", "image encoder", "picture reader", "image could not be read", "mmproj")


@dataclass(frozen=True)
class Limits:
    patch: int
    max_pixels: int
    max_side: int
    min_side: int
    max_aspect: float


def _pick(row: Any, where: str = "policies/vision.toml") -> dict:
    """一条规则里合法的键；写错的（0、负数、字符串）丢掉、用下一级的值，并记一次配置警告（N-D33-09）。"""
    if not isinstance(row, dict):
        return {}
    ok = {k: row[k] for k in KEYS if isinstance(row.get(k), (int, float)) and not isinstance(row.get(k), bool) and row[k] > 0}
    bad = [k for k in KEYS if k in row and k not in ok]
    if bad:
        from ..conf.config_check import warn

        warn(f"{where} 里 " + "、".join(f"{k} = {row[k]!r}" for k in bad) + " 写错了（要正数）；这几项按上一级的值运行")
    return ok


def limits_for(cfg: Any, model: str, upstream: str | None = None) -> Limits:
    """这个模型的图片上限：config.toml [image_limits."<模型名或别名>"] > policies/vision.toml 第一条 match 命中的 [[model]] > [default]，逐键回退。"""
    pol = design.policy("vision")
    got = {**DEFAULT, **_pick(pol.get("default", {}))}
    names = [n.lower() for n in (upstream, model) if n]
    for row in pol.get("model", []) or []:
        pats = [str(p).lower() for p in (row.get("match") or [])] if isinstance(row, dict) else []
        if any(fnmatch.fnmatchcase(n, p) for n in names for p in pats):
            got.update(_pick(row))
            break
    over = getattr(cfg, "image_limits", None) or {}
    for n in (model, upstream):
        if n and n in over:
            got.update(_pick(over[n], f'config.toml [image_limits."{n}"]'))
            break
    return Limits(patch=max(1, int(got["patch"])), max_pixels=int(got["max_pixels"]), max_side=int(got["max_side"]),
                  min_side=int(got["min_side"]), max_aspect=max(1.0, float(got["max_aspect"])))


def target_size(w: int, h: int, lim: Limits) -> tuple[tuple[int, int], tuple[int, int]]:
    """((补白后的画布宽, 高), (送出去的宽, 高))。画布：长宽比超上限时短边方向补白；送出去的宽高都是 patch 的倍数，
    像素数、长边不超上限，短边不小于下限（上限优先）。"""
    cw, ch = max(1, w), max(1, h)
    if cw > ch * lim.max_aspect:
        ch = math.ceil(cw / lim.max_aspect)
    elif ch > cw * lim.max_aspect:
        cw = math.ceil(ch / lim.max_aspect)
    p = lim.patch
    s = min(1.0, lim.max_side / max(cw, ch), math.sqrt(lim.max_pixels / (cw * ch)))
    s = max(s, lim.min_side / min(cw, ch))
    floor = max(p, math.ceil(lim.min_side / p) * p)
    cap = max(p, lim.max_side // p * p)
    tw = min(cap, max(floor, round(cw * s / p) * p))
    th = min(cap, max(floor, round(ch * s / p) * p))
    while tw * th > lim.max_pixels and max(tw, th) > p:
        if tw >= th:
            tw -= p
        else:
            th -= p
    return (cw, ch), (tw, th)


def _has_alpha(im) -> bool:
    try:
        if im.mode == "P":
            return "transparency" in im.info
        return im.mode in ("RGBA", "LA") and im.getchannel("A").getextrema()[0] < 255
    except Exception:  # noqa: BLE001
        return False


@lru_cache(maxsize=32)
def fit_url(url: str, lim: Limits) -> str:
    """data:image/...;base64 的图规整到 lim；已经合规的原样返回（不重压）。不是 data URL、解不开的原样返回，由服务端照旧处理。
    工具循环每一步都重发整段对话，同一张图按 (URL, 上限) 缓存。"""
    head, sep, b64 = url.partition(",")
    if not sep or not head.startswith("data:image/") or ";base64" not in head:
        return url
    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(base64.b64decode(b64))) as opened:
            turned = opened.getexif().get(0x0112, 1) not in (None, 0, 1)
            im = ImageOps.exif_transpose(opened)
            w, h = im.size
            (cw, ch), (tw, th) = target_size(w, h, lim)
            if (tw, th) == (w, h) and not turned:
                return url
            alpha = _has_alpha(im)
            im = im.convert("RGBA" if alpha else "RGB")
            if (cw, ch) != (w, h):
                canvas = Image.new(im.mode, (cw, ch), (255, 255, 255, 0) if alpha else (255, 255, 255))
                canvas.paste(im, ((cw - w) // 2, (ch - h) // 2))
                im = canvas
            if im.size != (tw, th):
                im = im.resize((tw, th), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            if alpha:
                im.save(out, format="PNG", optimize=True)
                mime = "image/png"
            else:
                im.save(out, format="JPEG", quality=85, optimize=True)
                mime = "image/jpeg"
    except Exception as e:  # noqa: BLE001  解不开的图原样送
        log.debug("image not fitted (%s); sent as is", e)
        return url
    log.debug("image %dx%d -> %dx%d (patch %d)", w, h, tw, th, lim.patch)
    return f"data:{mime};base64,{base64.b64encode(out.getvalue()).decode()}"


def has_images(messages: list[dict]) -> bool:
    return any(isinstance(m.get("content"), list) and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"])
               for m in messages)


def fit_messages(messages: list[dict], lim: Limits) -> list[dict]:
    """把消息里每个 image_url 规整到 lim。有改动时返回新列表（不改调用方的消息），没改动原样返回。"""
    out, changed = [], False
    for m in messages:
        content = m.get("content")
        if not isinstance(content, list):
            out.append(m)
            continue
        parts = []
        for p in content:
            iu = p.get("image_url") if isinstance(p, dict) and p.get("type") == "image_url" else None
            url = iu.get("url") if isinstance(iu, dict) else None
            if isinstance(url, str):
                fitted = fit_url(url, lim)
                if fitted is not url:
                    p = {**p, "image_url": {**iu, "url": fitted}}
                    changed = True
            parts.append(p)
        out.append({**m, "content": parts} if parts != content else m)
    return out if changed else messages


def vision_error(text: str | None) -> bool:
    """回包说的是视觉服务端出错（图片编码器挂了 / 起不来），不是请求本身的问题。关键词在 policies/vision.toml [errors] patterns。"""
    t = (text or "").lower()
    pats = design.policy("vision").get("errors.patterns", list(DEFAULT_PATTERNS)) or DEFAULT_PATTERNS
    return any(str(p).lower() in t for p in pats)


def cool_s() -> float:
    return float(design.policy("vision").get("errors.cool_s", 120))
