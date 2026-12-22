"""`pam pair` 终端二维码：黑码白底、4 模块白边、明确写颜色（浅色 / 深色终端都不反色）。
原来是 segno 的无色输出：亮处靠终端前景色、暗处靠终端背景色，浅色终端里整张码反色、白边只有 2 模块。"""
import re

import pytest

segno = pytest.importorskip("segno")

from pam.cli import QR_QUIET, qr_text  # noqa: E402

LINK = "familiar://join#" + "A" * 280


def _grid(text: str) -> list[list[bool]]:
    """把终端输出还原成像素表（True = 黑）：每个 ▀ 前面最近一次 SGR 给上半格（前景）和下半格（背景）的颜色。"""
    rows: list[list[bool]] = []
    for line in text.splitlines():
        top, bot, cells = None, None, []
        for tok in re.findall(r"\x1b\[([0-9;]*)m|(▀)", line):
            sgr, ch = tok
            if sgr:
                for code in sgr.split(";"):
                    if code in ("30", "97"):
                        top = code == "30"
                    elif code in ("40", "107"):
                        bot = code == "40"
            elif ch:
                cells.append((top, bot))
        rows.append([c[0] for c in cells])
        rows.append([c[1] for c in cells])
    return rows


def test_terminal_qr_is_black_on_white_with_four_module_quiet_zone():
    out = qr_text(LINK)
    g = _grid(out)
    m = segno.make(LINK, error="m", boost_error=False).matrix
    n = len(m)
    size = n + 2 * QR_QUIET
    assert QR_QUIET >= 4 and all(len(r) == size for r in g) and len(g) >= size
    for r in range(len(g)):
        for c in range(size):
            inside = QR_QUIET <= r < QR_QUIET + n and QR_QUIET <= c < QR_QUIET + n
            assert g[r][c] == (bool(m[r - QR_QUIET][c - QR_QUIET]) if inside else False), (r, c)  # 白边全白；码内黑 = 暗模块（不反色）
    assert "\x1b[0m" in out.splitlines()[0]  # 每行收尾复位，不把颜色漏给后面的输出
