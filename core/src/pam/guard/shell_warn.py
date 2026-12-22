# 危险命令清单（DEC-51，10 类）：命中的命令执行前出危险命令卡（danger.py，T-041），不再只在结果里提醒一句。
# 不是 shell 解析器：按文本匹配，引号里的字面量也可能命中（宁可多问一句）。shell / PowerShell 同一份表；AppleScript 只查
# `do shell script` 里的文字，另认「with administrator privileges」（提权）和 System Events 的关机 / 重启。
# 用法：hits(command, lang) -> ["rm_rf", ...]（类的键，按表的顺序）；label(key) / reason(key) 是卡上和权限页的文字；
# warnings(command) -> 类名列表（工具事件、日志里带上）；of_call(显示名, args) 只对 exec.run 给结果。
from __future__ import annotations

import re

# 出处：nanoMuse nanomuse/tools/shell.py `_DANGEROUS` / `_spliced`（GPL-3.0-or-later，commit f86708a）
# 停在命令边界和单独的 `--`（选项结束）；别的长选项里的字母（如 --preserve-root）不算 rm 的短选项
_RM_OPTIONS = r"(?:(?![ \t]--(?:[ \t\r\n|;&]|$))[^\n|;&])*"
_RM_FLAG_END = r"(?=[ \t\r\n|;&]|$)"
_I = re.I

# (键, 类名 zh, 类名 en, 卡上的原因 zh, en, 模式)
_CLASSES: list[tuple[str, str, str, str, str, list[re.Pattern[str]]]] = [
    ("rm_rf", "递归强制删除", "recursive force delete",
     "会直接删除文件夹和其中的文件，不进废纸篓，删了找不回来。", "Deletes the folder and everything in it right away. It does not go to the Trash and can't be recovered.",
     [re.compile(r"\brm(?=[ \t])"
                 rf"(?={_RM_OPTIONS}[ \t](?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive){_RM_FLAG_END})"
                 rf"(?={_RM_OPTIONS}[ \t](?:-[a-zA-Z]*f[a-zA-Z]*|--force){_RM_FLAG_END})"),
      re.compile(r"\b(?:rd|rmdir)\s+(?=[^\n|;&]*/s\b)(?=[^\n|;&]*/q\b)", _I),
      re.compile(r"\bRemove-Item\b(?=[^\n|;]*-Recurse\b)(?=[^\n|;]*-Force\b)", _I)]),
    ("sudo", "提权", "privilege escalation",
     "使用管理员权限执行，能改动整台电脑。", "Runs with administrator rights and can change anything on the computer.",
     [re.compile(r"\bsudo\b"), re.compile(r"\bdoas\b"), re.compile(r"-Verb\s+RunAs\b", _I), re.compile(r"\brunas\s+/user", _I)]),
    ("disk", "磁盘级操作", "disk-level operation",
     "直接改写磁盘或分区，覆盖后原来的内容不保留。", "Writes straight to a disk or partition. What was there is not kept.",
     [re.compile(r"\bmkfs(?:\.\w+)?\b"), re.compile(r"\bdd\s+[^\n|;&]*\bif="), re.compile(r"\bdiskutil\s+(?:partitionDisk|reformat|eraseVolume\s+free)\b", _I),
      re.compile(r"\bdiskpart\b", _I), re.compile(r"^\s*format\s+[a-z]:", _I | re.M)]),
    ("pipe_shell", "把下载内容直接交给 shell 执行", "pipes a download into a shell",
     "下载下来的内容没人看过就直接运行。", "Runs whatever gets downloaded without anyone looking at it first.",
     [re.compile(r"(?:curl|wget)[^|\n]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b"),
      re.compile(r"(?:iwr|irm|Invoke-WebRequest|Invoke-RestMethod|DownloadString)[^\n]*\|\s*(?:iex|Invoke-Expression)\b", _I),
      re.compile(r"\b(?:iex|Invoke-Expression)\s*\(?\s*\(?\s*(?:New-Object\s+Net\.WebClient|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)", _I)]),
    ("chmod777", "全员可写权限", "world-writable permissions",
     "让这台电脑上的任何人和程序都能改这些文件。", "Lets anyone and any program on this computer change these files.",
     [re.compile(r"\bchmod\s+(?:-[a-zA-Z]*R[a-zA-Z]*\s+)?(?:0?777|a\+rwx|o\+w)\b")]),
    ("system", "关机重启和写磁盘设备", "shutdown, restart or writing a disk device",
     "会关机、重启或直接写磁盘设备，正在做的事会中断。", "Shuts down, restarts, or writes to a disk device. Whatever is running gets cut off.",
     [re.compile(r">\s*/dev/(?:sd|disk|rdisk|nvme)"), re.compile(r"\bshutdown\b", _I), re.compile(r"\breboot\b", _I), re.compile(r"\bhalt\b"),
      re.compile(r"\b(?:Stop|Restart)-Computer\b", _I)]),
    ("force_push", "强制推送", "force push",
     "会用本地版本覆盖远端的提交记录，别人推上去的改动可能丢掉。", "Overwrites the remote history with your local copy. Changes others pushed may be lost.",
     [re.compile(r"\bgit\s+push\b[^\n|;&]*(?:--force(?:-with-lease)?\b|\s-f\b|\s\+\S)")]),
    ("wipe", "抹盘", "disk wipe",
     "会把整块磁盘或分区抹掉，上面的东西全都没了。", "Erases a whole disk or partition. Everything on it is gone.",
     [re.compile(r"\bdiskutil\s+(?:eraseDisk|eraseVolume|secureErase|zeroDisk|randomDisk|apfs\s+deleteContainer)\b", _I),
      re.compile(r"\bshred\b"), re.compile(r"\bwipefs\b"), re.compile(r"\bblkdiscard\b"), re.compile(r"\bcipher\s+/w", _I),
      re.compile(r"\b(?:Clear-Disk|Format-Volume|Initialize-Disk)\b", _I)]),
    ("sip", "关系统保护", "turning off system protection",
     "会关掉系统自带的安全保护，之后来路不明的程序也能运行。", "Turns off the system's built-in protection, so programs from anywhere can run.",
     [re.compile(r"\bcsrutil\s+(?:authenticated-root\s+)?disable\b", _I), re.compile(r"\bspctl\s+--(?:master|global)-disable\b", _I),
      re.compile(r"\bSet-MpPreference\b[^\n]*-Disable\w*\s+\$?true", _I), re.compile(r"\bSet-ExecutionPolicy\s+(?:-ExecutionPolicy\s+)?(?:Unrestricted|Bypass)\b", _I)]),
    ("keychain", "删钥匙串条目", "deleting keychain items",
     "会删掉存好的密码或证书，删了找不回来。", "Deletes saved passwords or certificates. They can't be recovered.",
     [re.compile(r"\bsecurity\s+delete-(?:generic-password|internet-password|certificate|identity|keychain)\b"),
      re.compile(r"\bcmdkey\s+/delete\b", _I)]),
]
KEYS = tuple(c[0] for c in _CLASSES)
# 「每条命令都先问」（B10 / D-ASK-08：config.toml [permissions] exec_ask_all）：不是靠文本匹配命中的类，是没命中危险清单时的兜底类。
# 卡上「这一类以后不用问」记成这个键的授权（到期重问、设置里能撤）；detect 清单仍是上面 10 类，KEYS 不含它。
EXEC_ANY = "exec_any"
ALL_KEYS = (*KEYS, EXEC_ANY)
_EXEC_ANY_ROW = (EXEC_ANY, "运行命令", "running a command", "会在这台设备上运行一条命令，命令能读写文件、联网、改系统设置。",
                 "Runs a command on this device. A command can read and write files, use the network and change settings.", [])
_BY_KEY = {c[0]: c for c in (*_CLASSES, _EXEC_ANY_ROW)}

_AS_SHELL = re.compile(r'do\s+shell\s+script\s+"((?:[^"\\]|\\.)*)"', _I)
_AS_ADMIN = re.compile(r"with\s+administrator\s+privileges", _I)
_AS_SYSTEM = re.compile(r'tell\s+application\s+"System Events"[^\n]*\b(?:shut\s+down|restart)\b', _I)


def _spliced(command: str) -> str:
    """POSIX shell 分词前去掉未加引号的「反斜杠+换行」：`rm \\<换行>-rf x` 实际跑的是 `rm -rf x`。"""
    return command.replace("\\\n", "")


def _shell_hits(s: str) -> list[str]:
    s = _spliced(s)
    return [k for k, *_r, pats in _CLASSES if any(p.search(s) for p in pats)]


def hits(command: str, lang: str = "shell") -> list[str]:
    """命中的类（键，按清单顺序、不重复）。lang = shell（含 PowerShell）/ applescript。"""
    text = command or ""
    if lang != "applescript":
        return _shell_hits(text)
    found = set(_shell_hits("\n".join(m.group(1).replace('\\"', '"') for m in _AS_SHELL.finditer(text))))
    if _AS_SHELL.search(text) and _AS_ADMIN.search(text):
        found.add("sudo")
    if _AS_SYSTEM.search(text):
        found.add("system")
    return [k for k in KEYS if k in found]


def label(key: str, lang: str = "zh") -> str:
    c = _BY_KEY.get(key)
    return (c[2] if lang == "en" else c[1]) if c else key


def reason(key: str, lang: str = "zh") -> str:
    c = _BY_KEY.get(key)
    return (c[4] if lang == "en" else c[3]) if c else ""


def warnings(command: str, lang: str = "zh", kind: str = "shell") -> list[str]:
    return [label(k, lang) for k in hits(command, kind)]


def of_call(name: str, args: dict, lang: str = "zh") -> list[str]:
    """工具调用（显示名 + 参数）的预警：只看 exec.run 的命令（shell 和 AppleScript 里的 do shell script）。"""
    if name != "exec.run":
        return []
    return warnings(str(args.get("command") or ""), lang, args.get("lang") or "shell")
