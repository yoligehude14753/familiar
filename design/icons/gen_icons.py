#!/usr/bin/env python3
# 干什么：Familiar 图标唯一来源 design/icons/svg/*.svg → 生成 web/src/components/Icon.tsx 和 Android ui/FamiliarIcons.kt（幂等，重复跑结果相同）。
# 怎么跑：python3 design/icons/gen_icons.py [--import <lucide-static 包目录>]；--import 按 manifest.tsv 从 Lucide 拷 SVG（custom 不动），不带参数只生成代码。
# 需要：Python 3.9+（只用标准库）；导入时需要 lucide-static 包（npm pack lucide-static@1.64.0 后解压，ISC 许可，见 design/icons/LICENSE-lucide.txt）。
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

# ---- 参数（改这里即可）----
STROKE = 1.75         # 24 网格上的描边宽度，所有图标统一
WEB_DEFAULT = 20      # web 默认尺寸 px（16 / 20 / 24 三档）
ROOT = Path(__file__).resolve().parents[2]
ICON_DIR = Path(__file__).resolve().parent
SVG_DIR = ICON_DIR / 'svg'
MANIFEST = ICON_DIR / 'manifest.tsv'
WEB_OUT = ROOT / 'web/src/components/Icon.tsx'
DOC = ROOT / 'docs/design/icons.md'  # 其中 <!-- icons:table --> 段由脚本重写
KT_OUT = ROOT / 'android/app/src/main/java/dev/yoli/pam/ui/FamiliarIcons.kt'
MIRROR = {'back', 'chev', 'reply', 'undo', 'send-left'}  # RTL 下需要镜像的方向性图标

NUM = r'-?\d*\.?\d+(?:e-?\d+)?'


def read_manifest():
    rows = []
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        concept, source, fill, use = (line.split('\t') + ['', '', ''])[:4]
        rows.append({'concept': concept, 'source': source, 'fill': fill == '1', 'use': use})
    return rows


def do_import(pkg: Path):
    src = pkg / 'icons'
    ver = re.search(r'"version":\s*"([^"]+)"', (pkg / 'package.json').read_text(encoding="utf-8")).group(1)
    for r in read_manifest():
        if not r['source'].startswith('lucide:'):
            continue
        name = r['source'].split(':', 1)[1]
        shutil.copyfile(src / f'{name}.svg', SVG_DIR / f"{r['concept']}.svg")
    shutil.copyfile(pkg / 'LICENSE', ICON_DIR / 'LICENSE-lucide.txt')
    (ICON_DIR / 'LUCIDE_VERSION').write_text(ver + '\n', encoding="utf-8")


def f(v):
    return float(v)


def n(x):
    s = f'{x:.3f}'.rstrip('0').rstrip('.')
    return '0' if s in ('-0', '') else s


def shape_to_d(el):
    tag = el.tag.split('}')[-1]
    a = el.attrib
    if tag == 'path':
        return a['d']
    if tag in ('circle', 'ellipse'):
        cx, cy = f(a.get('cx', 0)), f(a.get('cy', 0))
        rx = f(a['r']) if tag == 'circle' else f(a['rx'])
        ry = f(a['r']) if tag == 'circle' else f(a['ry'])
        return (f'M{n(cx - rx)} {n(cy)}a{n(rx)} {n(ry)} 0 1 0 {n(2 * rx)} 0'
                f'a{n(rx)} {n(ry)} 0 1 0 {n(-2 * rx)} 0Z')
    if tag == 'rect':
        x, y, w, h = f(a.get('x', 0)), f(a.get('y', 0)), f(a['width']), f(a['height'])
        rx = f(a.get('rx', a.get('ry', 0)))
        ry = f(a.get('ry', a.get('rx', 0)))
        rx, ry = min(rx, w / 2), min(ry, h / 2)
        if not rx:
            return f'M{n(x)} {n(y)}h{n(w)}v{n(h)}h{n(-w)}Z'
        return (f'M{n(x + rx)} {n(y)}h{n(w - 2 * rx)}a{n(rx)} {n(ry)} 0 0 1 {n(rx)} {n(ry)}'
                f'v{n(h - 2 * ry)}a{n(rx)} {n(ry)} 0 0 1 {n(-rx)} {n(ry)}h{n(-(w - 2 * rx))}'
                f'a{n(rx)} {n(ry)} 0 0 1 {n(-rx)} {n(-ry)}v{n(-(h - 2 * ry))}a{n(rx)} {n(ry)} 0 0 1 {n(rx)} {n(-ry)}Z')
    if tag == 'line':
        return f"M{a['x1']} {a['y1']}L{a['x2']} {a['y2']}"
    if tag in ('polyline', 'polygon'):
        pts = re.findall(NUM, a['points'])
        pairs = [f'{pts[i]} {pts[i + 1]}' for i in range(0, len(pts), 2)]
        return 'M' + 'L'.join(pairs) + ('Z' if tag == 'polygon' else '')
    raise ValueError(f'未支持的 SVG 元素 <{tag}>')


def svg_paths(concept):
    root = ET.fromstring(re.sub(r'<!--.*?-->', '', (SVG_DIR / f'{concept}.svg').read_text(encoding="utf-8"), flags=re.S))
    if root.attrib.get('viewBox', '0 0 24 24') != '0 0 24 24':
        raise ValueError(f'{concept}.svg 必须是 24×24 viewBox')
    return [' '.join(shape_to_d(el).split()) for el in root.iter() if el is not root]


def filled_paths(concept, data):
    """实心态图形：有 svg/<概念>.filled.svg 就用它（线条细节要镂空的图标，evenodd），否则直接把线性图形填实。"""
    if (SVG_DIR / f'{concept}.filled.svg').exists():
        return svg_paths(f'{concept}.filled')
    return data[concept]



def camel(s):
    p = s.split('-')
    return p[0] + ''.join(x.title() for x in p[1:])


def gen_web(rows, data):
    lines = [
        '// 由 design/icons/gen_icons.py 生成，不要手改；加图标：在 design/icons/manifest.tsv 加一行再跑脚本。见 docs/design/icons.md。',
        f'// 图标集：Lucide（ISC，版本见 design/icons/LUCIDE_VERSION）+ 少量同规则自绘；24 网格，描边 {STROKE}，圆头圆角。',
        "export { Avatar } from './Avatar'",
        '',
        '/** 每个概念一组 SVG 子路径（24×24）。 */',
        'const P: Record<string, string[]> = {',
    ]
    for r in rows:
        ds = ', '.join(repr(d) for d in data[r['concept']])
        lines.append(f"  {repr(r['concept'])}: [{ds}], // {r['use']}")
    lines += [
        '}',
        '',
        '/** 实心（选中）态图形：有 svg/<概念>.filled.svg 的用它（镂空细节，evenodd），其余同线性图形填实。 */',
        'const F: Record<string, string[]> = {',
    ]
    for r in rows:
        if r['fill'] and r['filled'] != data[r['concept']]:
            ds = ', '.join(repr(d) for d in r['filled'])
            lines.append(f"  {repr(r['concept'])}: [{ds}],")
    lines += [
        '}',
        '',
        '/** 只有这些概念有实心（选中）态。 */',
        'const FILLABLE = new Set([' + ', '.join(repr(r['concept']) for r in rows if r['fill']) + '])',
        '',
        'export type IconName = keyof typeof P',
        '',
        f'/** 尺寸只用 16 / 20 / 24（默认 {WEB_DEFAULT}）；颜色跟随 currentColor。 */',
        'export function Icon({ name, size, fill }: { name: IconName | string; size?: 16 | 20 | 24 | number; fill?: boolean }) {',
        '  const s = size ?? %d' % WEB_DEFAULT,
        '  const solid = !!fill && FILLABLE.has(name)',
        '  return (',
        "    <svg className=\"ico\" viewBox=\"0 0 24 24\" width={s} height={s} fill={solid ? 'currentColor' : 'none'} stroke=\"currentColor\"",
        f'      strokeWidth={{{STROKE}}} strokeLinecap="round" strokeLinejoin="round" fillRule="evenodd" aria-hidden="true">',
        '      {((solid && F[name]) || P[name] || P.ring).map((d, i) => <path key={i} d={d} />)}',
        '    </svg>',
        '  )',
        '}',
        '',
    ]
    return '\n'.join(lines)


def gen_kt(rows, data):
    out = [
        '// 由 design/icons/gen_icons.py 生成，不要手改；加图标：在 design/icons/manifest.tsv 加一行再跑脚本。见 docs/design/icons.md。',
        f'// 图标集：Lucide（ISC，版本见 design/icons/LUCIDE_VERSION）+ 少量同规则自绘；24 网格，描边 {STROKE}，圆头圆角。',
        '// 用法：Icon(FamiliarIcons.chat, desc, tint = Muse.text)；尺寸只用 16 / 20 / 24 dp，点按区域至少 44dp。',
        'package dev.yoli.pam.ui',
        '',
        'import androidx.compose.ui.graphics.Color',
        'import androidx.compose.ui.graphics.PathFillType',
        'import androidx.compose.ui.graphics.SolidColor',
        'import androidx.compose.ui.graphics.StrokeCap',
        'import androidx.compose.ui.graphics.StrokeJoin',
        'import androidx.compose.ui.graphics.vector.ImageVector',
        'import androidx.compose.ui.graphics.vector.addPathNodes',
        'import androidx.compose.ui.unit.dp',
        '',
        'object FamiliarIcons {',
    ]
    for r in rows:
        c, k = r['concept'], camel(r['concept'])
        mir = 'true' if c in MIRROR else 'false'
        ds = ', '.join('"' + d + '"' for d in data[c])
        out.append(f'    /** {r["use"]} */')
        out.append(f'    val {k}: ImageVector by lazy {{ build("{c}", false, {mir}, {ds}) }}')
        if r['fill']:
            fds = ', '.join('"' + d + '"' for d in r['filled'])
            out.append(f'    val {k}Filled: ImageVector by lazy {{ build("{c}.filled", true, {mir}, {fds}) }}')
    out += [
        '',
        '    private fun build(name: String, filled: Boolean, mirror: Boolean, vararg d: String): ImageVector {',
        '        val b = ImageVector.Builder(name, 24.dp, 24.dp, 24f, 24f, autoMirror = mirror)',
        '        for (p in d) b.addPath(',
        '            addPathNodes(p), pathFillType = PathFillType.EvenOdd,',
        '            fill = if (filled) SolidColor(Color.Black) else null,',
        f'            stroke = SolidColor(Color.Black), strokeLineWidth = {STROKE}f,',
        '            strokeLineCap = StrokeCap.Round, strokeLineJoin = StrokeJoin.Round,',
        '        )',
        '        return b.build()',
        '    }',
        '}',
        '',
    ]
    return '\n'.join(out)


def main():
    if len(sys.argv) > 2 and sys.argv[1] == '--import':
        do_import(Path(sys.argv[2]).expanduser())
    rows = read_manifest()
    data = {}
    for r in rows:
        p = SVG_DIR / f"{r['concept']}.svg"
        if not p.exists():
            sys.exit(f'缺 {p}：custom 图标要先手绘，lucide 图标要先 --import')
        data[r['concept']] = svg_paths(r['concept'])
    for r in rows:
        r['filled'] = filled_paths(r['concept'], data) if r['fill'] else None
    WEB_OUT.write_text(gen_web(rows, data), encoding="utf-8")
    if DOC.exists():
        doc = DOC.read_text(encoding="utf-8")
        a, b = '<!-- icons:table -->', '<!-- /icons:table -->'
        tbl = ['| 概念（web `name`） | Android | 来源 | 实心态 | 用在哪 |', '|---|---|---|---|---|']
        tbl += [f"| `{r['concept']}` | `FamiliarIcons.{camel(r['concept'])}` | {r['source'].replace('lucide:', 'Lucide `') + ('`' if r['source'].startswith('lucide:') else '')} | {'有' if r['fill'] else ''} | {r['use']} |" for r in rows]
        if a in doc and b in doc:
            DOC.write_text(doc[:doc.index(a) + len(a)] + '\n' + '\n'.join(tbl) + '\n' + doc[doc.index(b):], encoding="utf-8")
    KT_OUT.write_text(gen_kt(rows, data), encoding="utf-8")
    print(f'{len(rows)} 个图标 → {WEB_OUT.relative_to(ROOT)}、{KT_OUT.relative_to(ROOT)}')


if __name__ == '__main__':
    main()
