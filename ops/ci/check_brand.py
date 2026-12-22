#!/usr/bin/env python3
"""品牌名门禁（唯一一份）：仓库里不许出现旧品牌名的任何写法，白名单与「只减不增」基线除外。

旧实现是 ops/ci/check_brand.sh（rg + awk），有五种绕过并且没接线：二进制命中被 awk 当
"binary file matches" 丢掉、只查内容不查文件名、rg 不在 PATH 时计数 0 静默 exit 0、
xargs 不插 -- 时以 - 开头的文件整批漏检、只认三种 ASCII 大小写。这里换成纯标准库的
fail-closed 实现：git 异常、I/O 异常、配置缺失或腐化一律非 0，不依赖任何外部命令。

扫描面
  * 默认扫工作区的已跟踪文件（git ls-files 全量）的内容 + 路径名；--all / --untracked=report
    额外扫未跟踪且未 ignore 的文件（只报告，--untracked=fail 才让它们算失败，给 CI 用）。
  * --rev <sha> 扫「被推的那棵树」：git ls-tree -r -l 列对象、git cat-file --batch 读内容，
    与工作区无关。pre-push 用它，否则「commit 里带旧名、工作区改干净」就能推上去（门禁查的
    不是被推的东西）。--rev 与 --tracked / --all 互斥。
  * 子模块（ls-tree 里的 commit 类型 / 工作区的 gitlink）递归 git -C <path> ls-files 扫内容；
    扫不了就 fail-closed 并点名，跳过的条数进报告，不静默放过。
判定
  * 文本：UTF-8 解码，失败退化 latin-1。正则同时覆盖大小写、全角、西里尔/希腊同形字、
    以及字母之间插分隔符的写法（P u s e / p-u-s-e / p_u_s_e）。另外对百分号编码、
    HTML 实体、\\uXXXX / \\xNN 转义、base64 各解一层再看（base64 先算「旧名落在任意字节对齐上
    必然出现的 4 字符片段」，只对含片段的候选解码，免得对着几十万个候选白解）。
  * 数字编码档：0x50555345（0x5055_5345 这种带下划线的写法也认）、小端 0x45535550、
    以及十进制码点 112 117 115 101 / 80 85 83 69（逗号、空格、+、_ 分隔）。旧名以整数常量
    待在逻辑里（eventSourceUserData / 魔数 / 字节表），文本档永远看不见。
  * 编码上限：解码候选 / base64 候选各有上限，触顶就不再往下看 —— 这时记一条 problem 并让
    rc=1（输出里写「截断」）。静默 break 等于「后面的编码写法没查」，是白给的绕过。
  * 边界安全：命中两侧不许紧贴字母或数字（下划线算分隔符）。所以 cpuset、
    setAppUserModelId、ITSAppUsesNonExemptEncryption 不算命中（英文单词子串），
    而 PUSE_HOME、.puse-official、ops/puse_map.md 算命中。实测当前仓库这类
    "被更长单词包住"的行只有 3 行（windows/src/main.ts 的 setAppUserModelId、
    ios/project.yml 与 docs/design/ios-release.md 的 ITSAppUsesNonExemptEncryption），
    它们不是品牌残留，所以整类不判红；这类命中仍会在嵌入统计里列出来，藏不住。
  * 二进制（含 NUL 字节，PNG/PDF/字体/UTF-16 等都落这里）：单独一档，按
    ops/ci/brand_binary_baseline.json 的基线「只减不增」。UTF-16LE/BE 编码的旧名也查。
  * 别名（ops/ci/brand_aliases.json，例如昵称候选表里的「小噗」）：按同一份基线
    的 alias 段「只减不增」。
白名单
  * ops/ci/brand_whitelist.json：每条精确路径 + reason，目录必须写成 dir/**。
    结构性校验：缺 reason、目录没写 /**、路径既不在 git 里也不在磁盘上、条目重复、
    含 .. 或绝对路径 —— 都算失败（白名单只许随文件一起改，不许腐化）。
  * 不变量（脚本级，不是只靠 pytest）：
      - 条目总数 ≤ MAX_WHITELIST_ENTRIES，超了打印明细；
      - 目录条目覆盖的已跟踪文件数 ≤ MAX_DIR_COVERAGE，超了打印覆盖清单（整棵树洗白就是从这里开始的）；
        只有 VENDORED_DIRS 里写死的「整棵树都是外来/历史快照」的目录不受这条限制；
      - 一等公民目录（core/ relay/ web/ android/ macos/ windows/ proto/ ops/ci/）里不许有 dir/**
        条目，只许精确文件。
退出码
  0 干净；1 有白名单外命中 / 基线变大 / 白名单腐化 / 编码截断 / 子模块扫不了 / 锚点缺失；2 git、I/O、配置读不了。

用法
  python3 ops/ci/check_brand.py                  # 全量检查（默认 --tracked）
  python3 ops/ci/check_brand.py --rev <sha>      # 扫被推的提交树（pre-push 用；与 --tracked/--all 互斥）
  python3 ops/ci/check_brand.py --all            # 含未跟踪，仅报告，不失败（= --untracked=report）
  python3 ops/ci/check_brand.py --untracked=fail # 含未跟踪，未跟踪命中算失败（CI 用）
  python3 ops/ci/check_brand.py --list           # 列出白名单外命中（有命中仍退出 1）
  python3 ops/ci/check_brand.py --count          # 只打印统计
  python3 ops/ci/check_brand.py --binary-report  # 二进制/别名基线逐文件对账
  python3 ops/ci/check_brand.py --list-whitelist # 白名单机读输出（测试断言用）
  python3 ops/ci/check_brand.py --update         # 收紧基线（只许变少；变大则拒绝退出 1）
"""

from __future__ import annotations

import argparse
import base64
import binascii
import html
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

EXIT_CLEAN = 0
EXIT_HITS = 1
EXIT_ERROR = 2

CI_DIR = Path(__file__).resolve().parent
WHITELIST_NAME = "brand_whitelist.json"
ALIASES_NAME = "brand_aliases.json"
BASELINE_NAME = "brand_binary_baseline.json"

# 字母之间允许插的分隔符：空格、制表、点、下划线、连字符、中点、零宽与 BOM。
# 不含换行：跨行拼出来的 "p\nu\ns\ne" 在正常文本里不是品牌写法，放进来只会误报。
_SEP_CHARS = " \t\u3000._-·・‑–—\u00ad\u200b\u200c\u200d\u200e\u200f\u2060\ufeff"
_SEP = "[" + re.escape(_SEP_CHARS) + "]"
# 每个字母的写法：ASCII 大小写 + 西里尔/希腊同形字（р Р ρ Ρ）+ 全角（ｐ Ｐ）。
RE_BRAND = re.compile(
    f"[pPрРρΡｐＰ](?:{_SEP}{{0,2}})[uUуУυΥｕＵ](?:{_SEP}{{0,2}})[sSѕЅｓＳ](?:{_SEP}{{0,2}})[eEеЕёЁεΕｅＥ]"
)

RE_ENCODED = re.compile(
    r"%[0-9a-fA-F]{2}|&#\d{1,7};|&#[xX][0-9a-fA-F]{1,6};|\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}"
)
RE_B64 = re.compile(rb"[A-Za-z0-9+/]{8,120}={0,2}")

MAX_ENCODED_WINDOWS = 20_000
MAX_B64_CANDIDATES = 20_000
# 超过这个大小的二进制不解码、不跑正则（几 MB 的压缩流里跑文本正则没意义），
# 但仍按「只减不增」的基线规则计数，并进报告（report.large_blobs），不静默跳过。
BIG_BINARY_BYTES = 4 * 1024 * 1024

# 白名单不变量（脚本级）：条目总数、目录条目覆盖多少个已跟踪文件、哪些目录是一等公民不许整棵洗白。
MAX_WHITELIST_ENTRIES = 20
MAX_DIR_COVERAGE = 50
FIRST_CLASS_DIRS = ("core", "relay", "web", "android", "macos", "windows", "proto", "ops/ci")
# 整棵树都是外来源码或历史快照的目录：覆盖率天然超过 MAX_DIR_COVERAGE，上限对它们没有意义。
# 只许这两条；新增一律要在这里加，加之前先问「这棵子树里会不会长出本项目的代码」。
VENDORED_DIRS = ("third_party", ".kiro")

_BRAND_LETTERS = "puse"
VARIANTS = {
    "".join(ch.upper() if mask >> i & 1 else ch for i, ch in enumerate(_BRAND_LETTERS))
    for mask in range(16)
}


def _numeric_patterns() -> list[tuple[re.Pattern[str], str]]:
    """旧名的数字写法：整数常量（0x…）与十进制码点。都从 _BRAND_LETTERS 派生，不另抄一份旧名。

    0x50555345 是 "PUSE" 的大端读法，0x45535550 是小端（C 里 memcmp / SetConsoleTitle 那类写法）；
    Swift/Go 允许 0x5055_5345 这种下划线分组，所以字节之间容许一个分隔符。
    十进制 112 117 115 101 是 'p''u''s''e' 的码点，常见于 [112,117,115,101] 这种字节表。
    """
    upper, lower = _BRAND_LETTERS.upper().encode("ascii"), _BRAND_LETTERS.encode("ascii")

    def hex_form(raw: bytes) -> str:
        pairs = [f"{b:02X}" for b in raw]
        return "[ _]?".join(pairs)

    hex_alt = "|".join([hex_form(upper), hex_form(upper[::-1]), hex_form(lower), hex_form(lower[::-1])])
    dec_alt = "|".join(
        r"[\s,_+-]{1,2}".join(str(b) for b in form) for form in (upper, lower)
    )
    return [
        # 后面不许再接十六进制数字，否则 0x5055534 5A 这种更长的常量会被误当成命中
        (re.compile(r"0[xX](?:" + hex_alt + r")(?![0-9A-Fa-f])", re.I), "hex"),
        (re.compile(r"(?<![0-9])(?:" + dec_alt + r")(?![0-9])"), "decimal"),
    ]


NUMERIC_PATTERNS = _numeric_patterns()


def _b64_seeds() -> list[bytes]:
    """base64 里的必要条件：旧名落在任意一种对齐上时，base64 串里必然有这些 4 字符片段。

    做法：把旧名的每种大小写写法放在 3 个字节对齐位置上，周围字节分别填两种不同值，
    逐字符比较两次编码——相同的字符只由旧名决定，就是种子。解 base64 之前先查种子，
    避免对着几十万个 base64 候选白解。
    """
    seeds: set[bytes] = set()
    for variant in VARIANTS:
        for offset in range(3):
            length = offset + len(variant)
            length += (-length) % 3
            a = bytearray(b"\x41" * length)
            b = bytearray(b"\x5a" * length)
            a[offset : offset + len(variant)] = variant.encode("ascii")
            b[offset : offset + len(variant)] = variant.encode("ascii")
            enc_a = base64.b64encode(bytes(a))
            enc_b = base64.b64encode(bytes(b))
            run = bytearray()
            for char_a, char_b in zip(enc_a, enc_b):
                if char_a == char_b:
                    run.append(char_a)
                    continue
                if len(run) >= 4:
                    seeds.add(bytes(run[:4]))
                run = bytearray()
            if len(run) >= 4:
                seeds.add(bytes(run[:4]))
    return sorted(seeds)


RE_B64_SEED = re.compile(b"|".join(re.escape(seed) for seed in _b64_seeds()))

# 改名后必须还在的关键标识符：文件被 git 跟踪就逐条核对，文件不存在就跳过该条
# （文件本身的存在性归别的检查管，不归本包）。
ANCHORS = (
    ("profiles/official-cn.toml", "app.familiar.mac"),
    ("profiles/official-cn.toml", "familiar-official"),
    ("profiles/open.toml", "familiar"),
    ("scripts/lib/release_assets.txt", "Familiar-zh-<tag>.app.zip"),
    ("core/src/pam/data/config_table.json", "FAMILIAR_PROFILE"),
    ("site/wrangler.jsonc", '"name": "familiar-site"'),
)


class GateError(Exception):
    """git / I/O / 配置类异常：一律退出 2（fail-closed，不许静默通过）。"""


@dataclass
class Hit:
    path: str
    offset: int
    kind: str  # plain / encoded / base64 / numeric / alias / path
    # 行号与摘要在这里就算好：--rev 模式读的是提交里的 blob，事后按工作区路径回读会对不上（甚至不存在）。
    line: int = 0
    snippet: str = ""


@dataclass
class Report:
    hits: list[Hit] = field(default_factory=list)
    aliases: list[Hit] = field(default_factory=list)
    embedded: list[Hit] = field(default_factory=list)
    binary: dict[str, int] = field(default_factory=dict)
    scanned: int = 0
    skipped_whitelisted: int = 0
    binary_files: int = 0
    problems: list[str] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)
    elapsed: float = 0.0
    # 跳过 / 截断 / 超阈值都要进报告：静默跳过是绕过，静默截断也是绕过。
    skipped: list[str] = field(default_factory=list)
    truncated: list[str] = field(default_factory=list)
    large_blobs: list[str] = field(default_factory=list)
    untracked_hits: int = 0


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["LC_ALL"] = "C"
    return env


def git(args: list[str], cwd: Path) -> bytes:
    try:
        proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, env=_git_env())
    except OSError as exc:  # git 不存在 / 不可执行
        raise GateError(f"调不起 git（{exc}）：门禁不跳过，按失败处理") from exc
    if proc.returncode != 0:
        raise GateError(f"git {' '.join(args)} 退出码 {proc.returncode}：{proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout


def repo_root() -> Path:
    out = git(["rev-parse", "--show-toplevel"], cwd=CI_DIR)
    root = out.decode("utf-8", "surrogateescape").strip()
    if not root:
        raise GateError("git rev-parse --show-toplevel 没给出仓库根")
    return Path(root)


def tracked_files(root: Path) -> list[str]:
    raw = git(["ls-files", "-z"], cwd=root)
    return [p.decode("utf-8", "surrogateescape") for p in raw.split(b"\0") if p]


def tracked_modes(root: Path) -> dict[str, str]:
    """路径 → git 模式。160000 是 gitlink（子模块）：它在工作区里是目录、没有文件内容，
    但「没有内容」不等于「不用查」——内容要递归进去（scan_submodule）。"""
    raw = git(["ls-files", "-s", "-z"], cwd=root)
    modes: dict[str, str] = {}
    for record in raw.split(b"\0"):
        if not record:
            continue
        meta, _, name = record.partition(b"\t")
        fields = meta.split()
        if len(fields) < 3 or not name:
            raise GateError(f"git ls-files -s 的输出不可解析：{record[:120]!r}")
        modes[name.decode("utf-8", "surrogateescape")] = fields[0].decode("ascii", "replace")
    return modes


def scannable_files(root: Path) -> tuple[list[str], list[str]]:
    """返回 (已跟踪, 未跟踪但未 ignore)。--all 的扫描面是两者之和。"""
    raw = git(["ls-files", "-z", "--others", "--exclude-standard"], cwd=root)
    untracked = [p.decode("utf-8", "surrogateescape") for p in raw.split(b"\0") if p]
    modes = tracked_modes(root)
    return sorted(modes), [p for p in untracked if p not in modes]


# ---------------------------------------------------------------- 扫描面


class Source:
    """扫描面抽象：工作区（git ls-files）或被推的提交树（git ls-tree -r）。

    两种面必须给出同一套东西——路径清单、可读内容、哪些是子模块——否则「查工作区」和
    「查被推的提交」又会分叉，pre-push 就退化成「查的不是你推的东西」。
    """

    label = ""

    def paths(self) -> list[str]:
        raise NotImplementedError

    def tracked_paths(self) -> set[str]:
        raise NotImplementedError

    def is_untracked(self, rel: str) -> bool:
        return False

    def read(self, rel: str) -> bytes | None:
        """返回文件内容；None = 没有文件内容的条目（子模块 gitlink / commit 类型）。"""
        raise NotImplementedError

    def close(self) -> None:
        return None


class WorkTreeSource(Source):
    def __init__(self, root: Path, include_untracked: bool):
        self.root = root
        self.include_untracked = include_untracked
        self._modes = tracked_modes(root)
        self._tracked, self._untracked = scannable_files(root)
        self._tracked_set = set(self._tracked)
        self.label = "工作区已跟踪" + (" + 未跟踪" if include_untracked else "")

    def paths(self) -> list[str]:
        return self._tracked + (self._untracked if self.include_untracked else [])

    def tracked_paths(self) -> set[str]:
        return set(self._tracked_set)

    def is_untracked(self, rel: str) -> bool:
        return rel not in self._tracked_set

    def read(self, rel: str) -> bytes | None:
        target = self.root / rel
        # gitlink（160000）或工作区里的目录 = 子模块：没有文件内容，内容要递归进去扫。
        # 先看 git 模式、再看 is_dir：子模块没检出时目录根本不存在，光看 is_dir 会掉进
        # 「已跟踪文件不在了」的 I/O 错误里，就分不清「子模块没 init」和「文件被删了」。
        if self._modes.get(rel) == "160000" or target.is_dir():
            return None
        try:
            return target.read_bytes()
        except FileNotFoundError as exc:
            raise GateError(f"已跟踪文件在读的时候不在了：{rel}（{exc}）") from exc
        except OSError as exc:
            raise GateError(f"读不了 {rel}：{exc}") from exc


class RevBlobReader:
    """git cat-file --batch：整棵树只起一个进程，否则 9000 个文件就是 9000 次 fork。"""

    def __init__(self, root: Path, rev: str):
        self.rev = rev
        try:
            self.proc = subprocess.Popen(
                ["git", "cat-file", "--batch"],
                cwd=str(root),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_git_env(),
            )
        except OSError as exc:
            raise GateError(f"调不起 git cat-file（{exc}）：门禁不跳过，按失败处理") from exc

    def read(self, rel: str) -> bytes:
        spec = f"{self.rev}:{rel}"
        if self.proc.stdin is None or self.proc.stdout is None:
            raise GateError("git cat-file --batch 的管道不可用")
        try:
            self.proc.stdin.write(spec.encode("utf-8", "surrogateescape") + b"\n")
            self.proc.stdin.flush()
            header = self.proc.stdout.readline()
        except OSError as exc:
            raise GateError(f"git cat-file 读 {spec} 失败（{exc}）") from exc
        fields = header.split()
        if len(fields) < 3 or fields[2] == b"missing":
            raise GateError(f"git cat-file 读不到 {spec}：{header.decode('utf-8', 'replace').strip()}")
        try:
            size = int(fields[2])
        except ValueError as exc:
            raise GateError(f"git cat-file 对 {spec} 给出的长度不可解析：{header.decode('utf-8', 'replace').strip()}") from exc
        data = self.proc.stdout.read(size)
        self.proc.stdout.read(1)  # 内容后面那个换行
        if len(data) != size:
            raise GateError(f"git cat-file 读 {spec} 只拿到 {len(data)}/{size} 字节")
        return data

    def close(self) -> None:
        if self.proc.stdin is not None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


class RevSource(Source):
    """被推的那棵树：git ls-tree -r -l <sha> 列对象，git cat-file --batch 读内容。

    路径名照样扫（对象路径与工作区路径同一套判据），commit 类型（子模块）没有 blob，走递归。
    """

    def __init__(self, root: Path, rev: str):
        if rev.startswith("-"):
            raise GateError(f"--rev 的值 {rev!r} 看着像选项，拒绝执行")
        self.root = root
        self.rev = rev
        raw = git(["ls-tree", "-r", "-l", "-z", rev], cwd=root)
        self._types: dict[str, str] = {}
        self._paths: list[str] = []
        for record in raw.split(b"\0"):
            if not record:
                continue
            meta, _, name = record.partition(b"\t")
            fields = meta.split()
            if len(fields) < 3 or not name:
                raise GateError(f"git ls-tree 的输出不可解析：{record[:120]!r}")
            path = name.decode("utf-8", "surrogateescape")
            self._types[path] = fields[1].decode("ascii", "replace")
            self._paths.append(path)
        self._reader = RevBlobReader(root, rev)
        self.label = f"提交 {rev} 的树（{len(self._paths)} 个对象）"

    def paths(self) -> list[str]:
        return list(self._paths)

    def tracked_paths(self) -> set[str]:
        return {p for p, kind in self._types.items() if kind == "blob"}

    def read(self, rel: str) -> bytes | None:
        if self._types.get(rel) != "blob":
            return None  # commit（子模块）/ tree
        return self._reader.read(rel)

    def close(self) -> None:
        self._reader.close()



def load_json(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise GateError(f"读不到 {path}：{exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GateError(f"{path} 不是合法 JSON（第 {exc.lineno} 行）：{exc.msg}") from exc
    if not isinstance(data, dict):
        raise GateError(f"{path} 顶层必须是对象")
    return data


# ---------------------------------------------------------------- 白名单


@dataclass
class Whitelist:
    exact: dict[str, str] = field(default_factory=dict)
    dirs: dict[str, str] = field(default_factory=dict)

    def reason_for(self, path: str) -> str | None:
        if path in self.exact:
            return self.exact[path]
        for prefix, reason in self.dirs.items():
            if path.startswith(prefix):
                return reason
        return None


def load_whitelist(root: Path) -> tuple[Whitelist, list[str]]:
    path = CI_DIR / WHITELIST_NAME
    data = load_json(path)
    entries = data.get("whitelist")
    if not isinstance(entries, list):
        raise GateError(f"{WHITELIST_NAME} 缺 whitelist 数组")
    wl = Whitelist()
    problems: list[str] = []
    for idx, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            problems.append(f"第 {idx} 条不是对象")
            continue
        raw_path = entry.get("path")
        reason = entry.get("reason")
        if not isinstance(raw_path, str) or not raw_path.strip():
            problems.append(f"第 {idx} 条缺 path")
            continue
        if not isinstance(reason, str) or len(reason.strip()) < 4:
            problems.append(f"{raw_path}：缺 reason（白名单条目必须说明为什么是历史/第三方）")
        if raw_path.startswith("/") or ".." in raw_path.split("/"):
            problems.append(f"{raw_path}：只许写仓库内相对路径")
        if raw_path.endswith("/**"):
            prefix = raw_path[:-2]
            if not prefix.endswith("/"):
                problems.append(f"{raw_path}：目录条目要写成 dir/**")
                continue
            if prefix in wl.dirs:
                problems.append(f"{raw_path}：条目重复")
            wl.dirs[prefix] = reason or ""
            continue
        target = root / raw_path
        if target.is_dir():
            problems.append(f"{raw_path}：目录必须写成 {raw_path}/**（目录前缀会把整棵子树的未来文件都洗白）")
            continue
        if raw_path in wl.exact:
            problems.append(f"{raw_path}：条目重复")
        wl.exact[raw_path] = reason or ""
    return wl, problems


def whitelist_stale_entries(root: Path, wl: Whitelist, tracked: set[str], *, disk: bool = True) -> list[str]:
    """白名单指向的文件/目录没了（被删或改名）→ 条目必须同时删掉，否则门禁在替幽灵放行。

    disk=False（--rev 模式）时只认提交树里的路径：工作区里有、提交里没有的文件不算「还在」。
    """
    problems: list[str] = []
    for raw_path in wl.exact:
        if raw_path in tracked or (disk and (root / raw_path).exists()):
            continue
        problems.append(f"{raw_path}：白名单条目指向的路径既不在 git 里也不在磁盘上（文件被删/改名了就把条目一起删掉）")
    for prefix in wl.dirs:
        if (disk and (root / prefix).exists()) or any(p.startswith(prefix) for p in tracked):
            continue
        problems.append(f"{prefix}**：白名单目录不存在")
    return problems


def whitelist_invariants(wl: Whitelist, tracked: set[str]) -> list[str]:
    """白名单的硬不变量：条目总数、目录条目覆盖多少、哪些目录是一等公民。

    这些只能放在脚本里，pytest 断言管不住「别人 Clone 下来直接跑门禁」：
    白名单腐化一次（多加一条 dir/**）就等于整棵子树永久放行。
    """
    problems: list[str] = []
    total = len(wl.exact) + len(wl.dirs)
    if total > MAX_WHITELIST_ENTRIES:
        entries = sorted([*wl.exact, *[f"{p}**" for p in wl.dirs]])
        problems.append(
            f"白名单共 {total} 条，超过上限 {MAX_WHITELIST_ENTRIES}（豁免只许变少）：\n  " + "\n  ".join(entries)
        )
    for prefix in sorted(wl.dirs):
        bare = prefix.rstrip("/")
        covered = sorted(p for p in tracked if p.startswith(prefix))
        first = [d for d in FIRST_CLASS_DIRS if bare == d or bare.startswith(d + "/")]
        if first:
            detail = f"（现在会洗白 {len(covered)} 个已跟踪文件：{', '.join(covered[:5])}{' …' if len(covered) > 5 else ''}）" if covered else ""
            problems.append(
                f"{prefix}**：{first[0]}/ 是一等公民目录，里面只许写精确文件条目，不许用 dir/** 把整棵子树洗白{detail}"
            )
            continue
        if bare in VENDORED_DIRS:
            continue
        if len(covered) > MAX_DIR_COVERAGE:
            problems.append(
                f"{prefix}** 覆盖 {len(covered)} 个已跟踪文件，超过上限 {MAX_DIR_COVERAGE}"
                f"（目录条目会把未来文件一起洗白；只许改精确文件）：\n  " + "\n  ".join(covered)
            )
    return problems



# ---------------------------------------------------------------- 归一化 / 判定


def is_word_char(ch: str) -> bool:
    return bool(ch) and (ch.isalnum())


def boundary_ok(text: str, start: int, end: int) -> bool:
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    return not is_word_char(before) and not is_word_char(after)


def decode_layers(text: str) -> str:
    """百分号 / HTML 实体 / \\uXXXX / \\xNN 各解一层（%25 再解一层，覆盖双重编码）。"""
    out = text
    if "%" in out:
        out = unquote(out)
        if "%25" in text:
            out = unquote(out)
    if "&" in out:
        out = html.unescape(out)
    if "\\u" in out:
        out = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), out)
    if "\\x" in out:
        out = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), out)
    return out


_BRAND_CHARS = set("pusePUSE") | set("рРρРуУυΥѕЅеЕёЁεΕ") | {"%", "&", "\\"} | set(_SEP_CHARS)


def _candidate_char(raw: str) -> str | None:
    """把 %70 / &#112; / &#x70; / \\u0070 / \\x70 解成单个字符；解不出返回 None。"""
    try:
        if raw.startswith("%"):
            return chr(int(raw[1:], 16))
        if raw[:3].lower() == "&#x":
            return chr(int(raw[3:-1], 16))
        if raw.startswith("&#"):
            return chr(int(raw[2:-1]))
        if raw.startswith("\\u"):
            return chr(int(raw[2:], 16))
        if raw.startswith("\\x"):
            return chr(int(raw[2:], 16))
    except (ValueError, OverflowError):
        return None
    return None


def scan_text(text: str) -> tuple[list[Hit], list[Hit], list[str]]:
    """返回 (命中, 被更长单词包住的嵌入命中, 截断说明)。嵌入命中不判红，但列出来。

    触到解码窗口上限时不再往下看：这时「后面还有没有」是未知的，所以必须返回截断说明，
    由调用方记 problem 并让 rc=1。静默 break 等于白送一条绕过。
    """
    hits: list[Hit] = []
    embedded: list[Hit] = []
    truncated: list[str] = []
    seen: set[int] = set()

    pos = 0
    while True:
        match = RE_BRAND.search(text, pos)
        if match is None:
            break
        if boundary_ok(text, match.start(), match.end()):
            if match.start() not in seen:
                seen.add(match.start())
                hits.append(Hit("", match.start(), "plain"))
        else:
            embedded.append(Hit("", match.start(), "embedded"))
        pos = match.start() + 1

    windows = 0
    for cand in RE_ENCODED.finditer(text):
        if windows >= MAX_ENCODED_WINDOWS:
            truncated.append(f"编码候选超过 {MAX_ENCODED_WINDOWS} 个上限（截断）：百分号/实体/\\u/\\x 写法只验了前面一部分")
            break
        decoded_char = _candidate_char(cand.group(0))
        # 只展开可能有用的候选：品牌字母、字母间的分隔符（%20 / %2D）、百分号/实体前缀、
        # 以及非 ASCII（%D1%80 这种 UTF-8 同形字）。其余候选跳过，文件再大也不会白解。
        if decoded_char is not None and ord(decoded_char) < 128 and decoded_char not in _BRAND_CHARS:
            continue
        windows += 1
        window = text[max(0, cand.start() - 24) : cand.end() + 48]
        decoded = decode_layers(window)
        if decoded == window:
            continue
        inner = RE_BRAND.search(decoded)
        if inner is not None and boundary_ok(decoded, inner.start(), inner.end()):
            if cand.start() not in seen:
                seen.add(cand.start())
                hits.append(Hit("", cand.start(), "encoded"))
    return hits, embedded, truncated


def scan_numeric(text: str) -> list[Hit]:
    """数字编码档：0x50555345 / 0x5055_5345 / 0x45535550 / 112 117 115 101。

    旧名以整数常量待在逻辑里（eventSourceUserData 标记、魔数、字节表），文本档看不见；
    这一档就是补它。0x… 与十进制都从 _BRAND_LETTERS 派生，检查器里没有第二份旧名。
    """
    hits: list[Hit] = []
    for pattern, kind in NUMERIC_PATTERNS:
        for match in pattern.finditer(text):
            hits.append(Hit("", match.start(), kind))
    return hits


def scan_base64(data: bytes) -> tuple[list[Hit], list[str]]:
    """返回 (命中, 截断说明)。候选超过上限时同样必须让门禁红，不能静默 break。"""
    if RE_B64_SEED.search(data) is None:
        return [], []
    hits: list[Hit] = []
    truncated: list[str] = []
    for index, cand in enumerate(RE_B64.finditer(data)):
        if index >= MAX_B64_CANDIDATES:
            truncated.append(f"base64 候选超过 {MAX_B64_CANDIDATES} 个上限（截断）：后面的 base64 段没解")
            break
        chunk = cand.group(0)
        if RE_B64_SEED.search(chunk) is None:
            continue
        chunk = chunk.rstrip(b"=")
        if len(chunk) % 4 == 1:
            continue
        try:
            decoded = base64.b64decode(chunk + b"=" * (-len(chunk) % 4), validate=False)
        except (binascii.Error, ValueError):
            continue
        if b"puse" not in decoded.lower():
            continue
        lowered = decoded.lower()
        pos = lowered.find(b"puse")
        left = lowered[pos - 1 : pos]
        right = lowered[pos + 4 : pos + 5]
        if (left and left.decode("latin-1").isalnum()) or (right and right.decode("latin-1").isalnum()):
            continue
        hits.append(Hit("", cand.start(), "base64"))
    return hits, truncated


def count_binary(data: bytes) -> int:
    """ASCII 大小写 + UTF-16LE/BE 三种字节形态各数一遍（bytes.count 是 memchr，比正则快两个数量级）。"""
    lowered = data.lower()
    return (
        lowered.count(b"puse")
        + lowered.count(b"p\x00u\x00s\x00e\x00")
        + lowered.count(b"\x00p\x00u\x00s\x00e")
    )


def line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def snippet(text: str, offset: int, width: int = 40) -> str:
    start = max(0, offset - width)
    raw = text[start : offset + width]
    return " ".join(raw.split())


# ---------------------------------------------------------------- 扫描


def scan(root: Path, source: Source, aliases: list[str], whitelist: Whitelist, report: Report) -> None:
    for rel in source.paths():
        if whitelist.reason_for(rel) is not None:
            report.skipped_whitelisted += 1
            continue
        # 路径名先扫：目录、子模块、读不出内容的条目，名字仍然要查。原来这一步在
        # `except IsADirectoryError: continue` 之后，子模块和目录符号链接的名字整类免检。
        report.hits.extend(_scan_path(rel))

        data = source.read(rel)
        if data is None:  # 子模块：没有 blob，内容要递归进去
            scan_submodule(root, rel, aliases, report)
            continue
        report.scanned += 1
        scan_blob(rel, data, aliases, report)


def scan_submodule(root: Path, rel: str, aliases: list[str], report: Report) -> None:
    """子模块的内容默认完全免检（工作区里它就是个目录）。这里递归 `git -C <path> ls-files`。

    扫不了（子模块没 init、不是 git 仓库、git 出错）→ 记 problem 并点名：门禁宁可真红，
    不许因为「读不出来」就当成干净。
    """
    path = root / rel
    try:
        raw = git(["ls-files", "-z"], cwd=path)
    except GateError as exc:
        report.skipped.append(rel)
        report.problems.append(f"子模块 {rel}：内容扫不了（{exc}）—— 门禁不跳过，按失败处理（git submodule update --init）")
        return
    inner = [p.decode("utf-8", "surrogateescape") for p in raw.split(b"\0") if p]
    if not inner:
        report.skipped.append(rel)
        report.problems.append(f"子模块 {rel}：git ls-files 是空的，内容等于没查 —— 先 git submodule update --init")
        return
    report.skipped.append(f"{rel}（递归 {len(inner)} 个文件）")
    for name in inner:
        display = f"{rel}/{name}"
        report.hits.extend(_scan_path(display))
        try:
            data = (path / name).read_bytes()
        except OSError as exc:
            raise GateError(f"子模块里的文件读不了：{display}（{exc}）") from exc
        report.scanned += 1
        scan_blob(display, data, aliases, report)


def scan_blob(rel: str, data: bytes, aliases: list[str], report: Report) -> None:
    """一个 blob 的判定：二进制走基线计数，文本走文本档 + 编码档 + 数字编码档 + 别名。"""
    if b"\0" in data:
        report.binary_files += 1
        count = count_binary(data)
        if len(data) > BIG_BINARY_BYTES:
            # 超阈值的大二进制：不解码、不跑正则，但字节命中照样进「只减不增」的基线，并列进报告。
            report.large_blobs.append(rel)
        if count:
            report.binary[rel] = count
        return

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1")

    hits, embedded, truncated = scan_text(text)
    # 编码/base64/数字编码的命中按「行 + 类型」去重：相邻候选窗口会解出同一处写法。
    seen_kinds = set()
    for hit in [*hits, *scan_numeric(text)]:
        if hit.kind in ("encoded", "base64", "hex", "decimal"):
            key = (line_of(text, hit.offset), hit.kind)
            if key in seen_kinds:
                continue
            seen_kinds.add(key)
        hit.path = rel
        hit.line = line_of(text, hit.offset)
        hit.snippet = snippet(text, hit.offset)
        report.hits.append(hit)
    for hit in embedded:
        hit.path = rel
        hit.line = line_of(text, hit.offset)
        hit.snippet = snippet(text, hit.offset)
        report.embedded.append(hit)

    b64_hits, b64_truncated = scan_base64(data)
    for hit in b64_hits:
        hit.path = rel
        hit.line = line_of(text, hit.offset)
        hit.snippet = snippet(text, hit.offset)
        report.hits.append(hit)

    for note in [*truncated, *b64_truncated]:
        report.truncated.append(f"{rel}：{note}")

    for alias in aliases:
        index = text.find(alias)
        while index != -1:
            report.aliases.append(Hit(rel, index, "alias", line_of(text, index), snippet(text, index)))
            index = text.find(alias, index + 1)



def _scan_path(rel: str) -> list[Hit]:
    """路径名单独一档：旧名出现在目录名/文件名里，内容干净也照样命中。"""
    candidates = [rel]
    if "%" in rel:
        candidates.append(unquote(rel))
    for candidate in candidates:
        for match in RE_BRAND.finditer(candidate):
            if boundary_ok(candidate, match.start(), match.end()):
                return [Hit(rel, 0, "path")]
    return []


# ---------------------------------------------------------------- 基线


def load_baseline(root: Path) -> dict[str, dict[str, int]]:
    data = load_json(CI_DIR / BASELINE_NAME)
    out: dict[str, dict[str, int]] = {"binary": {}, "alias": {}}
    for section in ("binary", "alias"):
        raw = data.get(section) or {}
        if not isinstance(raw, dict):
            raise GateError(f"{BASELINE_NAME} 的 {section} 段必须是 {{路径: 次数}}")
        for key, value in raw.items():
            if not isinstance(key, str) or not isinstance(value, int) or value < 0:
                raise GateError(f"{BASELINE_NAME} 的 {section}.{key} 必须是非负整数")
            if value:
                out[section][key] = value
    return out


def baseline_diff(current: dict[str, int], baseline: dict[str, int]) -> tuple[list[tuple[str, int, int]], list[tuple[str, int, int]]]:
    """返回 (变多/新增, 变少/消失)。"""
    worse: list[tuple[str, int, int]] = []
    better: list[tuple[str, int, int]] = []
    for path in sorted(set(current) | set(baseline)):
        cur, base = current.get(path, 0), baseline.get(path, 0)
        if cur > base:
            worse.append((path, base, cur))
        elif cur < base:
            better.append((path, base, cur))
    return worse, better


def write_baseline(binary: dict[str, int], alias: dict[str, int]) -> None:
    payload = {
        "schema": 1,
        "note": (
            "旧名的「只减不增」基线（二进制字节噪声 + 别名债务）。"
            "binary：含 NUL 的二进制文件里旧名的字节命中次数，绝大多数是 PNG/GIF 压缩流里碰巧对上的字节；"
            "alias：昵称候选表等处的历史昵称出现次数。"
            "规则：出现基线里没有的文件、或次数变多 → 门禁失败；次数变少 → --update 收紧。"
            "不许手工加条目，只许用 --update。"
        ),
        "binary": dict(sorted(binary.items())),
        "alias": dict(sorted(alias.items())),
    }
    (CI_DIR / BASELINE_NAME).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_aliases() -> list[str]:
    data = load_json(CI_DIR / ALIASES_NAME)
    entries = data.get("aliases")
    if not isinstance(entries, list):
        raise GateError(f"{ALIASES_NAME} 缺 aliases 数组")
    aliases: list[str] = []
    for idx, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("text"), str) or not entry["text"].strip():
            raise GateError(f"{ALIASES_NAME} 第 {idx} 条缺 text")
        if not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
            raise GateError(f"{ALIASES_NAME} 第 {idx} 条缺 reason")
        aliases.append(entry["text"].casefold())
    return aliases


# ---------------------------------------------------------------- 输出


def print_hit(hit: Hit, stream=sys.stdout) -> None:
    """行号与摘要扫的时候就记在 Hit 上了：--rev 读的是提交里的 blob，按工作区路径回读会对不上。"""
    if hit.kind == "path":
        print(f"{hit.path}: 路径名命中（{hit.kind}）", file=stream)
        return
    print(f"{hit.path}:{hit.line}: {hit.kind}: {hit.snippet}", file=stream)


def whitelist_summary(wl: Whitelist) -> str:
    entries = sorted([*wl.exact, *[f"{p}**" for p in wl.dirs]])
    return f"白名单 {len(entries)} 条（精确 {len(wl.exact)}，目录 {len(wl.dirs)}）：" + ", ".join(entries)


def alias_report(report: Report, baseline: dict[str, int]) -> tuple[dict[str, int], list[str], list[str]]:
    current: dict[str, int] = {}
    for hit in report.aliases:
        current[hit.path] = current.get(hit.path, 0) + 1
    worse, better = baseline_diff(current, baseline)
    bad = [f"别名命中变多：{p} {b} → {c}" for p, b, c in worse]
    hints = [f"别名命中变少：{p} {b} → {c}（可 --update 收紧）" for p, b, c in better]
    return current, bad, hints


def anchors(source: Source) -> list[str]:
    """锚点（改名后必须还在的标识符）也要按扫描面读：--rev 时读的是提交里的那份内容。"""
    problems: list[str] = []
    tracked = source.tracked_paths()
    for rel, needle in ANCHORS:
        if rel not in tracked:
            continue
        data = source.read(rel)
        if data is None:
            continue
        if needle not in data.decode("utf-8", "replace"):
            problems.append(f"锚点缺失：{rel} 里没有 {needle!r}")
    return problems


# ---------------------------------------------------------------- 主流程


def build_report(root: Path, source: Source) -> tuple[Report, Whitelist]:
    report = Report()
    started = time.monotonic()
    wl, wl_problems = load_whitelist(root)
    report.problems.extend(wl_problems)
    report.problems.extend(whitelist_invariants(wl, source.tracked_paths()))
    aliases = load_aliases()
    baseline = load_baseline(root)

    scan(root, source, aliases, wl, report)

    report.problems.extend(
        whitelist_stale_entries(root, wl, source.tracked_paths(), disk=not isinstance(source, RevSource))
    )

    binary_worse, binary_better = baseline_diff(report.binary, baseline["binary"])
    for path, base, cur in binary_worse:
        report.problems.append(f"二进制里的旧名字节变多：{path} {base} → {cur}（新出现带旧名的二进制，或用基线拦；不许 --update）")
    _, alias_bad, alias_hints = alias_report(report, baseline["alias"])
    report.problems.extend(alias_bad)
    report.hints = [*[f"二进制命中变少：{p} {b} → {c}（可 --update 收紧）" for p, b, c in binary_better], *alias_hints]

    for note in report.truncated:
        report.problems.append(f"{note} —— 截断后没查的部分不算通过（拆小文件，或把编码写法改掉）")
    report.untracked_hits = sum(1 for hit in [*report.hits, *report.aliases] if source.is_untracked(hit.path))

    report.problems.extend(anchors(source))
    report.elapsed = time.monotonic() - started
    return report, wl


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="品牌名门禁：白名单外的旧名写法一律失败。")
    parser.add_argument("--tracked", action="store_true", help="只扫已跟踪文件（默认）")
    parser.add_argument("--rev", metavar="SHA", help="扫被推的提交树（git ls-tree + git cat-file），与 --tracked/--all 互斥")
    parser.add_argument(
        "--untracked",
        choices=("report", "fail"),
        default="report",
        help="配合 --all：未跟踪文件的命中只报告（report，默认）还是算失败（fail，CI 用）",
    )
    parser.add_argument("--all", action="store_true", help="额外扫未跟踪且未 ignore 的文件（默认仅报告）")
    parser.add_argument("--list", action="store_true", help="列出白名单外命中")
    parser.add_argument("--count", action="store_true", help="只打印统计")
    parser.add_argument("--binary-report", action="store_true", help="逐文件对账二进制/别名基线")
    parser.add_argument("--list-whitelist", action="store_true", help="白名单机读输出")
    parser.add_argument("--update", action="store_true", help="收紧基线（只许变少）")
    args = parser.parse_args(argv)

    if args.tracked and args.all:
        print("✗ --tracked 与 --all 互斥", file=sys.stderr)
        return EXIT_ERROR
    if args.rev and (args.tracked or args.all or args.untracked == "fail"):
        print("✗ --rev 只扫提交树，与 --tracked / --all / --untracked=fail 互斥", file=sys.stderr)
        return EXIT_ERROR
    if args.rev and args.update:
        print("✗ --rev 与 --update 互斥：基线只按工作区收紧（提交树里的基线是历史，不能拿它写回工作区）", file=sys.stderr)
        return EXIT_ERROR

    source: Source | None = None
    try:
        root = repo_root()
        if args.list_whitelist:
            wl, problems = load_whitelist(root)
            problems = [*problems, *whitelist_invariants(wl, set(tracked_files(root)))]
            payload = {
                "entries": [{"path": p, "reason": wl.exact[p]} for p in sorted(wl.exact)]
                + [{"path": f"{p}**", "reason": wl.dirs[p]} for p in sorted(wl.dirs)],
                "problems": problems,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
            return EXIT_HITS if problems else EXIT_CLEAN

        include_untracked = args.all
        source = RevSource(root, args.rev) if args.rev else WorkTreeSource(root, include_untracked)
        report, wl = build_report(root, source)
        baseline = load_baseline(root)
        current_alias, _, _ = alias_report(report, baseline["alias"])
        # --all + --untracked=report：未跟踪是本地 WIP（eval/、e2e/），命中只报不判红；
        # --untracked=fail 给 CI 用：那种场合未跟踪文件本来就不该出现。
        hits_fail = (not include_untracked) or args.untracked == "fail"

        if args.update:
            binary_worse, _ = baseline_diff(report.binary, baseline["binary"])
            alias_worse, _ = baseline_diff(current_alias, baseline["alias"])
            if binary_worse or alias_worse:
                print("✗ --update 只在命中变少时才成功；以下位置变多了，先改代码：", file=sys.stderr)
                for path, base, cur in binary_worse:
                    print(f"  binary {path}: {base} → {cur}", file=sys.stderr)
                for path, base, cur in alias_worse:
                    print(f"  alias  {path}: {base} → {cur}", file=sys.stderr)
                return EXIT_HITS
            write_baseline(report.binary, current_alias)
            print(f"基线已收紧：binary {len(report.binary)} 个文件 / {sum(report.binary.values())} 处，alias {len(current_alias)} 个文件 / {sum(current_alias.values())} 处")
            return EXIT_CLEAN

        if args.binary_report:
            print(f"二进制门禁：{report.binary_files} 个含 NUL 的文件，命中 {len(report.binary)} 个（基线 {len(baseline['binary'])} 个）")
            for path in sorted(set(report.binary) | set(baseline["binary"])):
                cur, base = report.binary.get(path, 0), baseline["binary"].get(path, 0)
                mark = "=" if cur == base else ("↑ 变多" if cur > base else "↓ 变少")
                print(f"  {mark:6} {cur:>4}/{base:<4} {path}")
            print(f"别名门禁：命中 {sum(current_alias.values())} 处 / {len(current_alias)} 个文件（基线 {len(baseline['alias'])} 个文件）")
            for path in sorted(set(current_alias) | set(baseline["alias"])):
                cur, base = current_alias.get(path, 0), baseline["alias"].get(path, 0)
                mark = "=" if cur == base else ("↑ 变多" if cur > base else "↓ 变少")
                print(f"  {mark:6} {cur:>4}/{base:<4} {path}")
            return EXIT_CLEAN

        if args.count:
            kinds: dict[str, int] = {}
            for hit in report.hits:
                kinds[hit.kind] = kinds.get(hit.kind, 0) + 1
            print(f"扫描面：{source.label}")
            print(f"扫描 {report.scanned} 个文件（跳过白名单 {report.skipped_whitelisted} 个，二进制 {report.binary_files} 个，跳过条目 {len(report.skipped)} 个），{report.elapsed:.2f}s")
            print(f"白名单外命中：{len(report.hits)} 处" + ("" if not kinds else "（" + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) + "）"))
            print(f"嵌入统计（被更长单词包住，不判红）：{len(report.embedded)} 处 / {len({h.path for h in report.embedded})} 个文件")
            print(f"编码截断：{len(report.truncated)} 个文件（截断即失败）")
            print(f"超阈值大二进制（走基线）：{len(report.large_blobs)} 个")
            print(f"二进制命中：{len(report.binary)} 个文件 / {sum(report.binary.values())} 处（基线 {len(baseline['binary'])} 个文件）")
            print(f"别名命中：{len(current_alias)} 个文件 / {sum(current_alias.values())} 处（基线 {len(baseline['alias'])} 个文件）")
            print(whitelist_summary(wl))
            return EXIT_CLEAN

        if args.list:
            for hit in [*report.hits, *report.aliases]:
                print_hit(hit)
            for problem in report.problems:
                print(f"✗ {problem}", file=sys.stderr)
            return EXIT_HITS if report.hits or report.problems else EXIT_CLEAN

        print(f"扫描面：{source.label}")
        print(f"扫描 {report.scanned} 个文件（跳过白名单 {report.skipped_whitelisted} 个，二进制 {report.binary_files} 个，跳过条目 {len(report.skipped)} 个），{report.elapsed:.2f}s")
        print(whitelist_summary(wl))
        if include_untracked:
            print(f"模式：--all（含未跟踪，未跟踪命中 {'算失败' if hits_fail else '仅报告'}）")
        if report.skipped:
            print(f"· 跳过条目：{'；'.join(report.skipped[:8])}" + (" …" if len(report.skipped) > 8 else ""))
        if report.truncated:
            print(f"· 编码截断：{len(report.truncated)} 个文件（按失败处理）")

        for problem in report.problems:
            print(f"✗ {problem}", file=sys.stderr)
        if report.hits:
            print(f"✗ 白名单外旧名残留 {len(report.hits)} 处：", file=sys.stderr)
            for hit in report.hits[:60]:
                print_hit(hit, stream=sys.stderr)
            if len(report.hits) > 60:
                print(f"  …还有 {len(report.hits) - 60} 处，用 --list 看全部", file=sys.stderr)
        for hint in report.hints:
            print(f"· {hint}")
        if report.embedded:
            files = sorted({h.path for h in report.embedded})
            print(f"· 嵌入统计：{len(report.embedded)} 处被更长单词包住（不判红）：" + ", ".join(files[:8]) + ("" if len(files) <= 8 else f" …共 {len(files)} 个文件"))

        if not hits_fail:
            print(f"--untracked=report：白名单外命中 {len(report.hits)} 处（其中未跟踪 {report.untracked_hits} 处，不产生失败）")
            return EXIT_HITS if report.problems else EXIT_CLEAN

        if report.hits or report.problems:
            print("", file=sys.stderr)
            print("改掉它们；确属历史/第三方的路径加进 ops/ci/brand_whitelist.json（每条要写 reason，目录写成 dir/**）。", file=sys.stderr)
            return EXIT_HITS
        print(f"品牌名检查通过：白名单外 0 处旧名，锚点齐全，二进制基线 {len(report.binary)} 个文件 / {sum(report.binary.values())} 处（只减不增）。")
        return EXIT_CLEAN
    except GateError as exc:
        print(f"✗ 品牌门禁失败（fail-closed）：{exc}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        if source is not None:
            source.close()


if __name__ == "__main__":
    sys.exit(main())
