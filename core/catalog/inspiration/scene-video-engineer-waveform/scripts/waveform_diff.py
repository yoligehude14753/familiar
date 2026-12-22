#!/usr/bin/env python3
# Waveform difference analysis for real VCD files produced by an HDL simulator.
# Run: python3 -I scripts/waveform_diff.py run --fixture fixtures --out references/local-run
#      python3 -I scripts/waveform_diff.py compare --actual A.vcd --expected G.vcd --signals 'tb.dut.*' --clock tb.clk
# The run mode compiles the package RTL twice with Icarus Verilog (reference and the
# fixture patch applied), dumps both VCDs, then compares them. Standard library only.
import argparse
import bisect
import fnmatch
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TIME_UNITS = {'s': 1, 'ms': 10**-3, 'us': 10**-6, 'ns': 10**-9, 'ps': 10**-12, 'fs': 10**-15}


class VCD:
    """Minimal IEEE 1364 VCD reader: scopes, aliased ids, scalar and vector changes."""

    def __init__(self, path):
        self.path = Path(path)
        self.timescale = None
        self.names = {}      # hierarchical name -> id
        self.widths = {}     # id -> bit width
        self.changes = {}    # id -> [(time, value)]
        self.end_time = 0
        self._parse(self.path.read_text(encoding='ascii', errors='strict'))

    def _parse(self, text):
        head, sep, body = text.partition('$enddefinitions')
        if not sep:
            raise ValueError(f'{self.path.name}: missing $enddefinitions, not a VCD file')
        scale = re.search(r'\$timescale\s+(\d+)\s*([a-z]+)\s+\$end', head)
        if not scale or scale.group(2) not in TIME_UNITS:
            raise ValueError(f'{self.path.name}: missing or unsupported $timescale')
        self.timescale = scale.group(1) + scale.group(2)
        scope = []
        for line in head.splitlines():
            parts = line.split()
            if not parts:
                continue
            if parts[0] == '$scope':
                scope.append(parts[2])
            elif parts[0] == '$upscope':
                scope.pop()
            elif parts[0] == '$var':
                width, ident, ref = int(parts[2]), parts[3], parts[4]
                self.names['.'.join(scope + [ref])] = ident
                self.widths[ident] = width
                self.changes.setdefault(ident, [])
        time = 0
        tokens = body.split()
        index = 1 if tokens and tokens[0] == '$end' else 0
        while index < len(tokens):
            token = tokens[index]
            index += 1
            if token[0] == '#':
                time = int(token[1:])
                self.end_time = max(self.end_time, time)
            elif token[0] in '01xzXZ':
                self._record(token[1:], time, token[0].lower())
            elif token[0] in 'bB':
                self._record(tokens[index], time, token[1:].lower())
                index += 1
            elif token[0] in 'rR':
                self._record(tokens[index], time, token[1:])
                index += 1
            # $dumpvars, $dumpoff, $end and comments carry no value themselves

    def _record(self, ident, time, value):
        if ident not in self.widths:
            raise ValueError(f'{self.path.name}: value change for undeclared id {ident}')
        width = self.widths[ident]
        if len(value) < width:
            pad = value[0] if value[0] in 'xz' else '0'
            value = pad * (width - len(value)) + value
        events = self.changes[ident]
        if events and events[-1][0] == time:
            events[-1] = (time, value)
        else:
            events.append((time, value))

    def events(self, name):
        """Collapsed transition list [(time, value)] for a hierarchical signal name."""
        out = []
        for time, value in self.changes[self.names[name]]:
            if not out or out[-1][1] != value:
                out.append((time, value))
        return out

    def value_before(self, name, time):
        """Value held just before `time`, the value a flop samples at an edge at `time`."""
        events = self.changes[self.names[name]]
        position = bisect.bisect_left([t for t, _ in events], time) - 1
        return events[position][1] if position >= 0 else 'x'

    def rising_edges(self, name):
        edges, previous = [], 'x'
        for time, value in self.events(name):
            if previous == '0' and value == '1':
                edges.append(time)
            previous = value
        return edges

    def select(self, patterns):
        return sorted(n for n in self.names if any(fnmatch.fnmatchcase(n, p) for p in patterns))


def value_at(events, time):
    """Value of a collapsed event list at `time`, including a change exactly at `time`."""
    position = bisect.bisect_right([t for t, _ in events], time) - 1
    return events[position][1] if position >= 0 else 'x'


def differing_intervals(actual, expected, end_time):
    times = sorted({t for t, _ in actual} | {t for t, _ in expected})
    intervals, start = [], None
    for position, time in enumerate(times):
        differ = value_at(actual, time) != value_at(expected, time)
        if differ and start is None:
            start = time
        if not differ and start is not None:
            intervals.append([start, time])
            start = None
    if start is not None:
        intervals.append([start, end_time])
    return intervals


def handshakes(vcd, clock, valid, ready, until=None):
    count = 0
    for edge in vcd.rising_edges(clock):
        if until is not None and edge > until:
            break
        if vcd.value_before(valid, edge) == '1' and vcd.value_before(ready, edge) == '1':
            count += 1
    return count


def first_fall(vcd, name, after=0):
    for time, value in vcd.events(name):
        if time > after and value == '0':
            return time
    return None


def compare(actual_path, expected_path, patterns, clock=None, pairs=()):
    actual, expected = VCD(actual_path), VCD(expected_path)
    if actual.timescale != expected.timescale:
        raise ValueError(f'timescales differ: {actual.timescale} vs {expected.timescale}')
    selected_a, selected_e = actual.select(patterns), expected.select(patterns)
    if not selected_a and not selected_e:
        return {'status': 'blocked', 'code': 'no_signal_matched', 'patterns': list(patterns)}
    only_actual = sorted(set(selected_a) - set(selected_e))
    only_expected = sorted(set(selected_e) - set(selected_a))
    end = max(actual.end_time, expected.end_time)
    edges = expected.rising_edges(clock) if clock else []
    period = (edges[1] - edges[0]) if len(edges) > 1 else None

    def cycle(time):
        return bisect.bisect_right(edges, time) if edges else None

    differences = []
    for name in sorted(set(selected_a) & set(selected_e)):
        if actual.widths[actual.names[name]] != expected.widths[expected.names[name]]:
            differences.append({'signal': name, 'code': 'width_mismatch'})
            continue
        intervals = differing_intervals(actual.events(name), expected.events(name), end)
        if intervals:
            first = intervals[0][0]
            differences.append({
                'signal': name, 'first_time': first, 'first_cycle': cycle(first),
                'actual_value': value_at(actual.events(name), first),
                'expected_value': value_at(expected.events(name), first),
                'differing_intervals': intervals,
                'differing_duration': sum(b - a for a, b in intervals)})
    differences.sort(key=lambda d: (d.get('first_time', -1), d['signal']))
    first_time = differences[0]['first_time'] if differences and 'first_time' in differences[0] else None
    handshake_report = []
    for valid, ready in pairs:
        row = {'valid': valid, 'ready': ready}
        for label, vcd in (('actual', actual), ('expected', expected)):
            stall = first_fall(vcd, ready)
            row[label] = {'total': handshakes(vcd, clock, valid, ready),
                          'before_first_ready_fall': handshakes(vcd, clock, valid, ready, stall) if stall else None,
                          'first_ready_fall_time': stall}
        handshake_report.append(row)
    return {
        'status': 'matched' if not differences and not only_actual and not only_expected else 'different',
        'timescale': actual.timescale, 'end_time': end, 'clock': clock, 'clock_period': period,
        'compared_signals': len(set(selected_a) & set(selected_e)),
        'only_in_actual': only_actual, 'only_in_expected': only_expected,
        'first_divergence_time': first_time,
        'first_divergence_cycle': cycle(first_time) if first_time is not None else None,
        'first_divergence_signals': [d['signal'] for d in differences if d.get('first_time') == first_time],
        'differences': differences, 'handshakes': handshake_report,
        'unknown_policy': 'x and z are compared as literal states',
        'input_sha256': {'actual': sha256(actual_path), 'expected': sha256(expected_path)},
        'viewer_recheck_required': True}


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def check_expected(report, expected, actual_log, expected_log):
    """Compare a diff report with an independently derived expected.json."""
    s_pair = report['handshakes'][0]
    m_pair = report['handshakes'][1]
    outputs = lambda text: [line for line in text.splitlines() if line.startswith('OUT ')]
    checks = {
        'timescale': report['timescale'] == expected['timescale'],
        'first_divergence_time': report['first_divergence_time'] == expected['first_divergence_time'],
        'first_divergence_signals': set(expected['first_divergence_signal_includes'])
        <= set(report['first_divergence_signals']),
        's_axis_beats_before_first_ready_fall':
            s_pair['expected']['before_first_ready_fall'] == expected['s_axis_beats_before_first_ready_fall']['expected']
            and s_pair['actual']['before_first_ready_fall'] == expected['s_axis_beats_before_first_ready_fall']['actual'],
        's_axis_beats_total': s_pair['expected']['total'] == expected['s_axis_beats_total']['expected']
            and s_pair['actual']['total'] == expected['s_axis_beats_total']['actual'],
        'm_axis_beats_total': m_pair['expected']['total'] == expected['m_axis_beats_total']['expected']
            and m_pair['actual']['total'] == expected['m_axis_beats_total']['actual'],
        'output_sequence_identical': (outputs(actual_log) == outputs(expected_log))
            == expected['output_sequence_identical'],
    }
    return {'passed': all(checks.values()), 'checks': checks}


def apply_patch(source_text, patch_text):
    """Apply a single-file unified diff with exact context checks."""
    lines = source_text.splitlines(keepends=True)
    out, cursor = [], 0
    hunks = re.split(r'(?m)^(?=@@ )', patch_text)
    for hunk in hunks[1:]:
        header, *body = hunk.splitlines(keepends=True)
        match = re.match(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', header)
        if not match:
            raise ValueError('malformed hunk header')
        start = int(match.group(1)) - 1
        out.extend(lines[cursor:start])
        cursor = start
        for row in body:
            tag, text = row[:1], row[1:]
            if tag in (' ', '-'):
                if cursor >= len(lines) or lines[cursor].rstrip('\n') != text.rstrip('\n'):
                    raise ValueError(f'patch context mismatch at source line {cursor + 1}')
                if tag == ' ':
                    out.append(lines[cursor])
                cursor += 1
            elif tag == '+':
                out.append(text if text.endswith('\n') else text + '\n')
            elif tag == '\\':
                continue
    out.extend(lines[cursor:])
    return ''.join(out)


def run_logged(command, cwd, log):
    process = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
    shown = [Path(command[0]).name] + [Path(a).name if a.startswith('/') else a for a in command[1:]]
    log.append({'command': shown, 'returncode': process.returncode,
                'stdout_tail': process.stdout.splitlines()[-4:], 'stderr_tail': process.stderr.splitlines()[-4:]})
    if process.returncode:
        raise RuntimeError(f'{Path(command[0]).name} failed with exit {process.returncode}')
    return process.stdout


def run_fixture(fixture, out):
    config = json.loads((fixture / 'waveform-case.json').read_text(encoding="utf-8"))
    compiler, runner = shutil.which('iverilog'), shutil.which('vvp')
    if not compiler or not runner:
        raise RuntimeError('iverilog and vvp must be on PATH')
    out.mkdir(parents=True, exist_ok=True)
    log = []
    with tempfile.TemporaryDirectory(prefix='waveform-diff-') as temp:
        work = Path(temp)
        rtl = (fixture / config['design']).read_text(encoding="utf-8")
        variants = {'reference': rtl, 'injected': apply_patch(rtl, (fixture / config['patch']).read_text(encoding="utf-8"))}
        shutil.copyfile(fixture / config['testbench'], work / Path(config['testbench']).name)
        for label, text in variants.items():
            design = work / f'{label}_{Path(config["design"]).name}'
            design.write_text(text, encoding="utf-8")
            image = work / f'{label}.vvp'
            vcd = out / f'{label}.vcd'
            # Relative source names keep simulator messages free of local absolute paths.
            run_logged([compiler, '-g2012', '-s', config['top'], '-o', str(image),
                        Path(config['testbench']).name, design.name], work, log)
            # Run inside the output directory with a bare file name: keeps the VCD path
            # short for the testbench string register and free of local absolute paths.
            stdout = run_logged([runner, '-n', str(image), f'+vcd={vcd.name}'], out, log)
            (out / f'{label}.sim.log').write_text(stdout, encoding="utf-8")
    report = compare(out / 'injected.vcd', out / 'reference.vcd', config['signals'],
                     config['clock'], [tuple(p) for p in config['handshakes']])
    report.update(actual='injected.vcd', expected='reference.vcd', steps=log,
                  outputs_sha256={p.name: sha256(p) for p in sorted(out.glob('*.vcd'))})
    if config.get('expected'):
        report['acceptance'] = check_expected(
            report, json.loads((fixture / config['expected']).read_text(encoding="utf-8")),
            (out / 'injected.sim.log').read_text(encoding="utf-8"), (out / 'reference.sim.log').read_text(encoding="utf-8"))
        if not report['acceptance']['passed']:
            report['status'] = 'acceptance_failed'
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('run', help='simulate reference and injected RTL, then diff')
    run.add_argument('--fixture', type=Path, required=True)
    run.add_argument('--out', type=Path, required=True)
    diff = commands.add_parser('compare', help='diff two existing VCD files')
    diff.add_argument('--actual', type=Path, required=True)
    diff.add_argument('--expected', type=Path, required=True)
    diff.add_argument('--signals', required=True, help='comma-separated hierarchical names or globs')
    diff.add_argument('--clock', help='clock signal used for cycle numbers and handshake sampling')
    diff.add_argument('--handshake', action='append', default=[], help='valid,ready pair sampled on the clock')
    args = parser.parse_args()
    try:
        if args.command == 'run':
            result = run_fixture(args.fixture.resolve(), args.out.resolve())
            (args.out / 'diff-report.json').write_text(json.dumps(result, indent=2) + '\n', encoding="utf-8")
        else:
            patterns = [s.strip() for s in args.signals.split(',') if s.strip()]
            pairs = [tuple(p.split(',')) for p in args.handshake]
            if pairs and not args.clock:
                raise ValueError('--handshake needs --clock')
            result = compare(args.actual, args.expected, patterns, args.clock, pairs)
        result.update(operation='waveform_diff_' + args.command, familiar_run=False)
        print(json.dumps({k: result[k] for k in result if k not in ('differences', 'steps')}, indent=2))
        return 0 if result['status'] in ('matched', 'different') else 1
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({'operation': 'waveform_diff_' + args.command, 'status': 'blocked',
                          'error': str(error), 'familiar_run': False}))
        return 2


if __name__ == '__main__':
    sys.exit(main())
