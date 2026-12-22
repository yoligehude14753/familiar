# 外部来源的 XML（RSS / Atom、CalDAV 回应）统一从这里解析：限体积、拒绝实体声明和内部子集（防 billion laughs / 二次膨胀）。
# 标准库 xml.etree 不防这类攻击；不引入新依赖：这些来源本来就不需要自定义实体。
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

MAX_XML_BYTES = 5 << 20
_ENTITY = re.compile(rb"<!\s*ENTITY", re.I)
_SUBSET = re.compile(rb"<!\s*DOCTYPE[^>\[]*\[", re.I)


class UnsafeXML(ET.ParseError):
    """体积超限或带实体声明的 XML；是 ParseError 的子类，原来接 ParseError 的地方照旧处理。"""


def fromstring(data: bytes | str, max_bytes: int = MAX_XML_BYTES) -> ET.Element:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    if len(raw) > max_bytes:
        raise UnsafeXML(f"XML 太大（{len(raw)} 字节，上限 {max_bytes}）")
    head = raw[:4096]  # DOCTYPE 只能在文档开头；实体声明在内部子集里
    if _SUBSET.search(head) or _ENTITY.search(head):
        raise UnsafeXML("XML 带实体声明，不解析")
    return ET.fromstring(raw)
