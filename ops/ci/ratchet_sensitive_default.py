#!/usr/bin/env python3
# 拦截写路径和数据类敏感字段的弱默认值，只减不增。
# 用法：python3 ops/ci/ratchet_sensitive_default.py [--init|--update]。
# 只需 Python 标准库；--root/--baseline 可用于独立测试。
from __future__ import annotations

import argparse
import ast
from collections import Counter
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / 'ops/ci/sensitive_default_baseline.json'
SENSITIVE = re.compile(r'(^|_)(id|ids|sid|session|run|attempt|token|params|constraints?|readonly|read_only|intent|provider|prov|model|mdl|budget|ctx|origin|via|principal|approval|grant|scope|role|owner|user|node|device|cmid|turn|task|source|src|prio|priority|tier|allow|policy|trust|auth|parent|delegation)($|_)')
READ = re.compile(r'^(get|list|find|query|count|latest|read|peek|lookup|has|is)(_|$)')
CLIENT_NAMES = r'(?:cmid|sessionId|runId|deviceId|nodeId|owner|origin|via|parent|constraints|params|approval|scope|provider|model|allow)'
CLIENT_DEFAULT = re.compile(r'\b(' + CLIENT_NAMES + r')\s*(?:\??\s*:\s*[^=\n]+?)?\s*=\s*(null\b|undefined\b|emptyList\(\)|emptyMap\(\)|JsonObject\(emptyMap\(\)\)|(?:ChatLogic\.)?newCmid\(\)|[\'\"]{2})')


def weak(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return node.value is None or node.value == '' or (type(node.value) is int and node.value == 0) or node.value in ('chat', 'never')
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return not node.elts
    if isinstance(node, ast.Dict):
        return not node.keys
    if isinstance(node, ast.Name):
        return node.id == 'USER'
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Constant) and node.slice.value == 0
    if isinstance(node, ast.Call):
        name = ast.unparse(node.func).split('.')[-1]
        if name == 'field':
            return any((k.arg == 'default' and weak(k.value)) or (k.arg == 'default_factory' and ast.unparse(k.value) in ('dict', 'list')) for k in node.keywords)
        return name.startswith(('new', 'uuid')) or name in ('dict', 'list') and not node.args and not node.keywords
    return False


def scan_python(source: str, path: str) -> Counter:
    lines, hits = source.splitlines(), Counter()

    def add(scope, name, value, kind):
        if not SENSITIVE.search(name) or not weak(value):
            return
        if re.search(r'#\s*default-ok:\s*\S', lines[value.lineno - 1]):
            return
        hits[f'{path}:{scope}:{kind}:{name}={ast.unparse(value)}'] += 1

    def visit(node, scope=''):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = f'{scope}.{node.name}'.strip('.')
            if not READ.match(node.name.lstrip('_')):
                args = node.args
                pairs = list(zip((args.posonlyargs + args.args)[-len(args.defaults):], args.defaults)) if args.defaults else []
                pairs += [(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None]
                for arg, default in pairs:
                    add(scope, arg.arg, default, 'param')
        elif isinstance(node, ast.ClassDef):
            scope = f'{scope}.{node.name}'.strip('.')
            data = any(ast.unparse(x).split('(')[0].split('.')[-1] == 'dataclass' for x in node.decorator_list) or any(ast.unparse(x).split('.')[-1] in ('BaseModel', 'TypedDict', 'NamedTuple') for x in node.bases)
            if data:
                for field in node.body:
                    if isinstance(field, ast.AnnAssign) and isinstance(field.target, ast.Name) and field.value is not None:
                        add(scope, field.target.id, field.value, 'field')
        for child in ast.iter_child_nodes(node):
            visit(child, scope)
    visit(ast.parse(source))
    return hits



def scan_client(source: str, path: str) -> Counter:
    hits, seen = Counter(), set()
    offset = 0
    for line in source.splitlines(keepends=True):
        if not re.match(r'\s*(//|\*|const |let |private (var|val) |var )', line) and not re.search(r'//\s*default-ok:\s*\S', line):
            for m in CLIENT_DEFAULT.finditer(line):
                if ':' in m.group(0).split('=')[0] or re.match(r'\s*(private\s+)?async\s+\w+\(', line):
                    seen.add(offset + m.start())
                    hits[f'{path}:{m.group(0)}'] += 1
        offset += len(line)
    # TS 无类型的参数也可跨行；只看 async 声明，不能把 Kotlin 调用处具名实参算成默认值。
    for header in re.finditer(r'\basync\s+\w+\s*\(', source):
        depth, end = 1, header.end()
        while end < len(source) and depth:
            depth += (source[end] == '(') - (source[end] == ')')
            end += 1
        for m in CLIENT_DEFAULT.finditer(source, header.end(), end):
            if m.start() not in seen:
                line = source[source.rfind('\n', 0, m.start()) + 1:source.find('\n', m.end()) if '\n' in source[m.end():] else len(source)]
                if not re.search(r'//\s*default-ok:\s*\S', line):
                    hits[f'{path}:{m.group(0)}'] += 1
    return hits


def scan(root: Path) -> dict[str, int]:
    hits = Counter()
    for p in sorted((root / 'core/src/pam').rglob('*.py')):
        hits.update(scan_python(p.read_text(encoding="utf-8"), p.relative_to(root).as_posix()))
    for folder, suffixes in [('web/src', ('.ts', '.tsx')), ('android/app/src/main', ('.kt',))]:
        for p in sorted((root / folder).rglob('*')):
            if p.suffix not in suffixes:
                continue
            hits.update(scan_client(p.read_text(encoding="utf-8"), p.relative_to(root).as_posix()))
    return dict(sorted(hits.items()))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root', type=Path, default=ROOT)
    ap.add_argument('--baseline', type=Path, default=BASE)
    ap.add_argument('--init', action='store_true')
    ap.add_argument('--update', action='store_true')
    a = ap.parse_args(argv)
    cur = scan(a.root)
    if a.init:
        if a.baseline.exists():
            print('基线已存在，只能 --update 调小')
            return 1
        base = cur
    else:
        base = json.loads(a.baseline.read_text(encoding="utf-8"))
    bad = [k for k, n in cur.items() if n > base.get(k, 0)]
    for k in bad:
        print(f'新增敏感默认值：{k}')
    print(f'敏感默认值 {sum(cur.values())}（基线 {sum(base.values())}），新增 {len(bad)}')
    if bad:
        return 1
    if a.init or a.update:
        a.baseline.write_text(json.dumps(cur, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
