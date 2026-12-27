# 在独立临时目录启动真实 Core 和本地 Worker，用 Chromium 验收直连、中继配对和附件。
# 在仓库根执行 core/.venv/bin/python e2e/own_machine/shell_transport.py [壳验收命令及参数…]。
# 需要 Core 依赖、Playwright Chromium、web/node_modules 和 Miniflare（MINIFLARE_DIR 或 npm 的 wrangler 缓存）。
from __future__ import annotations

import base64
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'core/tests/support'))
import temp_core as tc  # noqa: E402

HTTP = build_opener(ProxyHandler({}))
STARTUP_S = 45
WORKER = '''
const { Miniflare, convertV4MiniflareOptions = x => x } = require(process.env.MINIFLARE_DIR)
const mf = new Miniflare(convertV4MiniflareOptions({ host: '127.0.0.1', port: Number(process.env.E2E_PORT), cf: false,
  workers: [{ modules: true, scriptPath: 'relay/worker.js', compatibilityDate: '2026-10-10',
  durableObjects: { ROOM: { className: 'Room', useSQLite: true } },
  bindings: { RELAY_SECRET: process.env.E2E_SECRET, PLATFORM_TOKEN: process.env.E2E_JOIN_KEY } }] }))
mf.ready.catch(e => { console.error(e); process.exit(1) })
process.on('SIGTERM', () => mf.dispose().finally(() => process.exit()))
'''


def wait_for(url, *procs):
    last = ''
    until = time.monotonic() + STARTUP_S
    while time.monotonic() < until and all(p.poll() is None for p in procs):
        try:
            with HTTP.open(url, timeout=1) as r:
                return r.read()
        except (URLError, TimeoutError) as exc:
            last = str(exc)
            time.sleep(0.15)
    raise RuntimeError(f'{url} 未就绪，进程状态 {[p.poll() for p in procs]}，{last}')


class ShellPage(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.end_headers()
        self.wfile.write(b'<!doctype html><title>shell transport</title>')

    def log_message(self, *args):
        pass


def relay_only(link, relay):
    # 生产中会过滤不能跨机使用的回环中继。保留 Core 签发的一次性配对信息，只把测试名册换成同机 Worker。
    prefix, data = link.split('#', 1)
    payload = json.loads(base64.urlsafe_b64decode(data + '==='))
    payload['r'] = [{'kind': 'relay', 'url': relay}]
    return prefix + '#' + base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip('=')


def chromium(tmp, direct, relay, session, extra, procs):
    bundle = tmp / 'client.js'
    subprocess.run([ROOT / 'web/node_modules/.bin/rolldown', Path(__file__).with_suffix('.ts'),
                    '--file', bundle, '--platform', 'browser', '--format', 'iife', '--module-types', '.css:empty'],
                   cwd=ROOT, check=True)
    with sync_playwright() as pw, ThreadingHTTPServer(('127.0.0.1', 0), ShellPage) as ui:
        Thread(target=ui.serve_forever, daemon=True).start()
        origin = f'http://127.0.0.1:{ui.server_port}/'
        browser = pw.chromium.launch(args=['--disable-background-networking', '--no-proxy-server',
                                           '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'])
        link = None
        cases = [('direct', direct), ('relay-only', relay), ('direct-to-relay', direct)]
        for via, base in cases:
            context = browser.new_context(service_workers='block')
            page = context.new_page()
            page.on('pageerror', lambda e: print('页面错误', e.message[:160], file=sys.stderr))
            # 页面和 Core、Worker 分属三个源。只放行当次线路，防止悄悄切回直连。
            allowed = (direct + '/', relay + '/') if via == 'direct-to-relay' else (base + '/',)

            def route(r):
                if r.request.url == origin or r.request.url.startswith(allowed):
                    r.continue_()
                else:
                    r.abort()
            context.route('**/*', route)
            page.goto(origin)
            page.evaluate("version => { Object.assign(window, {__PAM_LOCALE__: 'zh', __PAM_VERSION__: version, "
                          "__PAM_BUILD__: '', __PAM_NOTES__: '', __GROUP_ENABLED__: false}) }",
                          (ROOT / 'VERSION').read_text(encoding='utf-8').strip())
            page.add_script_tag(path=bundle)
            result = page.evaluate('args => window.runTransport(args)', {
                'base': base, 'session': None if via == 'relay-only' else session, 'extra': extra,
                'link': link if via == 'relay-only' else None, 'switchTo': relay if via == 'direct-to-relay' else None,
            })
            if via == 'direct':
                wait_for(relay + '/v1/health', *procs)
                link = relay_only(result.pop('link'), relay)
                if extra:
                    (tmp / 'join').write_text(relay_only(result.pop('extraLink'), relay), encoding='utf-8')
            print(via, json.dumps(result, ensure_ascii=False), flush=True)
            context.close()
        browser.close()
        ui.shutdown()


def main(tmp):
    if sys.platform != 'darwin':
        raise SystemExit('该门禁需要 macOS sandbox-exec 隔离其他本机服务。')
    pkg = os.environ.get('MINIFLARE_DIR') or next(iter(Path.home().glob('.npm/_npx/*/node_modules/miniflare')), None)
    if not pkg:
        raise SystemExit('需要 MINIFLARE_DIR 指向本机 miniflare 包目录')
    os.environ.update(FAMILIAR_TEST_STATE=str(tmp / 'state'), FAMILIAR_TEST_TMP=str(tmp), UV_OFFLINE='1')
    relay_port = tc.free_port()
    endpoint = f'http://127.0.0.1:{relay_port}'
    join_key = secrets.token_hex(18)
    home = tc.make_home(endpoints={'PAM_RELAY_URL': endpoint, 'PAM_RELAY_JOIN_TOKEN': join_key, 'PAM_RELAY_BACKUP_URLS': '', 'PAM_BROWSER_AUTOINSTALL': '0'})
    direct = f'http://127.0.0.1:{home.port}'
    env = tc.env_for(home, base={'PATH': os.environ['PATH'], 'HOME': str(tmp), 'TMPDIR': str(tmp)},
                     PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=os.pathsep.join(str(ROOT / p) for p in ('core/src', 'diary/src')),
                     UV_OFFLINE='1', PAM_SKIP_BROWSER='1')
    (home.path / 'config.toml').write_text(f'''[gateway]
hosts = ["127.0.0.1"]
port = {home.port}
lan_auto = false
relay_auto = false
relay_proxy = "direct"
core_id = "shell-e2e"
[auth]
auto_login = true
[modules]
agent_ingest = false
model_sources = false
''', encoding='utf-8')
    tc.check(home.path)
    procs = []

    def launch(cmd, child_env, name):
        # Worker 需要临时回环口协调 workerd。Core 只连本次 Worker 和自身（Noise HTTP 回送），不能探到已有本机服务。
        ports = (relay_port, home.port) if name == 'core' else ('*',)
        policy = '(version 1)(allow default)(deny network-outbound (remote ip "*:*"))'
        policy += ''.join(f'(allow network-outbound (remote ip "localhost:{p}"))' for p in ports)
        cmd = ['/usr/bin/sandbox-exec', '-p', policy, *cmd]
        with (tmp / f'{name}.log').open('w', encoding='utf-8') as log:
            proc = subprocess.Popen(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=child_env)
        procs.append(proc)
        tc.register_proc(home, proc.pid)
        return proc

    try:
        worker = launch(['node', '-e', WORKER], {**env, 'MINIFLARE_DIR': str(pkg), 'E2E_PORT': str(relay_port),
                                                'E2E_SECRET': secrets.token_hex(32), 'E2E_JOIN_KEY': join_key}, 'worker')
        wait_for(endpoint + '/', worker)
        core = launch([sys.executable, '-m', 'pam.cli', 'serve'], env, 'core')
        health = json.loads(wait_for(direct + '/v1/health', core))
        relay = f'{endpoint}/h/{health["host_id"]}'
        info = json.loads((home.path / 'core.json').read_text(encoding='utf-8'))
        node = 'shell-e2e-owner'
        req = Request(direct + '/v1/auth/login', data=json.dumps({'node_id': node, 'platform': 'web'}).encode(),
                      headers={'Content-Type': 'application/json', 'X-Pam-Local': info['token']})
        with HTTP.open(req, timeout=5) as r:
            session = {**json.load(r), 'base': direct, 'node_id': node, 'saved_at': int(time.time() * 1000)}
        chromium(tmp, direct, relay, session, len(sys.argv) > 1, procs)
        if len(sys.argv) > 1:
            (tmp / 'session.json').write_text(json.dumps(session), encoding='utf-8')
            subprocess.run(sys.argv[1:], cwd=ROOT, check=True, env={**os.environ, 'FAMILIAR_E2E_CORE': direct,
                'FAMILIAR_E2E_RELAY': relay, 'FAMILIAR_E2E_SESSION': str(tmp / 'session.json'), 'FAMILIAR_E2E_JOIN': str(tmp / 'join')})
    except (RuntimeError, URLError):
        for path in tmp.glob('*.log'):
            for line in path.read_text(encoding='utf-8', errors='replace').splitlines()[-25:]:
                if not any(w in line.lower() for w in ('token', 'secret', 'password', 'claim', '?', 'join_key')):
                    print(path.name, line[:240], file=sys.stderr)
        raise
    finally:
        for proc in reversed(procs):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        tc.cleanup(home)


if __name__ == '__main__':
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='familiar-shell-') as folder:
        main(Path(folder).resolve())
