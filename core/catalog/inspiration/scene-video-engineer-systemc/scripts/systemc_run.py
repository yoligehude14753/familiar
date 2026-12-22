#!/usr/bin/env python3
# Build and run real SystemC models, compare logs and metrics with independent results.
# Run: python3 -I scripts/systemc_run.py run --fixture fixtures --out references/local-run --systemc-home DIR
#      python3 -I scripts/systemc_run.py setup --prefix DIR   (downloads and builds pinned SystemC 3.0.1)
# SYSTEMC_HOME may replace --systemc-home. DIR must contain include/systemc.h and lib/libsystemc.*.
# Without either, run builds SystemC 3.0.1 into a temporary prefix first (needs network, cmake, make).
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

SYSTEMC_URL = 'https://github.com/accellera-official/systemc/archive/refs/tags/3.0.1.tar.gz'
SYSTEMC_SHA256 = 'd07765d0d2ffd6c01767880d0c6aaf53cd9487975f898c593ffffd713258fcbb'
PARK_MILLER = [16807, 282475249, 1622650073, 984943658, 1144108930]
METRICS = {
    'average_depth': r'Average fifo fill depth: ([\d.eE+-]+)',
    'max_depth': r'Maximum fifo fill depth: (\d+)',
    'transfer_time_ps': r'Average transfer time per character: ([\d.]+) (fs|ps|ns|us|ms|s)\b',
    'num_read': r'Total characters transferred: (\d+)',
    'total_time_ns': r'Total time: ([\d.]+) (fs|ps|ns|us|ms|s)\b',
}
# sc_time prints in the largest unit that keeps the value exact, for example 10984 us
UNIT_PS = {'fs': 0.001, 'ps': 1, 'ns': 1000, 'us': 10**6, 'ms': 10**9, 's': 10**12}


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


MASKS = []


def run_tool(command, cwd, log, timeout=600):
    process = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    shown = [Path(command[0]).name] + [Path(a).name if a.startswith('/') else a for a in command[1:]]
    for real, label in MASKS:
        shown = [a.replace(real, label) for a in shown]
    log.append({'command': shown, 'returncode': process.returncode,
                'stderr_tail': process.stderr.splitlines()[-3:]})
    if process.returncode:
        raise RuntimeError(f'{shown[0]} exited {process.returncode}: ' + ' '.join(process.stderr.splitlines()[-2:]))
    return process.stdout


def find_systemc(explicit):
    home = explicit or os.environ.get('SYSTEMC_HOME')
    if not home:
        raise RuntimeError('SystemC not configured, pass --systemc-home or set SYSTEMC_HOME (see setup)')
    home = Path(home).expanduser().resolve()
    libs = [p for p in (home / 'lib').glob('libsystemc.*') if p.suffix in ('.dylib', '.so', '.a')] if (home / 'lib').is_dir() else []
    if not (home / 'include' / 'systemc.h').is_file() or not libs:
        raise RuntimeError(f'no include/systemc.h and lib/libsystemc.* under the configured SystemC home')
    return home


def setup(prefix):
    """Download the pinned SystemC release, verify it, build it with CMake into prefix."""
    for tool in ('cmake', 'make', os.environ.get('CXX', 'c++')):
        if not shutil.which(tool):
            raise RuntimeError(f'{tool} not found on PATH')
    prefix = prefix.expanduser().resolve()
    log = []
    with tempfile.TemporaryDirectory(prefix='systemc-build-') as temp:
        work = Path(temp)
        archive = work / 'systemc-3.0.1.tar.gz'
        with urllib.request.urlopen(SYSTEMC_URL, timeout=120) as response:
            archive.write_bytes(response.read())
        if sha256(archive) != SYSTEMC_SHA256:
            raise RuntimeError('downloaded SystemC archive sha256 mismatch')
        run_tool(['tar', 'xzf', str(archive)], work, log)
        build = work / 'build'
        build.mkdir()
        run_tool(['cmake', str(work / 'systemc-3.0.1'), '-DCMAKE_BUILD_TYPE=Release', '-DCMAKE_CXX_STANDARD=17',
                  f'-DCMAKE_INSTALL_PREFIX={prefix}', '-DBUILD_SHARED_LIBS=ON'], build, log)
        run_tool(['make', f'-j{os.cpu_count() or 2}', 'systemc'], build, log)
        run_tool(['make', 'install'], build, log)
    return {'status': 'installed', 'prefix': str(prefix), 'archive_sha256': SYSTEMC_SHA256, 'steps': log}


def rand_probe(work, log):
    """Print the first five rand() values of this platform's C library."""
    source = work / 'rand_probe.c'
    source.write_text('#include <stdio.h>\n#include <stdlib.h>\n'
                      'int main(void){for(int i=0;i<5;i++)printf("%d\\n",rand());return 0;}\n', encoding="utf-8")
    compiler = shutil.which(os.environ.get('CC', 'cc')) or shutil.which('c++')
    run_tool([compiler, '-x', 'c', source.name, '-o', 'rand_probe'], work, log, 60)
    return [int(x) for x in run_tool([str(work / 'rand_probe')], work, log, 30).split()]


def parse_metrics(text):
    values = {}
    for key, pattern in METRICS.items():
        match = re.search(pattern, text)
        if not match:
            raise ValueError(f'metric {key} missing from model output')
        if key == 'transfer_time_ps':
            values[key] = float(match.group(1)) * UNIT_PS[match.group(2)]
        elif key == 'total_time_ns':
            values[key] = round(float(match.group(1)) * UNIT_PS[match.group(2)] / 1000)
        elif key == 'average_depth':
            values[key] = float(match.group(1))
        else:
            values[key] = int(match.group(1))
    return values


def model_output(text):
    """Model output without the SystemC banner, which carries the library build date."""
    lines = text.splitlines()
    while lines and (not lines[0].strip() or 'SystemC' in lines[0] or 'Copyright' in lines[0] or 'ALL RIGHTS' in lines[0]):
        lines.pop(0)
    return '\n'.join(lines).strip()


def run_fixture(fixture, out, systemc_home):
    config = json.loads((fixture / 'systemc-case.json').read_text(encoding="utf-8"))
    expected = json.loads((fixture / config['expected']).read_text(encoding="utf-8"))
    home = find_systemc(systemc_home)
    MASKS[:] = [(str(home), '$SYSTEMC_HOME')]
    compiler = shutil.which(os.environ.get('CXX', 'c++'))
    if not compiler:
        raise RuntimeError('C++ compiler not found on PATH')
    version_header = (home / 'include' / 'sysc' / 'kernel' / 'sc_ver.h').read_text(encoding="utf-8")
    version = re.search(r'#define SC_VERSION_MAJOR\s+(\d+).*?#define SC_VERSION_MINOR\s+(\d+).*?#define SC_VERSION_PATCH\s+(\d+)',
                        version_header, re.S)
    found_version = '.'.join(version.groups()) if version else None
    out.mkdir(parents=True, exist_ok=True)
    log, models = [], {}
    with tempfile.TemporaryDirectory(prefix='systemc-run-') as temp:
        work = Path(temp)
        probe = rand_probe(work, log)
        for model in config['models']:
            source = work / Path(model['source']).name
            shutil.copyfile(fixture / model['source'], source)
            binary = model['id']
            run_tool([compiler, '-std=c++17', '-O2', f'-I{home / "include"}', source.name, f'-L{home / "lib"}',
                      '-lsystemc', f'-Wl,-rpath,{home / "lib"}', '-o', binary], work, log, 300)
            runs = model.get('sweep') or [None]
            results = {}
            for arg in runs:
                args = model.get('args', []) + ([arg] if arg is not None else [])
                stdout = run_tool([str(work / binary), *args], work, log, 300)
                name = f'{model["id"]}{"_" + arg if arg else ""}.log'
                (out / name).write_text(stdout, encoding="utf-8")
                results[arg or 'default'] = {'log': name, 'output': model_output(stdout)}
            models[model['id']] = results
    golden = (fixture / config['models'][0]['golden_log']).read_text(encoding="utf-8").strip()
    fifo_ok = models['simple_fifo']['default']['output'] == golden
    sweep = {size: parse_metrics(r['output']) for size, r in models['simple_perf'].items()}
    answers = {}
    for key, target in config['targets_ps'].items():
        meeting = sorted(int(size) for size, m in sweep.items() if m['transfer_time_ps'] <= target)
        answers[key] = meeting[0] if meeting else None
    platform_ok = probe == PARK_MILLER
    metric_checks = {}
    for size, metrics in sweep.items():
        reference = expected['simple_perf'].get(size)
        metric_checks[size] = reference is not None and all(
            # SystemC prints transfer time rounded to its 1 ps resolution and depth with 6 digits
            abs(metrics[k] - reference[k]) <= (0.5 if k == 'transfer_time_ps' else 0.0001 if k == 'average_depth' else 0)
            for k in METRICS)
    checks = {
        'systemc_version': found_version == config['systemc_version'],
        'simple_fifo_matches_upstream_golden_log': fifo_ok,
        'rand_is_park_miller': platform_ok,
        'simple_perf_metrics_match_replica': platform_ok and all(metric_checks.values()),
        'question_a': answers.get('question_a_min_fifo_for_110ns') == expected['question_a_min_fifo_for_110ns'],
        'question_b': answers.get('question_b_min_fifo_for_105ns') == expected['question_b_min_fifo_for_105ns'],
    }
    report = {
        'status': 'verified' if all(checks.values()) else ('platform_mismatch' if not platform_ok else 'acceptance_failed'),
        'systemc_version': found_version, 'compiler': run_tool([compiler, '--version'], out, [], 30).splitlines()[0],
        'platform': f'{platform.system()} {platform.machine()}', 'rand_probe': probe,
        'simple_fifo_output': models['simple_fifo']['default']['output'],
        'simple_perf_sweep': sweep, 'bottleneck_answers': answers,
        'acceptance': {'passed': all(checks.values()), 'checks': checks, 'per_size': metric_checks},
        'steps': log}
    (out / 'systemc-report.json').write_text(json.dumps(report, indent=2) + '\n', encoding="utf-8")
    report['outputs_sha256'] = {p.name: sha256(p) for p in sorted(out.iterdir())
                                if p.name not in ('run-record.json', 'run.stdout.json')}
    return report


def main():
    parser = argparse.ArgumentParser(description='SystemC model build, run and bottleneck check')
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('run')
    run.add_argument('--fixture', type=Path, required=True)
    run.add_argument('--out', type=Path, required=True)
    run.add_argument('--systemc-home', type=Path)
    build = commands.add_parser('setup')
    build.add_argument('--prefix', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == 'setup':
            result = setup(args.prefix)
            print(json.dumps(result, indent=2))
            return 0
        if args.systemc_home or os.environ.get('SYSTEMC_HOME'):
            report = run_fixture(args.fixture.resolve(), args.out.resolve(), args.systemc_home)
        else:
            # No configured SystemC: build the pinned, hash-checked release into a
            # throwaway prefix for this run only. Nothing persists outside --out.
            with tempfile.TemporaryDirectory(prefix='systemc-prefix-') as prefix:
                built = setup(Path(prefix))
                report = run_fixture(args.fixture.resolve(), args.out.resolve(), Path(prefix))
                report['systemc_source'] = {'url': SYSTEMC_URL, 'sha256': SYSTEMC_SHA256,
                                            'build_steps': len(built['steps']), 'prefix': 'temporary'}
        brief = {k: report[k] for k in ('status', 'systemc_version', 'compiler', 'platform', 'bottleneck_answers', 'outputs_sha256')}
        brief['systemc_source'] = report.get('systemc_source', 'configured SYSTEMC_HOME')
        brief['acceptance'] = report['acceptance']['checks']
        brief.update(operation='systemc_model_run', familiar_run=False)
        print(json.dumps(brief, indent=2))
        return 0 if report['status'] == 'verified' else 1
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({'operation': f'systemc_{args.command}', 'status': 'blocked', 'error': str(error), 'familiar_run': False}))
        return 2


if __name__ == '__main__':
    sys.exit(main())
