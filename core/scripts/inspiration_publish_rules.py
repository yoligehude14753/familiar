# 灵感库对外发布（官方站点 ${PAM_SITE_URL}/v1/app/inspiration/ 和安装包自带目录 inspiration-seed）的脱敏规则与扫描规则，只有一处定义：
#   build_inspiration_seed.py 生成时用 sanitize() 改写文本文件；ops/inspiration_public_scan.py 用 scan_text() 对产出做「零命中才算过」的检查。
# 规则的目标：公开内容里不出现疑似密钥、工作机的绝对路径 / 用户名、内部主机名 / 内网地址、个人邮箱。只改文本文件（utf-8 且没有 NUL），二进制（mp4 / 图片 / docx / xlsx / pdf）一律不动。
# 只依赖标准库（扫描脚本经 ssh 也要能跑）。
from __future__ import annotations

import hashlib
import re

# ---- 脱敏：(正则, 替换)，按顺序应用 ----
# 路径前面不能紧跟字母数字 / 点 / ~ / -：「standard/home/shop_airpods」「…com.cn/shop/browse/home/x」这类网址里的 /home/ 不是工作机路径；
# 「file:///Users/x」前面是 /，要算。
_BOUNDARY = r"(?<![\w.~-])"
SANITIZE = [
    (re.compile(_BOUNDARY + r"/(?:Users|home)/[A-Za-z][A-Za-z0-9._-]*"), "<HOME>"),                      # /Users/名字、/home/名字
    (re.compile(r"[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)[^\\/\"'\s]+"), "<HOME>"),                      # C:\Users\名字（含 JSON 转义的 C:\\Users\\名字）
    (re.compile(r"~/(?:Desktop|Documents|Downloads)(?=/)"), "<WORKDIR>"),                               # ~/Documents/xxx（来源记录里最多）
    (re.compile(_BOUNDARY + r"/private/(?:var|tmp)/"), "<TMP>/"),                                       # macOS 临时目录
    (re.compile(r"(?i)(?<![A-Za-z0-9])[A-Za-z0-9.-]*sslip\.io(?![A-Za-z0-9])"), "<mirror-host>"),       # 备用下载站
    (re.compile(r"(?i)(?<![A-Za-z0-9])(?:heyi|daheng|sunny)(?![A-Za-z0-9])"), "server"),                 # 内部机器名
    (re.compile(r"(?<![\d.])(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
                r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})(?![\d.])"), "<internal-ip>"),  # 内网 / tailscale 地址
    (re.compile(r"(?i)(?<![A-Za-z0-9])yoligehude[A-Za-z0-9]*"), "user"),                                 # 本机账户名（ls -l 的属主）
    (re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@(?!(?:[A-Za-z0-9-]+\.)*example\.(?:com|net|org)(?![A-Za-z0-9-]))[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![A-Za-z0-9-])"),
     "contact@example.com"),                                                                            # 非 example.* 的邮箱
]

# ---- 扫描：产出里不许命中的东西（和脱敏规则同一套口径；密钥只扫描、不改写，命中就是硬错误）----
SECRETS = re.compile(r"sk-[A-Za-z0-9]{20,}|pat_[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{30,}|AKIA[0-9A-Z]{16}|xox[bpa]-[A-Za-z0-9-]{20,}"
                     r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|[Bb]earer [A-Za-z0-9._~+/=-]{24,}")
SCAN = {
    "secret": [SECRETS],
    "path": [p for p, _ in SANITIZE[:4]],
    "host": [p for p, _ in SANITIZE[4:7]],
    "personal": [p for p, _ in SANITIZE[7:]],
}
PLACEHOLDERS = ("<HOME>", "<WORKDIR>", "<TMP>", "<mirror-host>", "<internal-ip>")

_HEX64 = re.compile(r"(?<![0-9a-fA-F])[0-9a-f]{64}(?![0-9a-fA-F])")


def sanitize_text(text: str) -> str:
    for pattern, replacement in SANITIZE:
        text = pattern.sub(replacement, text)
    return text


def as_text(data: bytes) -> str | None:
    """文本文件（utf-8、没有 NUL）→ str，二进制 → None。"""
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def sanitize_files(files: dict[str, bytes]) -> tuple[dict[str, bytes], dict]:
    """一个包的全部文件（相对路径 → 内容）脱敏。文本文件按规则改写；包里常记着别的文件的 sha256（回执、清单、计划），文件改了它的哈希就变，
    所以改写后把「旧哈希 → 新哈希」同步写回引用它的文本（反复到稳定），脚本里「读文件算哈希再和记录对比」的校验继续成立。
    返回 (新文件表, 统计)：changed = 被改写的文件，rehashed = 被同步了哈希的文件。"""
    out = dict(files)
    texts = {rel: t for rel, data in files.items() if (t := as_text(data)) is not None}
    original = {rel: hashlib.sha256(files[rel]).hexdigest() for rel in texts}
    new_text = {rel: sanitize_text(t) for rel, t in texts.items()}
    changed = {rel for rel in texts if new_text[rel] != texts[rel]}
    mapping: dict[str, str] = {}
    rehashed: set[str] = set()
    for _ in range(8):
        for rel, t in new_text.items():
            if mapping and _HEX64.search(t):
                t2 = _HEX64.sub(lambda m: mapping.get(m.group(0), m.group(0)), t)
                if t2 != t:
                    new_text[rel] = t2
                    rehashed.add(rel)
        moved = False
        for rel, t in new_text.items():
            sha = hashlib.sha256(t.encode("utf-8")).hexdigest() if (rel in changed or rel in rehashed) else original[rel]
            if sha != original[rel] and mapping.get(original[rel]) != sha:
                mapping[original[rel]] = sha
                moved = True
        if not moved:
            break
    for rel in changed | rehashed:
        out[rel] = new_text[rel].encode("utf-8")
    return out, {"changed": sorted(changed), "rehashed": sorted(rehashed - changed), "hash_map": len(mapping)}


def scan_text(text: str) -> dict[str, int]:
    """文本里每类命中几处（密钥 / 绝对路径 / 内部主机名与地址 / 个人邮箱与账户名）。"""
    return {k: n for k, ps in SCAN.items() if (n := sum(len(p.findall(text)) for p in ps))}


# ---- 对一份生成好的目录（站点 / 自带目录）做零命中检查 ----
# 二进制里的邮箱规则会在随机字节上误报（K@P.WR），所以二进制只扫密钥 / 路径 / 主机 / 账户名；邮箱只查文本
_BYTES = {k: [re.compile(p.pattern.encode("utf-8"), p.flags & ~re.UNICODE | re.ASCII) for p in ps if p is not SANITIZE[-1][0]]
          for k, ps in SCAN.items()}
SCAN_TEXT_MAX = 16 * 1024 * 1024


def _scan_member(label: str, data: bytes, found: list, counts: dict, kind: dict) -> None:
    text = as_text(data) if len(data) <= SCAN_TEXT_MAX else None
    if text is not None:
        kind["text"] += 1
        for cat, ps in SCAN.items():
            for p in ps:
                for m in p.finditer(text):
                    counts[cat] = counts.get(cat, 0) + 1
                    if len(found) < 40:
                        found.append({"where": label, "category": cat, "match": "(不显示)" if cat == "secret" else m.group(0)[:60]})
    else:  # 二进制：只按字节再扫一遍（文本规则都是 ASCII），不改
        kind["binary"] += 1
        for cat, ps in _BYTES.items():
            for p in ps:
                for m in p.finditer(data):
                    counts[cat] = counts.get(cat, 0) + 1
                    if len(found) < 40:
                        found.append({"where": label + "（二进制）", "category": cat, "match": "(不显示)" if cat == "secret" else m.group(0)[:60].decode("utf-8", "replace")})


def scan_dir(root) -> dict:
    """扫一份生成好的目录：index.json、packages/*.tar.gz 里的每个文件、其余文件（媒体）。→ {hits: {类别: 数量}, found: [样例], scanned: {...}, ok}；ok = 零命中。"""
    import json
    import tarfile
    from pathlib import Path

    root = Path(root)
    found: list = []
    counts: dict = {}
    kind = {"text": 0, "binary": 0}
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rel = path.relative_to(root).as_posix()
        if path.name.endswith(".tar.gz"):
            with tarfile.open(path) as tar:
                for member in tar:
                    if member.isfile():
                        _scan_member(f"{rel}:{member.name}", tar.extractfile(member).read(), found, counts, kind)
        else:
            _scan_member(rel, path.read_bytes(), found, counts, kind)
    index = root / "index.json"
    entries = len(json.loads(index.read_text(encoding="utf-8")).get("packages", [])) if index.is_file() else 0
    return {"root": str(root), "ok": not counts, "hits": counts, "found": found, "scanned": {**kind, "entries": entries}}
