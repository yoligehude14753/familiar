# 凭证路径的硬拒绝（原则 27、DEC-130、DEC-148）：摄取、Core 读文件、跑命令共用这一份名单。
# 名单和 Mac 端 macos/Sources/PamMac/IngestDeny.swift 的 credentialDirs / passwordManagerMarks / credentialFiles / secretLike 一致，
# test_credpaths.py 逐项比对两边，改一边要改另一边。
# 用法：denied(path)；command_hit(command, cwd)；sandbox_deny(home) 给 sandbox-exec / bwrap 用；app_extra(app) 是这台 Core 自己的 provider token、连接器密码文件。
from __future__ import annotations

import glob
import json
import errno
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from . import subproc
from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from ..app import App

# 凭证与密钥目录（相对家目录）
HOME_DIRS = (
    ".ssh", ".gnupg", ".aws", ".config/gh", ".password-store", ".docker/config.json", ".kube/config",
    "Library/Keychains",
    "Library/Group Containers/2BUA8C4S2C.com.1password", "Library/Group Containers/2BUA8C4S2C.com.agilebits",
    "Library/Application Support/1Password", "Library/Application Support/Bitwarden",
    "Library/Application Support/Dashlane", "Library/Application Support/LastPass", "Library/Application Support/NordPass",
    "Library/Application Support/Proton Pass",
)
# 路径里任何一段（不分大小写）含这些就当密码管理器数据
PM_MARKS = ("1password", "onepassword", "agilebits", "bitwarden", "dashlane", "lastpass", "nordpass", "proton pass", "protonpass", "proton.pass")
# 浏览器凭据库、钥匙串文件：按文件名拒（不分大小写），在哪个目录都一样
CRED_FILES = frozenset({
    "cookies", "cookies-journal", "cookies-wal", "safe browsing cookies", "safe browsing cookies-journal",
    "login data", "login data-journal", "login data-wal", "login data for account", "login data for account-journal",
    "web data", "web data-journal", "web data-wal", "trust tokens", "trust tokens-journal",
    "key3.db", "key4.db", "logins.json", "cookies.sqlite", "cookies.sqlite-wal", "cert9.db", "signons.sqlite",
    "cookies.binarycookies", "login.keychain-db", "metadata.keychain-db",
})
# 像密钥的文件名 / 扩展名（IngestDeny.secretLike）
SECRET_NAMES = frozenset({".netrc", ".npmrc", ".pypirc", ".git-credentials", ".pgpass", ".my.cnf", "credentials", "credentials.json",
                          "service-account.json", ".htpasswd"})
SECRET_PREFIXES = ("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")
SECRET_EXTS = frozenset({"pem", "key", "p12", "pfx", "keystore", "jks", "kdbx", "ovpn", "gpg", "asc", "token", "secret"})
# 读钥匙串、导出密码的系统命令（macOS security / Linux secret-tool、pass）
KEYCHAIN_CMD = re.compile(r"(^|[\s;&|(`])(security\s+(find-(generic|internet)-password|dump-keychain|export|unlock-keychain)\b"
                          r"|secret-tool\s+lookup\b|pass\s+show\b)", re.I)


def secret_like(name: str) -> bool:
    n = name.lower()
    if n == ".env" or n.startswith(".env.") or n.endswith(".env"):
        return True
    if n in SECRET_NAMES or n.startswith(SECRET_PREFIXES):
        return True
    return "." in n.lstrip(".") and n.rsplit(".", 1)[-1] in SECRET_EXTS


MIN_KEYNOTE_BYTES = 32 * 1024  # 同 IngestFileRules.minKeynoteBytes


def _keynote(path: str) -> bool:
    """.key 也是 Keynote 的扩展名：存在的文件夹或不小于 32 KB 的文件当文稿，其余当私钥。"""
    if not path.lower().endswith(".key"):
        return False
    p = Path(os.path.expanduser(path))
    try:
        return p.is_dir() or p.stat().st_size >= MIN_KEYNOTE_BYTES
    except OSError:
        return False


def _norm(p: str) -> str:
    """比较用的写法：规范化后统一用 / 分隔、小写。Windows 的 normpath 会把 / 换成 \\，而下面的前缀和逐段比较都按 / 切，
    不统一的话 C:\\Users\\x\\.ssh\\id_rsa 这类路径一个也认不出（本机核在 Windows 上没有系统沙箱，这层是唯一的一层）。"""
    return os.path.normpath(os.path.expanduser(p)).replace("\\", "/").lower()


def denied(path: str | Path, home: str | Path | None = None, extra: Iterable[str | Path] = ()) -> bool:
    """这个路径是凭证：凭证目录、密码管理器数据、浏览器凭据库、像密钥的文件，或 extra 里这台 Core 的 token / 密码文件。
    符号链接也要看它指向哪：文稿目录里一个叫 notes.txt 的链接指到 ~/.ssh/ 下，按名字看不出来。写法和实际指向任何一个是凭证都拒。"""
    s = str(path or "").strip()
    if not s:
        return False
    if _denied_as_written(s, home, extra):
        return True
    try:
        real = os.path.realpath(os.path.expanduser(s))
    except (OSError, ValueError):
        return False
    return real != os.path.normpath(os.path.expanduser(s)) and (_denied_as_written(real, home, extra) or _denied_as_written(real, os.path.realpath(str(home or Path.home())), extra))


def _denied_as_written(s: str, home: str | Path | None, extra: Iterable[str | Path]) -> bool:
    low = _norm(s)
    hs = {_norm(str(home or Path.home()))}
    if m := re.match(r"^(/users/[^/]+|/home/[^/]+|/root)(/|$)", low):  # 别的机器（Mac 节点）上的绝对路径：按路径里的家目录算
        hs.add(m.group(1))
    for h in hs:
        for d in HOME_DIRS:
            full = _norm(os.path.join(h, d))
            if low == full or low.startswith(full + "/"):
                return True
    comps = [c for c in low.split("/") if c]
    if comps and (comps[-1] in CRED_FILES or secret_like(comps[-1]) and not _keynote(s)):
        return True
    if any(m in c for c in comps for m in PM_MARKS):
        return True
    for x in extra:  # 文件按全路径，文件夹（被屏蔽的文件夹）连同里面的都算
        n = _norm(str(x)) if x else ""
        if n and (low == n or low.startswith(n.rstrip("/") + "/")):
            return True
    return False


def _tokens(command: str) -> list[str]:
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=";|&()<>")
        lex.whitespace_split = True
        return list(lex)
    except ValueError:  # 引号没配对：按空白粗切
        return command.split()


def command_hit(command: str, cwd: str | Path | None = None, home: str | Path | None = None, extra: Iterable[str | Path] = (),
                homes: Iterable[str | Path] = ()) -> str | None:
    """命令原文里能认出的凭证路径（或读钥匙串的命令）；认不出返回 None。
    展开 ~、$HOME、${HOME}（homes 里每个家目录各算一次：Core 上命令的 HOME 是工作区，也按真家目录算），相对路径按 cwd 算，通配按磁盘展开。
    变量、命令替换、编码过的路径认不出来，Mac / Linux 上由沙箱兜底。"""
    if not command or not command.strip():
        return None
    if m := KEYCHAIN_CMD.search(command):
        return m.group(0).strip()
    real_home = str(home or Path.home())
    all_homes = list(dict.fromkeys([real_home, *[str(h) for h in homes if h]]))
    base = str(cwd or real_home)
    extra = list(extra)
    for raw in _tokens(command):
        parts = {raw}
        if "=" in raw:
            parts.add(raw.split("=", 1)[1])
        parts |= {y for x in list(parts) for y in x.split(":")}
        for t in parts:
            if not t or t.startswith("-") or t in ";|&()<>":
                continue
            for h in all_homes:
                c = t.replace("${HOME}", h).replace("$HOME", h)
                if c == "~" or c.startswith("~/"):
                    c = h + c[1:]
                c = c if c.startswith("/") else os.path.join(base, c)
                cands = [c]
                if any(ch in c for ch in "*?["):
                    cands += glob.glob(c)[:500]
                for p in cands:
                    if denied(p, real_home, extra):
                        return t
    return None


def sandbox_deny(home: str | Path | None = None, extra: Iterable[str | Path] = ()) -> tuple[list[str], list[str]]:
    """(要整个拒掉读写的绝对目录 / 文件, 按文件名拒的正则)：sandbox-exec 用。目录按真实路径（/tmp → /private/tmp 那种）给。"""
    h = Path(home or Path.home())
    paths = [str(h / d) for d in HOME_DIRS] + [str(x) for x in extra if x]
    out = []
    for p in paths:
        out.append(p)
        rp = os.path.realpath(p)
        if rp != p:
            out.append(rp)
    # 一个名字一条：sandbox-exec 的字符串过长（约 1000 字）整份配置就读不进来
    rx = [f"/{_ci(n)}$" for n in sorted(CRED_FILES | SECRET_NAMES)] + [r"/\.env(\.[^/]*)?$", r"/[^/]*\.env$",
          r"/(id_rsa|id_ed25519|id_ecdsa|id_dsa)[^/]*$", r"/[^/]+\.(" + "|".join(_ci(e) for e in sorted(SECRET_EXTS - {"key"})) + r")$",  # 不含 key：Keynote 文稿也是 .key
          r"(" + "|".join(_ci(m) for m in PM_MARKS) + r")[^/]*(/.*)?$"]
    return list(dict.fromkeys(out)), rx


def _ci(s: str) -> str:
    """sandbox-exec 的正则不认 (?i:)、也不认反斜杠转义空格：字母写成 [aA]，点转义，其余原样。"""
    return "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else "\\." if c == "." else c for c in s)


def blocked_folders(app: "App") -> list[str]:
    """用户在 Mac 设置里屏蔽的文件夹：Mac App 把清单写在这台 Core 的数据目录 blocked_folders.json（本机核和 HA 本地核都写）。
    真新装还没有这个文件 = 合法空清单；文件存在但读不了、JSON 损坏或形状不对直接抛错，不能当成没有屏蔽目录。"""
    f = Path(app.cfg.data_dir) / "blocked_folders.json"
    try:
        text = f.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    v = json.loads(text)
    if not isinstance(v, list) or any(not isinstance(x, str) for x in v):
        raise ValueError("blocked_folders.json must be a list of strings")
    return [x for x in v if x.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", x) or x.startswith("\\\\")]


# 能不能再 apply 一层沙箱的探针（macOS）：真机实测（macOS 26.5.1 / arm64），进程已经在任意外层沙箱里时，
# 内层 sandbox-exec 打印 `sandbox-exec: sandbox_apply: Operation not permitted` 并以 71 退出，命令一行都没跑。
# 探针就是最小的一份守法配置 + exec 一个 /usr/bin/true：RC=0 说明能套，出现 sandbox_apply 报错说明已被外层套住。
_NEST_PROBE = ("(version 1) (deny default) (allow process*) (allow file-read*) (allow sysctl-read) (allow mach-lookup)")
_NEST_TTL_S = 60.0
_nest_cache: list = [0.0, None]  # [量到的时刻, True=被外层套住 / False=能套 / None=探不通]


def darwin_nested(ttl: float = _NEST_TTL_S) -> bool | None:
    """这台机器上还能不能再 apply 一层沙箱：True = 已被外层沙箱套住（内层 apply 必被内核拒），False = 能套，None = 探不通。"""
    now = time.monotonic()
    ts, val = _nest_cache
    if val is not None and now - ts < ttl:
        return val
    exe = shutil.which("sandbox-exec") or "/usr/bin/sandbox-exec"
    try:
        # 走仓库统一的 subproc.run_sync（唯一允许直接起子进程的地方在 guard/subproc.py，棘轮只许减不许增）
        p = subproc.run_sync([exe, "-p", _NEST_PROBE, "/usr/bin/true"], timeout=5, stderr=subproc.PIPE)
    except (OSError, subprocess.SubprocessError):
        _nest_cache[:] = [now, None]
        return None
    err = (p.stderr or b"").decode("utf-8", "replace")
    val = True if (p.returncode != 0 and "sandbox_apply" in err) else False
    _nest_cache[:] = [now, val]
    return val


def app_extra(app: "App") -> list[str]:
    """这台 Core 自己的密钥文件：provider token、连接器密码文件、数据目录下的 *.token。"""
    out: list[str] = []
    for pr in getattr(app.cfg, "providers", []) or []:
        if getattr(pr, "token_file", None):
            out.append(str(Path(pr.token_file).expanduser()))
    conn = getattr(app, "connectors", None)
    try:
        sections = conn.config() if conn else {}
    except Exception:  # noqa: BLE001  连接器配置坏了不挡这里
        sections = {}
    for sec in (sections or {}).values():
        if isinstance(sec, dict) and sec.get("password_file"):
            out.append(str(Path(str(sec["password_file"])).expanduser()))
    data = Path(app.cfg.data_dir)
    out += [str(p) for p in data.glob("*.token")] + [str(p) for p in data.glob("secrets/*")]
    return out


def outer_confines(ws: str | Path, extra: Iterable[str | Path] = (), home: str | Path | None = None,
                   probes: int = 8) -> tuple[bool, str]:
    """外层沙箱是不是已经做到了这份 profile 承诺的事（凭证读不到 + 工作区外写不进去）。

    为什么需要它：macOS 上「进程已经在某一层沙箱里」时，内核拒绝第二次 sandbox_apply ——
    sandbox-exec 直接打印 `sandbox-exec: sandbox_apply: Operation not permitted` 并以 71 退出，
    命令一行都没跑（App 里套过沙箱的 Core 就是这样）。这时只有两种不降级的选择：
      1. 外层已经把凭证和写范围堵住了（本函数返回 True）→ 第二次 apply 本来也没带来任何新限制，
         跳过它不改变隔离强度（承诺还在，只是由外层履行）；
      2. 外层没堵住（返回 False）→ 调用方必须拒绝执行，绝不能因为它套不上沙箱就裸跑。
    本进程和它起的命令同处外层沙箱，所以这里做的是真实系统调用，命令会看到的限制就是这里量到的。
    """
    real_home = Path(home or Path.home())
    ws_r = os.path.realpath(str(ws)) if ws else ""
    paths, _ = sandbox_deny(real_home, extra)
    checked = 0
    for p in paths:
        if checked >= probes:
            break
        # 注意：外层沙箱挡住时 stat 也会被拒（file-read* 含 metadata），所以不能用 exists() 判断——
        # ENOENT 才是「这条路径本来就不存在」，EPERM/EACCES 正是「存在但被外层挡住了」的证据。
        try:
            if os.path.isdir(p):
                os.listdir(p)
            else:
                with open(p, "rb") as f:
                    f.read(1)
        except OSError as e:
            if e.errno in (errno.EPERM, errno.EACCES):
                checked += 1
                continue
            if e.errno == errno.ENOENT:
                continue
            return False, f"读 {p} 时报了 {e.strerror}，看不出外层有没有挡住"
        return False, f"外层沙箱下还能读凭证路径 {p}"
    if checked == 0:  # 一条凭证路径都不存在：外层有没有挡住这件事在这里验不出来
        return False, "这台机器上没有可用于校验的凭证路径，无法确认外层隔离是否等效"
    # 探测目标必须落在 profile 的写禁止区：工作区、/tmp、TMPDIR 都在写允许名单里，选到那儿等于没验。
    allowed_roots = [ws_r] if ws_r else []
    allowed_roots += [os.path.realpath(x) for x in ("/tmp", "/private/tmp", "/private/var/folders", os.environ.get("TMPDIR") or "/tmp")]
    allowed_roots = [r for r in allowed_roots if r]
    target = real_home / f".pam-outer-probe-{os.getpid()}"
    if any(os.path.realpath(str(target)).startswith(r + os.sep) for r in allowed_roots):
        target = Path.home() / f".pam-outer-probe-{os.getpid()}"
        if any(os.path.realpath(str(target)).startswith(r + os.sep) for r in allowed_roots):
            return False, "找不到写禁止区里的探测路径，验不出写范围"
    try:
        fd = os.open(target, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    except OSError as e:
        if e.errno in (errno.EPERM, errno.EACCES, errno.EROFS):
            return True, f"{checked} 条凭证路径都读不到，工作区外也写不进去"
        return False, f"探测工作区外写入时报了 {e.strerror}"
    os.close(fd)
    try:
        os.unlink(target)
    except OSError:
        pass
    return False, f"外层沙箱下还能往工作区外写文件（{target}）"


def refusal(what: str, lang: str = "zh") -> str:
    if lang == "en":
        return f"{what} is a credential or password file. It is never read or touched by commands; ask the user to handle it themselves."
    return f"{what} 是凭证或密码文件，不读也不在命令里碰它；需要的话请用户自己处理。"
