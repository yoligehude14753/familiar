# 云浏览器「选文件卡」的纯函数（N11）：浏览器专家的 ask_files 入参 → 卡片负载、按 accept 筛候选、候选分页。不碰库、不碰页面。
# 卡上所有文字（说明、每个选项、不传）只来自模型：这里只做结构清洗，缺文字的丢掉，绝不补默认文字。
from __future__ import annotations

SOURCES = ("artifact", "upload", "device")  # Familiar 做出来的产物 / 用户传给过 Familiar 的文件 / 从这台设备选
PAGE_DEFAULT, PAGE_MAX = 30, 100


def _s(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def build_card(a: dict) -> dict | None:
    """ask_files 的入参清洗成卡片负载 {text, options: [{source, label}], cancel: {label}}。
    text 为空、或三个来源都没有 label：None（调用方回 bad_arguments、不出卡）；某个选项没有 label 就不下发；同一来源只留第一个；
    不传的 cancel_label 为空时不带 cancel。"""
    text = _s(a.get("text"))
    if not text:
        return None
    options, seen = [], set()
    for o in a.get("options") or []:
        if not isinstance(o, dict):
            continue
        src, label = _s(o.get("source")), _s(o.get("label"))
        if src in SOURCES and label and src not in seen:
            seen.add(src)
            options.append({"source": src, "label": label})
    if not options:
        return None
    card: dict = {"text": text, "options": options}
    if cancel := _s(a.get("cancel_label")):
        card["cancel"] = {"label": cancel}
    return card


def label_of(card: dict, source: str | None) -> str | None:
    """被点的那个选项的 label（source 为空 = 点的是「不传」，取 cancel.label）；卡上没有这一项 None。"""
    if not source:
        return (card.get("cancel") or {}).get("label") or None
    for o in card.get("options") or []:
        if o.get("source") == source:
            return o.get("label") or None
    return None


def accepts(accept: str, name: str, mime: str) -> bool:
    """input accept 的格式匹配：按扩展名（.pdf）、MIME 类型（image/*、application/pdf）；accept 为空不过滤。这是格式校验，不理解文字。"""
    toks = [t.strip().lower() for t in (accept or "").split(",") if t.strip()]
    if not toks:
        return True
    n, m = (name or "").lower(), (mime or "").lower()
    for t in toks:
        if t.startswith("."):
            if n.endswith(t):
                return True
        elif t.endswith("/*"):
            if m.startswith(t[:-1]):
                return True
        elif "/" in t and m == t:
            return True
    return False


def page(items: list[dict], limit, cursor) -> tuple[list[dict], str | None]:
    """按偏移分页：cursor 是上一页给的 next_cursor（字符串偏移），没有下一页返回 None。"""
    try:
        n = max(1, min(int(limit), PAGE_MAX)) if limit is not None else PAGE_DEFAULT
        start = max(0, int(cursor)) if cursor not in (None, "") else 0
    except (TypeError, ValueError) as ex:
        raise ValueError("limit / cursor 必须是整数") from ex
    out = items[start:start + n]
    return out, str(start + n) if start + n < len(items) else None


def norm_files(files) -> list[dict]:
    """set_upload_files 的 files：[{kind: "upload", file_id} | {kind: "artifact", artifact_id}]；形状不对 ValueError。"""
    if not isinstance(files, list):
        raise ValueError("files 必须是数组")
    out = []
    for f in files:
        if not isinstance(f, dict):
            raise ValueError("files 每一项必须是对象")
        kind = f.get("kind")
        key = {"upload": "file_id", "artifact": "artifact_id"}.get(kind)
        if key is None or not isinstance(f.get(key), str) or not f[key].strip():
            raise ValueError("files 每一项是 {kind: upload, file_id} 或 {kind: artifact, artifact_id}")
        out.append({"kind": kind, key: f[key].strip()})
    return out
