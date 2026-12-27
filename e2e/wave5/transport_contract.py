#!/usr/bin/env python3
"""W5-T1 Native Transport Bridge contract validator.

Usage (from repo root):
  core/.venv/bin/python e2e/wave5/transport_contract.py --mode contract-only
  core/.venv/bin/python e2e/wave5/transport_contract.py --mode unit-only
  core/.venv/bin/python e2e/wave5/transport_contract.py --mode all

contract-only validates proto/shell_transport.json + schema against Web constants/source.
unit-only runs the Node contract/unit suite (web/test/wave5NativeBridge.test.ts + webTransport.test.ts)
with fake native shells; it does NOT launch Chromium. A real browser transport matrix is out of
scope for this Linux-safe script and must not be advertised here.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROTO = ROOT / 'proto' / 'shell_transport.json'
SCHEMA = ROOT / 'proto' / 'shell_transport.schema.json'
WEB = ROOT / 'web'


def contract_only() -> int:
    doc = json.loads(PROTO.read_text(encoding='utf-8'))
    schema = json.loads(SCHEMA.read_text(encoding='utf-8'))
    errors: list[str] = []

    def check(cond: bool, msg: str) -> None:
        if not cond:
            errors.append(msg)

    check(doc.get('name') == 'pam.shell_transport', 'name must be pam.shell_transport')
    check(doc.get('protocol') == 1, 'protocol must be 1')
    check(schema.get('properties', {}).get('protocol', {}).get('const') == 1, 'schema protocol const must be 1')
    check(set(doc.get('platforms', [])) >= {'macos', 'android', 'windows', 'linux'}, 'missing platforms')
    check(doc.get('transport', {}).get('protocol') == 1 and doc['transport'].get('mode') == 'native', 'transport descriptor v1 missing')
    check(doc.get('logout', {}).get('message', {}) == {'type': 'session.clear', 'scope': 'local', 'clear_boot_cache': True}, 'logout message must match contract')
    ack = doc.get('logout', {}).get('ack', {})
    check(ack.get('ok_required') is True, 'logout ok_required')
    check(set(['transport', 'session', 'device_secret', 'tunnel']) <= set(ack.get('cleared_all_true', [])), 'logout cleared_all_true incomplete')
    check(doc.get('zero_divergence', {}).get('auth_owner') == 'native', 'auth owner must be native')
    check(doc.get('zero_divergence', {}).get('tokens_never_in_url_query_or_hash') is True, 'token URL rule')
    check(doc.get('events', {}).get('replay_min_buffer', 0) >= 512, 'event replay buffer >= 512')
    check(gate := bool(doc.get('messages', {}).get('page_to_native')), 'page_to_native empty')
    check(bool(doc.get('messages', {}).get('native_to_page')), 'native_to_page empty')
    if not gate:
        pass
    p2n_types = [m.get('type') for m in doc['messages']['page_to_native'] if isinstance(m, dict)]
    check(len(p2n_types) == len(set(p2n_types)), 'duplicate page_to_native message types')
    for required in (
        'transport.start', 'transport.stop', 'transport.status', 'transport.rpc', 'transport.cancel',
        'transport.http.open', 'transport.http.chunk', 'transport.http.end', 'transport.http.ack',
        'transport.http.cancel', 'transport.binary', 'transport.ws.open', 'transport.ws.send', 'transport.ws.close',
        'transport.auth.login', 'transport.auth.device', 'transport.auth.refresh', 'transport.auth.join', 'transport.auth.cancel',
        'session.save', 'session.clear', 'node.projects.get', 'node.projects.add', 'node.projects.remove',
        'ownmachine.ssh.status', 'ownmachine.ssh.start', 'ownmachine.ssh.cancel', 'ownmachine.ssh.retry',
        'ownmachine.ssh.trust_host_key', 'ownmachine.ssh.engine_plan', 'ownmachine.ssh.engine_install',
        'ownmachine.ssh.engine_cancel', 'ownmachine.ssh.engine_start', 'ownmachine.ssh.engine_skip',
        'ownmachine.ssh.model_test', 'ownmachine.ssh.finish', 'ownmachine.ssh.forget_pending',
        'permissions.blocked_apps.add', 'permissions.blocked_apps.remove',
    ):
        check(required in p2n_types, f'contract missing page_to_native {required}')
    errors_cfg = doc.get('error_codes', {})
    for code in ('timeout', 'offline', 'disconnected', 'unauthorized', 'clear_failed', 'unsupported'):
        check(code in errors_cfg.get('required', []), f'required error code missing {code}')
        check(code in errors_cfg.get('transport', []), f'transport error code missing {code}')

    bridge = (WEB / 'src/lib/bridge.ts').read_text(encoding='utf-8')
    contract_ts = (WEB / 'src/lib/transport/contract.ts').read_text(encoding='utf-8')
    for t in p2n_types:
        if t == 'ownmachine.open':
            check("'ownmachine.open'" in bridge, 'deprecated ownmachine.open must remain accepted')
            continue
        check(re.search(r"['\"]" + re.escape(t) + r"['\"]\s*:", bridge) is not None, f'bridge.ts missing NATIVE_MESSAGES {t}')
    for code in errors_cfg.get('transport', []):
        check(re.search(r"['\"]" + re.escape(code) + r"['\"]", contract_ts) is not None, f'contract.ts missing error code {code}')
    check((WEB / 'test/wave5NativeBridge.test.ts').is_file(), 'wave5NativeBridge.test.ts missing')
    if errors:
        for e in errors:
            print(f'FAIL {e}', file=sys.stderr)
        return 1
    print(f'OK contract v{doc["protocol"]}: {len(p2n_types)} page->native messages, {len(errors_cfg.get("transport", []))} error codes')
    return 0


def unit_only() -> int:
    # Node unit/contract suite (fake shells; no browser, no macOS sandbox-exec, no network).
    run = subprocess.run(['bash', 'test/run_all.sh', 'wave5NativeBridge', 'webTransport'], cwd=WEB)
    return run.returncode


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--mode', choices=['contract-only', 'unit-only', 'all'], default='all')
    args = ap.parse_args()
    rc = 0
    if args.mode in ('contract-only', 'all'):
        rc |= contract_only()
    if args.mode in ('unit-only', 'all') and rc == 0:
        rc |= unit_only()
    return rc


if __name__ == '__main__':
    raise SystemExit(main())
