#!/usr/bin/env python3
# Detect credit deadlock from real RTL simulation traces by building a wait-for graph.
# Run: python3 -I scripts/deadlock_analyze.py run --fixture fixtures --out references/local-run
# For every case in fixtures/deadlock-cases.json the script compiles the ring RTL with
# Icarus Verilog, simulates it with a full VCD dump, samples each clock edge and adds an
# edge A -> B whenever resource A holds a packet it cannot hand to B because B refuses it.
# A deadlock is a wait-for cycle whose every edge stays blocked from its formation to the
# end of the trace for at least the configured number of cycles. Standard library only.
import argparse
import bisect
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path


class Trace:
    """VCD reader keeping per-identifier value changes, names relative to the top scope."""

    def __init__(self, path):
        head, sep, body = Path(path).read_text(encoding="utf-8").partition('$enddefinitions')
        if not sep:
            raise ValueError('not a VCD file')
        scope, self.ids, self.width, self.changes = [], {}, {}, defaultdict(list)
        for line in head.splitlines():
            parts = line.split()
            if not parts:
                continue
            if parts[0] == '$scope':
                scope.append(parts[2])
            elif parts[0] == '$upscope':
                scope.pop()
            elif parts[0] == '$var':
                self.ids['.'.join(scope[1:] + [parts[4]])] = parts[3]
                self.width[parts[3]] = int(parts[2])
        time, tokens = 0, body.split()
        index = 1 if tokens and tokens[0] == '$end' else 0
        while index < len(tokens):
            token = tokens[index]
            index += 1
            if token[0] == '#':
                time = int(token[1:])
            elif token[0] in '01xzXZ':
                self._add(token[1:], time, token[0].lower())
            elif token[0] in 'bBrR':
                self._add(tokens[index], time, token[1:].lower())
                index += 1
        self.times = {i: [t for t, _ in v] for i, v in self.changes.items()}

    def _add(self, ident, time, value):
        events = self.changes[ident]
        if events and events[-1][0] == time:
            events[-1] = (time, value)
        else:
            events.append((time, value))

    def before(self, name, time):
        """Value just before `time`, which is what a flop samples at an edge at `time`."""
        ident = self.ids[name]
        position = bisect.bisect_left(self.times[ident], time) - 1
        if position < 0:
            return 'x' * self.width[ident]
        value = self.changes[ident][position][1]
        return value.rjust(self.width[ident], '0')

    def bit(self, name, time, index=0):
        value = self.before(name, time)
        return value[len(value) - 1 - index] == '1'

    def number(self, name, time):
        value = self.before(name, time)
        return int(value, 2) if set(value) <= {'0', '1'} else None

    def rising_edges(self, name):
        edges, previous = [], 'x'
        ident = self.ids[name]
        for time, value in self.changes[ident]:
            if previous == '0' and value == '1':
                edges.append(time)
            previous = value
        return edges


def wait_edges(trace, time, routers):
    """Blocked hand-offs at one clock edge, each with the observed signals behind it."""
    edges = {}
    for i in range(routers):
        nxt = (i + 1) % routers
        buffer, arb, down = f'r[{i}].buffer', f'r[{i}].arb', f'r[{nxt}].buffer'
        # buffer head is a transit packet that the arbiter transit port does not accept
        if trace.bit(f'r[{i}].fwd_valid', time) and not trace.bit(f'r[{i}].arb_s_ready', time, 1):
            edges[(buffer, arb)] = 'fwd_valid=1 arb_s_ready[1]=0'
        # arbiter holds an output beat that the downstream buffer does not accept
        if trace.bit(f'r[{i}].out_valid', time) and not trace.bit(f'r[{i}].out_ready', time):
            edges[(arb, down)] = 'out_valid=1 out_ready=0'
    return edges


def transfers(trace, time, routers):
    """Completed hand-offs at one clock edge on the ring links and transit ports."""
    done = set()
    for i in range(routers):
        nxt = (i + 1) % routers
        if trace.bit(f'r[{i}].fwd_valid', time) and trace.bit(f'r[{i}].arb_s_ready', time, 1):
            done.add((f'r[{i}].buffer', f'r[{i}].arb'))
        if trace.bit(f'r[{i}].out_valid', time) and trace.bit(f'r[{i}].out_ready', time):
            done.add((f'r[{i}].arb', f'r[{nxt}].buffer'))
    return done


def cycles_of(edges):
    graph = defaultdict(set)
    for a, b in edges:
        graph[a].add(b)
    nodes = sorted(set(graph) | {b for _, b in edges})
    found = []

    def walk(start, node, path):
        for nxt in sorted(graph[node]):
            if nxt == start:
                found.append(tuple(path))
            elif nxt not in path and nodes.index(nxt) > nodes.index(start):
                walk(start, nxt, path + [nxt])

    for start in nodes:
        walk(start, start, [start])
    return found


def analyse(trace, routers, depth, min_persist):
    edges_at = trace.rising_edges('clk')
    if len(edges_at) < 2:
        raise ValueError('trace has fewer than two clock edges')
    samples = []
    for time in edges_at:
        samples.append({'time': time, 'cycle': trace.number('cycle', time), 'edges': wait_edges(trace, time, routers),
                        'transfers': transfers(trace, time, routers)})
    last = len(samples) - 1
    candidates = {}
    for index, sample in enumerate(samples):
        for cycle in cycles_of(sample['edges']):
            if cycle not in candidates:
                candidates[cycle] = index
    deadlocks, transient = [], []
    for cycle, first_index in sorted(candidates.items(), key=lambda kv: kv[1]):
        pairs = list(zip(cycle, cycle[1:] + cycle[:1]))
        present = [all(p in s['edges'] for p in pairs) for s in samples]
        start = last
        while start > 0 and present[start - 1]:
            start -= 1
        persisted = present[last] and (last - start + 1) >= min_persist
        entry = {'cycle_nodes': list(cycle), 'length': len(cycle), 'first_seen_cycle': samples[first_index]['cycle'],
                 'formed_cycle': samples[start]['cycle'] if present[last] else None,
                 'persisted_samples': (last - start + 1) if present[last] else 0}
        if persisted:
            final = samples[last]
            entry['evidence'] = {f'{a}->{b}': final['edges'][(a, b)] for a, b in pairs}
            entry['buffer_depths_at_end'] = {f'r[{i}].buffer': trace.number(f'r[{i}].depth', final['time'])
                                             for i in range(routers)}
            entry['cycle_edge_transfers_after_formation'] = sum(
                len(set(pairs) & s['transfers']) for s in samples[start:])
            entry['all_buffers_in_cycle_full'] = all(
                trace.number(n.replace('.buffer', '.depth'), final['time']) == depth for n in cycle if n.endswith('.buffer'))
            deadlocks.append(entry)
        else:
            transient.append(entry)
    return {'samples': len(samples), 'last_cycle': samples[last]['cycle'],
            'max_wait_edges': max(len(s['edges']) for s in samples),
            'deadlock': bool(deadlocks), 'deadlock_cycles': deadlocks,
            'transient_cycles': len(transient),
            'transient_examples': transient[:3]}


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run_tool(command, cwd, log):
    process = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
    log.append({'command': [Path(command[0]).name] + command[1:], 'returncode': process.returncode,
                'stdout_tail': process.stdout.splitlines()[-2:], 'stderr_tail': process.stderr.splitlines()[-3:]})
    if process.returncode:
        raise RuntimeError(f'{Path(command[0]).name} exited {process.returncode}')
    return process.stdout


def testbench_summary(stdout):
    match = re.search(r'SUMMARY bubble=(\d+) injected=(\d+) delivered=(\d+) last_progress_cycle=(\d+) depth=([\d,]+)', stdout)
    if not match:
        raise ValueError('testbench SUMMARY line missing')
    return {'bubble': int(match.group(1)), 'injected': int(match.group(2)), 'delivered': int(match.group(3)),
            'last_progress_cycle': int(match.group(4)), 'depth': [int(x) for x in match.group(5).split(',')]}


def check(case, result, summary):
    expected = case['expected']
    checks = {
        'deadlock_verdict': result['deadlock'] == expected['deadlock'],
        'testbench_injected': summary['injected'] == expected['injected'],
        'testbench_delivered': summary['delivered'] == expected['delivered'],
    }
    if expected['deadlock']:
        cycle = result['deadlock_cycles'][0] if result['deadlock_cycles'] else {}
        checks['cycle_length'] = cycle.get('length') == expected['cycle_length']
        checks['cycle_buffers_full'] = cycle.get('all_buffers_in_cycle_full') is True
        # No hand-off may happen on any wait-for edge once the cycle has formed. Local
        # injection into an arbiter input register is outside the cycle and may still
        # complete in the formation cycle, so the testbench progress counter is only
        # required to stop within one cycle of formation.
        checks['no_cycle_edge_transfer_after_formation'] = cycle.get('cycle_edge_transfers_after_formation') == 0
        formed = cycle.get('formed_cycle')
        checks['testbench_progress_stops_at_formation'] = (
            formed is not None and summary['last_progress_cycle'] in (formed - 1, formed))
    else:
        checks['all_delivered'] = summary['delivered'] == summary['injected']
    return {'passed': all(checks.values()), 'checks': checks}


def run_fixture(fixture, out):
    config = json.loads((fixture / 'deadlock-cases.json').read_text(encoding="utf-8"))
    compiler, runner = shutil.which('iverilog'), shutil.which('vvp')
    if not compiler or not runner:
        raise RuntimeError('iverilog and vvp must be on PATH')
    out.mkdir(parents=True, exist_ok=True)
    results, log = [], []
    with tempfile.TemporaryDirectory(prefix='deadlock-') as temp:
        work = Path(temp)
        names = []
        for source in config['sources']:
            shutil.copyfile(fixture / source, work / Path(source).name)
            names.append(Path(source).name)
        for case in config['cases']:
            params = [f'-P{config["top"]}.{k}={v}' for k, v in sorted(case.get('parameters', {}).items())]
            image = f'{case["id"]}.vvp'
            run_tool([compiler, '-g2012', '-DDUMP_ALL', *params, '-s', config['top'], '-o', image, *names], work, log)
            stdout = run_tool([runner, '-n', image, *case.get('plusargs', []), f'+vcd={case["id"]}.vcd'], work, log)
            (out / f'{case["id"]}.sim.log').write_text(stdout, encoding="utf-8")
            summary = testbench_summary(stdout)
            trace = Trace(work / f'{case["id"]}.vcd')
            vcd_hash = sha256(work / f'{case["id"]}.vcd')
            result = analyse(trace, config['routers'], case.get('parameters', {}).get('DEPTH', config['depth']),
                             config['min_persist_cycles'])
            result.update(id=case['id'], description=case['description'], testbench_summary=summary,
                          vcd_sha256=vcd_hash, vcd_bytes=(work / f'{case["id"]}.vcd').stat().st_size)
            result['acceptance'] = check(case, result, summary)
            shutil.copyfile(work / f'{case["id"]}.vcd', out / f'{case["id"]}.vcd')
            results.append(result)
    report = {'status': 'analysed' if all(r['acceptance']['passed'] for r in results) else 'acceptance_failed',
              'method': 'wait-for graph sampled at every rising clock edge from full VCD traces',
              'min_persist_cycles': config['min_persist_cycles'], 'cases': results, 'steps': log}
    (out / 'deadlock-report.json').write_text(json.dumps(report, indent=2) + '\n', encoding="utf-8")
    report['outputs_sha256'] = {p.name: sha256(p) for p in sorted(out.iterdir()) if p.suffix in ('.json', '.log', '.vcd')
                                and p.name not in ('run-record.json', 'run.stdout.json')}
    return report


def main():
    parser = argparse.ArgumentParser(description='wait-for graph deadlock analysis on RTL traces')
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('run')
    run.add_argument('--fixture', type=Path, required=True)
    run.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        report = run_fixture(args.fixture.resolve(), args.out.resolve())
        brief = {'operation': 'deadlock_trace_analysis', 'status': report['status'], 'familiar_run': False,
                 'cases': [{'id': c['id'], 'deadlock': c['deadlock'],
                            'cycle_nodes': c['deadlock_cycles'][0]['cycle_nodes'] if c['deadlock_cycles'] else None,
                            'formed_cycle': c['deadlock_cycles'][0]['formed_cycle'] if c['deadlock_cycles'] else None,
                            'testbench': c['testbench_summary'], 'acceptance': c['acceptance']} for c in report['cases']],
                 'outputs_sha256': report['outputs_sha256']}
        print(json.dumps(brief, indent=2))
        return 0 if report['status'] == 'analysed' else 1
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({'operation': 'deadlock_trace_analysis', 'status': 'blocked', 'error': str(error), 'familiar_run': False}))
        return 2


if __name__ == '__main__':
    sys.exit(main())
