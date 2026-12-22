# 干什么：生成 settings-icons.js（设置页用到的 Lucide 图标内层 SVG），repo 已有的取 design/icons/svg，其余取 lucide-static 1.64.0
# 怎么跑：python3 settings-icons-gen.py [lucide-static 包目录，默认 /tmp/lucide/package]（npm pack lucide-static@1.64.0 后解压）
# 需要：Python 3；图标名与用途见下方 ICONS
import re, sys, pathlib
HERE = pathlib.Path(__file__).resolve().parent
REPO_SVG = HERE.parents[4] / "design/icons/svg"
LUC = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/lucide/package") / "icons"
# key: (repo 名 或 None, lucide 名)
ICONS = {
  "chev": ("chev", "chevron-right"), "back": ("back", "chevron-left"), "plus": ("plus", "plus"), "close": ("close", "x"),
  "check": ("check", "check"), "search": ("search", "search"), "bell": ("bell", "bell"), "palette": ("palette", "palette"),
  "lock": ("lock", "lock"), "info": ("info", "info"), "grid": ("grid", "layout-grid"), "settings": ("settings", "settings"),
  "edit": ("edit", "pencil"), "ext": ("ext", "external-link"), "trash": ("trash", "trash-2"), "refresh": ("refresh", "refresh-cw"),
  "clock": ("clock", "clock"), "eye": ("eye", "eye"), "warn": ("warn", "triangle-alert"), "chat": ("chat", "message-circle"),
  "copy": ("copy", "copy"), "image": ("image", "image"), "file": ("file", "file-text"), "globe": ("globe", "globe"),
  "laptop": ("laptop", "laptop"), "mic": ("mic", "mic"), "shield": ("shield", "shield"), "assistant": ("assistant", "bot"),
  "letter": ("letter", "mail"), "calendar": ("calendar", "calendar"), "expand": ("expand", "chevron-down"), "search-icon": ("search", "search"),
  "hand": (None, "hand"), "key": (None, "key-round"), "server": (None, "server"), "cpu": (None, "cpu"), "phone": (None, "smartphone"),
  "user": (None, "user"), "logout": (None, "log-out"), "download": (None, "download"), "upload": (None, "upload"),
  "voice": (None, "audio-lines"), "applock": (None, "lock-keyhole"), "defassist": (None, "monitor-smartphone"), "data": (None, "database"),
  "report": (None, "message-square-warning"), "terminal": (None, "terminal"), "swap": (None, "arrow-right-left"),
  "circle-check": (None, "circle-check"), "circle": (None, "circle"), "loader": (None, "loader-circle"), "camera": (None, "camera"),
  "fingerprint": (None, "fingerprint"), "help": (None, "circle-help"),
}
def inner(p):
    s = p.read_text()
    m = re.search(r"<svg[^>]*>(.*)</svg>", s, re.S)
    return re.sub(r"\s+", " ", m.group(1)).strip()
out = ["// 干什么：设置页图标（Lucide 1.64.0，ISC；24 网格）内层 SVG；由 settings-icons-gen.py 生成，不要手改", "// 怎么跑：被 settings-common.js 里的 ico() 引用；settings-run.sh 拼在 lib.js 之后", "// 需要：无", "const ICON_SVG = {"]
for k, (repo, luc) in ICONS.items():
    p = REPO_SVG / f"{repo}.svg" if repo and (REPO_SVG / f"{repo}.svg").exists() else LUC / f"{luc}.svg"
    out.append(f"  \"{k}\": {repr(inner(p))},")
out.append("};")
(HERE / "settings-icons.js").write_text("\n".join(out) + "\n")
print(len(ICONS), "icons")
