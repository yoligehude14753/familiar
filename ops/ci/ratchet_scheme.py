#!/usr/bin/env python3
"""深链 scheme 不许硬编码（基线 0）：加入 / 分享链接的 scheme（familiar / familiar-official / familiar-official-global / familiar-gov / familiar-par）
唯一来源是配置档 profiles/<档>.toml 的 identity 段（编译进 profiles/out/<档>.json 的 identity.url_scheme）：
Android 走 manifestPlaceholders + BuildConfig.URL_SCHEME，Core 走随包 BUILD_INFO.json 的 url_scheme，
Mac / Windows 的构建脚本从同一份 identity 取。scheme 一律连字符写法（profiles/compile.py 的 SCHEME_RE 允许 +.- ，
旧连写 familiargov / familiarpar / familiarcn / familiarofficial 已作废）。
源码里（非注释）两种写法都红，除非文件在下面的白名单：
  1. 带分隔符的链接字面量：`familiar://` / `familiar-gov://`，连写的老写法（familiargov://）同样红；
  2. 裸 scheme 常量：`const SCHEME = 'familiar'` / `let fallback = 'familiar-official'` 这种只写 scheme、不带 :// 的声明——
     以前只扫 ://，站点脚本里 `const SCHEME_WHEN_UNAVAILABLE = 'familiar'` 这种兜底常量扫不到，静默回落到 open 档就是这么漏出去的。
白名单只收：
  - 给人读的提示文案 / 输入框占位 / AI 助手提示词（不参与解析、不决定注册哪个 scheme）；
  - 单测（测试里就是要写具体 scheme 来验证各变体）。
站点侧（site/public、web/public）也在扫描面里：页面的 scheme 由生成的 _site/identity.js 提供
（ops/ci/gen_site_assets.py，--check 保证它等于各公开档的 identity.url_scheme），页面里写字面量同样红。
用法：ratchet_scheme.py [--root DIR]；有违规非零退出。"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCHEME = r"(?:familiar(?:-gov|-par|-official(?:-global)?)?|familiar(?:gov|par|cn|official(?:global)?))"
LITERAL = re.compile(r"\b" + SCHEME + r"://")
# 裸 scheme 常量（不带 ://）：`const SCHEME = 'familiar'` / `let fallback = "familiar-official"` 这类声明。
# 只认 const / let / var 声明：`owner="familiar"`（任务的执行者名）、`OWNER_FAMILIAR = "familiar"`（作业归属）这些是别的同形字符串，
# 一刀切会变成噪声，噪声多了这条规则就会被加白名单跳过——那才是真的失效。
BARE = re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+[A-Za-z_$][\w$]*\s*(?::\s*(?:string|String)\s*)?=\s*['\"]" + SCHEME + r"['\"]")
SCAN_DIRS = ("android/app/src/main", "android/app/build.gradle.kts", "core/src", "web/src", "windows/src", "windows/scripts",
             "macos/Sources", "macos/Resources", "macos/scripts", "ios/Familiar", "ios/FamiliarKit/Sources", "cli/lib", "ops", "e2e",
             "site/public", "web/public")
SCAN_EXT = {".kt", ".java", ".ts", ".tsx", ".swift", ".py", ".mjs", ".js", ".sh", ".kts", ".xml", ".plist", ".json"}
SKIP_PARTS = {"node_modules", "__pycache__", ".git", "build", "dist", "move_map", "x17"}
# 白名单（相对仓库根）：只放「展示用文案 / 提示词 / 占位」。新增前先想能不能改成从变体取。
ALLOW = {
    # AI 助手提示词正文（给人 / 模型读的步骤说明，介绍“终端里会出现一行 familiar://join#… 链接”）
    "android/app/src/main/java/dev/yoli/pam/ui/AgentPromptText.kt",
    "macos/Sources/PamMac/AgentPromptText.swift",
    "web/src/lib/agentPromptText.ts",
    # 上面那份提示词正文的站点副本（site/agent-prompt/*.md 生成）：只给人和模型读，页面不解析它
    "site/public/_site/agent-prompt.js",
    # 输入框占位 / 提示文案（只展示，不解析）
    "android/app/src/main/res/values/strings.xml",
    "android/app/src/main/res/values/strings_first_open.xml",
    "android/app/src/main/res/values/strings_own_machine_ssh.xml",
    "web/src/i18n/en.ts",
    "web/src/components/FirstOpen.tsx",
    # 运行主机页的粘贴框提示（只展示，不解析；真解析走 Graph.join / autoLogin）
    "android/app/src/main/java/dev/yoli/pam/ui/OwnMachineScreen.kt",
    "macos/Sources/PamMac/FirstOpenView.swift",
    "cli/lib/i18n.mjs",
    # iOS 没有变体，只认正式版 scheme（Info.plist 注册的就是 familiar）
    "ios/Familiar/AppModel.swift",
    "ios/Familiar/QRScanner.swift",
    "ios/FamiliarKit/Sources/FamiliarKit/FirstOpen.swift",
    # 卸载清单：登记“familiar:// 链接的系统登记”要去掉（正式版 scheme，治理版不走这条）
    "core/src/pam/data/uninstall_manifest.json",
    "cli/data/uninstall-manifest.json",
}
COMMENT = {
    ".kt": r"//|/\*|^\s*\*", ".java": r"//|/\*|^\s*\*", ".ts": r"(?<![:\w])//|/\*|^\s*\*", ".tsx": r"(?<![:\w])//|/\*|^\s*\*", ".swift": r"(?<![:\w])//|/\*|^\s*\*",
    ".mjs": r"(?<![:\w])//|/\*|^\s*\*", ".js": r"(?<![:\w])//|/\*|^\s*\*", ".kts": r"(?<![:\w])//", ".py": r"#", ".sh": r"#", ".xml": r"<!--", ".plist": r"<!--",
}


def code_part(line: str, ext: str) -> str:
    # 先把字面量里的 :// 遮掉再找注释起点
    masked = LITERAL.sub(lambda m: "X" * len(m.group(0)), line)
    pat = COMMENT.get(ext)
    m = re.search(pat, masked) if pat else None
    return line[: m.start()] if m else line


def scan(root: Path) -> list[str]:
    out: list[str] = []
    files: list[Path] = []
    for d in SCAN_DIRS:
        p = root / d
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            files += [f for f in p.rglob("*") if f.is_file()]
    for f in sorted(set(files)):
        rel = f.relative_to(root).as_posix()
        if f.suffix not in SCAN_EXT or rel in ALLOW or SKIP_PARTS & set(f.relative_to(root).parts):
            continue
        if "/src/test/" in rel or "/tests/" in rel or "/test/" in rel or f.name.startswith("test_") or ".test." in f.name:
            continue
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        in_doc = False
        for i, line in enumerate(lines, 1):
            if f.suffix == ".py" and line.count('"""') % 2 == 1:
                in_doc = not in_doc
                continue
            if in_doc:
                continue
            code = code_part(line, f.suffix)
            if LITERAL.search(code):
                out.append(f"{rel}:{i}: 硬编码深链 scheme：{line.strip()[:100]}")
            elif BARE.search(code):
                out.append(f"{rel}:{i}: 裸 scheme 常量（只写 scheme 不写 ://）：{line.strip()[:100]}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT))
    a = ap.parse_args(argv)
    bad = scan(Path(a.root))
    for b in bad:
        print(b, file=sys.stderr)
    if bad:
        print(f"{len(bad)} 处硬编码深链 scheme（familiar / familiar-gov / familiar-par / familiar-official[-global]，含已作废的连写形式，"
              f"以及不带 :// 的裸 scheme 常量）：scheme 要从配置档取——profiles/<档>.toml 的 identity.url_scheme → "
              f"Android BuildConfig.URL_SCHEME / Core BUILD_INFO.json url_scheme / Mac、Windows 构建脚本；"
              f"站点页面走 ops/ci/gen_site_assets.py 生成的 _site/identity.js（--check 保证与各公开档一致）；"
              "纯展示文案才可进 ALLOW 白名单。", file=sys.stderr)
        return 1
    print("ok   深链 scheme 无硬编码")
    return 0


if __name__ == "__main__":
    sys.exit(main())
