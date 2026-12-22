#!/usr/bin/env python3
# Derive a block-level dataflow graph from real RTL and render it as an SVG diagram.
# Run: python3 -I scripts/rtl_dataflow.py run --fixture fixtures --out references/local-run
# Icarus Verilog elaborates the design; the elaborated vvp netlist gives the instance
# hierarchy, port directions and every net driver. Each block input port is traced back
# through glue logic in the parent scope to the block output ports that feed it. A full
# VCD dump of the same design then confirms pure wire links by shared VCD identifiers.
import argparse
import hashlib
import html
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

LABEL = re.compile(r'\b(L_0x[0-9a-f]+|v0x[0-9a-f]+_\d+)')
SCOPE = re.compile(r'^\s*(S_0x[0-9a-f]+) \.scope (\w+), "([^"]+)" "([^"]+)"[^;]*?(?:, (S_0x[0-9a-f]+))?;$')
PORT = re.compile(r'^\s*\.port_info \d+ /(\w+) \d+ "([^"]+)"')
NET = re.compile(r'^\s*(v0x[0-9a-f]+_\d+) \.net\S* "([^"]+)", [-\d]+ [-\d]+, (\S+?);')
NODE = re.compile(r'^\s*(L_0x[0-9a-f]+)(?:/\w+)? (\.\S+)(.*);$')


def statements(text):
    """Yield vvp statements. Icarus writes one statement per line, often with a trailing
    comment after the semicolon such as `;  1 drivers`, so the line is the statement."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith('#') and not stripped.startswith(':'):
            yield line


class Netlist:
    def __init__(self, text):
        self.scopes = {}
        self.node_inputs = {}
        self.net_driver = {}
        current = None
        for line in statements(text):
            match = SCOPE.match(line)
            if match:
                current = match.group(1)
                self.scopes[current] = {'kind': match.group(2), 'name': match.group(3), 'type': match.group(4),
                                        'parent': match.group(5), 'ports': {}, 'nets': {}}
                continue
            match = PORT.match(line)
            if match and current:
                self.scopes[current]['ports'][match.group(2)] = match.group(1).lower()
                continue
            match = NET.match(line)
            if match and current:
                self.scopes[current]['nets'][match.group(2)] = match.group(3)
                self.net_driver[match.group(1)] = match.group(3)
                continue
            match = NODE.match(line)
            if match:
                self.node_inputs[match.group(1)] = LABEL.findall(match.group(3))

    def path(self, scope):
        names = []
        while scope:
            names.append(self.scopes[scope]['name'])
            scope = self.scopes[scope]['parent']
        return '.'.join(reversed(names))

    def top(self):
        tops = [s for s, v in self.scopes.items() if v['kind'] == 'module' and v['parent'] is None]
        if len(tops) != 1:
            raise ValueError(f'expected exactly one top module, found {len(tops)}')
        return tops[0]

    def module_depth(self, scope):
        depth, parent = 0, self.scopes[scope]['parent']
        while parent:
            depth += self.scopes[parent]['kind'] == 'module'
            parent = self.scopes[parent]['parent']
        return depth

    def blocks(self):
        """Module instances directly below the top module, generate scopes allowed in between."""
        return [s for s, v in self.scopes.items() if v['kind'] == 'module' and v['parent'] and self.module_depth(s) == 1]


def trace_sources(netlist, start, outputs, limit=10000):
    """Walk drivers backwards from a label and collect block output ports reached."""
    found, seen, stack = set(), set(), [start]
    while stack and len(seen) < limit:
        label = stack.pop()
        if label in seen:
            continue
        seen.add(label)
        if label in outputs:
            found.add(outputs[label])
            continue
        if label.startswith('v0x'):
            if label in netlist.net_driver:
                stack.append(netlist.net_driver[label])
            continue
        stack.extend(netlist.node_inputs.get(label, []))
    return found


def extract(netlist):
    top = netlist.top()
    top_path = netlist.path(top)
    blocks = netlist.blocks()
    short = {b: netlist.path(b)[len(top_path) + 1:] for b in blocks}
    outputs = {}
    for block in blocks:
        info = netlist.scopes[block]
        for port, direction in info['ports'].items():
            if direction == 'output' and port in info['nets']:
                outputs[info['nets'][port]] = f'{short[block]}.{port}'
    edges, direct = set(), set()
    for block in blocks:
        info = netlist.scopes[block]
        for port, direction in info['ports'].items():
            if direction != 'input' or port not in info['nets']:
                continue
            driver = info['nets'][port]
            for source in trace_sources(netlist, driver, outputs):
                edge = (source, f'{short[block]}.{port}')
                edges.add(edge)
                if outputs.get(driver) == source:
                    direct.add(edge)
    counts = Counter(netlist.scopes[b]['type'] for b in blocks)
    nested = Counter(v['type'] for s, v in netlist.scopes.items()
                     if v['kind'] == 'module' and v['parent'] and netlist.module_depth(s) > 1)
    return {'top': netlist.scopes[top]['name'], 'blocks': {short[b]: netlist.scopes[b]['type'] for b in blocks},
            'block_instances': dict(counts), 'nested_instances': dict(nested),
            'edges': sorted([list(e) for e in edges]), 'direct_wire_edges': sorted([list(e) for e in direct])}


def vcd_signals(path):
    """Map hierarchical names to (identifier code, collapsed value changes) from a full VCD."""
    head, _, body = Path(path).read_text(encoding="utf-8").partition('$enddefinitions')
    scope, names, changes = [], {}, defaultdict(list)
    for line in head.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == '$scope':
            scope.append(parts[2])
        elif parts[0] == '$upscope':
            scope.pop()
        elif parts[0] == '$var':
            names['.'.join(scope[1:] + [parts[4]])] = parts[3]
    time, tokens = 0, body.split()
    index = 1 if tokens and tokens[0] == '$end' else 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token[0] == '#':
            time = int(token[1:])
            continue
        if token[0] in 'bBrR':
            ident, value = tokens[index], token[1:].lower().lstrip('0') or '0'
            index += 1
        elif token[0] in '01xzXZ':
            ident, value = token[1:], token[0].lower()
        else:
            continue
        events = changes[ident]
        if not events or events[-1][1] != value:
            events.append((time, value))
    return {name: (ident, changes[ident]) for name, ident in names.items()}


def block_cycles(graph):
    """Elementary cycles between distinct blocks, ignoring per-block self loops."""
    adjacency = defaultdict(set)
    for source, target in graph['edges']:
        a, b = source.rsplit('.', 1)[0], target.rsplit('.', 1)[0]
        if a != b:
            adjacency[a].add(b)
    nodes = sorted(set(adjacency) | {n for v in adjacency.values() for n in v})
    cycles = []

    def walk(start, node, path, visited):
        for nxt in sorted(adjacency[node]):
            if nxt == start:
                cycles.append(path[:])
            elif nxt not in visited and nodes.index(nxt) > nodes.index(start):
                visited.add(nxt)
                path.append(nxt)
                walk(start, nxt, path, visited)
                path.pop()
                visited.discard(nxt)

    for start in nodes:
        walk(start, start, [start], {start})
    return cycles


def render_svg(graph, title):
    blocks = sorted(graph['blocks'], key=lambda b: (b.split('.')[0], b))
    groups = defaultdict(list)
    for name in blocks:
        groups[name.split('.')[0]].append(name)
    group_names = sorted(groups)
    # radius + box_w / 2 + margin must stay inside width / 2 so side boxes are not clipped
    box_w, box_h, margin, radius = 168, 46, 24, 290
    width = int(2 * (radius + box_w / 2 + margin))
    height = int(2 * (radius + box_h / 2 + margin)) + 80
    cx, cy = width / 2, (height + 80) / 2
    centers = {}
    count = len(blocks)
    order = [name for group in group_names for name in sorted(groups[group], key=lambda n: n.endswith('arb'))]
    for index, name in enumerate(order):
        angle = -math.pi / 2 + 2 * math.pi * index / count
        centers[name] = (cx + radius * math.cos(angle), cy + radius * math.sin(angle))
    links = defaultdict(list)
    for source, target in graph['edges']:
        a, b = source.rsplit('.', 1)[0], target.rsplit('.', 1)[0]
        if a != b:
            links[(a, b)].append(f"{source.rsplit('.', 1)[1]} to {target.rsplit('.', 1)[1]}")
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="t d">',
             f'<title id="t">{html.escape(title)}</title>',
             f'<desc id="d">Block level dataflow of {len(blocks)} instances and {len(links)} directed block links derived from the elaborated RTL netlist.</desc>',
             '<defs><marker id="arrow" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#334155"/></marker>'
             '<marker id="arrowb" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#b45309"/></marker></defs>',
             '<rect width="100%" height="100%" fill="#ffffff"/>',
             f'<text x="24" y="36" font-family="Helvetica, Arial, sans-serif" font-size="20" fill="#0f172a">{html.escape(title)}</text>',
             '<text x="24" y="60" font-family="Helvetica, Arial, sans-serif" font-size="13" fill="#475569">Dark arrows carry data and valid. Amber arrows carry ready or credit. Each arrow is a traced RTL port path.</text>']

    def edge_point(a, b):
        (x1, y1), (x2, y2) = centers[a], centers[b]
        dx, dy = x2 - x1, y2 - y1
        scale = min((box_w / 2) / abs(dx) if dx else 1e9, (box_h / 2) / abs(dy) if dy else 1e9)
        return x1 + dx * scale, y1 + dy * scale

    for (a, b), labels in sorted(links.items()):
        backward = all(any(k in l.split(' to ')[0] for k in ('ready', 'depth')) for l in labels)
        (x1, y1), (x2, y2) = edge_point(a, b), edge_point(b, a)
        # Offset along the normal of the canonical pair direction, so the forward and
        # the backward arrow between the same two blocks sit on opposite sides.
        low, high = sorted((a, b))
        (px, py), (qx, qy) = centers[low], centers[high]
        nx, ny = (qy - py), -(qx - px)
        norm = math.hypot(nx, ny) or 1
        offset = 7 if backward else -7
        x1, y1, x2, y2 = x1 + nx / norm * offset, y1 + ny / norm * offset, x2 + nx / norm * offset, y2 + ny / norm * offset
        colour, marker = ('#b45309', 'arrowb') if backward else ('#334155', 'arrow')
        tip = html.escape(f'{a} to {b}: ' + ', '.join(sorted(labels)))
        parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{colour}" stroke-width="2" marker-end="url(#{marker})"><title>{tip}</title></line>')
    for name in order:
        x, y = centers[name]
        kind = graph['blocks'][name]
        fill = '#e0f2fe' if kind == 'axis_fifo' else '#fef3c7'
        parts.append(f'<g><title>{html.escape(name + " (" + kind + ")")}</title>'
                     f'<rect x="{x - box_w / 2:.1f}" y="{y - box_h / 2:.1f}" width="{box_w}" height="{box_h}" rx="8" fill="{fill}" stroke="#0f172a" stroke-width="1.5"/>'
                     f'<text x="{x:.1f}" y="{y - 4:.1f}" text-anchor="middle" font-family="Helvetica, Arial, sans-serif" font-size="14" fill="#0f172a">{html.escape(name)}</text>'
                     f'<text x="{x:.1f}" y="{y + 14:.1f}" text-anchor="middle" font-family="Menlo, monospace" font-size="11" fill="#334155">{html.escape(kind)}</text></g>')
    parts.append('</svg>')
    return '\n'.join(parts) + '\n'


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run_tool(command, cwd, log):
    process = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
    log.append({'command': [Path(command[0]).name] + command[1:], 'returncode': process.returncode,
                'stdout_tail': process.stdout.splitlines()[-3:], 'stderr_tail': process.stderr.splitlines()[-3:]})
    if process.returncode:
        raise RuntimeError(f'{Path(command[0]).name} exited {process.returncode}')
    return process.stdout


def check_expected(graph, expected, vcd_check):
    checks = {
        'top': graph['top'] == expected['top'],
        'block_instances': graph['block_instances'] == expected['block_instances'],
        'nested_instances': graph['nested_instances'] == expected['nested_instances'],
        'edge_count': len(graph['edges']) == expected['edge_count'],
        'edges': graph['edges'] == expected['edges'],
        'block_cycles': sorted(graph['block_cycles']) == sorted(expected['block_cycles']),
        'direct_wire_edges_confirmed_in_vcd': vcd_check['checked'] > 0 and not vcd_check['mismatched'],
    }
    missing = [e for e in expected['edges'] if e not in graph['edges']]
    extra = [e for e in graph['edges'] if e not in expected['edges']]
    return {'passed': all(checks.values()), 'checks': checks, 'missing_edges': missing, 'extra_edges': extra}


def run_fixture(fixture, out):
    config = json.loads((fixture / 'design-case.json').read_text(encoding="utf-8"))
    compiler, runner = shutil.which('iverilog'), shutil.which('vvp')
    if not compiler or not runner:
        raise RuntimeError('iverilog and vvp must be on PATH')
    out.mkdir(parents=True, exist_ok=True)
    log = []
    with tempfile.TemporaryDirectory(prefix='rtl-dataflow-') as temp:
        work = Path(temp)
        names = []
        for source in config['sources']:
            shutil.copyfile(fixture / source, work / Path(source).name)
            names.append(Path(source).name)
        defines = [f'-D{d}' for d in config.get('defines', [])]
        run_tool([compiler, '-g2012', *defines, '-s', config['top'], '-o', 'design.vvp', *names], work, log)
        netlist = Netlist((work / 'design.vvp').read_text(encoding="utf-8"))
        sim = run_tool([runner, '-n', 'design.vvp', *config.get('plusargs', []), '+vcd=full.vcd'], work, log)
        (out / 'simulation.log').write_text(sim, encoding="utf-8")
        signals = vcd_signals(work / 'full.vcd')
    graph = extract(netlist)
    graph['block_cycles'] = block_cycles(graph)
    mismatched, checked, shared = [], 0, 0
    for source, target in graph['direct_wire_edges']:
        checked += 1
        a, b = signals.get(source), signals.get(target)
        if a is None or b is None:
            mismatched.append([source, target, 'not in VCD'])
        elif a[0] == b[0]:
            shared += 1
        elif a[1] != b[1]:
            mismatched.append([source, target, 'value changes differ'])
    vcd_check = {'checked': checked, 'shared_identifier': shared, 'mismatched': mismatched,
                 'method': 'each pure wire link must share one VCD identifier code or carry an identical value change stream in a full dump of the top'}
    graph['vcd_check'] = vcd_check
    (out / 'dataflow-graph.json').write_text(json.dumps(graph, indent=2) + '\n', encoding="utf-8")
    (out / 'microarchitecture.svg').write_text(render_svg(graph, config.get('title', graph['top'])), encoding="utf-8")
    report = {'status': 'extracted', 'top': graph['top'], 'block_instances': graph['block_instances'],
              'nested_instances': graph['nested_instances'], 'edge_count': len(graph['edges']),
              'direct_wire_edges': len(graph['direct_wire_edges']), 'block_cycles': graph['block_cycles'],
              'vcd_check': {'checked': checked, 'shared_identifier': shared, 'mismatched': len(mismatched)}, 'steps': log}
    if config.get('expected'):
        report['acceptance'] = check_expected(graph, json.loads((fixture / config['expected']).read_text(encoding="utf-8")), vcd_check)
        if not report['acceptance']['passed']:
            report['status'] = 'acceptance_failed'
    report['outputs_sha256'] = {p.name: sha256(p) for p in sorted(out.iterdir())
                                if p.name in ('dataflow-graph.json', 'microarchitecture.svg', 'simulation.log')}
    (out / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description='RTL block dataflow extraction and diagram')
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('run')
    run.add_argument('--fixture', type=Path, required=True)
    run.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        report = run_fixture(args.fixture.resolve(), args.out.resolve())
        report.update(operation='rtl_dataflow_run', familiar_run=False)
        print(json.dumps({k: v for k, v in report.items() if k != 'steps'}, indent=2))
        return 0 if report['status'] == 'extracted' else 1
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({'operation': 'rtl_dataflow_run', 'status': 'blocked', 'error': str(error), 'familiar_run': False}))
        return 2


if __name__ == '__main__':
    sys.exit(main())
