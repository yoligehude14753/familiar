"""macos/ios 的 shell 测试脚本凡是直接调 swiftc，必须带遮掉 CLT 重复 modulemap 的 vfsoverlay。

根因：Command Line Tools 里 usr/include/swift 同时有 module.modulemap 和 bridging.modulemap，
swiftc 报 `redefinition of module 'SwiftBridging'`；各脚本各自复制一段 vfsoverlay 绕开，新脚本漏抄就在装了这种 CLT 的机器
（自托管 runner pam-mac）上红，而 daheng / Xcode 机器上绿（PR #591 的 macos 检查：test_solo_removal.sh）。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SWIFTC = re.compile(r"^(?!\s*#).*\bswiftc\b.*(\.swift|-o\b)", re.M)


def test_every_swiftc_script_masks_clt_duplicate_modulemap():
    bad = []
    for sub in ("macos", "ios", "e2e"):
        for p in (ROOT / sub).rglob("*.sh"):
            t = p.read_text(errors="ignore")
            # 共用脚本 macos/scripts/lib/clt_overlay.sh 里已经有 vfsoverlay（clt_overlay "$OUT" 设 ARGS）：
            # 引了它就不必再在各自脚本里抄一遍，否则每加一个脚本都要复制那段 yaml
            if SWIFTC.search(t) and "vfsoverlay" not in t and "clt_overlay" not in t:
                bad.append(str(p.relative_to(ROOT)))
    assert not bad, f"直接调 swiftc 却没有 vfsoverlay（照 test_conn_timings.sh 的 ARGS 块加）：{bad}"
