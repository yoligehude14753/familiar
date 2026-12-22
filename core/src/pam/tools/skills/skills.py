# Skills（逆向 H6）：workspace/skills/<name>/{skill.yaml, SKILL.md, references/, scripts/}。
# 自带 skill 由 seeds/skills 拷进工作区，按种子哈希清单（skills/.seeds.json）自动升级；会话不能直接改自带的，要纠正就另写一份 amends（R-SK-05/06）。
# skill_improvement.managed=true 的是每日审计学到的；被人改过就转为非托管（R-SK-07）。参数：policies/skills.toml（docs/design/skills.md）。
# 检索：精确名优先，名称/标题/描述/类别权重高，正文低；include_in_prompt=true 的短描述按预算常驻（"手头的 skill"），其余用 skill_search。
# 用法：app.skills.list(); app.skills.find("邮件 日程"); app.skills.prompt_list(); Skills.validate(descriptor, markdown)
from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ...base import oscompat
from ...base import respath, design, yamlish
from ...mem.memory import query_terms
from ...base.seeding import SEEDS_MANIFEST, score, seed_tree, sha256, tree_hash

if TYPE_CHECKING:
    from ...app import App
    from ...store.events import EventBus
    from ...store.workspace import Workspace
    from ...conf.config import Config
    from ...store.db import DB

log = logging.getLogger("pam.skills")

NAME = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
CATEGORIES = ("Business", "Communication", "Creation", "Finance", "Health and fitness", "Home", "Learning and customization", "Media",
              "Personal planning", "Privacy", "Shopping", "Travel and local plans", "Work and knowledge", "Writing")
BANNED = ("；", ";", "——", "—", "–", "“", "”")  # 体例：不用分号、破折号、弯引号（H6）；只查代码块以外的文字
# 密钥形状（R-SK-21，OpenClaw skill-workshop 拒绝写入 critical secret；具体形状自定）
SECRETS = [re.compile(p) for p in (r"sk-[A-Za-z0-9_\-]{20,}", r"AKIA[0-9A-Z]{16}", r"gh[pousr]_[A-Za-z0-9]{30,}", r"xox[abpr]-[A-Za-z0-9\-]{10,}",
                                    r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"AIza[0-9A-Za-z_\-]{35}", r"(?i)\b(?:api[_-]?key|token|secret|password)\s*[=:]\s*['\"]?[A-Za-z0-9_\-/+]{16,}")]
_FENCE = re.compile(r"```.*?```", re.S)
_INLINE = re.compile(r"`[^`\n]*`")
_LABEL = re.compile(r"^\s*-\s*[^\s：:`*]{1,6}\s*[：:]\s*\S")  # "- 标签：内容" 式条目


def pol(key: str, default):
    return design.policy("skills").get(key, default)


def _prose(markdown: str) -> str:
    return _INLINE.sub("", _FENCE.sub("", markdown))


class Skills:
    DIR = "skills"

    def __init__(self, app: "App", db: "DB", cfg: "Config", ws: "Workspace", bus: "EventBus"):
        self.app = app
        self.db = db
        self.cfg = cfg
        self.ws = ws
        self.bus = bus
        # 技能目录 → (两个文件的指纹, 解析结果)。每轮列技能（prompt_list）原来对每个技能读两个文件、算一遍 sha256；
        # 指纹没变就复用解析结果，换成每个技能两次 stat。指纹见 _stamp。
        self._parsed: dict[str, tuple[tuple, tuple]] = {}
        self._builtin: tuple[tuple, frozenset] | None = None  # builtin_names 的缓存：(清单指纹, 名字)

    @staticmethod
    def _stamp(y: Path, md: Path) -> tuple | None:
        """skill.yaml 与 SKILL.md 的 (inode, 大小, mtime_ns)；缺一个返回 None。内容改了、换了文件、增删都会变。"""
        try:
            a, b = y.stat(), md.stat()
        except OSError:
            return None
        return (a.st_ino, a.st_size, a.st_mtime_ns, b.st_ino, b.st_size, b.st_mtime_ns)

    @staticmethod
    def _racy(stamp: tuple) -> bool:
        """mtime 离现在不到 1 秒：文件系统时间戳有粒度，紧接着的第二次同大小改写可能 mtime 不变，这种指纹不记（下次照常读）。"""
        return time.time_ns() - max(stamp[2], stamp[5]) < 1_000_000_000

    @property
    def root(self) -> Path:
        replica = getattr(self.ws, "replica", None)
        if replica and self.cfg.desktop_runtime == "local":
            return replica.root / self.DIR
        return self.ws.root / self.DIR

    def init(self) -> list[str]:
        if self.cfg.desktop_runtime == "local":
            # 只在副本首次建立时 seed；HA 复制来的云端 skill 不在 Mac 上升级或覆盖。
            if self.root.exists():
                return []
            return seed_tree("skills", self.root, upgrade=False)
        rep: dict = {}
        out = seed_tree("skills", self.root, upgrade=bool(pol("seeds.auto_upgrade", True)), report=rep, own=True)
        for name, local in rep["kept_local"]:
            self.record_change("kept_local", name, self._title_of(self.root / "_local" / local) or name, "upgrade", local=local)
        for name in rep["removed"]:
            self.record_change("removed", name, name, "upgrade")
        for name in rep["skipped"]:
            log.info("自带技能 %s 和你的同名技能撞名，留着你的、这个自带的不装", name)
        if (out or rep["kept_local"] or rep["removed"]) and self.ws.has_git():
            self.ws.commit(f"skills: seed {', '.join(out + rep['removed'])}")
        return out

    def builtin_names(self) -> set[str]:
        """自带 skill：种子清单里记着的目录（不信 skill.yaml 里的 builtin 字段，那是能被改的）。清单按指纹缓存（同 _load），改了就重读。"""
        manifest = self.root / SEEDS_MANIFEST
        try:
            st = manifest.stat()
            stamp = (str(manifest), st.st_ino, st.st_size, st.st_mtime_ns)
        except OSError:
            stamp = None
        if stamp is not None and self._builtin is not None and self._builtin[0] == stamp:
            return set(self._builtin[1])
        try:
            names = set(json.loads(manifest.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            self._builtin = None
            return {d.name for d in respath.pkg_file("seeds", "skills").iterdir() if d.is_dir()}
        if stamp is not None and not (time.time_ns() - stamp[3] < 1_000_000_000):
            self._builtin = (stamp, frozenset(names))
        else:
            self._builtin = None
        return names

    def _load(self, d: Path, builtin: set[str] | None = None) -> dict | None:
        y, md = d / "skill.yaml", d / "SKILL.md"
        stamp = self._stamp(y, md)
        if stamp is None:
            self._parsed.pop(d.name, None)
            return None
        hit = self._parsed.get(d.name)
        if hit is not None and hit[0] == stamp:
            meta, body, revision = hit[1]
        else:
            meta = yamlish.load_file(y)  # 坏 yaml 只跳过这一个，不拖垮列表和系统提示
            try:
                body = md.read_text(encoding="utf-8") if meta is not None else ""
            except (OSError, ValueError) as e:  # 不是 UTF-8（UnicodeDecodeError）、读不了
                log.warning("技能 %s 读不了，先跳过：%s", d.name, e)
                meta = None
            if meta is None:
                self._parsed.pop(d.name, None)
                return None
            revision = sha256(md)
            if self._racy(stamp):
                self._parsed.pop(d.name, None)
            else:
                self._parsed[d.name] = (stamp, (meta, body, revision))
        if meta.get("name") not in (None, "", d.name):  # 名字就是目录名（目录名唯一，名字也就唯一）
            log.warning("技能 %s 的 skill.yaml 写的名字是 %s，按目录名算", d.name, meta.get("name"))
        si = meta.get("skill_improvement") if isinstance(meta.get("skill_improvement"), dict) else {}
        is_builtin = d.name in (builtin if builtin is not None else self.builtin_names())
        return {"name": d.name, "dir": d.name, "title": str(meta.get("title") or d.name),
                "description": str(meta.get("description") or ""), "category": str(meta.get("category") or ""),
                "include_in_prompt": bool(meta.get("include_in_prompt", False)), "amends": meta.get("amends") or None,
                "learned": bool(si.get("managed")) and not is_builtin, "status": str(si.get("status") or "active"), "builtin": is_builtin,
                "edited_by_user": bool(si.get("edited_by_user")),
                "path": f"{self.DIR}/{d.name}/SKILL.md", "revision": revision, "meta": meta, "body": body}

    def list(self, include_retired: bool = False) -> list[dict]:
        if not self.root.exists():
            return []
        b = self.builtin_names()
        out = [s for d in sorted(self.root.iterdir()) if d.is_dir() and not d.name.startswith((".", "_")) for s in [self._load(d, b)] if s]
        if include_retired:
            return out
        market_refs = self._market_refs()
        enabled_market_refs = {r["skill_ref"] for r in self.db.all(
            "SELECT skill_ref FROM inspiration_adoptions WHERE enabled=1")}
        off = set(self.disabled())
        mods = self.app.modules
        return [s for s in out if s["status"] != "retired" and s["dir"] not in off and
                (s["dir"] not in market_refs or (s["dir"] in enabled_market_refs and mods.enabled("inspiration"))) and
                (not (m := s["meta"].get("module")) or m not in mods.specs or mods.enabled(m))]  # 技能归的功能模块关着不列（邮件和日程晨报归 accounts）

    def _market_refs(self) -> set[str]:
        refs = set()
        for r in self.db.all("SELECT value FROM kv WHERE key LIKE 'inspiration.installed:%'"):
            try:
                refs.add(json.loads(r["value"])["skill_ref"])
            except (ValueError, KeyError, TypeError):
                continue
        return refs

    # ---------- 技能页的停用与删除（DEC-112、DEC-53，T-411） ----------
    DISABLED_KEY = "skills.disabled"

    def disabled(self) -> list[str]:
        """用户在技能页停用的（自带、学到的、你的）；灵感库添加的停用记在 inspiration_adoptions.enabled。"""
        try:
            v = json.loads(self.db.kv_get(self.DISABLED_KEY) or "[]")
        except ValueError:
            return []
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []

    def _adoptions(self) -> dict[str, dict]:
        return {r["skill_ref"]: dict(r) for r in self.db.all("SELECT catalog_id,skill_ref,enabled FROM inspiration_adoptions")}

    def page(self) -> list[dict]:
        """技能页的行：模型能看到的那些（不含审计淘汰的、只为示例装上的灵感包），连同停用的；每行带来源和开关状态。
        source ∈ builtin / learned / yours / inspiration；灵感库添加的带 catalog_id、added_by（agent = Familiar 装的）、delisted（已下架）；
        灵感库关着时这些显示为停用、开关不能动（module_off），重新打开后回到各自原来的状态。"""
        ins = getattr(self.app, "inspiration", None)
        adopted = self._adoptions()
        market = self._market_refs()
        off = set(self.disabled())
        module_on = self.app.modules.enabled("inspiration")
        out = []
        for s in self.list(include_retired=True):
            if s["status"] == "retired":
                continue
            a = adopted.get(s["dir"])
            if a is None and s["dir"] in market:
                continue
            row = {**s, "enabled": s["dir"] not in off, "deletable": not s["builtin"],
                   "source": "builtin" if s["builtin"] else "learned" if s["learned"] else "yours"}
            if a is not None:
                ad = ins.adoption(a["catalog_id"]) if ins is not None else None
                delisted = False
                if ins is not None:
                    try:
                        ins.catalog.get(a["catalog_id"])
                    except KeyError:
                        delisted = True
                    except (OSError, ValueError):
                        pass
                row.update({"source": "inspiration", "catalog_id": a["catalog_id"], "enabled": bool(a["enabled"]) and module_on,
                            "module_off": not module_on, "added_by": (ad or {}).get("added_by", "user"), "delisted": delisted})
            out.append(row)
        return out

    def set_enabled(self, name: str, enabled: bool) -> dict:
        """停用 / 重新启用一个技能，四种来源都行；灵感库添加的转给 inspiration.set_enabled（灵感库关着时不能动）。"""
        s = self.get(name)
        if s is None:
            raise KeyError("没有这个技能")
        a = self._adoptions().get(s["dir"])
        if a is not None:
            if not self.app.modules.enabled("inspiration"):
                raise ValueError("module_off: 灵感库关着，打开后才能启用或停用从灵感库添加的技能")
            self.app.inspiration.set_enabled(a["catalog_id"], enabled)
        else:
            off = set(self.disabled())
            if enabled:
                off.discard(s["dir"])
            else:
                off.add(s["dir"])
            self.db.kv_set(self.DISABLED_KEY, json.dumps(sorted(off)) if off else None)
        self.bus.emit("skills.updated", {"name": s["dir"], "change": "enabled"})
        return {"name": s["dir"], "enabled": enabled}

    def delete(self, name: str) -> dict:
        """删除（不确认）：学到的、你的、灵感库添加的能删，自带的只能停用。灵感库添加的连同添加记录一起去掉，改过的文件也删。"""
        s = self.get(name)
        if s is None:
            raise KeyError("没有这个技能")
        if s["builtin"]:
            raise PermissionError("自带的技能不能删除，可以停用")
        d = self.root / s["dir"]
        a = self._adoptions().get(s["dir"])
        if a is not None:
            self.app.inspiration.remove(a["catalog_id"])
        if d.is_symlink():
            d.unlink()
        elif d.is_dir():
            oscompat.rmtree(d)
        off = set(self.disabled())
        if s["dir"] in off:
            off.discard(s["dir"])
            self.db.kv_set(self.DISABLED_KEY, json.dumps(sorted(off)) if off else None)
        if self.ws.has_git():
            self.ws.commit(f"skills: 删除 {s['dir']}")
        self.bus.emit("skills.updated", {"name": s["dir"], "change": "deleted"})
        return {"name": s["dir"], "deleted": True}

    def get(self, name: str) -> dict | None:
        return next((s for s in self.list(include_retired=True) if s["name"] == name or s["dir"] == name), None)

    # ---------- 会话写入（tools.file 调） ----------
    def guard_write(self, rel: str) -> None:
        """自带 skill 和种子清单不许会话直接改（R-SK-06）。"""
        parts = rel.replace("\\", "/").split("/")
        # macOS / Windows 的文件系统不分大小写：Skills/forget/SKILL.md 写的是同一个文件，按小写比（C12-17）
        parts = [x for x in parts if x not in ("", ".")]
        if len(parts) < 2 or parts[0].lower() != self.DIR.lower():
            return
        low = {n.lower(): n for n in self.builtin_names()}
        if parts[1].lower() in low:
            parts[1] = low[parts[1].lower()]
        elif parts[1].lower() == SEEDS_MANIFEST.lower():
            parts[1] = SEEDS_MANIFEST
        from ...base import locale as i18n

        en = i18n.effective(self.app) == "en"
        if parts[1] == SEEDS_MANIFEST:
            raise PermissionError("This file is maintained by the system and can't be changed" if en else "这个文件由系统维护，不能改")
        if parts[1] in self.builtin_names():
            raise PermissionError(f"{parts[1]} is a built-in skill: read-only, replaced whole on upgrade. To change how it works, create skills/<new_name>/ "
                                  f"with amends: {{skill: {parts[1]}, reviewed_revision: <sha256 of its SKILL.md>}} in skill.yaml" if en else
                                  f"{parts[1]} 是自带的 skill，只读，升级时会整份替换。要改做法就新建 skills/<新名字>/，"
                                  f"skill.yaml 里写 amends: {{skill: {parts[1]}, reviewed_revision: <它 SKILL.md 的 sha256>}}")

    def after_write(self, rel: str) -> None:
        """学到的 skill 被会话改过（用户让改的）：转为非托管，以后审计不再整份覆盖（R-SK-07）。"""
        parts = rel.split("/")
        if len(parts) < 3 or parts[0] != self.DIR:
            return
        self.mark_user_edited(parts[1])

    def mark_user_edited(self, name: str) -> bool:
        """学到的 skill 转成「你的」：文件工具、shell（ExecGuard，T-419）、审计发现被改过（publish）都走这里。"""
        d = self.root / name
        s = self._load(d) if d.is_dir() else None
        if not s or not s["learned"]:
            return False
        meta = s["meta"]
        si = dict(meta.get("skill_improvement") or {})
        si.update({"managed": False, "edited_by_user": True})
        meta["skill_improvement"] = si
        (d / "skill.yaml").write_text(yamlish.dumps(meta), encoding="utf-8")
        return True

    def learned_hashes(self) -> dict[str, str]:
        return {s["dir"]: tree_hash(self.root / s["dir"]) for s in self.list(include_retired=True) if s["learned"]}

    def check_write(self, rel: str, text: str) -> str | None:
        """会话写 skills/<x>/SKILL.md 或 skill.yaml 前查密钥和长度（G-D19-17，同审计的 validate）；不合格返回给模型看的原因。"""
        parts = rel.split("/")
        if len(parts) != 3 or parts[0] != self.DIR or parts[2] not in ("SKILL.md", "skill.yaml"):
            return None
        mx = int(pol("authoring.max_skill_bytes", 40000))
        if len(text.encode()) > mx:
            return f"{rel} 超过 {mx} 字节，没写。把做法写短：只留步骤和判断，长资料放 references/ 里"
        if any(p.search(text) for p in SECRETS):
            return f"{rel} 里有像密钥或口令的内容，没写。skill 里不放密钥，要用到时写「找用户要」或用 SECRET_ 代号"
        return None

    # ---------- 最近变化（DEC-113）与升级时另存的副本（T-420） ----------
    CHANGE_KEY = "skills.change:"
    CHANGE_DAYS = 7
    _change_ms = 0  # 最近一条「现在记的」变化的毫秒时间戳（record_change 保证键不撞）

    def record_change(self, kind: str, name: str, title: str, by: str, at: float | None = None, **extra) -> None:
        """kind：added / rewritten / retired（每晚审计）、kept_local / removed（自带技能升级）。只记不发消息；30 天前的顺手清掉。"""
        ms = int(at * 1000) if at is not None else max(int(time.time() * 1000), self._change_ms + 1)  # 键 = 毫秒 + 名字：同一毫秒里同一个技能连记几条（新增、改写、淘汰）会互相覆盖，
        if at is None:                                                                                  # 现在记的每条至少比上一条晚 1 毫秒，键不撞、顺序就是发生顺序
            self._change_ms = ms
        self.db.kv_set(f"{self.CHANGE_KEY}{ms:013d}:{name}",
                           json.dumps({"at": ms, "kind": kind, "name": name, "title": title, "by": by, **extra}, ensure_ascii=False))
        ts = ms / 1000
        cut = f"{self.CHANGE_KEY}{int((ts - 30 * 86400) * 1000):013d}"
        with self.db.write():
            for k, _ in self.db.kv_scan(self.CHANGE_KEY):
                if k < cut:
                    self.db.kv_del(self.CHANGE_KEY + k[len(self.CHANGE_KEY):])

    def changes(self, now: float | None = None) -> list[dict]:
        """最近 7 天的变化，新的在前。"""
        cut = f"{self.CHANGE_KEY}{int(((now if now is not None else time.time()) - self.CHANGE_DAYS * 86400) * 1000):013d}"
        rows = self.db.all("SELECT value FROM kv WHERE key LIKE ? AND key >= ? ORDER BY key DESC", (self.CHANGE_KEY + "%", cut))
        out = []
        for r in rows:
            try:
                out.append(json.loads(r["value"]))
            except ValueError:
                continue
        return out

    @staticmethod
    def _title_of(d: Path) -> str:
        meta = yamlish.load_file(d / "skill.yaml")
        return str(meta.get("title") or "") if meta else ""

    def local_copies(self) -> list[dict]:
        """_local 里升级时另存的那份（被改过的自带技能），还没找回的都列出来。"""
        base = self.root / "_local"
        if not base.is_dir():
            return []
        out = []
        for d in sorted(base.iterdir()):
            if d.is_dir() and (d / "SKILL.md").exists():
                name = d.name.rsplit("-", 1)[0]
                out.append({"local": d.name, "name": name, "title": self._title_of(d) or name, "at": int(d.stat().st_mtime * 1000)})
        return out

    def restore_local(self, local: str) -> dict:
        """找回 _local 里的一份：原名空着就用原名，否则 <原名>_mine（再撞加 _2…），变成「你的」技能；_local 里那份挪走。"""
        src = self.root / "_local" / local
        if "/" in local or local.startswith(".") or not (src / "SKILL.md").exists():
            raise KeyError("没有这份另存的技能")
        base = local.rsplit("-", 1)[0]
        name = base if not (self.root / base).exists() else f"{base}_mine"
        n = 2
        while (self.root / name).exists():
            name, n = f"{base}_mine_{n}", n + 1
        shutil.move(str(src), str(self.root / name))
        y = self.root / name / "skill.yaml"
        meta = (yamlish.load_file(y) if y.exists() else None) or {}
        meta["name"] = name
        meta.pop("builtin", None)
        si = dict(meta.get("skill_improvement") or {})
        if si:
            si.update({"managed": False, "edited_by_user": True})
            meta["skill_improvement"] = si
        y.write_text(yamlish.dumps(meta), encoding="utf-8")
        if self.ws.has_git():
            self.ws.commit(f"skills: 找回 {local} 为 {name}")
        return {"name": name, "title": str(meta.get("title") or name)}

    # ---------- 检索与常驻列表 ----------
    def find(self, query: str, top_k: int | None = None) -> dict:
        """skill_search（R-SK-12，结果契约照 OpenClaw）：精确名排第一；默认 search.default_top_k 条、最多 max_top_k；
        只返回名字、标题、位置、短描述和来源；命中的 skill 有 amends 修订时，修订一起带出来（不占名额）。"""
        k = int(top_k or pol("search.default_top_k", 5))
        k = max(1, min(k, int(pol("search.max_top_k", 20))))
        q = (query or "").strip().lower()
        terms = query_terms(query)
        rows = self.list()
        hits = []
        for s in rows:
            exact = q and q in (s["name"].lower(), s["name"].replace("_", " ").lower(), s["title"].lower(), s["dir"].lower())
            sc = 1000.0 if exact else score(terms, [s["name"].replace("_", " "), s["title"], s["description"], s["category"]], s["body"])
            if sc > 0:
                hits.append((sc, s))
        hits.sort(key=lambda x: x[0], reverse=True)
        top = [s for _, s in hits[:k]]
        names = {s["name"] for s in top}
        amends = [s for s in rows if isinstance(s["amends"], dict) and s["amends"].get("skill") in names and s["name"] not in names]
        return {"skills": [self._hit(s) for s in top + amends], "has_more": len(hits) > k}

    def search(self, query: str, top_k: int | None = None) -> list[dict]:
        return self.find(query, top_k)["skills"]

    @staticmethod
    def _hit(s: dict) -> dict:
        return {"name": s["name"], "title": s["title"], "description": s["description"], "path": s["path"],
                "source": "builtin" if s["builtin"] else ("learned" if s["learned"] else "workspace"),
                "amends": s["amends"].get("skill") if isinstance(s["amends"], dict) else None}

    def _lang(self) -> str:
        from ...base import locale as i18n

        return "en" if i18n.effective(self.app) == "en" else "zh"

    def _tag(self, s: dict) -> str:
        en = self._lang() == "en"
        if isinstance(s["amends"], dict):
            return f" (amends {s['amends'].get('skill')})" if en else f"（修订 {s['amends'].get('skill')}）"
        if s["builtin"]:
            return " (built-in)" if en else "（自带）"
        return (" (learned)" if en else "（学到的）") if s["learned"] else ""

    def prompt_list(self) -> str:
        """常驻列表（R-SK-10）：只放 include_in_prompt 的；超预算先去描述保名字和路径，再不够只列前几条并提示去搜。"""
        rows = [s for s in self.list() if s["include_in_prompt"]]
        en = self._lang() == "en"
        if not rows:
            return "(none)" if en else "（暂无）"
        budget, dmax = int(pol("prompt_list.budget_chars", 2400)), int(pol("prompt_list.description_chars", 120))
        sep = ": " if en else "："
        base = [(f"- {s['name']} ({s['path']})" if en else f"- {s['name']}（{s['path']}）") + self._tag(s) for s in rows]
        full = [b + f"{sep}{s['description'][:dmax]}" for b, s in zip(base, rows)]
        if sum(len(x) + 1 for x in full) <= budget:
            return "\n".join(full)
        left = budget - sum(len(x) + 1 for x in base)
        if left >= 0:  # 名字和路径都放得下：按顺序用剩下的预算放描述
            out = []
            for b, s in zip(base, rows):
                d = f"{sep}{s['description'][:dmax]}"
                if len(d) <= left:
                    out.append(b + d)
                    left -= len(d)
                else:
                    out.append(b)
            return "\n".join(out)
        out, used = [], 0
        for b in base:
            if used + len(b) + 1 > budget:
                break
            out.append(b)
            used += len(b) + 1
        more = len(rows) - len(out)
        return "\n".join(out) + (f"\n({more} more not listed; use skill_search)" if en else f"\n（还有 {more} 个没列出来，用 skill_search 搜）")

    def catalog_line(self) -> str:
        """常驻列表后面一行：灵感库里还没装、能用 skill_install 装上的做法（名称和 catalog_id），按 prompt_list.catalog_chars 截断；
        灵感库关着或目录还没算好时为空（OpenClaw：没列全的目录要明说，让模型按任务去搜）。"""
        ins = getattr(self.app, "inspiration", None)
        if ins is None or not self.app.modules.enabled("inspiration"):
            return ""
        budget = int(pol("prompt_list.catalog_chars", 0))
        if budget <= 0:  # 默认不常驻：没装的做法靠 skill_search 带出来（结果里的 catalog），系统提示每轮不背这份名单。先判预算再取目录：directory() 每次查三张表还会触发后台整库刷新
            return ""
        rows = ins.directory()
        if not rows:
            return ""
        en = self._lang() == "en"
        items, used = [], 0
        for cid, name in rows:
            item = f"{name} ({cid})" if en else f"{name}（{cid}）"
            if used + len(item) + 1 > budget:
                break
            items.append(item)
            used += len(item) + 1
        more = len(rows) - len(items)
        if en:
            return ("\nIn the inspiration library, not installed yet (if one fits the task, skill_install it, then read its SKILL.md; skill_search finds these too): "
                    + ", ".join(items) + (f", and {more} more" if more else ""))
        return "\n灵感库里还没装的（有对口的就用 skill_install 装上再读它的 SKILL.md；skill_search 也会搜出来）：" + "、".join(items) + (f" 等，另有 {more} 个" if more else "")

    # ---------- 校验与发布（Skill 审计用） ----------
    @staticmethod
    def validate(descriptor: dict, markdown: str, kind: str = "skill") -> list[str]:
        probs = []
        prose = _prose(markdown)
        if kind == "skill":
            if not NAME.match(str(descriptor.get("name") or "")):
                probs.append("name 必须是 snake_case（小写字母、数字、下划线）")
            for k in ("title", "description", "category"):
                if not str(descriptor.get(k) or "").strip():
                    probs.append(f"skill.yaml 缺 {k}")
            if descriptor.get("category") and descriptor["category"] not in CATEGORIES:
                probs.append(f"category 不在列表里：{descriptor['category']}")
            dmax = int(pol("authoring.description_max_chars", 160))
            if len(str(descriptor.get("description") or "")) > dmax:
                probs.append(f"description 超过 {dmax} 字")
            heads = re.findall(r"^## .+$", _FENCE.sub("", markdown), re.M)
            for sec in ("## Available connectors", "## Alternatives for better results"):
                if sec not in heads:
                    probs.append(f"SKILL.md 缺 {sec}")
            if heads and heads[-1] != "## Alternatives for better results":
                probs.append("最后一节必须是 ## Alternatives for better results")
            lines = _INLINE.sub("x", _FENCE.sub("", markdown)).splitlines()  # 行内代码换成占位，免得剥掉后把句子误判成标签
            if any(_LABEL.match(ln) or re.match(r"^\s*-\s*\*\*[^*]+\*\*\s*[：:]", ln) for ln in lines):
                probs.append("不要写“标签：内容”式条目，写成以动作开头的完整句子")
        else:
            if not re.match(r"^[a-z][a-z0-9_.\-]{1,63}$", str(descriptor.get("id") or "")):
                probs.append("connector id 无效")
            for sec in ("## Connect", "## Limits", "## Related skills"):
                if sec not in markdown:
                    probs.append(f"CONNECTOR.md 缺 {sec}")
        if not re.match(r"^# \S", markdown.lstrip()):
            probs.append("正文要以一个 # 标题开头")
        if markdown.lstrip().startswith("---"):
            probs.append("正文不要 frontmatter")
        if re.search(r"^\s*\|.*\|\s*$", prose, re.M):
            probs.append("不要用表格")
        bad = [b for b in BANNED if b in prose]
        if bad:
            probs.append(f"体例禁用字符：{' '.join(bad)}")
        mx = int(pol("authoring.max_skill_bytes", 40000))
        if len(markdown.encode()) > mx:
            probs.append(f"正文超过 {mx} 字节")
        blob = markdown + "\n" + json.dumps(descriptor, ensure_ascii=False)
        if any(p.search(blob) for p in SECRETS):
            probs.append("里面有像密钥或口令的内容，不能写进 skill")
        return probs

    def publish(self, descriptor: dict, markdown: str, expected_revision: str | None, measurement: dict | None, run_id: str) -> dict:
        """写 workspace/skills/<name>/。只允许新建或替换 managed=true 的；expected_revision 必须对上。"""
        name = descriptor["name"]
        d = self.root / name
        cur = self._load(d) if d.exists() else None
        if cur and not cur["learned"]:
            raise PermissionError(f"{name} 不是审计管理的 skill（自带的或被人改过的），不能替换")
        wrote = ((cur or {}).get("meta", {}).get("skill_improvement") or {}).get("revision")
        if cur and wrote and wrote != cur["revision"]:  # 上次审计写完后被别的路子改过（shell、外部编辑器）：转成「你的」，不覆盖
            self.mark_user_edited(name)
            raise PermissionError(f"{name} 上次写完后被人改过，已转成用户的，不能替换")
        if cur and expected_revision != cur["revision"]:
            raise ValueError(f"{name} 的 revision 对不上（期望 {expected_revision}，实际 {cur['revision'][:12]}）")
        if not cur and expected_revision:
            raise ValueError(f"{name} 不存在，expected_revision 应为空")
        meta = {k: v for k, v in descriptor.items() if k != "skill_improvement"}
        prev = (cur or {}).get("meta", {}).get("skill_improvement") or {}
        history = list(prev.get("history") or []) + [run_id]
        body = markdown.rstrip() + "\n"
        status = (descriptor.get("skill_improvement") or {}).get("status", "active")
        meta["skill_improvement"] = {"managed": True, "status": status, "history": history[-10:],
                                     "revision": hashlib.sha256(body.encode()).hexdigest(), **({"measurement": measurement} if measurement else {})}
        d.mkdir(parents=True, exist_ok=True)
        (d / "skill.yaml").write_text(yamlish.dumps(meta), encoding="utf-8")
        (d / "SKILL.md").write_text(body, encoding="utf-8")
        self.ws.commit(f"skill audit: {name}")
        kind = "added" if not cur else ("retired" if status == "retired" and cur["status"] != "retired" else "rewritten")
        if not (cur and status == "retired" and cur["status"] == "retired"):
            self.record_change(kind, name, str(meta.get("title") or name), "audit")
        return {"name": name, "path": f"{self.DIR}/{name}/SKILL.md", "status": meta["skill_improvement"]["status"]}


def skill_hits(app: "App", hit) -> list[dict]:
    """用户的技能（不含自带的）里记着这件事的：{name, title, lines:[行号]}。自带技能是产品的说明书，不会记着用户的事。"""
    sk = getattr(app, "skills", None)
    if sk is None:
        return []
    out = []
    for s in sk.list(include_retired=True):
        if s["builtin"]:
            continue
        nums = [i for i, ln in enumerate(s["body"].splitlines(), 1) if ln.strip() and not ln.lstrip().startswith("#") and hit(ln)]
        desc_hit = hit(f"{s['title']} {s['description']}")
        if nums or desc_hit:
            out.append({"name": s["name"], "dir": s["dir"], "title": s["title"], "lines": nums, "whole": desc_hit})
    return out


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（没有表，管用户的技能文件）：命中的行删掉；标题或说明本身就是这件事的，整份技能删掉（留着也只剩个空壳）。备份包里没有技能文件，不做。"""
    import shutil

    if scope.archive or not scope.matching:
        return {}
    sk = app.skills
    n = 0
    for h in skill_hits(app, scope.hit):
        d = sk.root / h["dir"]
        if h["whole"]:
            oscompat.rmtree(d, ignore_errors=True)
            n += 1
            continue
        md = d / "SKILL.md"
        lines = md.read_text(encoding="utf-8").splitlines()
        drop = set(h["lines"])
        md.write_text("\n".join(ln for i, ln in enumerate(lines, 1) if i not in drop).rstrip() + "\n", encoding="utf-8")
        n += 1
    return {"skills": n} if n else {}


def services() -> list:
    from ...base.lifecycle import Service

    return [Service("skills.init", "U15-tool-registry", "recover", "skills.init", after=("workspace.init",))]
