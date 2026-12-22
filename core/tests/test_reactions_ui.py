"""B:react-ui：心情选择器数据两端一致（web lib/reactions.ts 与 Android ui/Reactions.kt），快捷 6 个照 Muse，reactions.ui 已登记。"""
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "web/src/lib/reactions.ts"
KT = ROOT / "android/app/src/main/java/dev/yoli/pam/ui/Reactions.kt"
QUICK = ["👍", "❤️", "😂", "😮", "😢", "🙏"]
CATS = ["smileys", "gestures", "hearts", "animals", "food", "activities", "travel", "symbols"]
# 与 web 的 split 同规则：一个 Extended_Pictographic 码位 + 可选 U+FE0F（数据里只放单码位 emoji）
_PIC = re.compile("[\U0001F000-\U0001FAFF←-⯿⌀-⏿〰〽㊗㊙©®‼⁉™ℹ]️?")


def _cats(src: str) -> dict[str, list[str]]:
    block = src[src.index("EMOJI-DATA-START"):src.index("EMOJI-DATA-END")]
    out = {}
    for m in re.finditer(r"""id\s*=?\s*:?\s*["'](\w+)["'].*?split\(["']([^"']*)["']\)""", block):
        out[m.group(1)] = _PIC.findall(m.group(2))
    return out


def test_web_data():
    src = WEB.read_text(encoding="utf-8")
    assert re.search(r"QUICK_REACTIONS(?::[^=]*)? = \[(.*?)\]", src).group(1).replace("'", "").replace(" ", "").split(",") == QUICK
    cats = _cats(src)
    assert list(cats) == CATS
    for name, lst in cats.items():
        assert lst and len(lst) == len(set(lst)), name
    assert 300 <= sum(map(len, cats.values())) <= 450


def test_android_matches_web():
    if not KT.exists():
        return  # Android 那一端在后一个 PR
    web, kt = _cats(WEB.read_text(encoding="utf-8")), _cats(KT.read_text(encoding="utf-8"))
    assert kt == web
    assert all(e in KT.read_text(encoding="utf-8") for e in QUICK)


def test_registered():
    reg = tomllib.loads((ROOT / "core/src/pam/prompts/REGISTRY.toml").read_text(encoding="utf-8"))
    u = next(x for x in reg["unit"] if x["id"] == "reactions.ui")
    assert u["kind"] == "doc" and (ROOT / u["path"]).exists() and u["source"].startswith("muse:")


def test_core_tray_is_muse_six():
    """界面上实际显示的是 core.status.reactions.tray（policy user.tray），不是本地兜底；它也得是 Muse 的 6 个（RU-E1）。"""
    pol = tomllib.loads((ROOT / "core/src/pam/prompts/policies/reactions.toml").read_text(encoding="utf-8"))
    assert pol["user"]["tray"] == QUICK
