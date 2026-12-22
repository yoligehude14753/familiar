#!/usr/bin/env python3
# What: render scripts/wireframe.html to fixtures/wireframe.png using only Noto Sans CJK SC.
# Run: python scripts/make_wireframe.py --font-dir DIR_WITH_NOTO_TTF [--out fixtures/wireframe.png]
# Needs: playwright + chromium; DIR holds NotoSansCJKsc-Regular-subset.ttf and NotoSansCJKsc-Bold-subset.ttf (SIL OFL 1.1).
"""Render the static wireframe with embedded Noto fonts and report the platform fonts Chromium used."""

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

PACKAGE = Path(__file__).resolve().parents[1]
FONTS = {"noto-regular.ttf": "NotoSansCJKsc-Regular-subset.ttf", "noto-bold.ttf": "NotoSansCJKsc-Bold-subset.ttf"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=PACKAGE / "fixtures" / "wireframe.png")
    args = parser.parse_args()
    font_bytes = {name: (args.font_dir / file).read_bytes() for name, file in FONTS.items()}
    html = (PACKAGE / "scripts" / "wireframe.html").read_text(encoding="utf-8")
    used: dict[str, int] = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 760, "height": 900}, device_scale_factor=1,
                                  timezone_id="Asia/Shanghai")
        ctx.route("https://fonts.pam.invalid/*", lambda route: route.fulfill(
            status=200, content_type="font/ttf", body=font_bytes[route.request.url.rsplit("/", 1)[1]]))
        page = ctx.new_page()
        page.set_content(html, wait_until="load")
        page.evaluate("document.fonts.ready")
        cdp = ctx.new_cdp_session(page)
        cdp.send("DOM.enable")
        cdp.send("CSS.enable")
        root = cdp.send("DOM.getDocument", {"depth": -1})["root"]["nodeId"]
        for node in cdp.send("DOM.querySelectorAll", {"nodeId": root, "selector": "body *"})["nodeIds"]:
            for font in cdp.send("CSS.getPlatformFontsForNode", {"nodeId": node})["fonts"]:
                used[font["familyName"]] = used.get(font["familyName"], 0) + font["glyphCount"]
        args.out.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(args.out), full_page=True)
        browser.close()
    print(json.dumps({"out": args.out.name, "platform_fonts": used}, ensure_ascii=False))
    return 0 if used and all("Noto" in name for name in used) else 1


if __name__ == "__main__":
    raise SystemExit(main())
