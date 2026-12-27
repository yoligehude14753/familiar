# 改名迁移层：把改名前的用户配置、数据目录、后台服务收口到当前标识符，一处做完，调用点不再各补判断。
# 改名前的标识符只有一份数据表（core/src/pam/data/ 下的 *_identity.json）：本文件按表驱动，不写任何旧名字面量；
# 表里每一条都对应这里的一个动作：env 文件名 → 按键合并进当前文件名；数据目录 → 接管；launchd label → bootout；.app / bundle id → 只产出结论，交给 App 与安装器。
# 唯一入口 migrate()：返回 {"ok", "steps_ok", "steps", "skipped", "errors", "blocked", "blocked_codes", "services", "stale_apps", "backup"}；
# ok = 这几步是不是都做完了（安装器在 ok 为假时不写包内默认值：那会把用户旧文件里的地址与口令永久顶掉）；
# steps_ok 按步记；data-dir 那一步的阻塞分两类：HARD_BLOCK_CODES（认领必须现在完成：快照没做成、搬了一半、旧 Core 还在写旧库）
# 与软阻塞（two-databases / foreign-files：这次不认领，用当前库照常启动，靠 startup_notices 报给用户）。启动链路只看前一类；
# 每步留 <数据目录>/.migrated-* 标记，标记在就 skipped；
# 要人来的阻塞（两份数据、形状不对）在数据目录的父目录留 .migrate-blocked，同一个目标目录的同一个阻塞只报一次错。
# 调用点只有两个，走的都是这个入口：App.open（load_config / 打开 pam.db 之前的那一次）、core/scripts/install_core.sh（写包内默认值之前的那一次）。
# 这个模块只用标准库：安装脚本在 uv sync 之前就可能调它（venv 还不存在时用系统 python 跑 -m）。
from __future__ import annotations

import argparse
import errno
import json
import logging
import os
import plistlib
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from xml.parsers import expat

from ..base import oscompat, respath
from ..guard import subproc

log = logging.getLogger(__name__)

IDENTITY_FILE = "pre_rename_identity.json"
MARK_ENV = ".migrated-env"
MARK_DIR = ".migrated-dir"
MARK_APPS = ".migrated-apps"
MARK_TAKEN = ".taken-over"
MARK_BLOCKED = ".migrate-blocked"  # 写在数据目录的父目录：这件事要人来做，同一个阻塞只报一次
OFFICIAL_PREFIX = "official"  # 官方档的 profile_id（C1 身份契约 official-cn / official-global）；open 档的数据目录没有改过名
# 首启时数据目录里本来就会有的东西：config.toml 是 write_default 先写的（这就是上一版接管永远不触发的根因），空库是 Core 自己建的。
# 接管只看「里面有没有用户数据」，不看有没有 config.toml。
# 迁移自己跑过会留下的东西也算空壳：否则「env 先跑成功、data-dir 被拦」之后，下一次启动永远看到非首启文件，
# 接管再也不会发生（beta 走查踩到的真形状）。
# run-core（:19 建 runtime、:91 拷 core-build）与 cli（CoreLock 写 core.lock / core.json）都在 App.open（迁移入口）之前
# 就往目标目录写东西——真机走查实测：漏了这四个，App 双击升级的接管永远被拒，只有安装器那条路能过。
# 下面这一组是拿真机跑一次 App.open 实测出来的首启产物（不是猜的）：config.toml / pam.db(-wal/-shm) / diary.db(-wal/-shm) /
# connectors.toml / familiar.env / keys/（noise.key）/ backups/。漏一个的后果：本该接管的目录被判成「外来文件」而永久拦。
# mcp_auth/ 不是首启就落盘，但同样是 Core 自己写（MCP 登录令牌）、用户不会手建的。
# workspace/ 与 workspace.git/ 故意不在这里：里面是用户的 AGENTS.md / USER.md / artifacts / 提交历史，删掉就是删用户文件，
# 宁可判成外来文件交给人看。
SHELL_ENTRIES = {"config.toml", "pam.db", "pam.db-wal", "pam.db-shm",
                 "agent_sessions.db", "agent_sessions.db-wal", "agent_sessions.db-shm",
                 "design", "logs",
                 "core.json", "core.lock", "core-build", "runtime",
                 "diary.db", "diary.db-wal", "diary.db-shm", "connectors.toml", "keys", "mcp_auth",
                 MARK_ENV, MARK_DIR, MARK_APPS, "familiar.env"}
# 空目录也算空壳：上一次接管做到一半（或 App 自己）会先建出 backups/ 再往里写，空着就说明还没有备份落盘。
# 非空的 backups/ 仍然是外来文件：里面有东西是用户的数据，接管不动它（P0-1：空 backups 误阻二次接管）。
SHELL_DIRS = {"backups"}
# 接管前的只读快照落在数据目录的父目录（不在数据目录里，否则自己的产物会挡住下一次接管）。
BACKUP_DIR = ".familiar-pre-migration-backups"
# -wal 头 32 字节（magic / 格式 / 页大小 / checkpoint 号 / salt / 校验）；每帧 = 24 字节帧头 + 一页。
WAL_HEADER = 32
WAL_FRAME_HEADER = 24
# 首启就会自己写进空库的记账表：里面有行不代表库里已经有用户数据。
BOOKKEEPING_TABLES = {"kv", "editions", "events"}
# 旧 Core 还活着的两条证据（见 runtime/core_lock.py）：core.lock 只是 flock 锁（文件里不写 pid），持有者信息在 core.json。
LOCK_ENTRY = "core.lock"
INFO_ENTRY = "core.json"
# bootout 之后等旧 Core 放锁的上限：launchctl 返回时进程一般已经在收尾，给它一点时间再判「还在跑」。
STOP_WAIT_S = 2.0
STOP_POLL_S = 0.1
# 「认领必须现在完成」的阻塞码：出现这几个码时「跳过接管、用当前库接着跑」不成立——库马上要被替换（backup-failed 是
# 不敢替换）、已经被搬了一半（takeover-failed）、或者有活进程正写着那份库（old-core-running）。
# 启动链路（App.open）只对这几个码拒绝启动；two-databases / foreign-files 只是这次不认领，照常启动并出提示。
HARD_BLOCK_CODES = frozenset({"backup-failed", "takeover-failed", "old-core-running"})
# 软阻塞：这次不认领、照常启动；由人看过两边的数据后明确选一条路（resolve()，RPC 是 migration.resolve）才收口。
SOFT_BLOCK_CODES = frozenset({"two-databases", "foreign-files"})
# 人能选的两条路：接管旧目录（当前的挪到一边留档） / 就用当前目录（不再自动接管旧目录）。
RESOLVE_ACTIONS = ("takeover_old", "keep_current")


class _BackupFailed(Exception):
    """接管前快照做不出来：调用方必须停步（原物一个字节都不许删）。"""


def _identity() -> dict:
    """改名前的标识符表；读不了当作空表（每一步都会因此 skipped，不会误改）。"""
    try:
        doc = json.loads(respath.pkg_file("data", IDENTITY_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        log.warning("读不了标识符表 %s：%s", IDENTITY_FILE, err)
        return {}
    return doc if isinstance(doc, dict) else {}


def _write_marker(path: Path, text: str) -> str:
    """写标记；写不上返回错误文本（空串 = 写成了）。标记写不上等于「这件事没做完」，由调用方决定记不记 error。"""
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as err:
        log.warning("写不上迁移标记 %s：%s", path, err)
        return str(err)
    return ""


def _marker_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _dir_suffix(name: str) -> str:
    """数据目录名的档位后缀（".familiar-official-global" → "-official-global"）：按后缀对齐新旧名字，不靠旧品牌字符串。"""
    parts = name.lstrip(".").split("-", 1)
    return f"-{parts[1]}" if len(parts) > 1 else ""


def _describe(err: OSError) -> str:
    """系统错误翻成一句人话（errno 单独给人看没有意义，尤其 Windows 上「删不掉正被打开的库」只报 PermissionError）。"""
    human = {
        errno.ENOSPC: "磁盘空间不够",
        errno.EDQUOT: "磁盘配额用完了",
        errno.EACCES: "没有权限，或这个库正被别的进程打开（Windows 上删掉正开着的库就是这条）",
        errno.EPERM: "没有权限（文件属主或系统保护），或这个库正被别的进程打开",
        errno.EBUSY: "文件正被占用（还有进程开着这个库）",
        errno.ENOTEMPTY: "目标目录不是空的",
        errno.EEXIST: "目标已经存在",
        errno.EROFS: "磁盘是只读的",
        errno.EIO: "磁盘读写出错",
        errno.EXDEV: "跨盘操作没有走复制这条路",
    }.get(err.errno or 0)
    return f"{human}（{err}）" if human else f"系统错误（{err}）"


def _dev(p: Path) -> int | None:
    try:
        return p.stat().st_dev
    except OSError:
        return None


def _dir_entries(p: Path) -> list[str]:
    try:
        return sorted(one.name for one in p.iterdir())
    except OSError:
        return []


def _is_empty_shell_dir(p: Path) -> bool:
    """空目录（符号链接不算：指向别处的目录不在这里判，越界的东西留给人工看）。"""
    if not p.is_dir() or p.is_symlink():
        return False
    return not _dir_entries(p)


def _foreign_entries(data_dir: Path) -> list[str]:
    """新数据目录里除首启空壳以外的东西：有就不接管（形状不对，要人看）。
    backups/ 空着算空壳（上一次接管 / App 自己建的），里面有东西就仍然是外来文件。"""
    return [name for name in _dir_entries(data_dir)
            if name not in SHELL_ENTRIES and not (name in SHELL_DIRS and _is_empty_shell_dir(data_dir / name))]


def _bytes_of(p: Path) -> int:
    try:
        return p.stat().st_size if p.is_file() else 0
    except OSError:
        return 0


def _wal_pages(wal: Path) -> int:
    """-wal 里已经写了多少页（含还没 checkpoint 的页）：头 32 字节 + 每帧「24 字节帧头 + 一页数据」。"""
    try:
        with wal.open("rb") as fh:
            head = fh.read(WAL_HEADER)
            size = wal.stat().st_size
    except OSError:
        return 0
    if len(head) < WAL_HEADER or size <= WAL_HEADER:
        return 0
    page = int.from_bytes(head[8:12], "big")
    if not 512 <= page <= 65536:  # 头坏了按常见页大小估：宁可高估成有数据
        page = 4096
    return max(0, (size - WAL_HEADER) // (WAL_FRAME_HEADER + page))


def _db_footprint(db: Path) -> tuple[int, int]:
    """（主库字节数, -wal 页数）：WAL 模式下数据可以先只落在 -wal 里，只看主库大小会把有数据的目录当成空壳。"""
    return _bytes_of(db), _wal_pages(Path(f"{db}-wal"))


def _ro_connect(db: Path, *, immutable: bool = False) -> sqlite3.Connection:
    """只读连接。immutable=1 = 连 -wal 都不碰：不加锁、不回放 WAL、关连接也不 checkpoint
    （普通只读连接关掉时仍会回放并删掉 -wal；主库 0 字节时连回放都写不进去，那一步就是真丢数据）。"""
    uri = f"file:{db}?mode=ro" + ("&immutable=1" if immutable else "")
    return sqlite3.connect(uri, uri=True, timeout=1.0)


def _state_by_conn(conn: sqlite3.Connection) -> str:
    """按这个连接看得见的东西判："content"（有一行用户数据）/ "shell"（有表但没有一行用户数据）。"""
    names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    for name in names:
        if name in BOOKKEEPING_TABLES or "_fts" in name:  # FTS5 自己的影子表里就是有行
            continue
        quoted = name.replace('"', '""')
        if conn.execute(f'SELECT 1 FROM "{quoted}" LIMIT 1').fetchone():
            return "content"
    return "shell"


def _probe(db: Path, *, immutable: bool) -> str | None:
    """打开看一眼；打不开 / 读不了返回 None（调用方按「有数据」处理）。"""
    try:
        conn = _ro_connect(db, immutable=immutable)
    except sqlite3.Error:
        return None
    try:
        return _state_by_conn(conn)
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _state_from_copy(db: Path) -> str | None:
    """把主库 + -wal 拷到临时目录再问：要看见 WAL 里没回放的页，连接就得回放它，而回放是写盘
    （会删掉 -wal，主库 0 字节时还回放不出来）。问源目录等于动用户的库，所以问副本。拷不下来返回 None。"""
    with tempfile.TemporaryDirectory(prefix="pam-db-probe-") as tmp:
        dest = Path(tmp) / "pam.db"
        try:
            shutil.copy2(db, dest)
            for suffix in ("-wal", "-shm"):
                raw = Path(f"{db}{suffix}")
                if raw.is_file():
                    shutil.copy2(raw, Path(f"{dest}{suffix}"))
        except OSError as err:
            log.warning("探测 %s 时连副本都拷不出来（按有数据处理）：%s", db, err)
            return None
        try:
            conn = _ro_connect(dest, immutable=False)  # 副本里随便回放
        except sqlite3.Error:
            return None
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1").fetchone():
                return None  # 副本里连表都看不见（主库 0 字节 / 头部坏了）：看不出名堂就按有数据算
            return _state_by_conn(conn)
        except sqlite3.Error:
            return None
        finally:
            conn.close()


def _db_state(db: Path, *, no_side_effects: bool = False) -> str:
    """"absent"（没有库 / 一个字节都没有）/ "shell"（有表但没有一行用户数据）/ "content"（有用户数据）。
    判据是新目录里的 pam.db 有多空，不是「有没有 config.toml」：config.toml 是首启必然先写的东西，
    拿它当「已有人用」的证据，接管就永远不会触发（这就是 P0）。
    「多空」按主库 + -wal 一起算：WAL 模式下主库 0 字节、行全在 -wal 里是合法状态，只按主库大小判会返回 absent，
    接管就会把这个目录 rmtree 掉（真丢数据）。看不见行但 -wal 里还有页时按有数据算。
    no_side_effects=True 给纯提示的只读探针用：不碰 -wal、不复制库（模糊时按有数据报，只影响提示文案）。"""
    main_bytes, wal_pages = _db_footprint(db)
    if main_bytes == 0 and wal_pages == 0:
        return "absent"
    state = _probe(db, immutable=True)  # 不看 WAL、不动文件的那一次：看得见行就够下结论了
    if state is None:
        return "content"  # 打不开：当成有数据，宁可不动
    if state == "content" or wal_pages == 0:
        return state
    if no_side_effects:
        return "content"  # 纯提示：不为了报个数字去复制整库，宁可当有数据
    # 主库看不见行、-wal 里还有页：数据可能只在 WAL 里，得让连接回放 WAL 才看得见 —— 那只能问副本
    return _state_from_copy(db) or "content"


def _dir_db_state(data_dir: Path, *, no_side_effects: bool = False) -> str:
    """目录里 pam.db 与 agent_sessions.db 的合并状态：任一含用户行即 content；否则任一建了空表即 shell；都空即 absent。"""
    states = [_db_state(data_dir / name, no_side_effects=no_side_effects) for name in ("pam.db", "agent_sessions.db")]
    if "content" in states:
        return "content"
    return "shell" if "shell" in states else "absent"


def _old_data_dirs(data_dir: Path) -> tuple[list[Path], list[str]]:
    """该档改名前的数据目录（按档位后缀对齐）；另返回「存在但不是目录」的旧路径：形状不对要人看，不算「没有旧数据」。"""
    suffix = _dir_suffix(data_dir.name)
    found: list[Path] = []
    broken: list[str] = []
    if not suffix:
        return found, broken
    for name in _identity().get("data_dirs") or []:
        if _dir_suffix(name) != suffix:
            continue
        p = data_dir.parent / name
        if p.is_dir():
            found.append(p)
        elif p.exists() or p.is_symlink():
            broken.append(str(p))
    return found, broken


def _old_env_files(data_dir: Path) -> list[Path]:
    """改名前的配置文件：查目标数据目录，也查同档的旧数据目录（官方档的旧文件在旧目录里，只看目标目录永远找不到）。"""
    names = _identity().get("env_files") or []
    dirs, _broken = _old_data_dirs(data_dir)
    out: list[Path] = []
    for root in (data_dir, *dirs):
        for name in names:
            p = root / name
            if p.is_file() and p not in out:
                out.append(p)
    return out


def _platform() -> str:
    return sys.platform


def _launchctl(args: list[str]) -> tuple[int, str]:
    """launchctl 的注入点：测试换成假的，不真的执行。返回（退出码，标准输出）。"""
    try:
        done = subproc.run_sync(["launchctl", *args], timeout=20, text=True)  # 起外部命令只走这一个包装：超时整组结束
    except (OSError, subproc.SubprocessError) as err:
        return 1, str(err)
    return done.returncode, done.stdout or ""


def _loaded_labels() -> list[str]:
    code, out = _launchctl(["list"])
    if code != 0:
        return []
    labels = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and parts[0].strip() != "PID":
            labels.append(parts[2].strip())
    return labels


def _label_loaded(label: str) -> bool:
    """label 现在在不在 launchd 里：launchctl print gui/<uid>/<label> 退 0 = 在（找不到服务退非 0）。
    不用 launchctl list 的表格排版判：那个输出是人看的，列位置会变。"""
    uid = oscompat.current_uid()
    if uid is None:  # gui/<uid>/<label> 只有 macOS 有
        return False
    code, _out = _launchctl(["print", f"gui/{uid}/{label}"])
    return code == 0


def _bootout(label: str) -> tuple[bool, str]:
    """停掉一个改名前的 launchd 服务。返回（停掉了, 失败原因）。"""
    uid = oscompat.current_uid()
    if uid is None:
        return False, "没有当前用户 uid（不是 macOS 的 launchd）"
    code, out = _launchctl(["bootout", f"gui/{uid}/{label}"])
    return (True, "") if code == 0 else (False, (out or "").strip()[:200] or f"退出码 {code}")


def _lock_held(lock: Path) -> bool:
    """core.lock 上有没有活进程正持着排他锁（CoreLock 用 flock / msvcrt 锁它，锁随进程退出由系统释放）。
    拿得到锁就当场放开 = 没人在用；拿不到 = 有人在用。打不开 / 文件系统不支持锁都不算「在跑」：
    这条只用来回答「能不能现在搬这个目录」，判不出来时由 core.json 里的 pid 兜底。"""
    try:
        fd = os.open(lock, os.O_RDWR)
    except OSError:
        return False
    try:
        if not oscompat.lock_nb(fd):
            return True
        oscompat.unlock(fd)
    except OSError:
        return False
    finally:
        os.close(fd)
    return False


def _core_info(src: Path) -> dict:
    """core.json 里记的持有者（pid / role / port）；读不到是空 dict。锁文件里不写 pid，pid 只在这里。"""
    try:
        doc = json.loads((src / INFO_ENTRY).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _old_core_holder(src: Path) -> dict:
    """旧数据目录上还有没有活着的 Core 在写这份库：core.lock 被活进程持有，或者 core.json 记的 pid 还活着。
    返回持有者信息（空 dict = 没有人在跑）。只读：不建文件、不改内容、不拿锁留着（探一下就放开）。"""
    info = _core_info(src)
    pid = info.get("pid")
    alive = isinstance(pid, int) and pid > 0 and oscompat.pid_alive(pid)
    if _lock_held(src / LOCK_ENTRY) or alive:
        return info or {"pid": pid if alive else "?"}
    return {}


def _wait_for_old_core(src: Path) -> dict:
    """bootout 之后旧 Core 可能还在收尾（关库、放锁）：等一小会儿再判，别把「正在退出」当成「还在跑」。"""
    deadline = time.monotonic() + STOP_WAIT_S
    while True:
        holder = _old_core_holder(src)
        if not holder or time.monotonic() >= deadline:
            return holder
        time.sleep(STOP_POLL_S)


def _stop_old_core(data_dir: Path, src: Path, report: dict) -> bool:
    """接管数据目录之前确认「旧 Core 没在跑」。旧 label 是 RunAtLoad+KeepAlive 装出来的（install_core.py），
    不先 bootout 的话 os.replace / rmtree 就是把一个正在被写着的库搬走（真机升级路径上丢数据的根因）。
    返回 True = 可以动这个目录；False = 已经记了 old-core-running 阻塞，调用方必须停手、一个字节都不动。"""
    if _platform() == "darwin":
        for label in _identity().get("launchd_labels") or []:
            if not _label_loaded(label):
                continue
            ok, why = _bootout(label)
            if ok:
                report["services"].append(label)
                report["steps"].append(f"data-dir: 先 bootout 改名前的服务 {label}（它会在旧库里接着写）")
            else:
                report["errors"].append(f"data-dir: bootout {label} 失败，随后按「旧 Core 还在跑」判：{why}")
    holder = _wait_for_old_core(src)
    if holder:
        _block(data_dir, "old-core-running",
               f"{src} 上还有旧 Core 在跑（pid {holder.get('pid', '?')}），它可能正写着这份库："
               f"不搬、两个目录都不动。重启机器（或先退出正在运行的那个 Familiar）后再启动一次，接管会自动完成", report)
        return False
    return True


def _app_bundle_id(app: Path) -> str:
    try:
        with (app / "Contents" / "Info.plist").open("rb") as fh:
            info = plistlib.load(fh)
    except (OSError, ValueError, expat.ExpatError) as err:
        log.debug("读不了 %s 的 Info.plist：%s", app, err)
        return ""
    value = info.get("CFBundleIdentifier") if isinstance(info, dict) else None
    return value.strip() if isinstance(value, str) else ""


def _own_app() -> tuple[Path | None, str]:
    """正在跑的这个 Core 属于哪个 .app（从源码 / 命令行跑的时候没有）：用于只按 bundle id 认自己。"""
    for parent in respath.core_dir().parents:
        if parent.suffix == ".app":
            return parent.resolve(), _app_bundle_id(parent)
    return None, ""


def _app_roots() -> list[Path]:
    return [Path("/Applications"), Path.home() / "Applications"]


def _block(data_dir: Path, code: str, detail: str, report: dict) -> None:
    """要人来的阻塞：父目录记一条 .migrate-blocked（目标是哪个目录、为什么）。同一个目标目录记过的阻塞只报一次错，
    之后每次启动只进 skipped —— 否则日志里每次刷同一条，永远也不收敛。ok 仍然是假：这件事确实还没做完。
    码单独记进 blocked_codes：调用方要按码分开处理（HARD_BLOCK_CODES 拒绝启动，其余只跳过接管照常启动）。"""
    p = data_dir.parent / MARK_BLOCKED
    prev = _marker_text(p)
    head = f"{data_dir.name}: {code}: "
    report["blocked"].append(detail)  # 完整原因：启动链路要把这句人话直接给用户看
    codes = report.setdefault("blocked_codes", [])
    if code not in codes:
        codes.append(code)
    if any(line.startswith(head) for line in prev.splitlines()):
        report["skipped"].append(f"data-dir: 已报过，等人工处理（{p}）：{code}")
        return
    report["errors"].append(f"data-dir: {detail}（已记入 {p}，不再重复报）")
    text = prev if not prev or prev.endswith("\n") else prev + "\n"
    try:
        p.write_text(f"{text}{head}{detail}\n", encoding="utf-8")
    except OSError as err:
        report["errors"].append(f"data-dir: 阻塞标记写不上 {p}：{err}")


def _clear_block(data_dir: Path) -> None:
    """接管做成了：父目录里这个目标目录的阻塞记录就没用了，清掉（留着会让以后别的阻塞被判成「已报过」）。"""
    p = data_dir.parent / MARK_BLOCKED
    prev = _marker_text(p)
    if not prev:
        return
    head = f"{data_dir.name}: "
    keep = [line for line in prev.splitlines() if not line.startswith(head)]
    try:
        if keep:
            p.write_text("\n".join(keep) + "\n", encoding="utf-8")
        else:
            p.unlink()
    except OSError as err:
        log.warning("清不掉过期的阻塞标记 %s：%s", p, err)


def _migrate_env_file(data_dir: Path, profile_id: str, report: dict) -> None:
    """改名前的配置文件 → 当前文件名：按键合并，不整份覆盖。
    用户在当前文件里显式写过的键一律是现在的值（安装器先写的那份也算，用户显式值优先）；当前文件缺的键从旧文件补上。
    「文件在不在」不再是判据：安装器 / 上一次启动都可能先把当前文件建出来，那不代表没有要迁的东西。"""
    from . import familiar_env  # 当前文件名只有这一个来源

    new = data_dir / familiar_env.NAME
    marker = data_dir / MARK_ENV
    if marker.exists():
        report["skipped"].append("env: 已合并过（.migrated-env）")
        return
    olds = _old_env_files(data_dir)
    if not olds:
        report["skipped"].append("env: 没有改名前的配置文件")
        return
    try:
        old_texts = [(p, p.read_text(encoding="utf-8")) for p in olds]
        text = new.read_text(encoding="utf-8") if new.is_file() else None
    except (OSError, UnicodeError) as err:
        report["errors"].append(f"env: 读不了改名前的配置文件 {', '.join(p.name for p in olds)}：{err}")
        return
    if text is None:
        try:
            familiar_env.write_file(new, old_texts[0][1], mode=0o600)  # 里面有口令：新建一律 0600
        except OSError as err:
            report["errors"].append(f"env: 写 {familiar_env.NAME} 失败：{err}")
            return
        report["steps"].append(f"env: {old_texts[0][0].name} -> {familiar_env.NAME}")
        note = f"{old_texts[0][0].name} -> {familiar_env.NAME}\n"
    else:
        have = familiar_env.parse(text)
        missing: dict[str, str] = {}
        for _p, raw in old_texts:
            for key, value in familiar_env.parse(raw).items():
                if key not in have and key not in missing:
                    missing[key] = value  # 同名键：已有的不动，旧文件之间先到先得
        if not missing:
            report["skipped"].append(f"env: {new.name} 里已有改名前配置的全部键，不覆盖")
            note = "already complete\n"
        else:
            mode = new.stat().st_mode & 0o777
            try:
                familiar_env.write_file(new, familiar_env.update_text(text, missing), mode=0o600 if mode & 0o077 else mode)
            except OSError as err:
                report["errors"].append(f"env: 合并 {familiar_env.NAME} 失败：{err}")
                return
            report["steps"].append(f"env: {new.name} 从 {old_texts[0][0].name} 补了 {len(missing)} 个键（{', '.join(sorted(missing))}）")
            note = "merged: " + ", ".join(sorted(missing)) + "\n"
    if (err := _write_marker(marker, note)):
        report["errors"].append(f"env: 迁移完成但标记写不上（下次会重做，不丢键）：{err}")


def _copy_incoming(src: Path, data_dir: Path, incoming: Path) -> None:
    """跨盘接管：先复制到同盘的临时目录，成功后再换名成正式目录；复制到一半失败整份删掉，正式位置不留半截库。"""
    oscompat.rmtree(incoming, ignore_errors=True)  # 上一次崩在中间的残留
    shutil.copytree(src, incoming, symlinks=True)
    try:
        for root, dirs, _files in os.walk(incoming):  # 旧目录可能是 0500：复制出来的每一层都得让 Core 自己能写
            for name in (".", *dirs):
                one = incoming if name == "." else Path(root) / name
                try:
                    os.chmod(one, one.stat().st_mode | 0o700)
                except OSError:
                    pass
        os.replace(incoming, data_dir)
    except OSError:
        oscompat.rmtree(incoming, ignore_errors=True)
        raise


def _backup_into(src_db: Path, dest: Path) -> None:
    """src_db → dest 的 sqlite3 backup API 复制（逐页读，落出来的这份就是某一时刻的一致库）。"""
    try:
        src = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error as err:
        raise _BackupFailed(f"打不开 {src_db} 做一致性备份：{err}") from err
    try:
        out = sqlite3.connect(dest)
        try:
            src.backup(out)
        finally:
            out.close()
    except sqlite3.Error as err:
        raise _BackupFailed(f"备份 {src_db} 失败：{err}") from err
    finally:
        src.close()


def _snapshot_db(db: Path, dest: Path) -> str:
    """源库的一致性快照：走 sqlite3 的 backup API（-wal 里还没 checkpoint 的页也会进快照，直接拷 pam.db 会漏）。
    有 -wal 时先在同一目录拷一份副本再回放：回放（checkpoint）是写盘、还会把 -wal 删掉，不许对着源目录做。
    返回库的落法（"sqlite-backup" / "file-copy"），落不下来抛 _BackupFailed。"""
    main_bytes, wal_pages = _db_footprint(db)
    if main_bytes == 0 and wal_pages > 0:
        # 主库一个字节都没有：sqlite 连库头都没有，回放不出内容。原始 -wal 由调用方按 .raw 留档，这里只留原样文件。
        shutil.copy2(db, dest)
        return "file-copy"
    if wal_pages == 0:
        shutil.copy2(db, dest)  # 没有 -wal：文件本身就是一致的（每条事务都已落盘）
        return "file-copy"
    staging = dest.with_name(f"{dest.name}.staging")
    try:
        shutil.copy2(db, staging)
        for suffix in ("-wal", "-shm"):
            raw = Path(f"{db}{suffix}")
            if raw.is_file():
                shutil.copy2(raw, Path(f"{staging}{suffix}"))
        _backup_into(staging, dest)
    finally:
        for suffix in ("", "-wal", "-shm"):
            Path(f"{staging}{suffix}").unlink(missing_ok=True)
    return "sqlite-backup"


def _snapshot_before_takeover(data_dir: Path, src: Path) -> tuple[Path | None, str]:
    """接管前把源目录里的用户数据落一份只读快照：pam.db（sqlite3 backup API 的一致快照）+ 原始 -wal/-shm 留档
    + keys/、config.toml、familiar.env（以及改名前的配置文件名）。
    返回（快照目录, 失败原因）；失败原因非空时调用方必须停步，一个字节都不许删。"""
    root = data_dir.parent / BACKUP_DIR
    stamp = time.strftime("%Y%m%dT%H%M%S")
    dest = root / stamp
    n = 1
    while dest.exists():  # 同一秒里跑两次：不覆盖上一份快照
        dest = root / f"{stamp}-{n}"
        n += 1
    try:
        dest.mkdir(parents=True)
    except OSError as err:
        return None, f"快照目录建不出来 {dest}：{_describe(err)}"
    manifest = {"created_at": stamp, "source": str(src), "target": str(data_dir),
                "reason": "改名接管前的只读快照（源目录一个字节没动）", "db": "", "items": []}
    try:
        from . import familiar_env  # 当前文件名只有这一个来源

        for db_name in ("pam.db", "agent_sessions.db"):
            db = src / db_name
            if db.is_file():
                how = _snapshot_db(db, dest / db_name)
                if db_name == "pam.db":
                    manifest["db"] = how
                manifest["items"].append(db_name)
                for suffix in ("-wal", "-shm"):  # 原始 WAL 留档用：加 .raw 后缀，别让 sqlite 打开快照时去回放它
                    raw = Path(f"{db}{suffix}")
                    if raw.is_file():
                        shutil.copy2(raw, dest / f"{db_name}{suffix}.raw")
                        manifest["items"].append(f"{db_name}{suffix}.raw")
        for name in ("keys", "config.toml", familiar_env.NAME, *(_identity().get("env_files") or [])):
            one = src / name
            if not one.exists() and not one.is_symlink():
                continue
            if one.is_dir() and not one.is_symlink():
                shutil.copytree(one, dest / name, symlinks=True)
            else:
                shutil.copy2(one, dest / name, follow_symlinks=False)
            manifest["items"].append(name)
        (dest / "MANIFEST.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, sqlite3.Error, _BackupFailed) as err:
        oscompat.rmtree(dest, ignore_errors=True)  # 半截快照整份删掉：留一份看着像备份的残缺目录比没有更坏
        return None, str(err)
    try:
        for one in dest.rglob("*"):
            if one.is_file() and not one.is_symlink():
                one.chmod(0o444)  # 只读：快照是证据，不是可以接着写的目录（目录本身留可写，便于人工清理）
    except OSError as err:
        log.warning("快照 %s 收紧成只读失败（内容已经在了）：%s", dest, err)
    return dest, ""


def _archive_current(data_dir: Path, report: dict) -> Path | None:
    """migration.resolve(takeover_old)：当前目录里已经有用户数据 / 有外来文件，人明确选了用旧的那份。
    当前目录**一个字节都不删**：先给 pam.db 落一份只读快照（放 BACKUP_DIR），再把整个目录挪到旁边的 <名>.replaced-<时间>。
    快照做不出来抛 _BackupFailed，挪不动抛 OSError —— 调用方据此记阻塞、旧目录照旧不动。"""
    stamp = time.strftime("%Y%m%dT%H%M%S")
    dest = data_dir.parent / f"{data_dir.name}.replaced-{stamp}"
    n = 1
    while dest.exists():  # 同一秒里跑两次：不覆盖上一份留档
        dest = data_dir.parent / f"{data_dir.name}.replaced-{stamp}-{n}"
        n += 1
    snap_dbs = [name for name in ("pam.db", "agent_sessions.db") if (data_dir / name).is_file()]
    if snap_dbs:
        snapdir = data_dir.parent / BACKUP_DIR / f"replaced-{stamp}"
        snapdir.mkdir(parents=True, exist_ok=True)
        for name in snap_dbs:
            how = _snapshot_db(data_dir / name, snapdir / name)
            report["steps"].append(f"data-dir: 当前库换之前的只读快照（{how}）-> {snapdir / name}")
    os.replace(data_dir, dest)  # 同盘改名：原来那份一个字节不动，只是换了名字
    report["replaced"] = str(dest)
    report["steps"].append(f"data-dir: 当前目录挪到一边（不删）-> {dest}")
    return dest


def blocked_codes(data_dir: Path) -> list[str]:
    """这个数据目录现在挂着哪几条阻塞记录（父目录 .migrate-blocked 里以「<目录名>: <码>: <原因>」开头的行）。
    只读：不改标记、不碰数据。同一个码只回一次。"""
    d = Path(data_dir).expanduser()
    head = f"{d.name}: "
    out: list[str] = []
    for line in _marker_text(d.parent / MARK_BLOCKED).splitlines():
        if not line.startswith(head):
            continue
        code = line[len(head):].split(": ", 1)[0].strip()
        if code and code not in out:
            out.append(code)
    return out


def resolve(data_dir: Path, action: str, *, profile_id: str) -> dict:
    """人看过两边的数据之后明确选一条路，处置 two-databases / foreign-files 软阻塞（migration.resolve 的唯一实现）：
    - keep_current：就用当前库，以后也不再自动接管旧目录（写 .migrated-dir 标记 + 清掉这次数据目录的阻塞记录；旧目录原样不动）；
    - takeover_old：用旧目录取代当前目录（当前目录先落只读快照、整目录挪到旁边的 .replaced-*，不删），再照常落接管前快照、改名接管。
    返回 {"action", "pending", "changed", "restart", "replaced", "backup", "blocked", "errors", "ok"}：
    pending = 调用时挂着的软阻塞码；changed = 这次真的动了东西；restart = 换过库，Core 要重开才用得到新的那份；
    blocked / errors = 动作之后还剩下的阻塞与需要人看的原因。没有软阻塞时什么都不做（changed=False）。
    幂等：同一个决定重复下不会挪第二次（标记在就 skipped）。不抛异常，除了 action 不合法（ValueError）。"""
    if action not in RESOLVE_ACTIONS:
        raise ValueError(f"action 只能是 {' 或 '.join(RESOLVE_ACTIONS)}")
    d = Path(data_dir).expanduser()
    pending = [c for c in blocked_codes(d) if c in SOFT_BLOCK_CODES]
    out: dict = {"action": action, "pending": pending, "changed": False, "restart": False,
                 "replaced": "", "backup": "", "blocked": [], "errors": [], "ok": True}
    if not pending:
        return out
    if not profile_id:
        from . import profile_seed  # 随包的档位 id：唯一来源 BUILD_INFO.json

        profile_id = profile_seed.profile_id()
    if action == "keep_current":
        err = _write_marker(d / MARK_DIR, f"kept: current\nblock: {', '.join(pending)}\n")
        if err:
            raise OSError(err)
        _clear_block(d)
        out["changed"] = True
        return out
    report: dict = {"steps": [], "steps_ok": {}, "skipped": [], "errors": [], "blocked": [], "blocked_codes": [],
                    "services": [], "stale_apps": [], "backup": "", "replaced": "", "ok": True}
    _migrate_data_dir(d, profile_id, report, decision=action)
    out.update(changed=bool(report["replaced"]), restart=bool(report["replaced"]), replaced=report["replaced"],
               backup=report["backup"], blocked=list(report["blocked_codes"]), errors=list(report["errors"]),
               ok=not report["errors"] and not report["blocked_codes"])
    for line in report["steps"]:
        log.info("改名迁移（migration.resolve %s）：%s", action, line)
    return out


def _migrate_data_dir(data_dir: Path, profile_id: str, report: dict, *, decision: str = "") -> None:
    """官方档的数据目录接管：旧目录有 pam.db，新目录里只有这次首启刚建的空壳时，把旧目录接管过来。
    两份都有用户数据时只报错不动：合并两份 SQLite 会丢数据，只能由人来选。
    decision="takeover_old" = 人已经明确选了「用旧的那份」（resolve() 传进来）：软阻塞不再拦住，当前目录先落快照、
    整目录挪到旁边的 .replaced-*（一个字节不删），再照常接管。其余取值仍按老规矩只报错、两边都不动。"""
    if not profile_id.startswith(OFFICIAL_PREFIX):
        report["skipped"].append("data-dir: 非官方档，数据目录没有改过名")
        return
    marker = data_dir / MARK_DIR
    if marker.exists():
        report["skipped"].append("data-dir: 已接管过（.migrated-dir）")
        return
    olds, broken = _old_data_dirs(data_dir)
    for path in broken:
        report["errors"].append(f"data-dir: {path} 存在但不是目录（形状不对），不动，由人看")
    old = next((p for p in olds if (p / "pam.db").is_file()), None)
    if old is None:
        report["skipped"].append("data-dir: 没有改名前的数据目录（或里面没有 pam.db）")
        return
    is_link = old.is_symlink()
    src = old.resolve()  # 旧路径可能是指向别处的符号链接：按真实目标判同盘 / 跨盘，报告写真实路径
    if not src.is_dir():
        report["errors"].append(f"data-dir: {old} 指向的 {src} 不是目录，不动，由人看")
        return
    if data_dir.is_symlink():
        _block(data_dir, "target-link", f"{data_dir} 是指向别处的符号链接，接管不能跨过它，由人处理", report)
        return
    state = _dir_db_state(data_dir)
    foreign = [] if state == "content" else _foreign_entries(data_dir)
    if state == "content" or foreign:
        if decision != "takeover_old":  # 没有人的明确决定：两份都不动，只报（软阻塞）
            if state == "content":
                _block(data_dir, "two-databases", f"{old} 和 {data_dir} 都有用户数据（数据库里有表有行），两份都不动，由人决定用哪一份", report)
            else:
                _block(data_dir, "foreign-files", f"{data_dir} 里已有非首启文件（{', '.join(foreign[:5])}），不动，由人确认后再接管 {old}", report)
            return
        try:  # 人选了接管：当前目录先落快照、整目录挪到一边（不删），旧目录才有位置搬过来
            _archive_current(data_dir, report)
        except (_BackupFailed, OSError) as err:
            _block(data_dir, "backup-failed", f"人选了接管 {old}，但当前目录没能留档挪开（{err}），两边都没动", report)
            return
    # 落快照、rmtree、os.replace 之前必须确认旧 Core 没在跑：旧 label 是 RunAtLoad+KeepAlive 装出来的，
    # 它可能正写着 src/pam.db，这时把目录搬走就是把它脚下的库搬走（P0）。
    if not _stop_old_core(data_dir, src, report):
        return
    # 安全网：rmtree / os.replace 之前先落只读快照。做不出来就停步——宁可这次不接管，也不在没有备份的情况下动用户数据。
    snap, why = _snapshot_before_takeover(data_dir, src)
    if snap is None:
        _block(data_dir, "backup-failed", f"接管 {old} 前没做出一致性快照（{why}），原目录与新目录都没动，由人处理", report)
        return
    report["backup"] = str(snap)
    report["steps"].append(f"data-dir: 接管前只读快照 -> {snap}")
    same_disk = _dev(src) is not None and _dev(src) == _dev(data_dir.parent)
    incoming = data_dir.parent / f"{data_dir.name}.incoming-{os.getpid()}"
    took = ""
    try:
        if data_dir.is_dir():
            oscompat.rmtree(data_dir)  # 只有「首启刚建的空壳」会走到这里：里面那份 config.toml 与空库都不要了
        if same_disk:
            try:
                os.replace(src, data_dir)  # 同盘改名：只有一份数据，原位置留墓碑
                took = "rename"
            except OSError as err:
                if err.errno != errno.EXDEV:
                    raise
                _copy_incoming(src, data_dir, incoming)
                took = "copy"
        else:
            _copy_incoming(src, data_dir, incoming)
            took = "copy"
    except OSError as err:
        # best-effort: 接管失败不许拦住启动。复制到一半的东西整份删掉，正式位置不留半截库，原因进 errors 与阻塞标记
        oscompat.rmtree(incoming, ignore_errors=True)
        _block(data_dir, "takeover-failed", f"接管 {old} 没做成：{_describe(err)}", report)
        return
    try:
        os.chmod(data_dir, 0o700)  # 旧目录可能带着 0500 过来：接管后这份必须是 Core 自己能写的数据目录
    except OSError as err:
        report["errors"].append(f"data-dir: 接管完成但收紧 {data_dir} 权限失败：{err}")
    if took == "rename":
        if is_link:
            try:
                old.unlink()  # 真实目标已经改名走了：链接悬空，删掉，不留一个指向不存在目录的入口
            except OSError as err:
                report["errors"].append(f"data-dir: 删不掉旧路径的符号链接 {old}：{err}")
        try:
            old.mkdir(parents=True, exist_ok=True)  # 原位置留个墓碑：告诉后来的人数据搬到哪了
        except OSError as err:
            report["errors"].append(f"data-dir: 原位置留不下墓碑 {old}：{err}")
    tomb = old if old.is_dir() else src
    if (err := _write_marker(tomb / MARK_TAKEN, f"{took}: {data_dir}\nreal: {src}\n")):
        report["errors"].append(f"data-dir: 接管完成但 .taken-over 写不上：{err}")
    if (err := _write_marker(marker, f"from: {src}\nmode: {took}\n")):
        report["errors"].append(f"data-dir: 接管完成但标记写不上（当作未完成，下次会重做）：{err}")
        return
    _clear_block(data_dir)
    real = f"，真实路径 {src}" if is_link else ""
    report["steps"].append(f"data-dir: {old} -> {data_dir}（{took}{real}）")


def _migrate_services(data_dir: Path, profile_id: str, report: dict) -> None:
    """改名前的 launchd 服务：装成 App 的那份 Core 负责 bootout；从源码 / 命令行跑的只报 label，交给调用方。"""
    if _platform() != "darwin":
        report["skipped"].append("services: 非 macOS，没有 launchd")
        return
    if not profile_id:
        report["skipped"].append("services: 没有档位 id（开发树 / 测试），不碰 launchd")
        return
    labels = _identity().get("launchd_labels") or []
    loaded = _loaded_labels()
    hits = [label for label in labels if label in loaded]
    if not hits:
        report["skipped"].append("services: 改名前的 launchd 服务都没在运行")
        return
    own_app, _ = _own_app()
    if own_app is None:
        report["services"].extend(hits)
        report["skipped"].append("services: 不是随 App 运行的 Core，只报告要 bootout 的 label")
        return
    for label in hits:
        ok, why = _bootout(label)
        if ok:
            report["services"].append(label)
            report["steps"].append(f"services: bootout {label}")
        else:
            report["errors"].append(f"services: bootout {label} 失败：{why}")


def _name_head(app_name: str) -> str:
    """「Familiar 正式版.app」→ "Familiar"：同一个产品系列的几个产物共用的头部，用来决定要不要去读它的 Info.plist。"""
    return app_name.split(".app")[0].split(" ")[0]


def _stale_apps(own_app: Path | None, own_id: str) -> list[dict]:
    """改名前的 .app 与同名位置上的另一个产品：一律只认 bundle id，不认路径名，一个都不删。
    0.6.0 的两个 Familiar.app（open 与 official）路径名一样、bundle id 不同，靠 id 分；同一个 id 装在别处算重复安装。
    只对「表里点名的名字」与「和自己在跑的这个 App 同一名字头部」的 .app 读 Info.plist：扫一次是毫秒级。"""
    ident = _identity()
    known = set(ident.get("mac_bundle_ids") or [])
    old_names = set(ident.get("mac_app_names") or [])
    head = _name_head(own_app.name) if own_app is not None else ""
    found: list[dict] = []
    for root in _app_roots():
        if not root.is_dir():
            continue
        for app in sorted(root.glob("*.app")):
            if app.name not in old_names and (not head or _name_head(app.name) != head):
                continue
            try:
                resolved = app.resolve()
            except OSError:
                resolved = app
            bid = _app_bundle_id(app)
            if not bid:
                continue
            if bid in known:
                found.append({"path": str(app), "bundle_id": bid, "kind": "renamed"})
            elif own_id and bid == own_id and resolved != own_app:
                found.append({"path": str(app), "bundle_id": bid, "kind": "duplicate"})
    return found


def _migrate_apps(data_dir: Path, profile_id: str, report: dict) -> None:
    if _platform() != "darwin":
        report["skipped"].append("apps: 非 macOS，没有 .app")
        return
    if not data_dir.is_dir():
        report["skipped"].append("apps: 数据目录还不存在")
        return
    marker = data_dir / MARK_APPS
    if marker.exists():
        try:
            stored = json.loads(_marker_text(marker) or "[]")
        except ValueError:
            stored = []
        if isinstance(stored, list):
            report["stale_apps"].extend(one for one in stored if isinstance(one, dict))
        report["skipped"].append("apps: 已扫描过（.migrated-apps）")
        return
    own_app, own_id = _own_app()
    found = _stale_apps(own_app, own_id)
    report["stale_apps"].extend(found)
    if not found and own_app is None:
        report["skipped"].append("apps: 没有需要安装器处理的 App")  # 没装成 App（源码 / 命令行）又没发现东西：不留标记
        return
    if (err := _write_marker(marker, json.dumps(found, ensure_ascii=False) + "\n")):
        report["errors"].append(f"apps: 结论写不上文件：{err}")
    report["steps"].append(f"apps: 需要安装器处理的 App {len(found)} 个")


def _count_rows(db: Path, table: str) -> int:
    """只读数一张表的行数；表不在 / 打不开就是 0（只用于报告，不参与任何判断，也不碰 -wal）。"""
    if not db.is_file():
        return 0
    try:
        conn = _ro_connect(db, immutable=True)
    except sqlite3.Error:
        return 0
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            return 0
        quoted = table.replace('"', '""')
        return int(conn.execute(f'SELECT count(*) FROM "{quoted}"').fetchone()[0])
    except (sqlite3.Error, TypeError, ValueError):
        return 0
    finally:
        conn.close()


def _history_dirs(data_dir: Path) -> list[Path]:
    """同一父目录下「可能是上一版数据目录」的地方：点号开头的兄弟目录与 archive/retired-*。
    只看名字形状 + 里面有 pam.db，不认旧品牌字面量（改过几次名都找得到）；符号链接不跟（看到别处去的目录不在这里判）。"""
    out: list[Path] = []
    try:
        entries = sorted(data_dir.parent.iterdir())
    except OSError:
        return out
    for one in entries:
        if one.name in (data_dir.name, BACKUP_DIR) or ".incoming-" in one.name:
            continue
        if one.is_dir() and not one.is_symlink() and one.name.startswith(".") and (one / "pam.db").is_file():
            out.append(one)
    archive = data_dir.parent / "archive"
    try:
        retired = sorted(archive.glob("retired-*")) if archive.is_dir() else []
    except OSError:
        retired = []
    out.extend(one for one in retired if one.is_dir() and not one.is_symlink() and (one / "pam.db").is_file())
    return out


def _app_notices(data_dir: Path) -> list[dict]:
    """读 .migrated-apps：改名前的旧包（renamed）与同一个 bundle id 装在别处的重复包（duplicate）。
    已经不在磁盘上的条目不报：提示自己消失，不拿一条过期记录一直骚扰用户。"""
    try:
        doc = json.loads(_marker_text(data_dir / MARK_APPS) or "[]")
    except ValueError:
        return []
    out: list[dict] = []
    for one in doc if isinstance(doc, list) else []:
        if not isinstance(one, dict):
            continue
        path = one.get("path")
        if not isinstance(path, str) or not path:
            continue
        try:
            if not Path(path).exists():
                continue
        except OSError:
            continue
        kind = one.get("kind")
        out.append({"kind": kind if kind in ("duplicate", "renamed") else "duplicate", "path": path,
                    "source": "apps", "bundle_id": str(one.get("bundle_id") or "")})
    return out


def _sibling_notices(data_dir: Path, current_empty: bool) -> list[dict]:
    """同父目录里含用户数据、但这次没被接管的历史数据目录：只报告（path / kind / share_rows），不自动接管。"""
    out: list[dict] = []
    for one in _history_dirs(data_dir):
        db = one / "pam.db"
        if _db_state(db, no_side_effects=True) != "content":
            continue  # 空壳 / 没有库：不是「有用户数据的历史目录」，不打扰用户
        out.append({"kind": "sibling-data", "path": str(one), "source": "siblings",
                    "share_rows": _count_rows(db, "share_shares"), "current_db_empty": current_empty})
    return out


def startup_notices(data_dir: Path) -> list[dict]:
    """只读汇总改名迁移留下的历史痕迹，给端上（core.status → 壳）提示用，返回结构化列表：
    - {"kind": "duplicate"|"renamed", "path": <旧 .app>, "source": "apps", "bundle_id": str}
    - {"kind": "sibling-data", "path": <历史数据目录>, "source": "siblings", "share_rows": int}
    每条都带 current_db_empty（当前库还是首启空壳 / 根本没有库）：当前库是空库时这些目录尤其要报，
    用户看到的「数据不见了」通常就是它们。只读：不接管、不写标记、不改任何文件；读不出来的项跳过，不抛异常。"""
    d = Path(data_dir).expanduser()
    try:
        empty = _dir_db_state(d, no_side_effects=True) != "content"
    except (OSError, sqlite3.Error):
        empty = False
    notices: list[dict] = []
    for make in (_app_notices, lambda p: _sibling_notices(p, empty)):
        try:
            notices.extend(make(d))
        except (OSError, sqlite3.Error, ValueError) as err:
            log.warning("启动提示读不出来（%s）：%s", getattr(make, "__name__", "siblings"), err)
    for one in notices:
        one.setdefault("current_db_empty", empty)
    return notices


# 顺序是契约：先接管数据目录，再合并配置。反过来的话，env 步会先往新目录写 familiar.env / .migrated-env，
# 数据目录的「首启空壳」判据就被自己的产物破坏了（接管永不执行）。
STEPS = {"data-dir": _migrate_data_dir, "env": _migrate_env_file, "services": _migrate_services, "apps": _migrate_apps}


def migrate(data_dir: Path, *, profile_id: str, steps: tuple[str, ...] | None = None) -> dict:
    """改名迁移一次跑完（steps 给了就只跑指定的那几步），返回
    {"ok", "steps", "steps_ok", "skipped", "errors", "blocked", "blocked_codes", "services", "stale_apps"}；
    幂等，不抛异常。ok 为假 = 还有没做完的事（errors 或 blocked 非空），调用方据此不写包内默认值。
    blocked_codes 是阻塞的原因码（与 blocked 一一对应）：App.open 只对 HARD_BLOCK_CODES 拒绝启动，
    其余码（two-databases / foreign-files）意味着「这次不认领」，用当前库照常启动。"""
    d = Path(data_dir).expanduser()
    report: dict = {"steps": [], "steps_ok": {}, "skipped": [], "errors": [], "blocked": [], "blocked_codes": [],
                    "services": [], "stale_apps": [], "backup": "", "replaced": "", "ok": True}
    chosen = {name: STEPS[name] for name in (steps or tuple(STEPS))}
    for name, step in chosen.items():
        before = len(report["errors"]) + len(report["blocked"])
        try:
            step(d, profile_id, report)
        except Exception as err:  # noqa: BLE001 —— 单步出意外不许拦住启动：记进 errors，启动照常
            report["errors"].append(f"{step.__name__}: {err}")
            log.warning("迁移步骤 %s 出错：%s", step.__name__, err)
        report["steps_ok"][name] = len(report["errors"]) + len(report["blocked"]) == before
    report["ok"] = not report["errors"] and not report["blocked"]
    for line in report["steps"]:
        log.info("改名迁移：%s", line)
    for line in report["errors"]:
        log.warning("改名迁移需要人工处理：%s", line)
    return report


def _main(argv: list[str] | None = None) -> int:
    """安装脚本的入口（和 familiar_env.seed 调的是同一个 migrate）。退出码 0 = 做完了；3 = 还有没做完的（安装继续，
    但调用方这轮不许写包内默认值，下次启动会重试）。"""
    parser = argparse.ArgumentParser(description="改名后的用户配置 / 数据目录 / 后台服务迁移")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--profile", default="")
    args = parser.parse_args(argv)
    pid = args.profile
    if not pid:
        from . import profile_seed  # 随包的档位 id：唯一来源 BUILD_INFO.json

        pid = profile_seed.profile_id()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    report = migrate(Path(args.data_dir), profile_id=pid)
    for line in report["steps"]:
        print(line)
    for line in report["errors"]:
        print(f"需要人工处理：{line}", file=sys.stderr)
    if report["blocked"]:
        print(f"等人工处理：{len(report['blocked'])} 件（原因只在第一次报，见 {Path(args.data_dir).expanduser().parent / MARK_BLOCKED}）", file=sys.stderr)
    if not report["ok"]:
        print("迁移未完成：用户文件一个字节没动，下次启动会重试；这轮不写包内默认值", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(_main())
