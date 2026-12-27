# Frozen v1 inspiration packages: validation, public entries and declared assets.
# Usage: Catalog(root).entries(), Catalog.validate(package_dir).
# Requires only existing pam.skills/yamlish and the Python standard library.
from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
import re
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

from ..base import yamlish
from ..base.textnorm import has_text
from ..tools.skills.skills import Skills

MARKET_CATEGORIES = ("生产力", "知识工作", "生活健康", "多模态", "娱乐")
PUBLISH_STATES = ("draft", "package_ready", "demo_verified", "showcase", "published", "blocked", "retired")
PUBLIC_STATES = ("showcase", "published")
# 常用状态的命名常量，供测试和上层代码引用（避免字面量散落各处）
STATE_SHOWCASE = "showcase"
STATE_BLOCKED = "blocked"
RECORDING_KINDS = ("actual_run", "illustrative")
MEDIA_KEYS = ("gif", "poster", "icon", "source_video")
_SAFE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")


def _relative(value: Any) -> bool:
    return (isinstance(value, str) and bool(value) and "\\" not in value
            and "\0" not in value and not PurePosixPath(value).is_absolute()
            and not PureWindowsPath(value).drive
            and all(part not in ("", ".", "..") for part in value.split("/")))


def _safe_source(value: str) -> bool:
    parsed = urlsplit(value)
    if parsed.scheme:
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    return _relative(value)


def _file(root: Path, relative: Any) -> Path | None:
    if not _relative(relative):
        return None
    try:
        path = (root / relative).resolve(strict=True)
        path.relative_to(root.resolve(strict=True))
        return path if path.is_file() else None
    except (OSError, ValueError, RuntimeError):
        return None


def _document(package: Path) -> dict | None:
    path = _file(package, "catalog.json")
    if path is None:
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


_READ_BY_VALIDATE = ("catalog.json", "skill.yaml", "SKILL.md")


def _signature(package: Path) -> str:
    """包的指纹：包内每一项的 lstat（类型、大小、mtime）加 validate 会读的三个文本文件的内容哈希。
    增删文件、换成符号链接、改内容都会变；只 stat 不读媒体，3700 项约 15 ms（全量 validate 要 0.2–0.5 s）。"""
    digest = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(package):
        dirnames.sort()
        for name in sorted(dirnames + filenames):
            path = os.path.join(dirpath, name)
            try:
                st = os.lstat(path)
            except OSError:
                continue
            record = [os.path.relpath(path, package), st.st_mode, st.st_size, st.st_mtime_ns]
            digest.update(json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n")
    for name in _READ_BY_VALIDATE:
        try:
            digest.update(name.encode() + b"\0" + hashlib.sha256((package / name).read_bytes()).digest())
        except OSError:
            digest.update(name.encode() + b"\0-")
    return digest.hexdigest()


class Catalog:
    """Read packages without installing skills, executing scripts or rewriting paths."""

    def __init__(self, root: Path, verify_run=None):
        self.root = Path(root)
        self.verify_run = verify_run
        # catalog_id → (包指纹, 通过校验的 catalog.json 或 None)；指纹不变就不再 validate（bugs-0.3.9.2 K2）。
        # 按 catalog_id 串行校验，避免启动预热与首批请求同时全量扫包争抢 GIL
        self._validated: dict[str, tuple[str, dict | None]] = {}
        self._read_lock = threading.RLock()

    def _package(self, catalog_id: str) -> Path:
        if not isinstance(catalog_id, str) or not _SAFE_ID.fullmatch(catalog_id):
            raise KeyError(catalog_id)
        package = self.root / catalog_id
        try:
            package.resolve(strict=True).relative_to(self.root.resolve(strict=True))
        except (OSError, ValueError, RuntimeError):
            raise KeyError(catalog_id) from None
        if package.is_symlink() or not package.is_dir():
            raise KeyError(catalog_id)
        return package

    def _ids(self) -> list[str]:
        return sorted(p.name for p in self.root.iterdir()) if self.root.is_dir() else []

    def texts(self, catalog_id: str) -> dict | None:
        """发布时预先算好的卡片文案（远程目录有）；本地目录返回 None，由调用方读包内文件。"""
        return None

    def documents(self) -> list[dict]:
        """全部公开且通过校验的包（catalog.json），按 id 排序。"""
        rows = []
        for catalog_id in self._ids():
            try:
                rows.append(self.get(catalog_id))
            except KeyError:
                continue
        return rows

    @staticmethod
    def matches(entry: dict, query: str = "", market_category: str = "") -> bool:
        if market_category and entry["market_category"] != market_category:
            return False
        haystack = " ".join([entry["id"], entry["name"], entry["summary"], *entry["tags"]]).casefold()
        return all(term in haystack for term in query.strip().casefold().split())

    def entries(self, query: str = "", market_category: str = "") -> list[dict]:
        return [d["entry"] for d in self.documents() if self.matches(d["entry"], query, market_category)]

    def _problems(self, catalog_id: str, package: Path) -> list[str]:
        return self.validate(package)

    def _read(self, catalog_id: str) -> dict:
        package = self._package(catalog_id)
        signature = _signature(package)
        cached = self._validated.get(catalog_id)
        if cached is None or cached[0] != signature:
            with self._read_lock:
                cached = self._validated.get(catalog_id)
                if cached is None or cached[0] != signature:
                    document = None if self._problems(catalog_id, package) else _document(package)
                    cached = self._validated[catalog_id] = (signature, document)
        if cached[1] is None:
            raise KeyError(catalog_id)
        return copy.deepcopy(cached[1])

    def get(self, catalog_id: str) -> dict:
        document = self._read(catalog_id)
        state = document["entry"]["publish_state"]
        if state not in PUBLIC_STATES:
            raise KeyError(catalog_id)
        if state == "published":
            evidence = document.get("evidence") or {}
            if self.verify_run and not self.verify_run(catalog_id, evidence.get("run_id"), evidence.get("acceptance_result")):
                raise KeyError(catalog_id)
        return document

    def get_for_run(self, catalog_id: str) -> dict:
        package = self._package(catalog_id)
        problems = self._problems(catalog_id, package)
        if problems:
            raise ValueError("package_invalid: " + "; ".join(problems))
        document = _document(package)
        if document is None:
            raise ValueError("package_invalid: catalog.json is invalid")
        state = document["entry"]["publish_state"]
        if state not in ("package_ready", "demo_verified", "showcase", "published"):
            raise KeyError(catalog_id)
        if state in ("demo_verified", "published") and self.verify_run:
            evidence = document.get("evidence") or {}
            if not self.verify_run(catalog_id, evidence.get("run_id"), evidence.get("acceptance_result")):
                raise ValueError("package_invalid: evidence does not match a verified Familiar run")
        return document

    def package_dir(self, catalog_id: str) -> Path:
        """Return an existing safe package, including drafts for authoring validation."""
        return self._package(catalog_id)

    @staticmethod
    def public_assets(document: dict) -> tuple[set[str], set[str]]:
        """(公开的 fixture 文件, 公开的媒体文件) 的包内相对路径。"""
        fixture = document.get("fixture") or {}
        media = document.get("media") or {}
        files = {item["path"] for item in fixture.get("files", []) if item["public"] is True}
        shown = {media[key] for key in MEDIA_KEYS if key in media} if media.get("public") is True else set()
        return files, shown

    def asset(self, catalog_id: str, relative: str) -> Path:
        files, shown = self.public_assets(self.get(catalog_id))
        if not isinstance(relative, str) or relative not in files | shown:
            raise KeyError(relative)
        path = _file(self._package(catalog_id), relative)
        if path is None:
            raise KeyError(relative)
        return path

    def version(self, documents: list[dict] | None = None) -> str:
        """Hash the validated package fingerprints without reading large media files.
        documents: documents() 刚取到的结果，传了就不再把整个目录过一遍。"""
        digest = hashlib.sha256()
        for document in self.documents() if documents is None else documents:
            catalog_id = document["entry"]["id"]
            cached = self._validated.get(catalog_id)
            digest.update(f"{catalog_id}\0{cached[0] if cached else ''}\n".encode("utf-8"))
        return digest.hexdigest()

    @staticmethod
    def validate(package_dir: Path, external: frozenset[str] | set[str] = frozenset()) -> list[str]:
        """Validate schema and files for every state, and publication gates for published.
        external: media paths stored outside the package (remote catalog media, checked by sha256 instead)."""
        package = Path(package_dir)
        problems: list[str] = []
        if package.is_symlink():
            return ["package_dir must not be a symlink"]
        try:
            root = package.resolve(strict=True)
        except (OSError, RuntimeError):
            return ["package_dir does not exist"]
        if not root.is_dir():
            return ["package_dir must be a directory"]
        # Check undeclared scripts/references too: installation copies the whole package.
        # Non-symlink entries under an already-resolved root cannot escape; only symlinks need realpath checks.
        try:
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                for name in (*dirnames, *filenames):
                    full = os.path.join(dirpath, name)
                    if os.path.islink(full):
                        Path(full).resolve(strict=True).relative_to(root)
        except (OSError, ValueError, RuntimeError):
            return ["package contains an escaping or broken symlink"]
        for name in ("catalog.json", "skill.yaml", "SKILL.md"):
            if _file(root, name) is None:
                problems.append(f"{name} must be an existing package file")
        document = _document(root)
        if document is None:
            return problems + ["catalog.json must be a JSON object"]

        def text_fields(obj: dict, fields: tuple[str, ...], prefix: str) -> None:
            for field in fields:
                if not has_text(obj.get(field)):
                    problems.append(f"{prefix}.{field} must be a nonempty string")

        def strings(obj: dict, field: str, prefix: str) -> None:
            value = obj.get(field)
            if not isinstance(value, list) or not all(has_text(item) for item in value):
                problems.append(f"{prefix}.{field} must be a string array")

        def boolean(obj: dict, field: str, prefix: str) -> None:
            if type(obj.get(field)) is not bool:
                problems.append(f"{prefix}.{field} must be boolean")

        def object_array(value: Any, label: str) -> list[dict]:
            if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
                problems.append(f"{label} must be an object array")
                return []
            return value

        if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
            problems.append("schema_version must be 1")
        entry = document.get("entry")
        if not isinstance(entry, dict):
            return problems + ["entry must be an object"]
        text_fields(entry, ("id", "version", "name", "summary", "icon", "skill_ref"), "entry")
        if entry.get("id") != package.name:
            problems.append("entry.id must equal the package directory name")
        if not isinstance(entry.get("id"), str) or not _SAFE_ID.fullmatch(entry["id"]):
            problems.append("entry.id must be a safe catalog identifier")
        if entry.get("market_category") not in MARKET_CATEGORIES:
            problems.append("entry.market_category is invalid")
        if entry.get("publish_state") not in PUBLISH_STATES:
            problems.append("entry.publish_state is invalid")
        strings(entry, "tags", "entry")
        sources = object_array(entry.get("source"), "entry.source")
        for source in sources:
            text_fields(source, ("url", "license"), "entry.source")

        descriptor_path, markdown_path = _file(root, "skill.yaml"), _file(root, "SKILL.md")
        if descriptor_path and markdown_path:
            try:
                descriptor = yamlish.loads(descriptor_path.read_text(encoding="utf-8"))
                markdown = markdown_path.read_text(encoding="utf-8")
                if not isinstance(descriptor, dict):
                    problems.append("skill.yaml must be an object")
                else:
                    problems.extend(Skills.validate(descriptor, markdown))
                    if entry.get("skill_ref") != descriptor.get("name"):
                        problems.append("entry.skill_ref must equal skill.yaml.name")
            except (OSError, UnicodeError, ValueError, TypeError):
                problems.append("skill.yaml or SKILL.md cannot be read")

        prerequisites = object_array(document.get("prerequisites"), "prerequisites")
        prerequisite_ids: set[str] = set()
        for item in prerequisites:
            text_fields(item, ("id", "description", "setup"), "prerequisites")
            boolean(item, "required", "prerequisites")
            kind = item.get("type")
            if kind not in ("material", "runtime", "connection", "device"):
                problems.append("prerequisites.type is invalid")
            if has_text(item.get("id")):
                if item["id"] in prerequisite_ids:
                    problems.append("prerequisites.id must be unique")
                prerequisite_ids.add(item["id"])
            if kind == "material" and "accepts" in item:
                strings(item, "accepts", "prerequisites")
            for expected_kind, field in (("runtime", "command"), ("connection", "connector_id"), ("device", "capability")):
                if kind == expected_kind and field in item:
                    text_fields(item, (field,), "prerequisites")

        fixture = document.get("fixture")
        files: list[dict] = []
        if fixture is not None:
            if not isinstance(fixture, dict):
                problems.append("fixture must be an object or null")
            else:
                text_fields(fixture, ("id", "version", "prompt", "acceptance", "cost_note"), "fixture")
                strings(fixture, "expected", "fixture")
                strings(fixture, "restrictions", "fixture")
                seconds = fixture.get("estimated_seconds")
                if type(seconds) is not int or seconds < 0:
                    problems.append("fixture.estimated_seconds must be a nonnegative integer")
                files = object_array(fixture.get("files"), "fixture.files")
                for item in files:
                    text_fields(item, ("path", "prerequisite_id", "source", "license"), "fixture.files")
                    boolean(item, "public", "fixture.files")
                    if _file(root, item.get("path")) is None:
                        problems.append("fixture.files.path must be a safe existing package file")
                    if item.get("prerequisite_id") not in [p.get("id") for p in prerequisites if p.get("type") == "material"]:
                        problems.append("fixture.files.prerequisite_id must refer to a material prerequisite")

        media = document.get("media")
        if media is not None:
            if not isinstance(media, dict):
                problems.append("media must be an object or null")
            else:
                kind = media.get("recording_kind")
                # 示意录屏是历史素材，没有可对应的 Core run；只有实录才要求 run_id
                text_fields(media, ("gif", "poster", "source_video", "recorded_at", "recording_kind"), "media")
                if kind != "illustrative":
                    text_fields(media, ("run_id",), "media")
                elif media.get("run_id") is not None and not has_text(media.get("run_id")):
                    problems.append("media.run_id must be a nonempty string or null")
                boolean(media, "public", "media")
                present = lambda rel: (_relative(rel) and rel in external) or _file(root, rel) is not None  # noqa: E731
                for field in ("gif", "poster", "source_video"):
                    if not present(media.get(field)):
                        problems.append(f"media.{field} must be a safe existing package file")
                # 卡片图标可选；写了就必须是包内真实文件
                if "icon" in media and not present(media["icon"]):
                    problems.append("media.icon must be a safe existing package file")
                if kind not in RECORDING_KINDS:
                    problems.append("media.recording_kind must be actual_run or illustrative")
                elif kind == "illustrative" and entry.get("publish_state") != "showcase":
                    problems.append("media.recording_kind illustrative is only allowed for showcase")
                try:
                    datetime.fromisoformat(media.get("recorded_at", "").replace("Z", "+00:00"))
                except (ValueError, AttributeError, TypeError):
                    problems.append("media.recorded_at must be ISO8601")
        evidence = document.get("evidence")
        if evidence is not None:
            if not isinstance(evidence, dict):
                problems.append("evidence must be an object")
            else:
                run_id = evidence.get("run_id")
                acceptance_result = evidence.get("acceptance_result")
                if run_id is not None and not has_text(run_id):
                    problems.append("evidence.run_id must be a nonempty string or null")
                if acceptance_result is not None and not isinstance(acceptance_result, str):
                    problems.append("evidence.acceptance_result must be a string or null")
                boolean(evidence, "verified", "evidence")
                boolean(evidence, "license_verified", "evidence")
        if isinstance(media, dict) and isinstance(evidence, dict) and media.get("recording_kind") != "illustrative" \
                and media.get("run_id") != evidence.get("run_id"):
            problems.append("media.run_id must equal evidence.run_id")

        state = entry.get("publish_state")
        if state == "showcase":
            # 示意：只要有可公开的示意录屏，不要求 run/verified 证据；公开前仍不能泄露本机路径
            if not isinstance(media, dict) or media.get("public") is not True:
                problems.append("showcase requires public media")
            if any(not isinstance(item.get("url"), str) or not _safe_source(item["url"]) for item in sources):
                problems.append("showcase requires public URLs or safe relative source references")
        if state in ("demo_verified", "published"):
            if not isinstance(evidence, dict) or not has_text(evidence.get("run_id")) or evidence.get("verified") is not True \
                    or not has_text(evidence.get("acceptance_result")):
                problems.append(f"{state} requires a real run id and verified acceptance evidence")
        if state == "published":
            if not files or not any(item.get("public") is True for item in files):
                problems.append("published requires public fixture files")
            if not isinstance(media, dict) or media.get("public") is not True:
                problems.append("published requires public actual-run media")
            if not isinstance(evidence, dict) or evidence.get("verified") is not True or evidence.get("license_verified") is not True:
                problems.append("published requires verified and license_verified evidence")
            if isinstance(media, dict) and (not isinstance(evidence, dict) or media.get("run_id") != evidence.get("run_id")):
                problems.append("published requires matching media/evidence run_id")
            if not sources or any(not isinstance(item.get("license", ""), str) or item["license"].strip().casefold() in ("", "unknown") for item in sources):
                problems.append("published requires known source licenses")
            if any(not isinstance(item.get("url"), str) or not _safe_source(item["url"]) for item in sources):
                problems.append("published requires public URLs or safe relative source references")
            if any(not isinstance(item.get("license", ""), str) or item["license"].strip().casefold() in ("", "unknown") for item in files):
                problems.append("published requires known fixture licenses")
        return problems


def services() -> list:
    from ..base.lifecycle import Service

    def check(app, ctx) -> None:
        import asyncio

        ctx.jm.spawn(asyncio.to_thread(app.inspiration.catalog.documents), name="once:inspiration_catalog")

    return [Service("inspiration.catalog_check", "U20-feed-ideas", "background", check, needs_gateway=True, required=False, module="inspiration")]
