# 发给模型的上下文窗口里的图片保留（docs/design/context-budget.md §9）：只有最新 keep 条带图消息保留图片，
# 更早的把图片换成一句说明。一轮里截图、贴图越攒越多，每一步都把全部图片再发一遍既费 token 又容易超窗。
# 只改请求副本，库里的消息不动。
# 库行里图片在两处：用户消息 meta.attachments 里 kind == "image" 的附件（上传的图），
# 或 content 为 JSON 多段内容（[{"type": "image_url", …}, …]）。两种都认。
from __future__ import annotations

import json
from typing import Any

OMITTED_NOTE = {
    "zh": "[较早的图片已省略，需要再看请让用户重新发送或重新读取]",
    "en": "[Earlier images were left out; ask the user to send them again or read them again if you need them]",
}


def _meta(row: dict) -> dict:
    raw = row.get("meta")
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}") or {}
    except (TypeError, ValueError):
        return {}


def _content_parts(row: dict) -> list | None:
    content = row.get("content")
    if isinstance(content, list):
        return content
    if isinstance(content, str) and content.startswith("[{"):
        try:
            parsed = json.loads(content)
        except ValueError:
            return None
        return parsed if isinstance(parsed, list) else None
    return None


def _is_image_part(part: Any) -> bool:
    return isinstance(part, dict) and part.get("type") == "image_url"


def has_images(row: dict) -> bool:
    if any(attachment.get("kind") == "image" for attachment in _meta(row).get("attachments") or [] if isinstance(attachment, dict)):
        return True
    parts = _content_parts(row)
    return bool(parts) and any(_is_image_part(part) for part in parts)


def _without_images(row: dict, note: str) -> dict:
    """去掉图片的副本：附件标 image_omitted（说明行照旧，不再附图）、多段内容里的图片块删掉，正文末尾补说明。"""
    copied = dict(row)
    meta = _meta(row)
    attachments = meta.get("attachments") or []
    if any(isinstance(attachment, dict) and attachment.get("kind") == "image" for attachment in attachments):
        marked_attachments = [{**attachment, "image_omitted": True} if isinstance(attachment, dict) and attachment.get("kind") == "image" else attachment
                              for attachment in attachments]
        new_meta = {**meta, "attachments": marked_attachments}
        copied["meta"] = new_meta if isinstance(row.get("meta"), dict) else json.dumps(new_meta, ensure_ascii=False)
    parts = _content_parts(row)
    if parts is not None and any(_is_image_part(part) for part in parts):
        kept_parts = [part for part in parts if not _is_image_part(part)] + [{"type": "text", "text": note}]
        copied["content"] = kept_parts if isinstance(row.get("content"), list) else json.dumps(kept_parts, ensure_ascii=False)
    else:
        text = copied.get("content") or ""
        copied["content"] = f"{text}\n{note}" if text else note
    return copied


# 出处：nanoMuse nanomuse/llm/vision.py keep_newest_images（GPL-3.0-or-later）；改为处理库行（meta.attachments / JSON 多段内容），说明分中英文
def keep_newest_images(rows: list[dict], keep: int, lang: str = "zh") -> list[dict]:
    """只有最新 keep 条带图消息保留图片，更早的带图消息换成去图副本并补一句说明；keep <= 0 时全保留。返回新列表，不改传入的行。"""
    if keep <= 0:
        return list(rows)
    with_images = [index for index, row in enumerate(rows) if has_images(row)]
    omitted_indexes = set(with_images[:-keep]) if len(with_images) > keep else set()
    if not omitted_indexes:
        return list(rows)
    note = OMITTED_NOTE.get(lang, OMITTED_NOTE["zh"])
    return [_without_images(row, note) if index in omitted_indexes else row for index, row in enumerate(rows)]
