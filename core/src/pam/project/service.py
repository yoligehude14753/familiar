# 项目实体与目录绑定（Group §3.1 目录契约、§4.2 T-113）。
# 一条硬规则：**目录即项目**，`.familiar/project.json` 是身份的唯一真相（schema=1），
# 用户原有业务子目录一律不移动、不重排（T-113 禁止行为）。目录改名/移动后靠 project.json 里的
# project_id + `.familiar/index.json` 的 path -> project_id 映射把「同一个项目」认回来，
# 账本（iterations.jsonl）与只读链接（按 project_id 命名）因此不断链。
# 本文件不 import iteration / review / share_sync：renderer 只做惰性导入（另一个 Worker 并行写，可能还不存在）。
# 错误口径：跨模块可见的业务错误抛 GroupError；调用方参数非法（kind/visibility 不在枚举里）抛 ValueError。
# 用法：
#   pid = create_project(db, "/path/to/某项目", name="某项目", kind="finance", owner_member="mem_owner")
#   assert stable_id("/path/to/改名后的目录") == pid
#   report = doctor("/path/to/某项目")        # 巡检，永远不抛
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ..group_core import CURRENT_SCHEMA
from ..group_core.errors import GroupError
from ..group_core.principal import ProjectRole, tier_of
from ..store.tables import columns_of

log = logging.getLogger("pam.project.service")

FAMILIAR_DIR = ".familiar"
PROJECT_JSON = "project.json"
INDEX_JSON = "index.json"
LEDGER_NAME = "iterations.jsonl"
ITERATION_MD = "ITERATION.md"
SUBDIRS = ("sessions", "reviews", "checkpoints", "bundles")

KINDS = ("finance", "code", "research", "mixed")
VISIBILITIES = ("team", "restricted", "link")
STATUS_ACTIVE = "active"
STATUS_DELETED = "deleted"

DEFAULT_DEFAULTS: dict[str, str] = {
    "session_visibility": "inherit",  # inherit | shared（单会话 Private 已下线，见 group_core.visibility）
    "review_profile": "default_reviewer",
    "sensitive_scan": "on",
}
DEFAULT_SENSITIVE_RULES = ["default_v1"]
DEFAULT_QUOTA: dict[str, int] = {"bundle_max_bytes": 2_147_483_648, "review_tokens_per_day": 400_000}
DEFAULT_SYNC: dict[str, Any] = {"mode": "auto", "channel": "relay", "last_published": None}

# 属主是 project 模块的 DDL（规格 §3.3 / §13.1）。正式登记由 store/tables.py 的属主做（另一个 Worker 独占），
# 这里保留一份同构定义：tests/group 用它自建最小表，迁移与 doctor 也按这套列名读。
PROJECT_DDL = """
CREATE TABLE IF NOT EXISTS projects (
  project_id TEXT PRIMARY KEY, team_id TEXT, name TEXT NOT NULL, kind TEXT NOT NULL,
  root TEXT NOT NULL, owner_member TEXT NOT NULL, visibility TEXT NOT NULL DEFAULT 'team',
  status TEXT NOT NULL DEFAULT 'active', schema INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, deleted_at REAL,
  meta_json TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS ix_projects_team ON projects(team_id, status);
CREATE INDEX IF NOT EXISTS ix_projects_root ON projects(root);
CREATE TABLE IF NOT EXISTS project_members (
  project_id TEXT NOT NULL, member_id TEXT NOT NULL, role TEXT NOT NULL,
  granted_by TEXT, granted_at REAL NOT NULL, PRIMARY KEY (project_id, member_id));
CREATE INDEX IF NOT EXISTS ix_project_members_member ON project_members(member_id);
-- WP-02（REV-02）：路径级 ACL 表（路径前缀 × 主体 × perm）已下线，读写路径一起删除；
--         老库里可能还留着这张表（不主动 DROP：动用户数据要单独迁移），代码不再读也不再写它。
"""


# ---------------------------------------------------------------- 路径与时间

def _now() -> float:
    return time.time()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _base(root: str | os.PathLike[str]) -> Path:
    return Path(root).expanduser()


def _real(root: str | os.PathLike[str]) -> str:
    """绝对真实路径（改名/移动后用来识别「同一个目录」）。"""
    return str(_base(root).resolve())


def familiar_dir(root: str | os.PathLike[str]) -> Path:
    return _base(root) / FAMILIAR_DIR


def project_json_path(root: str | os.PathLike[str]) -> Path:
    return familiar_dir(root) / PROJECT_JSON


def index_json_path(root: str | os.PathLike[str]) -> Path:
    return familiar_dir(root) / INDEX_JSON


def ledger_path(root: str | os.PathLike[str]) -> Path:
    return familiar_dir(root) / LEDGER_NAME


def iteration_md_path(root: str | os.PathLike[str]) -> Path:
    return familiar_dir(root) / ITERATION_MD


def new_project_id() -> str:
    """`prj_` + 12 位随机（与 store.db.new_id 同形，但不依赖 store 包，免得项目域被存储层绑住）。"""
    return f"prj_{uuid.uuid4().hex[:12]}"


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _md_digest(text: str) -> str:
    """MD 内容指纹：优先用 iteration.renderer.md_digest（行尾统一、忽略首尾空白，编辑器补个换行不算漂移）；
    renderer 还没落地时退回裸 sha256。"""
    try:
        from ..iteration import renderer

        fn = getattr(renderer, "md_digest", None)
        if callable(fn):
            return str(fn(text))
    except Exception:  # noqa: BLE001  renderer 半成品：退回裸 sha256，不让巡检崩
        pass
    norm = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return _sha256_text(norm)


def _atomic_write_text(path: Path, text: str) -> None:
    """tmp + fsync + os.replace：写一半断电也不会留下半个 project.json。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _write_json(path: Path, obj: dict) -> None:
    _atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _read_json(path: Path) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------- project.json 契约

def _roles_in_members(members: Iterable[dict]) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for m in members:
        mid = str((m or {}).get("member_id") or "").strip()
        if not mid or mid in seen:
            continue  # member_id 全局唯一（§4.2 字段约束）：重复的直接略过，doctor 会报
        role = tier_of(m.get("role") or ProjectRole.READ)  # 旧 6 角色按迁移表归一成 read / write
        seen.add(mid)
        if role is None:
            continue  # 认不出来的档位不落进 project.json（doctor 会报）
        # display_name 是**离线快照**（FIX-05 §2.3）：喂进来的就留着，没喂的由 snapshot_members 现场补
        row: dict = {"member_id": mid, "role": role.value}
        if isinstance(m, dict) and "display_name" in m:
            row["display_name"] = str(m.get("display_name") or "")
        out.append(row)
    return out


def snapshot_members(db: Any, members: Iterable[dict] | None, *, directory: Any = None) -> list[dict]:
    """把成员当前的 `display_name` 拍进 `project.json::members[]`（离线兜底用，Review §2.3 第 3 条）。

    一次查询建表（走 `team.directory.MemberDirectory`，全表只在首次读一次），逐行盖名字：
      · 库里有这个人 → 用**当前的**真名（不带「已离开」后缀，那是展示层的事）；
      · 库里没有（还没建团队表 / 成员是别的核上的）→ 保留调用方给的值，没有就留空串；
      · 快照永远是「写的那一刻」的名字：成员之后改名**不会**回写历史（`tests/group/test_member_directory.py`
        的 `test_project_members_snapshot_survives_member_rename` 钉住这条）。
    """
    rows = [dict(m) for m in (members or ()) if isinstance(m, dict)]
    if not rows:
        return rows
    d = directory
    if d is None:
        try:
            from ..team.directory import MemberDirectory

            d = MemberDirectory(db)  # 一次性目录：只为这次快照读一遍 members 表，不订阅事件
        except Exception:  # noqa: BLE001  团队包不在（裁掉的构建）/ 库不可读：全按调用方给的值落
            d = None
    for row in rows:
        mid = str(row.get("member_id") or "")
        live = ""
        if d is not None and mid:
            prof = d.get(mid)
            live = (prof.display_name.strip() if prof is not None else "")
        if live:
            row["display_name"] = live
        else:
            row["display_name"] = str(row.get("display_name") or "")
    return rows


def _minimal_project_errors(meta: dict) -> list[str]:
    """内部最小校验（group_core.schemas 还没落地时的降级路径）。返回人类可读的问题列表。"""
    errs: list[str] = []
    if meta.get("schema") != CURRENT_SCHEMA:
        errs.append(f"schema 必须是 {CURRENT_SCHEMA}，实际 {meta.get('schema')!r}")
    if not str(meta.get("project_id") or "").startswith("prj_"):
        errs.append("project_id 缺失或不是 prj_ 前缀")
    if not str(meta.get("name") or "").strip():
        errs.append("name 不能为空")
    if meta.get("kind") not in KINDS:
        errs.append(f"kind 必须是 {KINDS} 之一，实际 {meta.get('kind')!r}")
    if meta.get("visibility") not in VISIBILITIES:
        errs.append(f"visibility 必须是 {VISIBILITIES} 之一，实际 {meta.get('visibility')!r}")
    members = meta.get("members")
    if not isinstance(members, list) or not members:
        errs.append("members 不能为空")
    else:
        ids = [str((m or {}).get("member_id") or "") for m in members]
        if len(set(ids)) != len(ids):
            errs.append("members 里 member_id 重复")
        for m in members:
            if tier_of((m or {}).get("role")) is None:
                errs.append(f"members 里 role 非法（只能是 read / write）：{(m or {}).get('role')!r}")
    if meta.get("owner") not in {str((m or {}).get("member_id")) for m in (members or []) if isinstance(m, dict)}:
        errs.append("owner 必须是 members 里的成员")
    for key in ("defaults", "quota", "sync"):
        if not isinstance(meta.get(key), dict):
            errs.append(f"{key} 必须是对象")
    if not isinstance(meta.get("sensitive_rules"), list):
        errs.append("sensitive_rules 必须是数组")
    return errs


def _schemas_module() -> Any:
    """group_core.schemas 由另一个 Worker 并行写（T-101），惰性导入：拿不到就走内部最小校验。"""
    try:
        from ..group_core import schemas  # 故意延迟到调用时：group_core.schemas 由另一个 Worker 并行写
    except ImportError:
        return None
    return schemas


def validate_project_meta(meta: dict) -> list[str]:
    """校验 project.json；返回问题列表（空 = 通过）。优先用 group_core.schemas 的校验器。"""
    schemas = _schemas_module()
    if schemas is not None:
        fn = getattr(schemas, "validate_project", None) or getattr(schemas, "validate_project_json", None)
        if callable(fn):
            try:
                res = fn(meta)
            except Exception as exc:  # noqa: BLE001  校验器自身炸了不该连累调用方：降级到内部最小校验
                res = [f"schemas 校验器异常：{exc!r}"]
            if isinstance(res, list):
                return [str(x) for x in res]
            return []
    # TODO(lead): schemas 落地后去掉降级
    return _minimal_project_errors(meta)


def build_project_meta(
    *,
    project_id: str,
    name: str,
    kind: str,
    owner_member: str,
    visibility: str = "team",
    members: Iterable[dict] | None = None,
    defaults: dict | None = None,
    sensitive_rules: Iterable[str] | None = None,
    quota: dict | None = None,
    sync: dict | None = None,
    created_by: str | None = None,
    team_id: str | None = None,  # default-ok: 不传=落默认团队（DEFAULT_TEAM_ID），单用户核就是这个团队
) -> dict:
    """拼一份 schema=1 的 project.json（字段顺序照规格 §4.2；缺省项一律落默认值，不留空洞）。"""
    name = str(name or "").strip()
    if not name:
        raise ValueError("name 不能为空")
    if kind not in KINDS:
        raise ValueError(f"kind 必须是 {KINDS} 之一，实际 {kind!r}")
    if visibility not in VISIBILITIES:
        raise ValueError(f"visibility 必须是 {VISIBILITIES} 之一，实际 {visibility!r}")
    owner_member = str(owner_member or "").strip()
    if not owner_member:
        raise ValueError("owner_member 不能为空")
    member_list = _roles_in_members(list(members or [{"member_id": owner_member, "role": ProjectRole.WRITE}]))
    if owner_member not in {m["member_id"] for m in member_list}:
        member_list.insert(0, {"member_id": owner_member, "role": ProjectRole.WRITE.value})
    else:
        for m in member_list:
            if m["member_id"] == owner_member:
                m["role"] = ProjectRole.WRITE.value
    meta = {
        "schema": CURRENT_SCHEMA,
        "project_id": project_id,
        "name": name,
        "kind": kind,
        "created_at": _now_iso(),
        "created_by": str(created_by or owner_member),
        "owner": owner_member,
        "root": ".",
        "visibility": visibility,
        "status": STATUS_ACTIVE,
        "members": member_list,
        "defaults": {**DEFAULT_DEFAULTS, **(defaults or {})},
        "sensitive_rules": list(sensitive_rules if sensitive_rules is not None else DEFAULT_SENSITIVE_RULES),
        "quota": {**DEFAULT_QUOTA, **(quota or {})},
        "sync": {**DEFAULT_SYNC, **(sync or {})},
    }
    if team_id is not None:
        meta["team_id"] = str(team_id)
    return meta


# ---------------------------------------------------------------- index.json（path -> project_id）

def _index_load(root: str | os.PathLike[str]) -> dict:
    data = _read_json(index_json_path(root))
    if not data or data.get("schema") != CURRENT_SCHEMA:
        data = {"schema": CURRENT_SCHEMA, "paths": {}, "projects": {}}
    data.setdefault("paths", {})
    data.setdefault("projects", {})
    if not isinstance(data["paths"], dict):
        data["paths"] = {}
    if not isinstance(data["projects"], dict):
        data["projects"] = {}
    return data


def _index_register(root: str | os.PathLike[str], meta: dict) -> dict:
    """把当前路径写进 `.familiar/index.json` 的 path -> project_id 映射，顺手清掉同一项目的历史陈旧路径。"""
    pid = str(meta.get("project_id") or "")
    idx = _index_load(root)
    cur = _real(root)
    paths: dict[str, str] = {}
    for path, mapped in idx["paths"].items():
        if path == cur:
            continue  # 当前路径稍后统一写
        if mapped == pid:
            continue  # 同一项目改名/移动前的历史路径：丢掉，不留悬空指针
        if not os.path.isdir(path):
            continue  # 别的项目的陈旧路径：目录都没了也丢掉
        paths[str(path)] = str(mapped)
    paths[cur] = pid
    idx["paths"] = paths
    idx["projects"][pid] = {
        "name": meta.get("name"),
        "path": cur,
        "visibility": meta.get("visibility"),
        "status": meta.get("status", STATUS_ACTIVE),
        "updated_at": _now_iso(),
    }
    _write_json(index_json_path(root), idx)
    return idx


def index_map(root: str | os.PathLike[str]) -> dict[str, str]:
    """当前项目目录里的 path -> project_id 映射（只读快照）。"""
    return dict(_index_load(root)["paths"])


# ---------------------------------------------------------------- DB 投影（表由 store/tables.py 属主登记）

def _db_upsert_project(db: Any, meta: dict, root: str | os.PathLike[str]) -> bool:
    """把项目写进 projects / project_members 投影表；表还没登记就跳过（以 project.json 为准，不阻塞建项目）。"""
    cols = columns_of(db, "projects")
    if "project_id" not in cols or db is None:
        return False
    row: dict[str, Any] = {
        "project_id": meta.get("project_id"),
        "team_id": meta.get("team_id"),
        "name": meta.get("name"),
        "kind": meta.get("kind"),
        "root": _real(root),
        "owner_member": meta.get("owner"),
        "visibility": meta.get("visibility"),
        "status": meta.get("status", STATUS_ACTIVE),
        "schema": meta.get("schema", CURRENT_SCHEMA),
        "created_at": _now(),
        "updated_at": _now(),
        "deleted_at": None,
        "meta_json": json.dumps(meta, ensure_ascii=False),
    }
    row = {k: v for k, v in row.items() if k in cols}
    names = list(row)
    keep = [n for n in names if n not in ("project_id", "created_at")]  # created_at 只在首次插入时落
    sql = (f"INSERT INTO projects ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)}) "
           "ON CONFLICT(project_id) DO UPDATE SET " + ", ".join(f"{n}=excluded.{n}" for n in keep))
    mcols = columns_of(db, "project_members")
    member_ok = {"project_id", "member_id", "role"} <= mcols
    try:
        with db.write() as conn:
            conn.execute(sql, tuple(row[n] for n in names))
            if member_ok:
                conn.execute("DELETE FROM project_members WHERE project_id=?", (meta.get("project_id"),))
                for m in meta.get("members") or []:
                    spec = {"project_id": meta.get("project_id"), "member_id": m.get("member_id"),
                            "role": m.get("role"), "granted_by": meta.get("owner"), "granted_at": _now()}
                    spec = {k: v for k, v in spec.items() if k in mcols}
                    conn.execute(
                        f"INSERT INTO project_members ({', '.join(spec)}) VALUES ({', '.join('?' for _ in spec)})",
                        tuple(spec.values()))
    except (sqlite3.Error, TypeError):  # best-effort: 投影表可能还没建（单用户核没开 team 模块），镜像失败不回滚磁盘上的 project.json
        return False
    return True


def _db_mark_deleted(db: Any, project_id: str) -> bool:
    cols = columns_of(db, "projects")
    if "project_id" not in cols:
        return False
    sets = [c for c in ("status", "deleted_at", "updated_at") if c in cols]
    if not sets:
        return False
    vals = {"status": STATUS_DELETED, "deleted_at": _now(), "updated_at": _now()}
    try:
        with db.write() as conn:
            conn.execute(f"UPDATE projects SET {', '.join(f'{c}=?' for c in sets)} WHERE project_id=?",
                         tuple(vals[c] for c in sets) + (project_id,))
    except (sqlite3.Error, TypeError):  # best-effort: 软删除以 project.json 为准，投影表没建时只影响列表页，不影响数据
        return False
    return True


# ---------------------------------------------------------------- 读

def load_project(root: str | os.PathLike[str], *, strict: bool = True) -> dict | None:
    """读项目身份。strict=True 时缺失抛 project_not_found、版本更新抛 schema_too_new（§3.1 版本规则）。"""
    path = project_json_path(root)
    if not path.exists():
        if strict:
            raise GroupError("project_not_found", f"{path} 不存在")
        return None
    meta = _read_json(path)
    if meta is None:
        if strict:
            raise GroupError("ledger_corrupt", f"{path} 不是合法 JSON")
        return None
    try:
        schema = int(meta.get("schema") or 0)
    except (TypeError, ValueError):
        schema = 0
    if schema > CURRENT_SCHEMA and strict:
        raise GroupError("schema_too_new", f"project.json schema={schema} > {CURRENT_SCHEMA}")
    return meta


# ---------------------------------------------------------------- 建项目

def ensure_version_store(root: str | os.PathLike[str], *, first_commit: bool = True) -> dict[str, Any]:
    """补建这个项目的版本库（**幂等**）：没有就建，已经有就什么都不做。

    为什么要这个口子（WP-07 的根因之一）：`create_project` 以前只建目录 / project.json / 账本骨架，从不碰版本库；
    而「夹具导入」的项目（`iteration/fixture_entry.run_fixture`）走的是 `build_changes(None, …)`，
    账本行里的 `changes[]` 是照磁盘现状记的，**一版提交都没有**。于是版本库 `has_git()` 为假 →
    `iterations.fork` 直接回 not_implemented，端上「从这一版重跑」连入口都没有。

    口径：
      - 只走 `VersionedRoot` 的公开 API（`has_git` / `init` / `flush`），不在这里自己拼 git 命令；
      - `first_commit=True`（缺省）：建库时把**当前工作树**记成第一版（"init workspace"），与
        `VersionedRoot.init()` 单独调用时的口径一致 —— 这样这个库有一个真实的历史起点，
        `iterations.rebuild` 补建出来的项目立刻就能按提交比、按提交 fork（既有内容仍然走账本清单那条路）；
      - `first_commit=False`：只建库、留空历史（调用方自己会紧接着记第一版时用，免得凭空多一版）；
      - 没装 git / 磁盘不够 / 建库失败都不抛：返回 `error`，调用方（建项目、iterations.rebuild）照常往下走。

    返回 `{"created": 这次是不是新建的库, "git": 现在有没有库, "error": 失败原因或 None}`。
    """
    out: dict[str, Any] = {"created": False, "git": False, "error": None}
    try:
        from ..store.versioned_root import VersionedRoot  # 惰性导入：project 模块不硬依赖 store
    except Exception as e:  # noqa: BLE001  版本库模块可能还没落地（并行 Worker）：补建不上而已
        out["error"] = f"版本库模块不可用：{e}"
        return out
    vr: Any = None
    try:
        vr = VersionedRoot(_base(root))
        existed = vr.has_git()
        if not existed:
            vr.init(first_commit=first_commit)
        vr.flush()
        out["created"] = (not existed) and vr.has_git()
        out["git"] = vr.has_git()
    except Exception as e:  # noqa: BLE001  目录只读 / 没装 git / 磁盘不够：补建失败不该让建项目失败
        log.warning("补建版本库失败（%s）：%s", root, e)
        out["error"] = str(e)
        out["git"] = bool(vr is not None and vr.has_git())
    finally:
        if vr is not None:
            try:
                vr.close()
            except Exception:  # noqa: BLE001  收尾失败不影响结果
                log.warning("关闭补建的版本库实例失败：%s", root)
    return out


def create_project(
    db: Any,
    root: str | os.PathLike[str],
    *,
    name: str,
    kind: str,
    owner_member: str,
    visibility: str = "team",
    members: Iterable[dict] | None = None,
    defaults: dict | None = None,
    sensitive_rules: Iterable[str] | None = None,
    quota: dict | None = None,
    sync: dict | None = None,
    created_by: str | None = None,
    team_id: str | None = None,  # default-ok: 不传=落默认团队（DEFAULT_TEAM_ID），单用户核就是这个团队
) -> str:
    """建项目：建目录（不动已有子目录）→ 写 `.familiar/project.json` → 建元数据子目录 → 登记 index 与 DB 投影。

    幂等：目录里已经有合法 project.json 时直接返回它原来的 project_id（目录 ↔ 项目 1:1 绑定，改名/移动不换 ID）。
    返回 project_id（`prj_` + 12 位）。
    """
    base = _base(root)
    base.mkdir(parents=True, exist_ok=True)  # exist_ok：绝不重排用户已有业务子目录
    if not base.is_dir():
        raise ValueError(f"root 不是目录：{base}")

    existing = load_project(base, strict=False)
    if existing is not None:
        pid = existing.get("project_id")
        try:
            schema = int(existing.get("schema") or 0)
        except (TypeError, ValueError):
            schema = 0
        if schema > CURRENT_SCHEMA:
            raise GroupError("schema_too_new", f"project.json schema={schema} > {CURRENT_SCHEMA}")
        if isinstance(pid, str) and pid.startswith("prj_"):
            _ensure_layout(base, existing)
            _index_register(base, existing)
            _db_upsert_project(db, existing, base)
            ensure_version_store(base)  # 幂等：老项目（夹具导入 / 上一版建出来的）下次建项目时顺手补上版本库
            return pid

    meta = build_project_meta(
        project_id=new_project_id(), name=name, kind=kind, owner_member=owner_member,
        visibility=visibility, members=members, defaults=defaults, sensitive_rules=sensitive_rules,
        quota=quota, sync=sync, created_by=created_by, team_id=team_id,
    )
    # 建项目这一刻把每个成员的显示名拍进 project.json（离线兜底）：之后成员改名不再回写历史快照
    meta["members"] = snapshot_members(db, meta.get("members"))
    errs = validate_project_meta(meta)
    if errs:
        raise ValueError("project.json 校验失败：" + "；".join(errs))

    _write_json(project_json_path(base), meta)
    _ensure_layout(base, meta)
    _index_register(base, meta)
    _db_upsert_project(db, meta, base)
    # 建项目同时把版本库建出来（幂等、best-effort）：fork / compare 靠它读「当时那份」，
    # 没建过的项目要等到第一笔迭代才被动建库，那些项目的「从这一版重跑」就没有快照可读。
    ensure_version_store(base)
    return str(meta["project_id"])


def _ensure_layout(base: Path, meta: dict) -> None:
    """建 `.familiar/` 下的元数据骨架；已有文件一律不覆盖（账本是真相，MD 由 renderer 生成）。"""
    fam = familiar_dir(base)
    for sub in SUBDIRS:
        (fam / sub).mkdir(parents=True, exist_ok=True)
    ledger = ledger_path(base)
    if not ledger.exists():
        ledger.touch()
    if not index_json_path(base).exists():
        _write_json(index_json_path(base), {"schema": CURRENT_SCHEMA, "paths": {}, "projects": {}})
    # 根目录的 ITERATION.md 是 .familiar/ITERATION.md 的软链（D-06），内容归 renderer；
    # 两者都缺时先落一份骨架（renderer 可用就渲染空账本，不可用就留空占位 → doctor 记 render=skipped）
    root_md = base / ITERATION_MD
    if not iteration_md_path(base).exists() and not root_md.exists():
        try:
            from ..iteration import renderer

            md_text: str | None = renderer.render_iteration_md([], meta)
        except Exception:  # noqa: BLE001  renderer 半成品 / 入参形态在变：留空占位，doctor 记 skipped
            md_text = None
        if md_text is None:
            iteration_md_path(base).touch()
        else:
            _atomic_write_text(iteration_md_path(base), md_text)
        try:
            root_md.symlink_to(Path(FAMILIAR_DIR) / ITERATION_MD)
        except OSError:
            try:
                _atomic_write_text(root_md, iteration_md_path(base).read_text(encoding="utf-8"))
            except OSError:
                pass  # 只读目录：MD 缺失由 doctor 报出来


# ---------------------------------------------------------------- 稳定 ID

def stable_id(root: str | os.PathLike[str]) -> str | None:
    """目录改名/移动后仍认出同一个项目：读 `.familiar/project.json`，并修正 index 里的 path -> project_id 映射。
    没有 project.json 的项目返回 None（不是错误：目录还不是项目）。绝不抛。"""
    base = _base(root)
    meta = _read_json(project_json_path(base))
    if not meta:
        return None
    pid = meta.get("project_id")
    if not isinstance(pid, str) or not pid.startswith("prj_"):
        return None
    try:
        _index_register(base, meta)  # 路径变了就在这里顺手把映射改到新路径
    except OSError:
        pass  # 目录只读等场景：ID 照旧认出来，映射留给下次写
    return pid


def resolve_project_id(root: str | os.PathLike[str], *, index: dict[str, str] | None = None) -> str | None:
    """先认 project.json，再退回 index 映射（目录被移动、project.json 暂时读不到时的兜底）。"""
    pid = stable_id(root)
    if pid:
        return pid
    mapping = index if index is not None else index_map(root)
    return mapping.get(_real(root))


# ---------------------------------------------------------------- 改名 / 移动 / 删除

def rename(db: Any, root: str | os.PathLike[str], new_name: str) -> dict:
    """改项目名：只动 project.json 的 name 与 index，project_id、账本、链接都不变。

    顺手把成员显示名快照刷成**当前**的名字（FIX-05 §2.3 第 3 条「改名路径同步快照」）：刷的是快照，
    不碰账本——历史时间线的署名靠 `team.directory` 实时水合，不靠这里。
    """
    new_name = str(new_name or "").strip()
    if not new_name:
        raise ValueError("name 不能为空")
    base = _base(root)
    meta = load_project(base)
    assert meta is not None
    meta["name"] = new_name
    meta["members"] = snapshot_members(db, meta.get("members"))
    meta["updated_at"] = _now_iso()
    _write_json(project_json_path(base), meta)
    _index_register(base, meta)
    _db_upsert_project(db, meta, base)
    return meta


def move(db: Any, src_root: str | os.PathLike[str], dst_root: str | os.PathLike[str]) -> str:
    """移动项目目录：目录搬到新位置后只更新映射，project_id 与账本字节不变（不重写、不重置）。
    返回 project_id。目标已存在 → ValueError；源不是项目 → project_not_found。"""
    src, dst = _base(src_root), _base(dst_root)
    meta = load_project(src)  # 缺失抛 project_not_found，版本更新抛 schema_too_new
    assert meta is not None
    pid = str(meta.get("project_id"))
    if dst.exists():
        raise ValueError(f"目标目录已存在：{dst}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    meta["updated_at"] = _now_iso()
    _write_json(project_json_path(dst), meta)
    _index_register(dst, meta)
    _db_upsert_project(db, meta, dst)
    return pid


def delete(db: Any, root: str | os.PathLike[str], *, soft: bool = True) -> dict:
    """软删除：只在 project.json / index / projects 表里标 status=deleted，文件与账本一律不删（人走数据留，§7.8）。"""
    if not soft:
        raise ValueError("硬删除不在项目域做：业务文件归用户，清理由数据控制/回收站负责")
    base = _base(root)
    meta = load_project(base)
    assert meta is not None
    meta["status"] = STATUS_DELETED
    meta["deleted_at"] = _now_iso()
    meta["updated_at"] = _now_iso()
    _write_json(project_json_path(base), meta)
    _index_register(base, meta)
    _db_mark_deleted(db, str(meta.get("project_id")))
    return meta


# ---------------------------------------------------------------- doctor

def _iter_ledger_issues(path: Path) -> tuple[int, list[dict]]:
    """逐行解析账本：返回（坏行数, 问题列表）。空行跳过；行号从 1 起。"""
    bad = 0
    issues: list[dict] = []
    try:
        with open(path, encoding="utf-8") as f:
            for no, line in enumerate(f, start=1):
                raw = line.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except ValueError as exc:
                    bad += 1
                    if bad <= 20:
                        issues.append({"check": "ledger", "code": "ledger_line_unparsable",
                                       "line": no, "detail": str(exc), "fatal": True})
                    continue
                if not isinstance(rec, dict) or rec.get("op") not in ("add", "patch", "tombstone"):
                    bad += 1
                    if bad <= 20:
                        issues.append({"check": "ledger", "code": "ledger_line_schema",
                                       "line": no, "detail": f"op={rec.get('op')!r}", "fatal": True})
    except OSError as exc:
        issues.append({"check": "ledger", "code": "ledger_unreadable", "detail": str(exc), "fatal": True})
    return bad, issues


def _ledger_records(path: Path) -> list[dict]:
    out: list[dict] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue  # 坏行已由 _iter_ledger_issues 报出
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        pass
    return out


def _render_check(records: list[dict], meta: dict, md_text: str) -> str:
    """renderer.render_digest 与 ITERATION.md 内容是否一致。renderer 不存在 → "skipped"。"""
    try:
        from ..iteration import renderer  # 另一个 Worker 并行写，可能还不存在
    except ImportError:
        return "skipped"
    fn = getattr(renderer, "render_digest", None)
    if not callable(fn):
        return "skipped"
    try:
        expect = fn(records, meta)
    except Exception:  # noqa: BLE001  renderer 半成品 / 入参形态还在变：巡检降级为 skipped，不误报漂移
        return "skipped"
    if not isinstance(expect, str):
        return "skipped"
    actual = _md_digest(md_text)
    if _looks_like_digest(expect):
        return "ok" if expect.strip().lower() == actual else "drift"
    return "ok" if _md_digest(expect) == actual else "drift"


def _looks_like_digest(text: str) -> bool:
    t = text.strip()
    return len(t) == 64 and all(c in "0123456789abcdef" for c in t.lower())


def doctor(root: str | os.PathLike[str]) -> dict:
    """项目体检：返回 {ok, checks, issues}，任何情况下都不抛（巡检不许把用户界面打崩）。
    checks 键：project_json / schema / ledger / iteration_md / render / index；issues[].fatal=False 的只提示不算失败。"""
    base = _base(root)
    checks: dict[str, str] = {
        "project_json": "ok", "schema": "ok", "ledger": "ok",
        "iteration_md": "ok", "render": "skipped", "index": "ok",
    }
    issues: list[dict] = []
    counts: dict[str, int] = {"ledger_lines": 0, "bad_lines": 0}

    def issue(check: str, code: str, detail: str = "", *, line: int | None = None, fatal: bool = True) -> None:
        item: dict[str, Any] = {"check": check, "code": code, "detail": detail, "fatal": fatal}
        if line is not None:
            item["line"] = line
        issues.append(item)

    meta: dict | None = None
    try:
        pj = project_json_path(base)
        if not pj.exists():
            checks["project_json"] = "missing"
            issue("project_json", "project_json_missing", str(pj))
        else:
            meta = _read_json(pj)
            if meta is None:
                checks["project_json"] = "invalid"
                issue("project_json", "project_json_invalid", "不是合法 JSON 对象")
            else:
                schema = meta.get("schema")
                try:
                    too_new = int(schema) > CURRENT_SCHEMA
                except (TypeError, ValueError):
                    too_new = False
                    issue("project_json", "project_json_schema_missing", f"schema={schema!r}")
                if too_new:
                    checks["schema"] = "too_new"
                    issue("project_json", "schema_too_new",
                          f"schema={schema} > {CURRENT_SCHEMA}（只能只读打开）")
                for err in validate_project_meta(meta):
                    issue("project_json", "project_json_field", err)

        led = ledger_path(base)
        if not led.exists():
            checks["ledger"] = "missing"
            issue("ledger", "ledger_missing", str(led))
        else:
            bad, led_issues = _iter_ledger_issues(led)
            counts["bad_lines"] = bad
            counts["ledger_lines"] = len(_ledger_records(led))
            if bad:
                checks["ledger"] = "corrupt"
            issues.extend(led_issues)

        md = iteration_md_path(base)
        root_md = base / ITERATION_MD
        if not md.exists() and not root_md.exists():
            checks["iteration_md"] = "missing"
            issue("iteration_md", "iteration_md_missing", f"{md} 与 {base / ITERATION_MD} 都不存在")
        else:
            target = md if md.exists() else root_md
            try:
                md_text = target.read_text(encoding="utf-8")
            except OSError as exc:
                md_text = ""
                issue("iteration_md", "iteration_md_unreadable", str(exc))
            if meta is not None and led.exists():
                verdict = _render_check(_ledger_records(led), meta, md_text)
                checks["render"] = verdict
                if verdict == "drift":
                    issue("render", "render_drift",
                          "ITERATION.md 与账本重算结果不一致，可一键 rebuild")

        if meta is not None:
            paths = _index_load(base)["paths"]
            cur = _real(base)
            pid = str(meta.get("project_id"))
            if not paths:
                checks["index"] = "missing"
                issue("index", "index_missing", "index.json 没有 path -> project_id 映射", fatal=False)
            elif paths.get(cur) != pid:
                checks["index"] = "stale"
                issue("index", "index_stale",
                      f"{cur} 映射到 {paths.get(cur)!r}，本目录是 {pid!r}", fatal=False)
    except Exception as exc:  # noqa: BLE001  doctor 自己不得抛：任何没料到的异常都收成一条 issue
        checks["internal"] = "error"
        issue("internal", "doctor_failed", repr(exc))

    ok = not any(i["fatal"] for i in issues)
    return {"ok": ok, "project_id": (meta or {}).get("project_id"), "root": str(base),
            "checks": checks, "issues": issues, "counts": counts}


__all__ = [
    "DEFAULT_DEFAULTS", "DEFAULT_QUOTA", "DEFAULT_SYNC", "FAMILIAR_DIR", "INDEX_JSON", "ITERATION_MD",
    "KINDS", "LEDGER_NAME", "PROJECT_DDL", "PROJECT_JSON", "STATUS_ACTIVE", "STATUS_DELETED", "SUBDIRS",
    "VISIBILITIES", "build_project_meta", "create_project", "delete", "doctor", "ensure_version_store",
    "familiar_dir",
    "index_json_path", "index_map", "iteration_md_path", "ledger_path", "load_project", "move",
    "new_project_id", "project_json_path", "rename", "resolve_project_id", "snapshot_members", "stable_id",
    "validate_project_meta",
]
