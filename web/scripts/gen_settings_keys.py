#!/usr/bin/env python3
"""把 Core 的设置行真源（core/src/pam/modules/settings_rows.toml）生成成 Web 的键集合：web/src/generated/settingsRowKeys.ts。

干什么：Core 拥有设置行的结构与平台真源（key / section / module / kind / platforms），端上只留文案和图标。
        这里把 toml 里的每个 key 生成成 TypeScript 联合类型，Web 注册表用
        `satisfies Record<WebSettingsRowKey, SettingsEntrySpec>` 编译期穷举：
        新增一行忘了在 Web 注册表里配 → tsc 直接报错（根治 F-01 入口静默丢失 / F-07 空壳页）。
怎么跑：python3 web/scripts/gen_settings_keys.py            # 生成（覆盖）
        python3 web/scripts/gen_settings_keys.py --check    # 只校验：文件过期退出码 1（给 CI 门禁用）
        cd web && npm run gen:settings                      # 等价于第一条
需要：Python 3.11+（tomllib）。不连 Core、不读环境。
口径：
  - platforms 缺省 = ["all"]（老行现在都没写，端上不能因此漏画）；
  - Web 端要实现的键 = platforms 含 "web" 或 "all"；
  - Core 声明了但 platforms 不含 web/all 的行（目前只有 default-assistant，仅 android）不进 Web 键集，
    单独导出 CoreOnlySettingsRowKey / CORE_ONLY_SETTINGS_ROW_KEYS，让契约测试能明确说明「Core 声明了、Web 不支持」。
"""
from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOML_PATH = ROOT / "core" / "src" / "pam" / "modules" / "settings_rows.toml"
OUT_PATH = ROOT / "web" / "src" / "generated" / "settingsRowKeys.ts"

KINDS = ("subpage", "own_page")
DEFAULT_PLATFORMS = ("all",)


class Bad(Exception):
    """toml 里的契约字段不合法。"""


def ts_list(items: list[str]) -> str:
    return " | ".join(f"'{x}'" for x in items)


def read_rows(path: Path) -> list[dict]:
    """读 toml：按 分区顺序 + 子页顺序 返回每行 {key, section, kind, platforms}。字段不合法直接抛。"""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    rows: list[dict] = []
    seen: set[str] = set()

    def one(r: dict, where: str) -> dict:
        key = r.get("key")
        if not isinstance(key, str) or not key:
            raise Bad(f"{where}：缺 key")
        if key in seen:
            raise Bad(f"{where}：设置行 key 重复 {key}")
        seen.add(key)
        kind = r.get("kind")
        if kind not in KINDS:
            raise Bad(f"{where}：{key} 的 kind 必须是 {' / '.join(KINDS)}，现在是 {kind!r}（这一行补上 kind = \"subpage\" 或 \"own_page\"）")
        # own_page = true 是「能移出主栏的功能」，这种行一定有一整页；反过来 kind = own_page 的行不一定是 own_page 功能（admin / memory 常驻）。
        if r.get("own_page") is True and kind != "own_page":
            raise Bad(f"{where}：{key} 标了 own_page = true，kind 必须是 own_page")
        plats = r.get("platforms", list(DEFAULT_PLATFORMS))
        if not isinstance(plats, list) or not plats or not all(isinstance(p, str) and p for p in plats):
            raise Bad(f"{where}：{key} 的 platforms 必须是至少一个非空字符串的数组，现在是 {plats!r}")
        return {"key": key, "section": "" if where == "subpage" else where, "root": where != "subpage", "kind": kind,
                "platforms": [p.lower() for p in plats]}

    for sec in raw.get("section", []):
        sid = sec.get("id")
        if not isinstance(sid, str) or not sid:
            raise Bad("有一个 [[section]] 没有 id")
        for r in sec.get("rows", []):
            rows.append(one(r, sid))
    for sp in raw.get("subpage", []):
        rows.append(one(sp, "subpage"))
    if not rows:
        raise Bad(f"{path} 里没有一行设置行")
    return rows


def web_keys(rows: list[dict]) -> list[str]:
    """Web 端要实现的键：platforms 含 web 或 all。"""
    return [r["key"] for r in rows if "all" in r["platforms"] or "web" in r["platforms"]]


def render(rows: list[dict], toml_rel: str) -> str:
    core = [r["key"] for r in rows]
    web = web_keys(rows)
    core_only = [k for k in core if k not in set(web)]
    out: list[str] = []
    a = out.append
    a("// GENERATED，勿手改：由 web/scripts/gen_settings_keys.py 从 " + toml_rel + " 生成。")
    a("// 重新生成：cd web && npm run gen:settings（加/删设置行 → 改 toml → 重跑；--check 只校验是否过期）。")
    a("// 为什么生成：Core 拥有设置行的结构与平台真源（key / section / module / kind / platforms），端上只留行名和图标；")
    a("// 这里把 key 变成联合类型，web/src/lib/settingsRegistry.ts 用 Record<WebSettingsRowKey, …> 编译期穷举，")
    a("// 新增一行漏配端上就直接编译报错（UI 根治 spec §4.1，根治 F-01 入口静默丢失 / F-07 空壳页）。")
    a("")
    a("/** 这一行点进去是什么：subpage = 设置内子页（#/settings?p=<key>）；own_page = 它自己有一整页，?p=<key> 要 replace 过去 */")
    a("export type SettingsRowKind = '" + "' | '".join(KINDS) + "'")
    a("")
    a("/** Core 声明的全部设置行 key（含当前端不支持的平台行） */")
    a(f"export type CoreSettingsRowKey = {ts_list(core)}")
    a("")
    a("/** 同一份键的运行时数组：顺序 = Core 的显示顺序（根页按它排行，契约测试按它比对） */")
    a("export const CORE_SETTINGS_ROW_KEYS = [")
    for k in core:
        a(f"  '{k}',")
    a("] as const")
    a("")
    a("/** Web 端要实现的设置行 key：toml 里 platforms 含 'web' 或 'all'（缺省视为 ['all']） */")
    if web:
        a(f"export type WebSettingsRowKey = {ts_list(web)}")
    else:  # 理论上不会发生；真发生了也要能编译，只是注册表必须为空
        a("export type WebSettingsRowKey = never")
    a("")
    a("export const WEB_SETTINGS_ROW_KEYS = [")
    for k in web:
        a(f"  '{k}',")
    a("] as const")
    a("")
    a("/** Core 声明了、但 platforms 不含 web/all 的行：Web 注册表里不出现，由对应原生端实现（契约测试据此说明「Core 声明了、Web 不支持」） */")
    if core_only:
        a("export type CoreOnlySettingsRowKey = Exclude<CoreSettingsRowKey, WebSettingsRowKey>")
    else:
        a("export type CoreOnlySettingsRowKey = never")
    a("export const CORE_ONLY_SETTINGS_ROW_KEYS: readonly CoreOnlySettingsRowKey[] = [")
    for k in core_only:
        a(f"  '{k}',")
    a("]")
    a("")
    a("/** 每行的平台（toml 原样，缺省已补成 ['all']） */")
    a("export const SETTINGS_ROW_PLATFORMS: Record<CoreSettingsRowKey, readonly string[]> = {")
    for r in rows:
        a(f"  '{r['key']}': [" + ", ".join(f"'{p}'" for p in r["platforms"]) + "],")
    a("}")
    a("")
    a("/** 每行的形态（决定 ?p=<key> 是重定向到整页还是画子页） */")
    a("export const SETTINGS_ROW_KINDS: Record<CoreSettingsRowKey, SettingsRowKind> = {")
    for r in rows:
        a(f"  '{r['key']}': '{r['kind']}',")
    a("}")
    a("")
    a("/** 每行所在的分区 id（main / assistant / …；只在 [[subpage]] 里的子页记作 ''，根页不画它们） */")
    a("export const SETTINGS_ROW_SECTIONS: Record<CoreSettingsRowKey, string> = {")
    for r in rows:
        a(f"  '{r['key']}': '{r['section']}',")
    a("}")
    a("")
    a("/** 这一行是不是设置根页上的一行（false = 只在 [[subpage]] 里，是别的页面的子页） */")
    a("export const SETTINGS_ROW_IN_ROOT_PAGE: Record<CoreSettingsRowKey, boolean> = {")
    for r in rows:
        a(f"  '{r['key']}': {str(r['root']).lower()},")
    a("}")
    a("")
    return "\n".join(out)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="从 core 的 settings_rows.toml 生成 web/src/generated/settingsRowKeys.ts")
    ap.add_argument("--toml", default=str(TOML_PATH), help=f"输入 toml（默认 {TOML_PATH}）")
    ap.add_argument("--out", default=str(OUT_PATH), help=f"输出 ts（默认 {OUT_PATH}）")
    ap.add_argument("--check", action="store_true", help="只校验输出是否最新；过期退出码 1")
    args = ap.parse_args(argv)

    toml_path, out_path = Path(args.toml), Path(args.out)
    if sys.version_info < (3, 11):
        print("需要 Python 3.11+（tomllib）", file=sys.stderr)
        return 2
    try:
        rows = read_rows(toml_path)
    except Bad as e:
        print(f"settings_rows.toml 契约不合法：{e}", file=sys.stderr)
        return 2
    try:
        rel = str(toml_path.resolve().relative_to(ROOT))
    except ValueError:  # 自定义路径（测试用）：写绝对路径会随机器变，退回文件名
        rel = toml_path.name
    text = render(rows, rel)

    old = out_path.read_text(encoding="utf-8") if out_path.exists() else None
    if args.check:
        if old == text:
            print(f"OK {out_path} 与 {rel} 一致（{len(rows)} 行）")
            return 0
        print(f"过期：{out_path} 和 {rel} 不一致，跑 python3 web/scripts/gen_settings_keys.py 重新生成", file=sys.stderr)
        return 1
    if old == text:
        print(f"OK {out_path} 已是最新（{len(rows)} 行：Core {len(rows)} 键，Web {len(web_keys(rows))} 键）")
        return 0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    core_only = [r["key"] for r in rows if r["key"] not in set(web_keys(rows))]
    print(f"写入 {out_path}：Core {len(rows)} 键，Web {len(web_keys(rows))} 键" + (f"，仅原生 {core_only}" if core_only else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
