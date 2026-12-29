# 内部模型通路的统一读侧隐私范围（RC6 G1）：屏蔽目录里的会话 / 观察整条不进，遗忘词 / 墓碑命中的句子按句剔除。
# 规则只读现有两份：guard.credpaths.blocked_folders(app)（data_dir/blocked_folders.json）与 mem.forget_block.snapshot；
# 一次加载成内存快照（含墓碑解禁时刻），后续判句不再逐句查库；不复制关键词表、不改用户原始存储。
# 宿主策略不可读时抛 PrivacyScopeUnavailable，由各通路停止发送模型请求（fail closed）。
from __future__ import annotations

import copy
import json
import ntpath
import os
import re
import sqlite3
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import unquote, urlparse

if TYPE_CHECKING:
    from ..app import App


class PrivacyScopeUnavailable(RuntimeError):
    """宿主隐私策略不可判定：调用方必须停掉该通路的模型请求，不能把坏策略当成空清单。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = str(reason)


_SENTENCE = re.compile(r"[^。！？!?…\n]*[。！？!?…\n]|[^。！？!?…\n]+")  # 与 annual familiar_context 同一按句口径（只切标点 / 换行，不切 .）
# 「不再记的话题」是给写记忆模型的指令，不是被忘掉的内容：它必须带着话题名，不能被按句剔除（否则模型就不知道不要记什么）。
_NO_RECORD_SENTENCE = re.compile(r"^\s*他说过不要记的话题：")
_POLICY_ERRORS = (OSError, ValueError, TypeError, RuntimeError, AttributeError, UnicodeError, sqlite3.Error)
SESSION_ENTITY = "privacy_session"  # agent_ingest/obs 写进 observation.entities 的完整会话元数据（cwd / 全量文件集 / 身份）


def mask_entity(entity: dict, mask: Callable[[Any], Any]) -> dict:
    """路径因密钥遮盖而不能再匹配原目录时，保留会话身份并标明路径不可判定。"""
    clean = mask(entity)
    if entity.get("type") == SESSION_ENTITY and any(clean.get(k) != entity.get(k) for k in ("cwd", "session_file", "files")):
        return {**clean, "type": SESSION_ENTITY, "paths_redacted": True}
    return clean


def _normalize_path(raw: Any, base: Any = None) -> str:
    """文件引用 / 节点键 / 普通路径 → 规范绝对路径；相对路径按 base（会话 cwd）解析。非路径返回空串。"""
    if not isinstance(raw, str):
        return ""
    s = raw.strip()
    if not s:
        return ""
    if s.startswith("node:"):
        parts = s.split(":", 2)
        if len(parts) == 3:
            s = parts[2].strip()
    if s.startswith("file://"):
        try:
            parsed = urlparse(s)
            s = unquote(parsed.path)
        except ValueError:
            return ""
    elif "://" in s:
        return ""
    if "#" in s:
        s = s.split("#", 1)[0]
    if s.startswith("~"):
        s = os.path.expanduser(s)
    win = bool(re.match(r"^[A-Za-z]:[\\/]", s) or s.startswith("\\\\"))
    if win:
        s = ntpath.normpath(s.replace("/", "\\")).replace("\\", "/")
        return s
    s = s.replace("\\", "/")
    if not s.startswith("/") and base:
        parent = _normalize_path(base)
        if parent and re.match(r"^[A-Za-z]:/", parent):
            return ntpath.normpath(ntpath.join(parent, s.replace("/", "\\"))).replace("\\", "/")
        if parent and parent.startswith("/"):
            s = os.path.join(parent, s)
    if not s.startswith("/"):
        return ""
    try:
        return os.path.normpath(s).replace("\\", "/")
    except (OSError, ValueError):
        return ""


def resolve_path(raw: Any, cwd: Any = None) -> str:
    """公共路径口径：去 file:// / node: / #片段，展开 ~，相对路径按 cwd 规范成绝对路径。"""
    return _normalize_path(raw, cwd)


def _path_key(value: str) -> str:
    """路径比较键：统一 /、去尾斜杠（根保留）、casefold；macOS / Windows 默认大小写不敏感。"""
    s = str(value or "").replace("\\", "/")
    return (s.rstrip("/") or "/").casefold()


def _real_path(path: str) -> str:
    try:
        return os.path.realpath(path).replace("\\", "/")
    except (OSError, ValueError):
        return path


def _load_blocked_dirs(app: "App") -> tuple[str, ...]:
    """严格读 blocked_folders.json：复用 credpaths.blocked_folders(app) 一次读取并校验结果。
    文件不存在 = 明确没有屏蔽目录；畸形 JSON / 非列表 / 非字符串项 / 读失败 = 不可判定，抛异常；
    列表里的相对路径与 credpaths 原口径一致忽略。"""
    try:
        from ..guard import credpaths

        raw = credpaths.blocked_folders(app)
    except (ImportError, *_POLICY_ERRORS) as e:
        raise PrivacyScopeUnavailable("blocked_dirs_unreadable") from e
    if not isinstance(raw, (list, tuple)) or any(not isinstance(x, str) for x in raw):
        raise PrivacyScopeUnavailable("blocked_dirs_unreadable")
    return tuple(dict.fromkeys(p for x in raw if (p := _normalize_path(x))))


def _load_forgotten(app: "App") -> tuple[tuple[str, ...], tuple[str, ...], tuple[tuple[str, float], ...]]:
    """严格读 forget_block.snapshot(app.db)（禁用表 + 活跃墓碑 + 带解禁时刻的墓碑）；读不到或形状不对就抛，不能退成空清单。"""
    try:
        from . import forget_block

        loaded = forget_block.snapshot(getattr(app, "db", None))
    except (ImportError, *_POLICY_ERRORS) as e:
        raise PrivacyScopeUnavailable("forgotten_unreadable") from e
    if not isinstance(loaded, (list, tuple)) or len(loaded) != 3:
        raise PrivacyScopeUnavailable("forgotten_unreadable")
    terms, exclude, released = loaded
    if not isinstance(terms, (list, tuple)) or not isinstance(exclude, (list, tuple)) or not isinstance(released, (list, tuple)):
        raise PrivacyScopeUnavailable("forgotten_unreadable")
    if any(not isinstance(x, str) for x in terms) or any(not isinstance(x, str) for x in exclude):
        raise PrivacyScopeUnavailable("forgotten_unreadable")
    aged: list[tuple[str, float]] = []
    for row in released:
        if not isinstance(row, (list, tuple)) or len(row) != 2 or not isinstance(row[0], str):
            raise PrivacyScopeUnavailable("forgotten_unreadable")
        when = row[1]
        if isinstance(when, bool) or not isinstance(when, (int, float)):
            raise PrivacyScopeUnavailable("forgotten_unreadable")
        aged.append((row[0], float(when)))
    return tuple(terms), tuple(exclude), tuple(aged)


class PrivacyScope:
    """一次调用内使用的只读策略快照：屏蔽目录 + 遗忘规则；fence_hit 按该条内容的时间判活跃 / 解禁墓碑。"""

    __slots__ = ("blocked_dirs", "terms", "exclude", "released", "_blocked_keys")

    def __init__(self, blocked_dirs: tuple[str, ...], terms: tuple[str, ...], exclude: tuple[str, ...],
                 released: tuple[tuple[str, float], ...] = ()):
        self.blocked_dirs = blocked_dirs
        self.terms = terms
        self.exclude = exclude
        self.released = released
        keys: list[str] = []
        for blocked in blocked_dirs:
            for variant in (blocked, _real_path(blocked)):
                if k := _path_key(variant):
                    keys.append(k)
        self._blocked_keys = tuple(dict.fromkeys(keys))

    def fingerprint(self) -> tuple:
        """缓存必须绑定同一份有效策略：任一规则 / 解禁时刻变化都不复用旧结果。"""
        return self.blocked_dirs, self.terms, self.exclude, self.released

    def path_blocked(self, value: Any, cwd: Any = None) -> bool:
        path = _normalize_path(value, cwd)
        if not path:
            return False
        keys = {_path_key(path), _path_key(_real_path(path))}
        for low in keys:
            for base in self._blocked_keys:
                if base == "/" or low == base or low.startswith(base + "/"):
                    return True
        return False

    def paths_blocked(self, values: Any, cwd: Any = None) -> bool:
        return any(self.path_blocked(f, cwd=cwd) for f in values or [] if isinstance(f, str) and f)

    def _meta_blocked(self, ent: dict, observation: dict | None = None) -> bool:
        if ent.get("paths_redacted"):
            return True
        base = ent.get("cwd") or (observation or {}).get("cwd") or (observation or {}).get("project")
        if self.path_blocked(ent.get("cwd")) or self.path_blocked(ent.get("session_file")):
            return True
        return self.paths_blocked(ent.get("files"), cwd=base)

    @staticmethod
    def _entities(entities: Any) -> list:
        if isinstance(entities, str):
            try:
                entities = json.loads(entities)
            except ValueError:
                return []
        return entities if isinstance(entities, list) else []

    def _observation_entities(self, observation: dict) -> list:
        return self._entities(observation.get("entities"))

    def _has_blocked_entity(self, observation: dict) -> bool:
        for ent in self._observation_entities(observation):
            if not isinstance(ent, dict):
                continue
            if ent.get("type") == SESSION_ENTITY and self._meta_blocked(ent, observation):
                return True
        return False

    def mentions_blocked(self, text: str) -> bool:
        """文本里出现被屏蔽目录的绝对路径（含 file:// 包装、反斜杠、URL 编码）即算命中。"""
        if not text or not self.blocked_dirs:
            return False
        raw = str(text).replace("\\", "/")
        views = [raw.casefold()]
        try:
            decoded = unquote(raw).casefold()
        except (ValueError, TypeError):
            decoded = ""
        if decoded and decoded != views[0]:
            views.append(decoded)
        for view in views:
            for needle in self._blocked_keys:
                if needle == "/":
                    if "/" in view:
                        return True
                    continue
                start = 0
                while True:
                    i = view.find(needle, start)
                    if i < 0:
                        break
                    before = view[i - 1] if i else ""
                    end = i + len(needle)
                    after = view[end] if end < len(view) else ""
                    if (not before or not (before.isalnum() or before == "_")) and (
                            not after or not (after.isalnum() or after in "_-.")):
                        return True
                    start = i + 1
        return False

    def session_blocked(self, session: dict) -> bool:
        """会话本身（工作目录 / 会话文件 / 引用）或它携带的文件路径落在屏蔽目录里：整条不读。"""
        base = session.get("cwd") or session.get("project")
        for key in ("key", "path", "project", "cwd", "ref", "url"):
            if self.path_blocked(session.get(key), cwd=base if key in ("key", "path", "ref", "url") else None):
                return True
        for key in ("files", "privacy_files", "pending_files"):
            if self.paths_blocked(session.get(key), cwd=base):
                return True
        return False

    def observation_blocked(self, observation: dict) -> bool:
        """观察的引用 / 文件实体 / 正文任一带屏蔽目录绝对路径：整条不送模型。"""
        if not isinstance(observation, dict):
            return True
        base = observation.get("cwd") or observation.get("project")
        if self.path_blocked(observation.get("cwd")) or self.path_blocked(observation.get("project")) or self.path_blocked(observation.get("raw_ref")):
            return True
        if self._has_blocked_entity(observation):
            return True
        if self.paths_blocked(observation.get("files"), cwd=base) or self.paths_blocked(observation.get("privacy_files"), cwd=base):
            return True
        for key in ("raw_ref", "path", "file_path", "cwd", "project", "url", "ref"):
            if self.path_blocked(observation.get(key), cwd=base):
                return True
        for ent in self._observation_entities(observation):
            value = ent.get("value") if isinstance(ent, dict) else ent
            if isinstance(value, str) and self.path_blocked(value, cwd=base):
                return True
        return self.mentions_blocked(str(observation.get("text") or ""))

    def sanitize_observation(self, observation: Any) -> dict | None:
        """整条被屏蔽则返回 None；否则返回清洗后的独立副本，模型/归并/缓存只拿副本，原对象不改。"""
        if not isinstance(observation, dict) or self.observation_blocked(observation):
            return None
        at = observation.get("observed_at") or observation.get("created_at")
        clean = copy.deepcopy(observation)
        text = observation.get("text")
        clean["text"] = self.scrub(text if isinstance(text, str) else ("" if text is None else str(text)), at=at)
        ents = observation.get("entities")
        if isinstance(ents, list):
            clean["entities"] = self._sanitize_entities(ents, at)
        elif isinstance(ents, str):
            try:
                parsed = json.loads(ents)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                clean["entities"] = json.dumps(self._sanitize_entities(parsed, at), ensure_ascii=False)
        return clean

    def sanitize_text(self, text: str, at: float | None = None, *, protect_no_record: bool = False) -> str:
        """与 scrub 同一实现：按当前策略快照清洗一段文字（供各模型输入面共用）。"""
        return self.scrub(text, at=at, protect_no_record=protect_no_record)

    def scrub_value(self, value: Any, at: float | None = None, *, protect_no_record: bool = False) -> Any:
        """递归清洗 dict / list / tuple / str 里的每一个字符串值，返回独立副本（不改原对象）。
        非字符串标量原样保留；键名保留（实体 type / path 等结构字段不能丢）。"""
        if isinstance(value, str):
            return self.scrub(value, at=at, protect_no_record=protect_no_record)
        if isinstance(value, dict):
            return {k: self.scrub_value(v, at=at, protect_no_record=protect_no_record) for k, v in value.items()}
        if isinstance(value, list):
            return [self.scrub_value(v, at=at, protect_no_record=protect_no_record) for v in value]
        if isinstance(value, tuple):
            return tuple(self.scrub_value(v, at=at, protect_no_record=protect_no_record) for v in value)
        return copy.deepcopy(value)

    def scrub_messages(self, messages: list[dict], at: float | None = None, *, protect_no_record: bool = False) -> list[dict]:
        """模型消息列表的统一清洗入口：返回独立副本，content / tool_calls（含嵌套块里的 text / alt）逐字符串 scrub。
        role / tool_call_id / message_id / name 等结构字段保持原样；原消息不改。"""
        out: list[dict] = []
        for msg in messages or []:
            if not isinstance(msg, dict):
                out.append(self.scrub_value(msg, at=at, protect_no_record=protect_no_record))
                continue
            item = dict(msg)
            if "content" in item:
                item["content"] = self.scrub_value(item["content"], at=at, protect_no_record=protect_no_record)
            if "tool_calls" in item and item["tool_calls"] is not None:
                item["tool_calls"] = self.scrub_value(item["tool_calls"], at=at, protect_no_record=protect_no_record)
            if isinstance(item.get("images"), list):
                item["images"] = self.scrub_images(item["images"], at=at, protect_no_record=protect_no_record)
            out.append(item)
        return out

    def scrub_images(self, images: list[dict] | None, at: float | None = None, *, protect_no_record: bool = False) -> list[dict] | None:
        """读图步骤的 images 块：只清洗文字字段（text / alt），图片数据 / URL 保持原样（不改原对象）。"""
        if not images:
            return images
        out: list[dict] = []
        for img in images:
            if isinstance(img, dict):
                item = dict(img)
                for key in ("text", "alt"):
                    if isinstance(item.get(key), str):
                        item[key] = self.scrub(item[key], at=at, protect_no_record=protect_no_record)
                if isinstance(item.get("image_url"), dict):
                    url = dict(item["image_url"])
                    if isinstance(url.get("detail"), str):
                        url["detail"] = self.scrub(url["detail"], at=at, protect_no_record=protect_no_record)
                    item["image_url"] = url
                out.append(item)
            else:
                out.append(self.scrub_value(img, at=at, protect_no_record=protect_no_record))
        return out

    def _sanitize_entities(self, ents: list, at: float | None) -> list:
        out: list = []
        for ent in ents:
            if isinstance(ent, dict):
                if ent.get("type") == SESSION_ENTITY:
                    item = self.scrub_value(ent, at=at)
                    item["type"] = SESSION_ENTITY
                    if isinstance(ent.get("files"), list):
                        item["files"] = [v for f in ent["files"] if isinstance(f, str) and (v := self.scrub(f, at=at)) and v.strip()]
                    if ent.get("paths_redacted"):
                        item["paths_redacted"] = True
                    out.append(item)
                    continue
                item = self.scrub_value(ent, at=at)
                if isinstance(ent.get("type"), str):
                    item["type"] = ent["type"]
                value = item.get("value")
                if isinstance(ent.get("value"), str) and not (isinstance(value, str) and value.strip()):
                    continue
                out.append(item)
            elif isinstance(ent, str):
                value = self.scrub(ent, at=at)
                if value.strip():
                    out.append(value)
        return out

    def _terms_at(self, at: float | None) -> tuple[str, ...]:
        if not self.released:
            return self.terms
        extra = [term for term, when in self.released if at is None or at <= when]
        if not extra:
            return self.terms
        return self.terms + tuple(term for term in dict.fromkeys(extra) if term not in self.terms)

    def scrub(self, text: str, at: float | None = None, *, protect_no_record: bool = False) -> str:
        """按快照逐句剔除：命中屏蔽路径或遗忘/墓碑（含解禁时间窗）的整句不要；脏文本才重组，干净原文逐字保留。
        默认连「不再记的话题」那句也按普通文本清洗：绝不能因为一句普通对话/跨会话文本带着这个前缀就绕过遗忘词
        与屏蔽路径过滤；只有受信任的内部记忆写回提示显式传 protect_no_record=True 时才保留那一句（路径仍照删）。"""
        if not isinstance(text, str) or not text:
            return ""
        try:
            from . import forget_block

            terms = self._terms_at(at)
            pieces = list(_SENTENCE.finditer(text)) or [re.match(r".*", text, re.S)]
            assert pieces[0] is not None
            dropped = False
            drop = [False] * len(pieces)
            protected = [protect_no_record and bool(_NO_RECORD_SENTENCE.match(m.group(0))) for m in pieces]
            for i, m in enumerate(pieces):
                if self.mentions_blocked(m.group(0)):
                    drop[i] = dropped = True
            visible = "".join(m.group(0) for i, m in enumerate(pieces) if not protected[i])
            if not dropped and self.mentions_blocked(visible):
                # 路径本身跨过句界 / 标点：逐片看不出时整条保守丢掉。
                return ""
            spans = forget_block.term_spans(text, terms, self.exclude)
            if not spans and terms and forget_block.term_hit(visible, terms, self.exclude):
                return ""
            for start, end in spans:
                hits = [i for i, m in enumerate(pieces) if m.start() < end and m.end() > start]
                if hits and all(protected[i] for i in hits):
                    continue
                for i, m in enumerate(pieces):
                    if not protected[i] and m.start() < end and m.end() > start:
                        drop[i] = dropped = True
            kept: list[str] = []
            for i, m in enumerate(pieces):
                if not drop[i]:
                    kept.append(m.group(0))
        except PrivacyScopeUnavailable:
            raise
        except _POLICY_ERRORS as e:
            raise PrivacyScopeUnavailable("forgotten_unreadable") from e
        return "".join(kept).strip() if dropped else text


def load(app: "App") -> PrivacyScope:
    """读一份宿主隐私快照。app=None / 无策略模块 / 策略读坏都抛 PrivacyScopeUnavailable（不降级成空清单）。"""
    if app is None:
        raise PrivacyScopeUnavailable("app_missing")
    return PrivacyScope(_load_blocked_dirs(app), *_load_forgotten(app))


__all__ = ["PrivacyScope", "PrivacyScopeUnavailable", "SESSION_ENTITY", "load", "resolve_path", "mask_entity"]
