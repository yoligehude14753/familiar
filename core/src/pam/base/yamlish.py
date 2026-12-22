# skill.yaml / connector.yaml / 关系页 frontmatter 的 YAML 读写。底层是 PyYAML：读写往返由库保证，不再手写子集解析。
# 与旧手写版保持一致的一处定制：不把 2026-10-28 这类值读成 date，一律当字符串（旧数据和调用方都按字符串用）。
# 用法：data = loads(text)；text = dumps({"name": "x", "amends": {"skill": "y"}})；读文件用 load_file(path)
from __future__ import annotations

import logging
import re
from pathlib import Path

import yaml

log = logging.getLogger(__name__)


class _PlainLoader(yaml.SafeLoader):
    """SafeLoader 去掉 timestamp 解析"""


_PlainLoader.yaml_implicit_resolvers = {
    first: [(tag, rx) for tag, rx in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


class YamlError(ValueError):
    """语法错误。继承 ValueError：调用方原有的 except ValueError 照常接住。"""


def _parse(text: str):
    try:
        return yaml.load(text or "", Loader=_PlainLoader)
    except yaml.YAMLError as e:
        raise YamlError(str(e)) from None


def loads(text: str) -> dict:
    """解析 YAML 文本；空文本或顶层不是映射给 {}。语法错误抛 YamlError（ValueError），只想跳过坏文件请用 load_file。"""
    data = _parse(text)
    return data if isinstance(data, dict) else {}


class _Dumper(yaml.SafeDumper):
    """带换行 / 控制字符（含 U+0085、U+2028、U+2029）的字符串一律写成双引号串：发射器会把它们转义成 \\N \\L \\P \\x..，
    一个值只占一行；不这样做 allow_unicode 会原样写出 U+0085，读回时被当成换行（C12-13 注入回归）。"""


_UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def _str(dumper: yaml.SafeDumper, value: str):
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style='"' if _UNSAFE.search(value) else None)


_Dumper.add_representer(str, _str)


def dumps(data: dict) -> str:
    # width 放大：长描述不折行，一个值写在一行里，人改文件时好找
    return yaml.dump(data, Dumper=_Dumper, allow_unicode=True, sort_keys=False, default_flow_style=False, width=1 << 16)


def load_file(path: Path) -> dict | None:
    """读一个 yaml 文件的唯一入口：读不了、解析失败都记 warning 给 None，调用方跳过这一份，不拖垮整张列表。
    顶层不是映射（含空文件）给 {}，与 loads 一致。"""
    try:
        return loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:  # ValueError 含 UnicodeDecodeError 与 YamlError
        log.warning("yaml 读不了，跳过 %s：%s", path, e)
        return None


def split_frontmatter(text: str) -> tuple[dict, str]:
    """'---\\nk: v\\n---\\nbody' -> ({k: v}, body)。没有 frontmatter 返回 ({}, text)；frontmatter 坏了当没有，正文照旧给出。"""
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", text or "", re.S)
    if not m:
        return {}, text or ""
    try:
        meta = loads(m.group(1))
    except YamlError as e:
        log.warning("frontmatter 解析失败，按无 frontmatter 处理：%s", e)
        meta = {}
    return meta, text[m.end():]


def with_frontmatter(meta: dict, body: str) -> str:
    return "---\n" + dumps(meta) + "---\n\n" + body.lstrip("\n")
