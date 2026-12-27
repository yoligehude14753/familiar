# 灵感库服务：安装发布包、检查真实前置、持久化示例运行与反馈。
# 用法：app._mk(Inspiration)；RPC begin_run 后后台 await run(run_id)。
# 依赖 catalog、现有 Skills/Agent/uploads/artifacts 与 inspiration_* 数据表。
from __future__ import annotations

import asyncio
import copy
import json
import logging
import mimetypes
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

from ..base import oscompat
from ..base import respath, yamlish
from ..store.db import dumps, new_id, now
from ..jobs import bg
from .inspiration_catalog import PUBLIC_STATES, Catalog
from ..base.seeding import tree_hash
from ..tools.skills.skills import Skills

if TYPE_CHECKING:
    from ..store.db import DB
    from ..store.events import EventBus
    from ..store.workspace import Workspace

log = logging.getLogger("pam.inspiration")
DIRECTORY_TTL = 600
DEMO_RUN_MODULE = "inspiration_demo_run"  # 「运行演示」入口的开关：灵感库下面的子功能，默认关（modules/REGISTRY.toml）
_DIRECTORY: dict[str, tuple[float, list[tuple[str, str]]]] = {}
_DIRECTORY_BUSY: set[str] = set()
_DIRECTORY_LOCK = threading.Lock()
# 装 / 升级 / 移除灵感技能的全进程锁（RPC 在线程池里跑、模型工具也用线程池）：可重入，add 里套 install
_INSTALL_LOCK = threading.RLock()


def selection_metadata(meta: dict) -> dict:
    ids = meta.get("inspiration_ids")
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 6
            or not all(isinstance(cid, str) and 1 <= len(cid) <= 128 for cid in ids)
            or len(set(ids)) != len(ids)):
        return {}
    return {"inspiration_ids": ids}


BUNDLED = respath.core_dir() / "catalog/inspiration"  # 源码里的内置目录；安装包不带（打包时跳过 core/catalog/）


HIDDEN_KV = "inspiration.hidden"  # 管理页隐藏的灵感 id 数组


class Inspiration:
    def __init__(self, app, db: "DB", ws: "Workspace", bus: "EventBus"):
        self.app = app
        self.db, self.ws, self.bus = db, ws, bus
        bundled = BUNDLED
        source = app.cfg.inspiration_source
        if source == "auto":  # 源码里有内置目录（开发、服务器部署）就读它；安装包不带（太大），走外置站点 + 自带的小目录
            source = "local" if bundled.is_dir() else "remote"
        if source == "remote":  # 外置站点（docs/design/inspiration-external.md）
            from .inspiration_remote import SEED_DIR, RemoteCatalog

            self.catalog = RemoteCatalog(app.cfg, self._verify_run, seed=SEED_DIR, from_env=app.cfg.inspiration_source == "auto")
        else:
            self.catalog = Catalog(bundled, self._verify_run)
        self._connection_checks: dict[str, tuple[float, dict]] = {}

    def sync_start(self) -> None:
        """启动时调：外置目录马上在后台同步一次（新装的先用自带的，联网后换成站点上的）；内置目录不用同步。"""
        warm = getattr(self.catalog, "warm", None)
        if warm:
            warm()

    def _get_for_run(self, catalog_id: str) -> dict:
        return self.catalog.get_for_run(catalog_id)

    def _verify_run(self, catalog_id: str, run_id: str | None, acceptance_result: str | None) -> bool:
        if not run_id or not acceptance_result:
            return False
        row = self.db.one("SELECT status,acceptance_result,session_id,created_at,updated_at FROM inspiration_runs WHERE run_id=? AND catalog_id=?",
                           (run_id, catalog_id))
        if not row:
            # 随版本打包的条目是在制作机上跑的，本机库里没有这条 run：只能信包内证据。
            # 包内证据已由 Catalog.validate 静态核过（run_id、verified、license_verified、实录媒体与 run_id 一致、公开 fixture）。
            return True
        if row["status"] != "succeeded" or row["acceptance_result"] != acceptance_result or not row["session_id"]:
            return False
        return any(self.ws.path(a["path"]).is_file() for a in self.db.all(
            "SELECT path FROM artifacts WHERE session_id=? AND deleted=0 AND created_at>=? AND created_at<=?",
            (row["session_id"], row["created_at"], row["updated_at"])))

    # 谁添加的：kv inspiration.added_by:<id> = {"by":"agent","session_id","origin"}；没有记录 = 用户在灵感库里点的
    ADDED_BY_KEY = "inspiration.added_by:"

    def _adoption(self, catalog_id: str) -> dict | None:
        row = self.db.one("SELECT * FROM inspiration_adoptions WHERE catalog_id=?", (catalog_id,))
        if not row:
            return None
        try:
            by = json.loads(self.db.kv_get(self.ADDED_BY_KEY + catalog_id) or "{}")
        except ValueError:
            by = {}
        return {"catalog_id": row["catalog_id"], "version": row["version"], "enabled": bool(row["enabled"]),
                "skill_ref": row["skill_ref"], "added_at": int(row["added_at"] * 1000), "package_status": "installed",
                "added_by": "agent" if by.get("by") == "agent" else "user", "added_session_id": by.get("session_id"),
                "modified": self._modified(catalog_id, row["skill_ref"])}

    def adoption(self, catalog_id: str) -> dict | None:
        return self._adoption(catalog_id)

    @staticmethod
    def media_label(document: dict) -> str | None:
        media = document.get("media") or {}
        return "示意" if media.get("public") and media.get("recording_kind") == "illustrative" else None

    def _texts(self, catalog_id: str, summary: str) -> dict:
        """卡片一句话 intro（skill.yaml ui_summary_<lang>）与详情 description（SKILL.md 首个正文段），缺了回落 summary。"""
        from ..base import locale as i18n

        prebuilt = self.catalog.texts(catalog_id)
        if prebuilt is not None:  # 远程目录：发布时算好，列表不下载包
            intro = prebuilt.get("intro_en" if i18n.effective(self.app) == "en" else "intro_zh") or ""
            return {"intro": intro or summary, "description": prebuilt.get("description") or summary}
        package = self.catalog.package_dir(catalog_id)
        intro = description = ""
        descriptor = yamlish.load_file(package / "skill.yaml")
        if descriptor:
            intro = str(descriptor.get("ui_summary_en" if i18n.effective(self.app) == "en" else "ui_summary_zh") or "").strip()
        try:
            markdown = (package / "SKILL.md").read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            markdown = ""
        for block in re.split(r"\n[ \t]*\n", markdown):
            block = block.strip()
            if block and not re.match(r"(#|[-*+][ \t]|\d+[.)][ \t]|\||```|~~~|>|---)", block):
                description = " ".join(line.strip() for line in block.splitlines())
                break
        return {"intro": intro or summary, "description": description or summary}

    def _entry(self, entry: dict, document: dict | None = None) -> dict:
        document = document or self.catalog.get(entry["id"])
        adoption = self._adoption(entry["id"])
        public = self._public_document(entry["id"], document)
        media = public.get("media")
        # 已进公开目录说明包已通过校验；这里只再要求 fixture 存在，前置缺项留给 readiness 报
        return {**entry, **self._texts(entry["id"], entry["summary"]), "adoption": adoption,
                "media_label": self.media_label(document),
                "media": {key: media.get(key) for key in ("icon", "gif", "poster")} if media else None,
                "prerequisites": public.get("prerequisites", []),
                # run_demo：设置 › 管理 › 灵感库里的「运行演示」开关（模块 inspiration_demo_run，默认关）开着，且这个包带示例材料；端上据此显不显示入口。
                # 四个 inspiration.demo.* 接口不看这个开关（制作灵感包的工具一直在用）
                "actions": {"add": adoption is None, "run_demo": self.app.modules.enabled(DEMO_RUN_MODULE) and bool(document.get("fixture")),
                            "show_demo": bool((document.get("media") or {}).get("public"))}}

    # 管理页「显示哪些灵感」：隐藏的条目不进灵感库列表和推荐，已添加的技能照常可用；kv inspiration.hidden 存 id 数组
    def hidden(self) -> list[str]:
        try:
            v = json.loads(self.db.kv_get(HIDDEN_KV) or "[]")
        except ValueError:
            return []
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []

    def set_hidden(self, ids: list[str]) -> dict:
        known = {e["id"] for e in self.catalog.entries()}
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise KeyError(unknown[0])
        clean = sorted(set(ids))
        self.db.kv_set(HIDDEN_KV, json.dumps(clean) if clean else None)
        self.bus.emit("inspiration.updated", {"change": "visibility"})
        return {"hidden": clean}

    def list(self, query: str = "", market_category: str = "", added_only: bool = False, include_hidden: bool = False) -> dict:
        hidden = set(self.hidden())
        documents = self.catalog.documents()
        listed = {d["entry"]["id"]: d for d in documents}
        adopted = self.db.all("SELECT catalog_id,version,skill_ref FROM inspiration_adoptions ORDER BY added_at")
        for r in adopted:  # 已添加的随目录升级（没改过的才升）
            d = listed.get(r["catalog_id"])
            if d and (d["entry"]["version"] != r["version"] or d["entry"]["skill_ref"] != r["skill_ref"]):
                self.upgrade(r["catalog_id"], d)
        rows = [{**self._entry(d["entry"], d), "hidden": d["entry"]["id"] in hidden} for d in documents
                if self.catalog.matches(d["entry"], query, market_category) and (include_hidden or d["entry"]["id"] not in hidden)]
        # 目录里已经没有、但用户加过的：排在最后，标 delisted（「已下架」），照常能用、能停用、能移除（DEC-29）
        if not market_category:
            gone = [self._delisted(r["catalog_id"]) for r in adopted if r["catalog_id"] not in listed]
            rows += [e for e in gone if e and self.catalog.matches(e, query)]
        return {"catalog_version": self.catalog.version(documents),
                "entries": [e for e in rows if not added_only or e["adoption"] is not None]}

    def _delisted(self, catalog_id: str) -> dict | None:
        """已下架条目的最小 entry：名字和简介取本地装着的 skill.yaml，没有就用 skill_ref。"""
        adoption = self._adoption(catalog_id)
        if not adoption:
            return None
        ref = adoption["skill_ref"]
        name, summary = (self._installed(catalog_id, ref) or {}).get("name") or "", ""
        descriptor = yamlish.load_file(self.app.skills.root / ref / "skill.yaml")
        if descriptor:
            name = name or str(descriptor.get("title") or "").strip()
            summary = str(descriptor.get("description") or "").strip()
        return {"id": catalog_id, "version": adoption["version"], "name": name or ref, "summary": summary, "intro": summary,
                "description": summary, "market_category": "", "tags": [], "icon": "", "skill_ref": ref, "delisted": True,
                "adoption": adoption, "hidden": False, "media": None, "media_label": None, "prerequisites": [],
                "actions": {"add": False, "run_demo": False, "show_demo": False}}

    def _public_document(self, catalog_id: str, document: dict) -> dict:
        result = copy.deepcopy(document)
        prefix = f"/v1/inspiration/assets/{quote(catalog_id, safe='')}/"
        fixture, media = result.get("fixture"), result.get("media")
        is_public = document["entry"]["publish_state"] in PUBLIC_STATES
        for prerequisite in result.get("prerequisites", []):
            for field in ("command", "connector_id", "capability"):
                prerequisite.pop(field, None)
        if fixture:
            for item in fixture.get("files", []):
                if item.get("public") and is_public:
                    item["path"] = prefix + quote(item["path"], safe="/")
                else:
                    item["name"] = item["path"].rsplit("/", 1)[-1]
                    item["path"] = None
                    item.pop("source", None)
                    item.pop("license", None)
        if media:
            if media.get("public") and is_public:
                for key in ("gif", "poster", "icon", "source_video"):
                    if media.get(key):
                        media[key] = prefix + quote(media[key], safe="/")
            else:
                result["media"] = None
        return result

    def public_catalog(self, query: str = "", market_category: str = "") -> dict:
        """GET /v1/inspiration/catalog 的结果；同步读盘，调用方放线程池。"""
        documents = self.catalog.documents()
        return {"catalog_version": self.catalog.version(documents),
                "entries": self.public_entries(query, market_category, documents)}

    def public_entries(self, query: str = "", market_category: str = "", documents: list[dict] | None = None) -> list[dict]:
        hidden = set(self.hidden())
        return [{**d["entry"], "media_label": self.media_label(d)}
                for d in (self.catalog.documents() if documents is None else documents)
                if self.catalog.matches(d["entry"], query, market_category) and d["entry"]["id"] not in hidden]

    def public_detail(self, catalog_id: str) -> dict:
        doc = self.catalog.get(catalog_id)
        public = self._public_document(catalog_id, doc)
        result = {key: public.get(key) for key in ("entry", "prerequisites", "fixture", "media")}
        result["entry"] = {**result["entry"], "media_label": self.media_label(doc)}
        return result

    def selected_context(self, catalog_ids: list[str]) -> str:
        if not catalog_ids:
            return ""
        selected = []
        for catalog_id in catalog_ids:
            adoption = self._adoption(catalog_id)
            if not adoption or not adoption["enabled"]:
                raise ValueError(f"灵感 {catalog_id} 尚未添加或已停用")
            self.upgrade(catalog_id)
            adoption = self._adoption(catalog_id) or adoption
            # 改过的、已下架的、目录换了新版但本地改过没升的都照常能用：只要本地那份还在、是这个灵感装的、能读（T-145）
            ref = adoption["skill_ref"]
            target = self.app.skills.root / ref
            if not self._installed(catalog_id, ref) or target.is_symlink() or not target.is_dir():
                raise ValueError(f"灵感 {catalog_id} 的已安装技能不可用")
            self._validate_skill(target)
            selected.append(f"- {catalog_id}: skills/{ref}/SKILL.md")
        skills = "\n".join(selected)
        from ..base import locale as i18n

        if i18n.effective(self.app) == "en":
            return ("Apply the selected inspiration skills to this message when relevant. Read the listed SKILL.md files. "
                    "Selection does not start a demo or authorize external actions.\n" + skills)
        return "在本条消息相关时使用用户选定的灵感技能，并先读取列出的 SKILL.md。选用不会启动 demo，也不代表允许外部操作。\n" + skills

    def get(self, catalog_id: str) -> dict:
        try:
            doc = self.catalog.get(catalog_id)
        except KeyError:
            entry = self._delisted(catalog_id)  # 已下架但加过：详情照样打开，能停用、能移除
            if entry is None:
                raise
            return {"entry": entry, "prerequisites": [], "fixture": None, "media": None, "runs": []}
        self.upgrade(catalog_id, doc)
        result = self._public_document(catalog_id, doc)
        result["entry"] = self._entry(doc["entry"], doc)
        result["runs"] = [self.get_run(r["run_id"]) for r in self.db.all(
            "SELECT run_id FROM inspiration_runs WHERE catalog_id=? ORDER BY created_at DESC", (catalog_id,))]
        return result

    @staticmethod
    def _validate_skill(directory: Path) -> None:
        try:
            descriptor = yamlish.loads((directory / "skill.yaml").read_text(encoding="utf-8"))
            markdown = (directory / "SKILL.md").read_text(encoding="utf-8")
            problems = Skills.validate(descriptor, markdown)
        except (OSError, ValueError, TypeError) as exc:  # 校验要报出具体错因，所以不走 load_file
            raise ValueError(f"package_invalid: {exc}") from exc
        if problems:
            raise ValueError("package_invalid: " + "; ".join(problems))

    def _installed(self, catalog_id: str, skill_ref: str) -> dict | None:
        value = self.db.kv_get("inspiration.installed:" + catalog_id)
        owner = json.loads(value) if value else None
        return owner if owner and owner.get("skill_ref") == skill_ref else None

    def _check_target(self, catalog_id: str, skill_ref: str) -> Path:
        """装的位置：不存在、或是这个灵感自己装的（改过也算，照常能用）才行；别人的同名技能、链接、文件 → package_conflict。"""
        target = self.app.skills.root / skill_ref
        if target.exists() or target.is_symlink():
            owner = self._installed(catalog_id, skill_ref)
            if target.is_symlink() or not target.is_dir() or not owner:
                raise ValueError("package_conflict: 本地同名技能已存在")
            self._validate_skill(target)
        return target

    def _modified(self, catalog_id: str, skill_ref: str) -> bool:
        """装好以后本地文件被改过（用户或模型动过 SKILL.md 等）：不再随目录升级，界面标「已修改」。"""
        owner = self._installed(catalog_id, skill_ref)
        target = self.app.skills.root / skill_ref
        return bool(owner and target.is_dir() and not target.is_symlink() and tree_hash(target) != owner["installed_hash"])

    def _stage(self, source: Path, temp: str) -> tuple[Path, str]:
        staged = Path(temp) / "package"
        staged.mkdir()
        for name in ("skill.yaml", "SKILL.md", "references", "scripts"):
            src = source / name
            if src.is_dir():
                shutil.copytree(src, staged / name)
            elif src.is_file():
                shutil.copy2(src, staged / name)
        self._validate_skill(staged)
        return staged, tree_hash(staged)

    def _put(self, catalog_id: str, entry: dict, source: Path, replace: Path | None = None) -> dict:
        """把目录里的包装到 skills/<skill_ref>/：先在同一目录里拼好再 rename；replace 是要换掉的旧版（没改过的那份）。"""
        target = self.app.skills.root / entry["skill_ref"]
        self.app.skills.root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".inspiration-", dir=self.app.skills.root) as temp:
            staged, digest = self._stage(source, temp)
            old = Path(temp) / "old"
            if replace is not None and replace.is_dir():
                replace.rename(old)  # 旧版挪进临时目录，退出 with 时一起删掉
            try:
                # No overwrite: target is absent here, and rename refuses a populated target.
                if target.exists() or target.is_symlink():
                    raise ValueError("package_conflict: 本地同名技能已存在")
                staged.rename(target)
            except (OSError, ValueError):
                if old.is_dir() and not replace.exists():
                    old.rename(replace)  # 没换成：旧版放回去
                raise
        owner = {"skill_ref": entry["skill_ref"], "version": entry["version"], "installed_hash": digest, "name": entry.get("name") or ""}
        self.db.kv_set("inspiration.installed:" + catalog_id, dumps(owner))
        with self.db.write() as c:
            c.execute("UPDATE inspiration_adoptions SET version=?,skill_ref=?,installed_hash=? WHERE catalog_id=?",
                      (entry["version"], entry["skill_ref"], digest, catalog_id))
        return owner

    def upgrade(self, catalog_id: str, document: dict | None = None) -> bool:
        """已添加的灵感随目录升级（T-145，DEC-29）：目录里版本变了、本地那份没改过 → 换成新版，记 change=upgraded；
        改过的保留不动（标「已修改」）；目录里没了（已下架）不动。升了返回 True。"""
        row = self.db.one("SELECT version,skill_ref FROM inspiration_adoptions WHERE catalog_id=?", (catalog_id,))
        if not row:
            return False
        if document is None:
            try:
                document = self.catalog.get(catalog_id)
            except (KeyError, ValueError):
                return False
        entry = document["entry"]
        if row["version"] == entry["version"] and row["skill_ref"] == entry["skill_ref"]:
            return False
        with _INSTALL_LOCK:
            row = self.db.one("SELECT version,skill_ref FROM inspiration_adoptions WHERE catalog_id=?", (catalog_id,))
            if not row or (row["version"] == entry["version"] and row["skill_ref"] == entry["skill_ref"]):
                return False
            old = self.app.skills.root / row["skill_ref"]
            if not self._installed(catalog_id, row["skill_ref"]) or self._modified(catalog_id, row["skill_ref"]) or old.is_symlink():
                return False
            new = self.app.skills.root / entry["skill_ref"]
            if new != old and (new.exists() or new.is_symlink()):
                return False  # 新名字被别的技能占了：先留着旧版
            try:
                source = self.catalog.package_dir(catalog_id)
                self._validate_skill(source)
                self._put(catalog_id, entry, source, replace=old if old.is_dir() else None)
            except (OSError, ValueError) as exc:
                log.warning("灵感 %s 没能升级到 %s：%s", catalog_id, entry["version"], exc)
                return False
        self.bus.emit("inspiration.updated", {"catalog_id": catalog_id, "change": "upgraded", "version": entry["version"]})
        return True

    def remove(self, catalog_id: str) -> dict:
        """「移除」（已添加里，含已下架的）：去掉添加记录；没改过的技能文件一并删掉，改过的留在 skills/ 里变成普通技能，不丢用户的改动。"""
        with _INSTALL_LOCK:
            row = self.db.one("SELECT skill_ref FROM inspiration_adoptions WHERE catalog_id=?", (catalog_id,))
            if not row:
                raise KeyError(catalog_id)
            ref = row["skill_ref"]
            target = self.app.skills.root / ref
            kept = self._modified(catalog_id, ref)
            if self._installed(catalog_id, ref) and not kept and target.is_dir() and not target.is_symlink():
                oscompat.rmtree(target)
            with self.db.write() as c:
                c.execute("DELETE FROM inspiration_adoptions WHERE catalog_id=?", (catalog_id,))
            self.db.kv_set("inspiration.installed:" + catalog_id, None)
            self.db.kv_set(self.ADDED_BY_KEY + catalog_id, None)
        self.bus.emit("inspiration.updated", {"catalog_id": catalog_id, "change": "removed"})
        return {"catalog_id": catalog_id, "removed": True, "kept_files": kept}

    def install(self, catalog_id: str, for_run: bool = False) -> dict:
        """装到 skills/ 并记下 owner；重复调用不重装。已装的是旧版且没改过就升到目录里的版本，改过的原样留着（modified=true）。
        用户点添加、模型 skill_install、点子执行、示例运行都走这里，全进程一把锁，同时来的只装一次（T-145）。"""
        doc = self._get_for_run(catalog_id) if for_run else self.catalog.get(catalog_id)
        entry = doc["entry"]
        source = self.catalog.package_dir(catalog_id)
        self._validate_skill(source)
        with _INSTALL_LOCK:
            target = self._check_target(catalog_id, entry["skill_ref"])
            owner = self._installed(catalog_id, entry["skill_ref"])
            if target.exists():
                if self._modified(catalog_id, entry["skill_ref"]):
                    return {**owner, "catalog_id": catalog_id, "package_status": "installed", "modified": True}
                if owner["version"] != entry["version"]:
                    owner = self._put(catalog_id, entry, source, replace=target)
                return {**owner, "catalog_id": catalog_id, "package_status": "installed"}
            owner = self._put(catalog_id, entry, source)
        return {**owner, "catalog_id": catalog_id, "package_status": "installed"}

    def add(self, catalog_id: str, by: dict | None = None) -> dict:
        """by：Agent 自己装时传 {"by":"agent","session_id","origin"}，灵感库和工具卡据此标出是 Agent 装的。"""
        existing = self._adoption(catalog_id)
        if existing:
            return existing
        with _INSTALL_LOCK:  # 用户点添加和模型 skill_install 同时来：只装一次、只记一次是谁加的
            existing = self._adoption(catalog_id)
            if existing:
                return existing
            installed = self.install(catalog_id)
            with self.db.write() as c:
                c.execute("INSERT OR IGNORE INTO inspiration_adoptions(catalog_id,version,enabled,skill_ref,installed_hash,added_at)"
                          " VALUES(?,?,1,?,?,?)", (catalog_id, installed["version"], installed["skill_ref"], installed["installed_hash"], now()))
            if by:
                self.db.kv_set(self.ADDED_BY_KEY + catalog_id, dumps(by))
        self.bus.emit("inspiration.updated", {"catalog_id": catalog_id, "change": "added",
                                                  "added_by": "agent" if (by or {}).get("by") == "agent" else "user"})
        return self._adoption(catalog_id)

    def _search_texts(self, catalog_id: str) -> tuple[list[str], str, str]:
        """检索用的 (额外标题字段, 正文, 一句描述)：远程目录用发布时算好的文案（不下载包），本地目录读 skill.yaml 与 SKILL.md。"""
        prebuilt = self.catalog.texts(catalog_id)
        if prebuilt is not None:
            description = str(prebuilt.get("description") or "")
            return [str(prebuilt.get(k) or "") for k in ("intro_zh", "intro_en")], description, description
        package = self.catalog.package_dir(catalog_id)
        heads: list[str] = []
        description = ""
        descriptor = yamlish.load_file(package / "skill.yaml")
        if descriptor:
            heads = [str(descriptor.get(k) or "") for k in ("title", "description", "ui_summary_zh", "ui_summary_en")]
            description = str(descriptor.get("description") or "")
        try:
            body = (package / "SKILL.md").read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            body = ""
        return heads, body, description

    def _not_offered(self) -> set[str]:
        """不再推给 Agent 的条目：已添加的（含用户停用的）、用户隐藏的、点过不感兴趣的。"""
        skip = set(self.hidden())
        skip.update(r["catalog_id"] for r in self.db.all("SELECT catalog_id FROM inspiration_adoptions"))
        skip.update(r["catalog_id"] for r in self.db.all("SELECT catalog_id FROM inspiration_feedback WHERE kind='dismiss'"))
        return skip

    def directory(self) -> list[tuple[str, str]] | None:
        """常驻 skill 列表后面那行「灵感库里还没装的」：[(catalog_id, 名称)]。全目录过一遍要一两秒，放后台线程算、按目录根全进程缓存
        DIRECTORY_TTL 秒；还没算好返回 None（这一轮不列，不卡回合）。已添加 / 隐藏 / 不感兴趣的每次现滤。"""
        key = str(self.catalog.root)
        with _DIRECTORY_LOCK:
            at, rows = _DIRECTORY.get(key, (0.0, None))
            if time.monotonic() - at > DIRECTORY_TTL and key not in _DIRECTORY_BUSY:
                _DIRECTORY_BUSY.add(key)
                bg.start_thread(self._fill_directory, key, kind="inspiration", name="inspiration.directory")
        if rows is None:
            return None
        skip = self._not_offered()
        return [r for r in rows if r[0] not in skip]

    def _fill_directory(self, key: str) -> None:
        # 不查本机运行记录（不碰数据库，全进程共用）：发布包的证据已由 Catalog.validate 静态核过，真装时 install 还会再核
        catalog = copy.copy(self.catalog)
        catalog.verify_run = None
        try:
            rows = [(d["entry"]["id"], d["entry"]["name"]) for d in catalog.documents()]
            with _DIRECTORY_LOCK:
                _DIRECTORY[key] = (time.monotonic(), rows)
        except Exception as exc:  # noqa: BLE001  目录读不了：这一行不列，下次再试
            log.debug("灵感目录列表没算出来：%s", exc)
        finally:
            with _DIRECTORY_LOCK:
                _DIRECTORY_BUSY.discard(key)

    def search(self, query: str, top_k: int = 3) -> dict:
        """Agent 按任务在灵感目录里找还没装的 skill（skill_search 带出）。已添加的（含用户停用的）、用户隐藏或不感兴趣的不列。
        打分同 Skills.find：精确名 / id 排第一，名称、简介、标签、描述命中权重高，SKILL.md 正文低。"""
        from ..mem.memory import query_terms
        from ..base.seeding import score

        q = (query or "").strip().casefold()
        terms = query_terms(query or "")
        skip = self._not_offered()
        hits = []
        for doc in self.catalog.documents():
            entry = doc["entry"]
            if entry["id"] in skip:
                continue
            extra, body, description = self._search_texts(entry["id"])
            exact = q and q in (entry["id"].casefold(), entry["name"].casefold(), entry["skill_ref"].casefold())
            sc = 1000.0 if exact else score(terms, [entry["name"], entry["summary"], entry.get("market_category") or "", *entry["tags"], *extra], body)
            if sc > 0:
                hits.append((sc, doc, description))
        hits.sort(key=lambda x: x[0], reverse=True)
        out = []
        for _, doc, description in hits[:top_k]:
            entry = doc["entry"]
            out.append({"catalog_id": entry["id"], "name": entry["name"], "summary": entry["summary"],
                        "description": description or entry["summary"], "installed": False,
                        "needs": [p["description"] for p in doc.get("prerequisites", []) if p.get("required", True)]})
        return {"candidates": out, "has_more": len(hits) > top_k}

    def set_enabled(self, catalog_id: str, enabled: bool) -> dict:
        if type(enabled) is not bool:
            raise ValueError("enabled must be boolean")
        if self._adoption(catalog_id) is None:
            raise KeyError(catalog_id)
        with self.db.write() as c:
            c.execute("UPDATE inspiration_adoptions SET enabled=? WHERE catalog_id=?", (int(enabled), catalog_id))
        self.bus.emit("inspiration.updated", {"catalog_id": catalog_id, "change": "enabled"})
        return self._adoption(catalog_id)

    def _fixture_files(self, catalog_id: str, fixture: dict) -> list[tuple[dict, Path]]:
        root = self.catalog.package_dir(catalog_id).resolve()
        files = []
        for item in fixture.get("files", []):
            path = (root / item["path"]).resolve()
            path.relative_to(root)
            if not path.is_file():
                raise ValueError("fixture_missing: 示例文件不存在")
            files.append((item, path))
        return files

    async def refresh_readiness(self, catalog_id: str, mode: str = "demo", materials: dict | None = None) -> dict:
        """取包、校验在线程池里做：远端目录时可能要下载包（T-413），不卡事件循环。"""
        try:
            doc = await asyncio.to_thread(self._get_for_run, catalog_id)
        except (KeyError, ValueError):
            return await asyncio.to_thread(self.readiness, catalog_id, mode, materials)
        for p in doc["prerequisites"]:
            if p["type"] != "connection":
                continue
            cid = p.get("connector_id")
            if not cid:
                continue
            conn = self.app.connectors.get(cid)
            checked = {"status": "not_configured"}
            if conn and conn.get("configured") and conn.get("state") != "disconnected":
                try:
                    checked = await self.app.connectors.check(conn)
                except Exception as exc:  # failed probe must never make the prerequisite ready  # noqa: BLE001  既有异常边界，吞错数量由 ratchet_swallow 限制
                    checked = {"status": "error", "error": str(exc)}
            self._connection_checks[cid] = (time.monotonic(), checked)
        return await asyncio.to_thread(self.readiness, catalog_id, mode, materials)

    def readiness(self, catalog_id: str, mode: str = "demo", materials: dict | None = None) -> dict:
        if mode not in ("demo", "user"):
            raise ValueError("mode must be demo or user")
        if materials is not None and (not isinstance(materials, dict) or any(not isinstance(v, str) for v in materials.values())):
            raise ValueError("materials must map prerequisite ids to file ids")
        try:
            doc = self._get_for_run(catalog_id)
        except KeyError:
            if not self._adoption(catalog_id):
                raise
            # 已下架但加过：示例跑不了（目录里没有示例了），本地技能照常能在聊天里用
            blocker = {"id": "package", "type": "package", "code": "delisted", "message": "这条灵感已下架，没有示例可运行", "setup": ""}
            return {"catalog_id": catalog_id, "ready": False, "blockers": [blocker], "checks": [dict(blocker, ready=False)]}
        except ValueError as exc:
            message = str(exc)
            blocker = {"id": "package", "type": "package", "code": "package_invalid", "message": message, "setup": "修复内容包"}
            return {"catalog_id": catalog_id, "ready": False, "blockers": [blocker], "checks": [dict(blocker, ready=False)]}
        blockers, checks = [], []

        def check(p, ok, code, message, **extra):
            result = {"id": p["id"], "type": p["type"], "ready": bool(ok), "code": None if ok else code,
                      "message": message, "setup": p.get("setup", ""), **extra}
            checks.append(result)
            if not ok and p.get("required", True):
                blockers.append({k: result[k] for k in ("id", "type", "code", "message", "setup")})

        package = {"id": "package", "type": "package", "required": True, "setup": "检查技能包"}
        try:
            self._validate_skill(self.catalog.package_dir(catalog_id))
            target = self._check_target(catalog_id, doc["entry"]["skill_ref"])
            check(package, True, "package_invalid", "技能包已校验", installed=target.is_dir())
        except ValueError as exc:
            check(package, False, "package_invalid", str(exc))
        fixture_files = []
        if mode == "demo":
            fixture = doc.get("fixture")
            fp = {"id": "fixture", "type": "fixture", "setup": "提供可用示例材料"}
            try:
                if not fixture:
                    raise ValueError("fixture_missing: 没有示例")
                fixture_files = self._fixture_files(catalog_id, fixture)
                check(fp, True, "fixture_missing", "示例文件存在")
            except (OSError, ValueError) as exc:
                check(fp, False, "fixture_missing", str(exc))
        for p in doc["prerequisites"]:
            kind = p["type"]
            ok = False
            extra = {}
            if kind == "material":
                if mode == "demo":
                    candidates = [path for item, path in fixture_files if item["prerequisite_id"] == p["id"]]
                    ok = bool(candidates) and all(not p.get("accepts") or path.suffix.lower() in p["accepts"] for path in candidates)
                else:
                    fid = (materials or {}).get(p["id"])
                    if fid:
                        try:
                            attachments = self.app.uploads.resolve([fid])
                            ok = bool(attachments) and all(self.ws.path(a["path"]).is_file() and (
                                not p.get("accepts") or Path(a["name"]).suffix.lower() in p["accepts"]) for a in attachments)
                        except (KeyError, ValueError, OSError):
                            ok = False
                code, message = "material_required", "材料已核对" if ok else "请提供有效材料"
            elif kind == "runtime":
                command = p.get("command")
                ok = bool(command and shutil.which(command))
                code, message = "runtime_missing", "运行环境可用" if ok else "找不到所需命令"
            elif kind == "connection":
                cid = p.get("connector_id")
                conn = self.app.connectors.get(cid) if cid else None
                at, probe = self._connection_checks.get(cid, (0, {"status": "unknown"})) if cid else (0, {"status": "unknown"})
                fresh = time.monotonic() - at < 30
                ok = bool(conn and conn.get("configured") and conn.get("state") != "disconnected"
                          and fresh and probe.get("status") == "connected")
                extra = {"configured": bool(conn and conn.get("configured")),
                         "connection_status": probe.get("status") if fresh else "unknown",
                         "verification": "connector_status" if fresh else "configuration_only"}
                code, message = "connection_required", "服务状态检查通过" if ok else "服务配置或连通状态尚未确认"
            elif kind == "device":
                cap = p.get("capability")
                from ..mesh.nodes import public_nodes_of

                for node in public_nodes_of(self.app.nodes):
                    commands = [c.get("name") if isinstance(c, dict) else c for c in node.get("commands", [])]
                    if cap and node.get("online") and (
                            cap == node.get("platform") or cap in commands or cap in node.get("capabilities", [])):
                        ok = True
                        break
                code, message = "device_offline", "在线设备具备所需能力" if ok else "没有具备所需能力的在线设备"
            else:
                code, message = "package_invalid", "未知前置类型"
            check(p, ok, code, message, **extra)
        return {"catalog_id": catalog_id, "ready": not blockers, "blockers": blockers, "checks": checks}

    def prepare(self, catalog_id: str) -> dict:
        doc = self._get_for_run(catalog_id)
        return {"catalog_id": catalog_id, "fixture": self._public_document(catalog_id, doc).get("fixture"),
                "readiness": self.readiness(catalog_id), "requires_confirmation": False}

    def _emit_run(self, run_id: str) -> None:
        row = self.db.one("SELECT run_id,catalog_id,session_id,status FROM inspiration_runs WHERE run_id=?", (run_id,))
        self.bus.emit("inspiration.run_updated", row)

    def _finish(self, run_id: str, status: str, error: str | None = None) -> dict:
        with self.db.write() as c:
            c.execute("UPDATE inspiration_runs SET status=?,error=?,updated_at=? WHERE run_id=?", (status, error, now(), run_id))
        self._emit_run(run_id)
        return self.get_run(run_id)

    def begin_run(self, catalog_id: str, request_id: str) -> tuple[dict, str | None, bool]:
        # 用户点「运行」就是同意（一次同意原则），不再要 confirmed
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128 or not request_id.strip():
            raise ValueError("a 1–128 character request_id is required")
        previous = self.db.one("SELECT * FROM inspiration_runs WHERE request_id=?", (request_id,))
        if previous:
            if previous["catalog_id"] != catalog_id:
                raise ValueError("idempotency_conflict: request_id 已用于另一条目")
            return self.get_run(previous["run_id"]), previous["session_id"], True
        doc = self._get_for_run(catalog_id)
        readiness = self.readiness(catalog_id)
        run_id, t = new_id("insrun"), now()
        status = "queued" if readiness["ready"] else "failed"
        fixture = doc.get("fixture") or {}
        try:
            with self.db.write() as c:
                c.execute("INSERT INTO inspiration_runs(run_id,request_id,catalog_id,catalog_version,fixture_version,status,blockers,error,created_at,updated_at)"
                          " VALUES(?,?,?,?,?,?,?,?,?,?)", (run_id, request_id, catalog_id, doc["entry"]["version"], fixture.get("version", ""),
                          status, dumps(readiness["blockers"]), None if readiness["ready"] else "前置条件未满足", t, t))
        except sqlite3.IntegrityError:
            previous = self.db.one("SELECT * FROM inspiration_runs WHERE request_id=?", (request_id,))
            if not previous or previous["catalog_id"] != catalog_id:
                raise ValueError("idempotency_conflict: request_id 已用于另一条目") from None
            return self.get_run(previous["run_id"]), previous["session_id"], True
        sid = None
        if readiness["ready"]:
            try:
                installed = self.install(catalog_id, for_run=True)
                # Freeze exact prompt and file identity before returning to the RPC background task.
                attachments = self._stage_fixture(catalog_id, fixture)
                context = {"inspiration": {"run_id": run_id, "catalog_id": catalog_id,
                           "catalog_version": doc["entry"]["version"], "fixture_version": fixture["version"],
                           "skill_ref": installed["skill_ref"], "prompt": fixture["prompt"],
                           "acceptance": fixture["acceptance"], "restrictions": fixture["restrictions"], "attachments": attachments}}
                sid = self.app.session_store.new_session("side", title=doc["entry"]["name"], context=context)
                self.app.session_store.post_agent_message(sid, f"灵感库示例：{doc['entry']['name']}\n{fixture['prompt']}",
                                                 meta={"inspiration_run_id": run_id, "inspiration_anchor": True})
                with self.db.write() as c:
                    c.execute("UPDATE inspiration_runs SET session_id=?,updated_at=? WHERE run_id=?", (sid, now(), run_id))
            except Exception as exc:  # noqa: BLE001  既有异常边界，吞错数量由 ratchet_swallow 限制
                self._finish(run_id, "failed", str(exc))
        self._emit_run(run_id)
        return self.get_run(run_id), sid, False

    def _stage_fixture(self, catalog_id: str, fixture: dict) -> list[dict]:
        attachments = []
        for item, source in self._fixture_files(catalog_id, fixture):
            fid = new_id("upl")
            relative = f"uploads/inspiration/{fid}-{source.name}"
            dest = self.ws.path(relative)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
            mime = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
            self.app.uploads.put({"file_id": fid, "name": source.name, "mime": mime, "size": dest.stat().st_size, "path": relative, "created_at": now()})
            attachments.extend(self.app.uploads.resolve([fid]))
        return attachments

    async def run(self, run_id: str) -> dict:
        row = self.db.one("SELECT * FROM inspiration_runs WHERE run_id=?", (run_id,))
        if not row:
            raise KeyError(run_id)
        if row["status"] != "queued" or not row["session_id"]:
            return self.get_run(run_id)
        if not all(self.app.modules.enabled(mid) for mid in ("inspiration", "skills")):
            return self._finish(run_id, "failed", "module_disabled: 灵感库或技能模块已关闭")
        # Claim before awaiting, so duplicate background dispatch cannot execute twice.
        self._finish(run_id, "running")
        try:
            ctx = self.app.session_store.session(row["session_id"])["context"]["inspiration"]
            text = (f"使用 skills/{ctx['skill_ref']}/SKILL.md 执行下面的公开示例。\n{ctx['prompt']}\n"
                    f"验收要求：{ctx['acceptance']}\n限制：" + "；".join(ctx["restrictions"]))
            result = await self.app.agent.queue.submit(text, session_id=row["session_id"], origin="inspiration", hidden_input=True,
                                                 input_meta={"inspiration_run_id": run_id, "attachments": ctx["attachments"]}, llm_kind="chat.main")
            if result["status"] == "cancelled":
                return self._finish(run_id, "cancelled", "运行已取消")
            if result["status"] in ("error", "failed"):
                return self._finish(run_id, "failed", result.get("error") or "模型运行失败")
            if result["status"] == "done" and self.get_run(run_id)["outputs"]:
                return self._finish(run_id, "needs_user", "产物已生成，尚未按 fixture.acceptance 验收")
            return self._finish(run_id, "failed", result.get("error") or "未生成可核对的真实产物，尚未验收")
        except asyncio.CancelledError:
            self._finish(run_id, "cancelled", "运行已取消")
            raise
        except Exception as exc:  # noqa: BLE001  既有异常边界，吞错数量由 ratchet_swallow 限制
            return self._finish(run_id, "failed", f"{type(exc).__name__}: {exc}")

    def verify_run(self, run_id: str, accepted: bool, acceptance_result: str) -> dict:
        if type(accepted) is not bool or not isinstance(acceptance_result, str) or not acceptance_result.strip():
            raise ValueError("accepted must be boolean and acceptance_result must be nonempty")
        row = self.db.one("SELECT * FROM inspiration_runs WHERE run_id=?", (run_id,))
        if not row:
            raise KeyError(run_id)
        if row["status"] != "needs_user":
            raise ValueError("run must be waiting for acceptance review")
        if accepted and not self.get_run(run_id)["outputs"]:
            raise ValueError("run has no real outputs to verify")
        status = "succeeded" if accepted else "failed"
        with self.db.write() as c:
            c.execute("UPDATE inspiration_runs SET status=?,acceptance_result=?,verified_at=?,error=?,updated_at=? WHERE run_id=? AND status='needs_user'",
                      (status, acceptance_result.strip(), now() if accepted else None,
                       None if accepted else acceptance_result.strip(), now(), run_id))
        self._emit_run(run_id)
        return self.get_run(run_id)

    def get_run(self, run_id: str) -> dict:
        row = self.db.one("SELECT * FROM inspiration_runs WHERE run_id=?", (run_id,))
        if not row:
            raise KeyError(run_id)
        end = now() if row["status"] in ("queued", "running") else row["updated_at"]
        artifacts = self.db.all("SELECT * FROM artifacts WHERE session_id=? AND deleted=0 AND created_at>=? AND created_at<=? ORDER BY created_at",
                                (row["session_id"], row["created_at"], end)) if row["session_id"] else []
        outputs = [{"artifact_id": a["artifact_id"], "title": a["title"], "kind": a["kind"],
                    "created_at": int(a["created_at"] * 1000), "file": self.app.artifacts.file_info(a)} for a in artifacts
                   if self.ws.path(a["path"]).is_file()]
        return {**row, "blockers": json.loads(row["blockers"]), "outputs": outputs,
                "created_at": int(row["created_at"] * 1000), "updated_at": int(row["updated_at"] * 1000)}

    def recover(self) -> int:
        rows = self.db.all("SELECT run_id FROM inspiration_runs WHERE status IN ('queued','running')")
        for row in rows:
            self._finish(row["run_id"], "failed", "Familiar 重启中断了运行；未自动重跑")
        return len(rows)

    def feedback(self, catalog_id: str, kind: str) -> dict:
        if kind not in ("dismiss", "like", "none"):
            raise ValueError("kind must be dismiss, like or none")
        self.catalog.get(catalog_id)
        with self.db.write() as c:
            c.execute("INSERT INTO inspiration_feedback(catalog_id,kind,updated_at) VALUES(?,?,?) ON CONFLICT(catalog_id)"
                      " DO UPDATE SET kind=excluded.kind,updated_at=excluded.updated_at", (catalog_id, kind, now()))
        self.bus.emit("inspiration.updated", {"catalog_id": catalog_id, "change": "feedback"})
        return {"catalog_id": catalog_id, "kind": kind}

    def recommendations(self, query: str = "", limit: int = 10) -> dict:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        excluded = {r["catalog_id"] for r in self.db.all("SELECT catalog_id FROM inspiration_adoptions")}
        excluded.update(r["catalog_id"] for r in self.db.all("SELECT catalog_id FROM inspiration_feedback WHERE kind='dismiss'"))
        excluded.update(self.hidden())
        picked = [d for d in self.catalog.documents() if self.catalog.matches(d["entry"], query) and d["entry"]["id"] not in excluded]
        return {"entries": [self._entry(d["entry"], d) for d in picked[:limit]]}


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("inspiration.recover", "U20-feed-ideas", "recover", "inspiration.recover", recover_only=True),
            Service("inspiration.sync_start", "U20-feed-ideas", "recover", "inspiration.sync_start", module="inspiration"),
            Service("inspiration.directory", "U20-feed-ideas", "recover", "inspiration.directory", after=("inspiration.sync_start",), module="inspiration")]
