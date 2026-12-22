#!/usr/bin/env python3
# 干什么：不经 codex 模型，直接经 figma-call.mjs 调 figma MCP：拼接原型脚本（前面注入统一图标集 PI_SVG + PI()）→ use_figma → out/<名>-result.json；带 shots 时把结果里的 frame 逐个截图存 out/<名>--NN.png
# 怎么跑：python3 figma-proto.py <预设> [shots]；预设见 PRESETS（如 artifacts-list@mac、connectors-android、onboarding-empty@mac、soul-avatar-moods@moods-a）；SKIP_DRAW=1 只截图；CHECK=1 只拼接并 node --check
# 需要：python3、node 18+；codex CLI 已登录 figma MCP；design/icons/svg（Lucide 1.64.0 + custom，见 docs/design/icons.md）；soul-avatar 预设另需 web/node_modules
import json, os, re, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
CALL = HERE / "figma-call.mjs"
LIMIT = 50000  # use_figma code 上限
sys.path.insert(0, str(ROOT / "design/icons"))
import gen_icons  # noqa: E402  复用唯一图标来源的 SVG → path 解析

# 预设：名字 → (工作目录, 拼接文件, VARIANT 或 None, 输出名)
PRESETS = {
    "artifacts-list@mac": (HERE, ["lib.js", "artifacts-list.js"], "mac", "artifacts-list-mac"),
    "artifacts-list@android": (HERE, ["lib.js", "artifacts-list.js"], "android", "artifacts-list-android"),
    "proactive-ui": (HERE, ["lib.js", "proactive-ui.js"], None, "proactive-ui"),
    "settings-structure": (HERE, ["lib.js", "settings-structure.js"], None, "settings-structure"),
    "settings-notify-appearance": (HERE, ["lib.js", "settings-notify-appearance.js"], None, "settings-notify-appearance"),
    "app-lock": (HERE, ["lib.js", "app-lock.js"], None, "app-lock"),
    "default-assistant": (HERE, ["lib.js", "default-assistant.js"], None, "default-assistant"),
    "connectors-mac": (HERE, ["lib.js", "connectors-common.js", "connectors-mac.js"], None, "connectors-mac"),
    "connectors-android": (HERE, ["lib.js", "connectors-common.js", "connectors-android.js"], None, "connectors-android"),
    "onboarding-empty@mac": (HERE / "onboarding-empty", ["../lib.js", "oe-common.js", "oe-mac.js"], None, "mac"),
    "onboarding-empty@android": (HERE / "onboarding-empty", ["../lib.js", "oe-common.js", "oe-android.js"], None, "android"),
}
for base, batches in {"soul-avatar-moods": ["moods-a", "moods-b"], "soul-avatar-actions": ["actions-a", "actions-b"],
                      "soul-avatar-pages-a": ["pages-a"], "soul-avatar-pages-b": ["pages-b"]}.items():
    for b in batches:
        PRESETS[f"{base}@{b}"] = (HERE, [f"out/soul-avatar-geom-{b}.js", "soul-avatar-lib.js", f"{base}.js"], None, f"{base}-{b}")
SHOT_KEYS = ("frames", "shots", "frame")  # 只截这些键下的节点（old / sortRemoved 等是旧帧）


def icon_prelude(code):
    """按脚本里出现的带引号概念名，从 design/icons/svg 取图形，生成 PI_SVG 和 PI()。"""
    rows = gen_icons.read_manifest()
    names = {r["concept"] for r in rows}
    used = set(re.findall(r"""["'`]([a-z0-9-]+)["'`]""", code))
    data = {}
    for r in rows:
        c = r["concept"]
        if c in used:
            data[c] = gen_icons.svg_paths(c)
        if r["fill"] and c + "-filled" in used:
            data[c + "-filled"] = gen_icons.filled_paths(c, {c: gen_icons.svg_paths(c)})
    js = ["// 统一图标集（design/icons/svg，Lucide 1.64.0 ISC + custom）；由 figma-proto.py 按用到的概念注入，不要手改",
          "const PI_SVG = " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";",
          f"const PI_STROKE = {gen_icons.STROKE};",
          "// 只允许 16 / 20 / 24 三档（docs/design/icons.md 规则 3）；颜色可传 hex 或 [hex, alpha]；概念名带 -filled 是实心选中态",
          "function PI(parent, k, size, col) {",
          "  if (![16, 20, 24].includes(size)) throw new Error(`图标 ${k} 尺寸 ${size} 不在 16/20/24`);",
          "  const d = PI_SVG[k]; if (!d) throw new Error(`图标 ${k} 不在统一图标集`);",
          "  const [hex, a] = Array.isArray(col) ? col : [col, 1], solidFill = k.endsWith(\"-filled\");",
          "  const body = d.map(p => `<path d=\"${p}\"/>`).join(\"\");",
          "  const n = figma.createNodeFromSvg(`<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"${size}\" height=\"${size}\" viewBox=\"0 0 24 24\" fill=\"${solidFill ? hex : \"none\"}\" fill-rule=\"evenodd\" stroke=\"${hex}\" stroke-width=\"${PI_STROKE}\" stroke-linecap=\"round\" stroke-linejoin=\"round\">${body}</svg>`);",
          "  n.name = \"图标/\" + k; parent.appendChild(n); n.opacity = a; return n;",
          "}", ""]
    unknown = sorted(u for u in re.findall(r"""\bPI\([^,]+,\s*["']([a-z0-9-]+)["']""", code) if u not in names and not u.endswith("-filled"))
    if unknown:
        sys.exit(f"脚本里有不在 manifest 的图标：{unknown}")
    return "\n".join(js)


def build(name):
    if name not in PRESETS and name.endswith("probe") and (HERE / f"{name}.js").exists():
        PRESETS[name] = (HERE, [f"{name}.js"], None, name)  # *-probe 只读脚本原样执行
    if name not in PRESETS:
        sys.exit(f"没有预设 {name}；可用：{', '.join(PRESETS)}")
    cwd, files, variant, out = PRESETS[name]
    if name.startswith("soul-avatar") and not (cwd / files[0]).exists():
        subprocess.run(["web/node_modules/.bin/rolldown", str(HERE.relative_to(ROOT) / "soul-avatar-gen.ts"), "--file", "/tmp/soul-gen.mjs", "--platform", "node"], cwd=ROOT, check=True)
        subprocess.run(["node", "/tmp/soul-gen.mjs"], cwd=ROOT, check=True)
    body = "".join((cwd / f).read_text() for f in files)
    code = (f'const VARIANT = "{variant}";\n' if variant else "") + icon_prelude(body) + body
    od = cwd / "out"; od.mkdir(exist_ok=True)
    src = od / f"{out}.js"; src.write_text(code)
    if len(code) > LIMIT:
        sys.exit(f"{src} 共 {len(code)} 字符，超过 use_figma 上限 {LIMIT}")
    return cwd, od, out, src


def frame_ids(res):
    found = []
    def walk(v, label):
        if isinstance(v, str):
            for m in re.finditer(r"\b\d+:\d+\b", v):
                found.append((label or v.replace(m.group(0), "").strip(), m.group(0)))
        elif isinstance(v, list):
            if len(v) >= 2 and isinstance(v[0], str) and re.fullmatch(r"\d+:\d+", v[0]) and isinstance(v[1], str):
                found.append((v[1], v[0])); return
            for x in v: walk(x, label)
        elif isinstance(v, dict):
            if isinstance(v.get("id"), str) and re.fullmatch(r"\d+:\d+", v["id"]):
                found.append((v.get("name") or label or v["id"], v["id"])); return
            for k, x in v.items(): walk(x, k)
    for k in SHOT_KEYS:
        if k in res: walk(res[k], None if k != "frame" else "frame")
    seen, outl = set(), []
    for lab, i in found:
        if i not in seen: seen.add(i); outl.append((lab, i))
    return outl


def main():
    name, shots = sys.argv[1], len(sys.argv) > 2 and sys.argv[2] == "shots"
    cwd, od, out, src = build(name)
    if os.environ.get("CHECK"):
        chk = od / f"{out}-check.js"; chk.write_text("(async () => {\n" + src.read_text() + "\n})")
        subprocess.run(["node", "--check", str(chk)], check=True); chk.unlink(); print("语法 OK", src, len(src.read_text())); return
    res_p = od / f"{out}-result.json"
    if not os.environ.get("SKIP_DRAW"):
        args = od / f"{out}-args.json"
        args.write_text(json.dumps({"codeFile": str(src), "skillNames": "resource:figma-use", "description": f"Puse 原型 {name}"}, ensure_ascii=False))
        r = subprocess.run(["node", str(CALL), "use_figma", str(args)], capture_output=True, text=True)
        args.unlink()
        (od / f"{out}-raw.txt").write_text(r.stdout + ("\n[stderr]\n" + r.stderr if r.stderr.strip() else ""))
        head, _, body = r.stdout.partition("\n")
        a, b = body.find("{"), body.rfind("}")
        try:
            if json.loads(head or "{}").get("isError"): raise ValueError
            res = json.loads(body[a:b + 1])
        except Exception:
            sys.exit("use_figma 失败：" + (r.stdout + r.stderr)[:1500])
        res_p.write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print("OK", res_p)
    if not shots: return
    res = json.loads(res_p.read_text())
    ids = frame_ids(res)
    resume = bool(os.environ.get("SKIP_DRAW"))  # 只截图时保留已有的图，补缺的
    if not resume:
        for p in od.glob(f"{out}--*.png"): p.unlink()
    items = [{"nodeId": i, "out": str(od / f"{out}--{n + 1:02d}.png")} for n, (_, i) in enumerate(ids)]
    todo = [it for it in items if not (resume and Path(it["out"]).exists())]
    (od / f"{out}-shots.txt").write_text("".join(f"{n + 1:02d}\t{lab}\t{i}\n" for n, (lab, i) in enumerate(ids)))
    if todo:
        jp = od / f"{out}-shot-args.json"; jp.write_text(json.dumps(todo))
        r = subprocess.run(["node", str(CALL), "batch_screenshot", str(jp)], capture_output=True, text=True)
        if r.returncode: print("截图有失败：" + r.stdout[-400:] + r.stderr[-400:])
        jp.unlink()
    got = sum(Path(it["out"]).exists() for it in items)
    print(got, "/", len(items), "张截图")
    if got < len(items): sys.exit(1)


if __name__ == "__main__":
    main()
