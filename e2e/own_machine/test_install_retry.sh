#!/usr/bin/env bash
# 验证 install_core.sh 失败后的步骤续装和既有 STEP 协议，以及 --no-relay / --extra-host、--background / --poll。
# 运行：bash e2e/own_machine/test_install_retry.sh；需要 bash、python3 和基本 POSIX 工具。
# git/uv/curl/systemd 全用临时桩，不联网、不安装引擎、不启动 Core。依赖换源用真的 core/scripts/uv_sync_mirrors.sh（装进桩仓库和安装包）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
python3 -I - "$ROOT" <<'PY'
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT = Path(sys.argv[1]) / 'core/scripts/install_core.sh'
sys.argv = [sys.argv[0]]

LOCK = '''[[package]]
name = "six"
source = { registry = "https://pypi.org/simple" }
wheels = [{ url = "https://files.pythonhosted.org/packages/d9/5a/six-1.16.0-py2.py3-none-any.whl", hash = "sha256:00" }]
'''

MOCK = r'''
import json
import os
from pathlib import Path
import sys
import time

name = Path(sys.argv[0]).name
a = sys.argv[1:]
root = Path(os.environ['MOCK_ROOT'])
def log(event):
    with (root / 'calls').open('a') as f:
        f.write(event + '\n')
def failing(event):
    return (root / ('fail_' + event)).exists()
def opt(flag):
    return a[a.index(flag) + 1] if flag in a else None
if name == 'df':
    print('Filesystem 1024-blocks Used Available Capacity Mounted on\nmock 999999999 0 999999999 0% /')
elif name == 'sudo':
    sys.exit(1)
elif name == 'git':
    if a[0] == 'clone':
        log('clone')
        if failing('download'):
            sys.exit(1)
        if failing('auth'):
            print("fatal: could not read Username for 'https://github.com': No such device or address", file=sys.stderr)
            sys.exit(128)
        repo = Path(a[-1])
        (repo / '.git').mkdir(parents=True)
        (repo / 'core').mkdir()
        (repo / 'core/pyproject.toml').write_text('[project]\n')
        for rel, text in json.loads(os.environ['MOCK_SYNC_FILES']).items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
    else:
        log('pull')
elif name == 'uv':
    if a[0] == '--version':
        print('uv mock')
    elif a[0] == 'sync':
        log('sync')
        while (root / 'hang_sync').exists():  # 模拟装依赖要很久：删掉这个文件才往下走
            time.sleep(0.05)
        log('index:' + os.environ.get('UV_DEFAULT_INDEX', ''))
        lock = Path('uv.lock').read_text() if Path('uv.lock').exists() else ''
        log('lock:' + ('tuna' if 'tuna.tsinghua' in lock else 'aliyun' if 'aliyun' in lock else 'pypi'))
        if failing('sync'):
            print('error: Failed to fetch: `https://files.pythonhosted.org/packages/x.whl` (dns error)', file=sys.stderr)
            sys.exit(1)
        if (root / 'fail_sync_net_once').exists():
            (root / 'fail_sync_net_once').unlink()
            print('error: Failed to download `cffi==2.1.1`: Failed to extract archive (network)', file=sys.stderr)
            sys.exit(2)
        for b in ('pam', 'python'):
            f = Path('.venv/bin') / b
            f.parent.mkdir(parents=True, exist_ok=True)
            if not f.exists():
                f.symlink_to(root / 'bin/mock')
elif name == 'python':
    if a[:2] == ['-m', 'pam.conf.deploy_config']:
        log('models:' + ' '.join(a[2:]))
    elif a[0] == '-c':
        log('config')
        if failing('config'):
            sys.exit(1)
        Path(a[2]).write_text(json.dumps(a[3:]))
elif name == 'pam':
    data = Path(a[1])
    cmd = a[2:]
    if cmd[0] == 'init':
        log('init')
        if failing('init'):
            sys.exit(1)
        data.mkdir(parents=True, exist_ok=True)
        (data / 'config.toml').write_text('[gateway]\n')
    elif cmd[0] == 'host-id':
        print(json.dumps({'host_id': 'aal55j3xb57m755l', 'pubkey': 'cHVi'}) if '--json' in cmd else 'aal55j3xb57m755l')
    elif cmd[:2] == ['owner', '--help']:
        print('set-claim')
    elif cmd[0] == 'pair':
        log('pair')
        print('familiar://join#MOCKLINK')
    elif cmd[:2] == ['owner', 'set-claim']:
        log('claim')
        sys.stdin.read()
        if failing('claim'):
            sys.exit(1)
elif name == 'curl':
    url = next(x for x in a if x.startswith(('http://', 'https://')))
    out, fmt = opt('-o'), opt('-w')
    if '-r' in a and '/packages/' in url:  # uv_sync_mirrors.sh 测速：写了 speed_<主机>（字节/秒）才取得到，否则退回探 /pip/
        host = url.split('/')[2]
        log('speed:' + host)
        sp = root / ('speed_' + host)
        if failing('net') or not sp.exists():
            sys.exit(22)
        print('262144 ' + sp.read_text().strip(), end='')
        sys.exit(0)
    if url.endswith('/pip/'):  # uv_sync_mirrors.sh 探索引：fail_probe_<主机> 或 fail_net 就当不通
        log('probe:' + url.split('/')[2])
        sys.exit(6 if failing('net') or failing('probe_' + url.split('/')[2]) else 0)
    def reply(code, body=b''):
        if out and body:
            Path(out).write_bytes(body)
        if fmt:
            print(code, end='')
    if url.endswith('/join'):
        log('join')
        if failing('join'):
            sys.exit(22)
        print(json.dumps({'code': 'J-selfpair1', 'expires_in': 1800}))
    elif '/register?' in url:
        body = json.loads(sys.stdin.read() or '{}') if '--data-binary' in a else {}
        log('register:' + url.split('code=')[-1])
        if body.get('prev_token'):
            log('register_prev:' + ('ok' if body['prev_token'] == 'mock-relay-token' else 'bad'))
        # 和真中继一样按状态码拒：接入码过期 410、host_id 已登记且没带对原令牌 409
        if failing('register'):
            print('code expired' + ('\n410' if fmt else ''))
        elif failing('register_claimed') and body.get('prev_token') != 'mock-relay-token':
            print('host_id already claimed' + ('\n409' if fmt else ''))
        else:
            print(json.dumps({'relay_token': 'mock-relay-token'}) + ('\n200' if fmt else ''))
    elif '/v1/health' in url:
        log('health')
        if failing('health'):
            sys.exit(7)
        print(json.dumps({'ok': True}))
    elif '/report-error?' in url:
        log('report')
    elif '/manifest?platform=core' in url:
        log('manifest:' + url.split('/')[2])
        site = (root / 'sites' / url.split('/')[2])
        if not site.exists():
            sys.exit(6)  # 解析不了域名
        if not (site / 'manifest.json').exists():
            reply('404', b'{"error":"not_found"}')
        else:
            reply('200', (site / 'manifest.json').read_bytes())
    elif '/v1/app/' in url:
        log('pkg:' + url.split('/')[2])
        f = root / 'sites' / url.split('/')[2] / url.rsplit('/', 1)[-1]
        reply('200', f.read_bytes()) if f.exists() else reply('404', b'{"error":"not_found"}')
elif name == 'systemctl':
    log('systemctl:' + a[1])
    if a[1] == 'restart' and failing('start'):
        sys.exit(1)
elif name == 'loginctl':
    if a[0] == 'show-user':
        print('yes' if (root / 'lingering').exists() else 'no')
    else:
        log('linger')
        if failing('linger'):
            sys.exit(1)
        (root / 'lingering').touch()
elif name == 'sleep':
    pass
elif name == 'systemd-run':
    log('systemd-run')
    rest, i = [], 0
    while i < len(a):
        if a[i] == '--unit':
            i += 2
        elif a[i].startswith('--') and not rest:
            i += 1
        else:
            rest = a[i:]
            break
    os.execvp(rest[0], rest)
'''


class InstallRetry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='pam-install-retry-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        mock = self.bin / 'mock'
        mock.write_text('#!' + sys.executable + '\n' + MOCK)
        mock.chmod(0o755)
        for name in ('git', 'uv', 'curl', 'df', 'sudo', 'systemctl', 'loginctl', 'sleep', 'systemd-run'):
            (self.bin / name).symlink_to(mock)
        self.repo = self.root / 'repo'
        self.data = self.home / '.pam-own'
        root = SCRIPT.parents[2]
        sync_files = {rel: (root / rel).read_text() for rel in ('core/scripts/uv_sync_mirrors.sh', 'core/src/pam/prompts/policies/deps.toml')}
        sync_files['core/uv.lock'] = LOCK
        self.sync_files = sync_files
        self.env = dict(os.environ, HOME=str(self.home), MOCK_ROOT=str(self.root), MOCK_SYNC_FILES=json.dumps(sync_files),
                        PATH=str(self.bin) + ':' + os.environ['PATH'],
                        PAM_REPO_DIR=str(self.repo), PAM_SKIP_BROWSER='1',
                        PAM_HOME=str(self.data), PAM_NODE_ID='own-retry',
                        PAM_CLAIM='', PAM_PORT='18820', PAM_UNIT='pam-core-own.service',
                        PAM_REPO_URL='example.invalid/pam.git', PAM_MIRROR='off',
                        PAM_RELAY_URL='https://relay.example.invalid', USER='mock')
        self.password = 'mock-password-never-save'
        self.claim = 'mock-claim-never-save-0123456789'

    def set_failure(self, name):
        (self.root / ('fail_' + name)).touch()

    def recover(self, name):
        (self.root / ('fail_' + name)).unlink()

    def run_install(self, *args, code='J-abcd1234', claim=None):
        join = ['--join', code] if code else []
        p = subprocess.run(['bash', str(SCRIPT), *join, '--secrets-stdin', *args],
                           input=self.password + '\n' + (self.claim if claim is None else claim) + '\n',
                           text=True, capture_output=True, env=self.env, timeout=20)
        self.assertNotIn(self.password, p.stdout + p.stderr)
        self.assertNotIn(self.claim, p.stdout + p.stderr)
        for f in self.data.rglob('*') if self.data.exists() else []:
            if f.is_file():
                self.assertNotIn(self.password, f.read_text())
                self.assertNotIn(self.claim, f.read_text())
        return p

    def run_bg(self, code='J-abcd1234'):
        p = self.run_install('--background', code=code)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout.strip().splitlines()[-1]

    def poll(self, seen=0):
        p = subprocess.run(['bash', str(self.data / 'install-run/install_core.sh'), '--poll', str(seen)],
                           text=True, capture_output=True, env=self.env, timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = p.stdout.splitlines()
        return lines[:-1], lines[-1]

    def wait_bg(self, until=lambda log, st: st.startswith('BG:exit:'), timeout=30):
        seen, log = 0, []
        end = time.time() + timeout
        while time.time() < end:
            new, st = self.poll(seen)
            log += new
            seen += len(new)
            if until(log, st):
                return log, st
            time.sleep(0.1)
        self.fail('后台安装没在 %ss 内到预期状态：%s' % (timeout, log[-5:]))

    def assert_bg_success(self, log, st):
        self.assertEqual(st, 'BG:exit:0', log[-5:])
        ids = ('preflight', 'download', 'install', 'detect', 'register', 'start')
        self.assertEqual([l for l in log if l.startswith('STEP:')], [f'STEP:{v}:{i}' for i in ids for v in ('start', 'done')])
        for f in self.data.rglob('*'):
            if f.is_file():
                self.assertNotIn(self.password, f.read_text(errors='replace'))
                self.assertNotIn(self.claim, f.read_text(errors='replace'))

    def test_background_install_runs_detached_and_polls(self):
        self.assertEqual(subprocess.run(['bash', str(SCRIPT), '--poll', '0'], text=True, capture_output=True, env=self.env).stdout, 'BG:none\n')
        self.assertEqual(self.run_bg(), 'BG:started:nohup')
        self.assert_bg_success(*self.wait_bg())
        self.assertIn('claim', self.calls())  # claim 经管道交给了后台那一份
        self.assertNotIn('systemd-run', self.calls())
        # 装完再用同一个接入码点重试：不重装，直接接上看结果
        self.assertEqual(self.run_bg(), 'BG:attached')
        self.assertEqual(self.calls().count('sync'), 1)
        _, st = self.poll(0)
        self.assertEqual(st, 'BG:exit:0')

    def test_background_uses_systemd_run_with_linger(self):
        (self.root / 'lingering').touch()
        self.assertEqual(self.run_bg(), 'BG:started:systemd')
        self.assert_bg_success(*self.wait_bg())
        self.assertIn('systemd-run', self.calls())

    def test_background_attach_and_replace(self):
        (self.root / 'hang_sync').touch()
        self.assertEqual(self.run_bg(), 'BG:started:nohup')
        log, st = self.wait_bg(lambda log, st: 'STEP:start:install' in log)
        self.assertEqual(st, 'BG:running')
        # ssh 断了重连后用同一个接入码再来：接上正在跑的那一次
        self.assertEqual(self.run_bg(), 'BG:attached')
        old = int((self.data / 'install-run/pid').read_text())
        # 换了接入码（App 重开后重新填密码）：停掉旧的，按续装记录接着装
        self.assertEqual(self.run_bg(code='J-newcode1'), 'BG:started:nohup')
        with self.assertRaises(ProcessLookupError):
            os.kill(old, 0)
        self.wait_bg(lambda log, st: 'STEP:start:install' in log)
        time.sleep(0.5)
        hung = subprocess.run(['pgrep', '-f', str(self.bin / 'uv') + ' sync'], capture_output=True, text=True).stdout.split()
        self.assertEqual(len(hung), 1, '旧的那次连同子进程都要停掉，只剩新的一份在装依赖')
        (self.root / 'hang_sync').unlink()
        log, st = self.wait_bg()
        self.assertEqual(st, 'BG:exit:0', log[-5:])
        self.assertIn('STEP:done:download', log)
        self.assertEqual(self.calls().count('clone'), 1)
        self.assertIn('register:J-newcode1', self.calls())

    def test_background_failure_reports_exit_code(self):
        self.set_failure('sync')
        self.run_bg()
        log, st = self.wait_bg()
        self.assertEqual(st, 'BG:exit:1')
        self.assertTrue([l for l in log if l.startswith('STEP:fail:install:安装依赖失败')])
        # 后台进程没写退出码就没了（被杀、机器重启）：报 dead
        rd = self.data / 'install-run'
        (rd / 'exit').unlink()
        (rd / 'pid').write_text('999999\n')
        self.assertEqual(self.poll(0)[1], 'BG:dead')
        # 一次给不完的行分几次给，读到最后才报退出码
        (rd / 'log').write_text(''.join(f'line {i}\n' for i in range(600)))
        (rd / 'exit').write_text('0\n')
        lines, st = self.poll(0)
        self.assertEqual((len(lines), st), (500, 'BG:running'))
        lines, st = self.poll(500)
        self.assertEqual((len(lines), st), (100, 'BG:exit:0'))

    def calls(self):
        p = self.root / 'calls'
        return p.read_text().splitlines() if p.exists() else []

    def state(self):
        return (self.data / 'install.state').read_text().splitlines()

    def assert_success(self, p):
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        ids = ('preflight', 'download', 'install', 'detect', 'register', 'start')
        self.assertEqual([l for l in p.stdout.splitlines() if l.startswith('STEP:')],
                         [f'STEP:{v}:{i}' for i in ids for v in ('start', 'done')])
        self.assertEqual(p.stdout.count('DETECT_RESULT:'), 1)
        self.assertFalse((self.data / 'install.state').exists())

    def test_linger_failure_fails_start_and_says_why(self):
        # T-332：enable-linger 开不了，ssh 断开后 Core 会停——这一步算失败、照实说，修好后重试接着装
        self.set_failure('linger')
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        self.assertIn('STEP:fail:start:没法让 Core 在你断开 ssh 后继续运行', p.stdout)
        self.assertIn('sudo loginctl enable-linger mock', p.stdout)
        self.assertNotIn('STEP:done:start', p.stdout)
        self.recover('linger')
        self.assert_success(self.run_install())

    def test_linger_already_on_is_not_touched(self):
        (self.root / 'lingering').touch()
        self.assert_success(self.run_install())
        self.assertNotIn('linger', self.calls())

    def test_download_failure_retries_download(self):
        self.set_failure('download')
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        self.assertIn('STEP:fail:download:', p.stdout)
        self.assertEqual(self.state(), [f'repo:{self.repo}', 'done:preflight'])
        self.recover('download')
        self.assert_success(self.run_install())
        self.assertEqual(self.calls().count('clone'), 2)

    def test_local_source_and_dry_run_do_not_clone(self):
        self.assert_success(self.run_install())
        (self.root / 'calls').unlink()
        self.set_failure('register')
        (self.data / 'secrets/relay.token').unlink()
        p = self.run_install('--local-src', str(self.repo))
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.calls().count('clone'), 0)
        self.assertEqual(self.calls().count('pull'), 0)
        self.recover('register')
        self.assert_success(self.run_install('--local-src', str(self.repo)))
        self.assertEqual(self.calls().count('sync'), 1)

    def test_dependency_failure_retries_without_cloning(self):
        self.set_failure('sync')
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        self.assertIn('STEP:fail:install:安装依赖失败', p.stdout)
        self.assertEqual(self.state(), [f'repo:{self.repo}', 'done:preflight', 'done:download'])
        self.assertNotIn('STEP:start:detect', p.stdout)
        self.assertEqual(self.calls().count('sync'), 3, 'PyPI, 清华, 阿里云 each tried once')
        self.recover('sync')
        self.assert_success(self.run_install())
        self.assertEqual(self.calls().count('clone'), 1)
        self.assertEqual(self.calls().count('sync'), 4)

    def test_init_and_config_failure_keep_dependencies(self):
        for failure in ('init', 'config'):
            with self.subTest(failure=failure):
                self.set_failure(failure)
                p = self.run_install()
                self.assertEqual(p.returncode, 1)
                self.assertIn('STEP:fail:install:', p.stdout)
                self.assertNotIn('STEP:done:install', p.stdout)
                self.assertIn('done:dependencies', self.state())
                before = self.calls().count('sync')
                self.recover(failure)
                self.set_failure('register')
                p = self.run_install()
                self.assertEqual(p.returncode, 1)
                self.assertIn('STEP:fail:register:', p.stdout)
                self.assertEqual(self.calls().count('sync'), before)
                self.recover('register')

    def test_registration_failure_keeps_completed_work(self):
        self.set_failure('register')
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stdout.count('STEP:fail:'), 1)
        self.assertIn('done:install', self.state())
        self.assertNotIn('done:register', self.state())
        self.recover('register')
        self.assert_success(self.run_install(code='J-newcode1'))
        self.assertEqual(self.calls().count('sync'), 1)
        self.assertEqual(self.calls().count('config'), 2)
        self.assertEqual(stat.S_IMODE((self.data / 'secrets/relay.token').stat().st_mode), 0o600)

    def test_claim_failure_belongs_to_register(self):
        self.set_failure('claim')
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        self.assertIn('STEP:fail:register:', p.stdout)
        self.assertNotIn('STEP:done:register', p.stdout)
        self.recover('claim')
        self.assert_success(self.run_install())
        self.assertEqual(self.calls().count('register:J-abcd1234'), 1)
        self.assertEqual(self.calls().count('claim'), 2)
        self.assertEqual(self.calls().count('sync'), 1)

    def test_start_retry_registers_new_join_code(self):
        self.set_failure('start')
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        self.assertIn('STEP:fail:start:', p.stdout)
        self.assertIn('done:register', self.state())
        self.recover('start')
        self.assert_success(self.run_install(code='J-newcode1'))
        self.assertEqual(self.calls().count('register:J-newcode1'), 1)
        self.assertIn('register_prev:ok', self.calls())  # 换码重新登记带上原来的令牌（中继据此认出同一台）
        self.assertEqual(self.calls().count('sync'), 1)
        self.assertEqual(self.calls().count('claim'), 2)

    def test_reinstall_reclaims_with_prev_token_and_says_why(self):
        self.assert_success(self.run_install())
        self.set_failure('register_claimed')  # 中继上这台已登记过：带对原令牌照常换码登记成功
        self.assert_success(self.run_install('--fresh', code='J-newcode2'))
        (self.data / 'secrets/relay.token').unlink()  # 原令牌丢了：说清是没法证明同一台，不再说「配对码过期」
        p = self.run_install('--fresh', code='J-newcode3')
        self.assertEqual(p.returncode, 1)
        self.assertIn('STEP:fail:register:这台服务器在中继上登记过', p.stdout)
        self.recover('register_claimed')
        self.set_failure('register')
        p = self.run_install('--fresh', code='J-newcode4')
        self.assertIn('STEP:fail:register:加入码已过期', p.stdout)
        self.assertNotIn('配对码', p.stdout)

    def test_health_failure_retries_start(self):
        self.set_failure('health')
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        self.assertIn('STEP:fail:start:', p.stdout)
        self.assertNotIn('done:start', self.state())
        self.recover('health')
        self.assert_success(self.run_install())
        self.assertEqual(self.calls().count('sync'), 1)
        self.assertEqual(self.calls().count('register:J-abcd1234'), 1)

    def test_missing_venv_reinstalls(self):
        self.set_failure('register')
        self.run_install()
        shutil.rmtree(self.repo / 'core/.venv')
        self.recover('register')
        self.assert_success(self.run_install())
        self.assertEqual(self.calls().count('sync'), 2)

    def test_missing_source_invalidates_dependency_checkpoint(self):
        self.set_failure('register')
        self.run_install()
        (self.repo / 'core/pyproject.toml').unlink()
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.calls().count('sync'), 2)
        self.assertEqual(self.calls().count('pull'), 1)

    def test_fresh_and_dry_run(self):
        self.set_failure('register')
        self.run_install()
        state = (self.data / 'install.state').read_bytes()
        p = self.run_install('--dry-run', '--fresh')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((self.data / 'install.state').read_bytes(), state)
        self.assertEqual(self.calls().count('sync'), 1)
        self.recover('register')
        self.assert_success(self.run_install('--fresh'))
        self.assertEqual(self.calls().count('sync'), 2)
        self.assertEqual(self.calls().count('pull'), 1)

    def test_retry_reads_and_validates_fresh_secrets(self):
        self.set_failure('register')
        self.run_install()
        p = self.run_install(claim='short')
        self.assertEqual(p.returncode, 1)
        self.assertIn('STEP:fail:preflight:claim 至少', p.stdout)
        self.assertEqual(self.calls().count('sync'), 1)
        self.recover('register')
        self.assert_success(self.run_install())

    def test_legacy_token_and_source_change(self):
        self.set_failure('start')
        self.run_install()
        (self.data / 'relay.join').unlink()
        self.recover('start')
        self.env['PAM_REPO_DIR'] = str(self.root / 'other-repo')
        self.assert_success(self.run_install(code='J-newcode1'))
        self.assertEqual(self.calls().count('sync'), 2)
        self.assertEqual(self.calls().count('register:J-newcode1'), 0)

    def test_success_removes_checkpoint_for_next_update(self):
        self.assert_success(self.run_install())
        self.assert_success(self.run_install())
        self.assertEqual(self.calls().count('pull'), 1)
        self.assertEqual(self.calls().count('sync'), 2)

    def test_no_relay_listens_on_extra_host(self):
        p = self.run_install('--no-relay', '--extra-host', '192.168.1.20', '--extra-host=192.168.1.20', code=None)
        self.assert_success(p)
        self.assertFalse([c for c in self.calls() if c.startswith(('register:', 'report'))])
        relay, _token, port, node, hosts, no_relay_requested = json.loads((self.data / 'config.toml').read_text())
        self.assertEqual((relay, port, node, hosts), ('', '18820', 'own-retry', '127.0.0.1,192.168.1.20'))
        self.assertEqual(no_relay_requested, '1')
        unit = (self.home / '.config/systemd/user/pam-core-own.service').read_text()
        self.assertIn('pam serve --host 127.0.0.1 --host 192.168.1.20 --port 18820', unit)
        self.assertIn('http://192.168.1.20:18820', p.stdout)
        self.assertFalse((self.data / 'secrets/relay.token').exists())

    def test_relay_install_keeps_loopback_only(self):
        self.assert_success(self.run_install())
        relay, _token, _port, _node, hosts, no_relay_requested = json.loads((self.data / 'config.toml').read_text())
        self.assertEqual((relay, hosts), ('https://relay.example.invalid', '127.0.0.1'))
        self.assertEqual(no_relay_requested, '0')

    def test_no_relay_argument_errors(self):
        for args, code in ((['--no-relay'], 'J-abcd1234'), (['--no-relay', '--extra-host', '0.0.0.0'], None),
                           (['--no-relay', '--extra-host', 'lan.local'], None)):  # 不带任何参数现在是合法的（自己要接入码），见下面 test_no_join_code_*
            with self.subTest(args=args, code=code):
                p = self.run_install(*args, code=code)
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertFalse(self.calls())

    # —— 安装包（core-src.zip，发布站点 /v1/app/manifest?platform=core&channel=src）——
    def publish(self, host, version='1'):
        import hashlib, zipfile
        site = self.root / 'sites' / host
        site.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(site / 'core-src.zip', 'w') as z:
            z.writestr('core/pyproject.toml', '[project]\n')
            z.writestr('core/VERSION_MARK', version)
            for rel, text in self.sync_files.items():
                z.writestr(rel, text)
            z.writestr('diary/pyproject.toml', '[project]\n')
        sha = hashlib.sha256((site / 'core-src.zip').read_bytes()).hexdigest()
        (site / 'manifest.json').write_text(json.dumps({'url': '/v1/app/core-src.zip', 'sha256': sha, 'version': '9.9.9+1'}))
        return sha

    def use_dist(self, *hosts):
        del self.env['PAM_REPO_URL']
        self.env['PAM_DIST_URL'] = ' '.join(f'https://{h}/v1/app' for h in hosts)

    def test_dist_package_falls_through_to_next_site_and_skips_same_package(self):
        (self.root / 'sites/empty.invalid').mkdir(parents=True)  # 站点在、但这个版本没发 Core 安装包
        sha = self.publish('ok.invalid')
        self.use_dist('empty.invalid', 'ok.invalid')
        self.assert_success(self.run_install())
        self.assertEqual((self.repo / '.pam-dist').read_text().strip(), sha)
        self.assertTrue((self.repo / 'diary/pyproject.toml').is_file())
        self.assertEqual(self.calls().count('pkg:ok.invalid'), 1)
        self.assertEqual(self.calls().count('clone'), 0)
        p = self.run_install()  # 再装一次（升级检查）：同一个包不重下，uv sync 照常补差
        self.assert_success(p)
        self.assertIn('不重下', p.stdout)
        self.assertEqual(self.calls().count('pkg:ok.invalid'), 1)

    def test_dist_failure_says_which_site_and_why(self):
        (self.root / 'sites/empty.invalid').mkdir(parents=True)
        self.use_dist('empty.invalid', 'gone.invalid')
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        fail = next(l for l in p.stdout.splitlines() if l.startswith('STEP:fail:download:'))
        self.assertIn('拿不到 Core 安装包', fail)
        self.assertIn('empty.invalid 上没有 Core 安装包（404', fail)
        self.assertIn('连不上 gone.invalid（解析不了域名', fail)
        self.assertNotIn('超时', fail)

    def test_listed_but_missing_package_is_not_called_network(self):
        self.publish('half.invalid')
        (self.root / 'sites/half.invalid/core-src.zip').unlink()  # manifest 登记了、包没传上去（0.3.9.3 线上就是这样）
        self.use_dist('half.invalid')
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        fail = next(l for l in p.stdout.splitlines() if l.startswith('STEP:fail:download:'))
        self.assertIn('half.invalid 登记了 Core 9.9.9+1 的安装包，但文件不在（404', fail)
        self.assertIn('不是你这边的问题', fail)
        self.assertNotIn('网络恢复', fail)

    def test_git_without_access_is_not_called_network(self):
        self.set_failure('auth')
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        self.assertIn('不存在或没有访问权限（不是网络问题）', p.stdout)

    def lock_text(self):
        return (self.repo / 'core/uv.lock').read_text()

    def test_dependency_network_failure_switches_to_mirror_once(self):
        # PyPI 探得通但下载断了：换清华，锁文件里的地址临时换成清华的同一路径（版本、哈希不变），装完换回去
        (self.root / 'fail_sync_net_once').touch()
        p = self.run_install()
        self.assert_success(p)
        self.assertEqual(self.calls().count('sync'), 2)
        idx = [c for c in self.calls() if c.startswith('index:')]
        self.assertEqual(idx[-1], 'index:https://pypi.tuna.tsinghua.edu.cn/simple')
        self.assertEqual([c for c in self.calls() if c.startswith('lock:')], ['lock:pypi', 'lock:tuna'])
        self.assertEqual(self.lock_text(), LOCK, 'the lock file is put back after a mirror install')
        self.assertFalse((self.repo / 'core/uv.lock.pypi').exists())
        self.assertIn('从PyPI下载失败', (self.data / 'logs/install.log').read_text())

    def test_pypi_unreachable_goes_to_tsinghua_without_touching_pypi(self):
        self.set_failure('probe_pypi.org')
        self.assert_success(self.run_install())
        self.assertEqual([c for c in self.calls() if c.startswith('lock:')], ['lock:tuna'], 'no download attempt against PyPI')
        self.assertIn('连不上PyPI', (self.data / 'logs/install.log').read_text())
        self.assertEqual(self.lock_text(), LOCK)

    def test_pypi_and_tsinghua_unreachable_goes_to_aliyun(self):
        self.set_failure('probe_pypi.org')
        self.set_failure('probe_pypi.tuna.tsinghua.edu.cn')
        self.assert_success(self.run_install())
        self.assertEqual([c for c in self.calls() if c.startswith('index:')], ['index:https://mirrors.aliyun.com/pypi/simple'])
        self.assertEqual([c for c in self.calls() if c.startswith('lock:')], ['lock:aliyun'])

    def test_cn_machine_tries_mirrors_before_pypi(self):
        self.env['PAM_MIRROR'] = 'cn'
        self.assert_success(self.run_install())
        self.assertEqual([c for c in self.calls() if c.startswith('lock:')], ['lock:tuna'])

    def test_fastest_measured_index_is_used_even_when_pypi_answers(self):
        # PyPI 通但慢（国内办公网 ~80 KB/s）：按测速用最快的阿里云，不再「通就用」
        for host, bps in (('files.pythonhosted.org', 80_000), ('pypi.tuna.tsinghua.edu.cn', 300_000), ('mirrors.aliyun.com', 600_000)):
            (self.root / ('speed_' + host)).write_text(str(bps))
        self.assert_success(self.run_install())
        self.assertEqual([c for c in self.calls() if c.startswith('lock:')], ['lock:aliyun'])
        self.assertEqual(sorted(c for c in self.calls() if c.startswith('speed:')),
                         ['speed:files.pythonhosted.org', 'speed:mirrors.aliyun.com', 'speed:pypi.tuna.tsinghua.edu.cn'])
        self.assertIn('测速 585 KB/s', (self.data / 'logs/install.log').read_text())
        self.assertEqual(self.lock_text(), LOCK)

    def test_offline_fails_install_and_says_network(self):
        self.set_failure('net')
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        fail = next(l for l in p.stdout.splitlines() if l.startswith('STEP:fail:install:'))
        self.assertIn('下载依赖包时网络出错', fail)
        self.assertEqual(self.calls().count('sync'), 0, 'every index is probed and skipped, nothing half-installed')
        self.assertEqual(self.lock_text(), LOCK)

    def test_upgrade_whose_dependencies_cannot_be_installed_rolls_back(self):
        # 升级：新安装包下好了、新依赖装不上 → 代码和已装的环境退回上一版，Core 照常；联网后重试会重新下这个包
        old = self.publish('ok.invalid', version='1')
        self.use_dist('ok.invalid')
        self.assert_success(self.run_install())
        venv = self.repo / 'core/.venv/bin/pam'
        self.assertTrue(venv.exists())
        new = self.publish('ok.invalid', version='2')
        self.assertNotEqual(old, new)
        self.set_failure('net')
        p = self.run_install()
        self.assertEqual(p.returncode, 1)
        fail = next(l for l in p.stdout.splitlines() if l.startswith('STEP:fail:install:'))
        self.assertIn('已退回上一版，Core 照常运行', fail)
        self.assertEqual((self.repo / 'core/VERSION_MARK').read_text(), '1')
        self.assertEqual((self.repo / '.pam-dist').read_text().strip(), old)
        self.assertTrue(venv.exists(), 'the installed environment went back with the old code')
        self.assertFalse(Path(str(self.repo) + '.old').exists())
        self.assertNotIn('done:download', self.state())
        self.recover('net')
        self.assert_success(self.run_install())
        self.assertEqual((self.repo / 'core/VERSION_MARK').read_text(), '2')
        self.assertFalse(Path(str(self.repo) + '.old').exists(), 'the previous version is removed once the new one is installed')

    def test_models_left_empty_without_engine_and_share_relay_set(self):
        self.env['PAM_SHARE_RELAY_URL'] = 'https://share.example.invalid'
        self.assert_success(self.run_install())
        models = [c for c in self.calls() if c.startswith('models:')]
        self.assertEqual(len(models), 1)
        self.assertIn('own-retry --config', models[0])
        self.assertIn('--no-engine', models[0])
        self.assertIn('--share-relay https://share.yoliyoli.uk', models[0])

    def test_no_join_code_gets_one_from_relay_and_prints_pairing_link(self):
        # 在服务器上直接跑、不带任何参数：自己向中继要接入码、注册，装完打印加入码（pam pair）
        pick = lambda: [c for c in self.calls() if c.startswith(('join', 'register:', 'pair', 'claim'))]
        p = self.run_install(code=None, claim='')
        self.assert_success(p)
        self.assertEqual(pick(), ['join', 'register:J-selfpair1', 'pair'])
        self.assertIn('familiar://join#MOCKLINK', p.stdout)
        self.assertIn(' pair)', p.stdout)  # 过期了再要一个的那条命令
        # 再跑一遍：已经在中继上，不再要接入码、不再注册，只再出一个加入码
        p = self.run_install(code=None, claim='')
        self.assert_success(p)
        self.assertEqual(pick(), ['join', 'register:J-selfpair1', 'pair', 'pair'])

    def test_no_join_code_relay_unreachable_fails_in_register(self):
        self.set_failure('join')
        p = self.run_install(code=None, claim='')
        self.assertEqual(p.returncode, 1)
        self.assertIn('STEP:fail:register:向中继要加入码失败', p.stdout)
        self.assertFalse([c for c in self.calls() if c.startswith(('register:', 'pair'))])

    def test_app_driven_install_does_not_print_pairing(self):
        p = self.run_install()
        self.assert_success(p)
        self.assertFalse([c for c in self.calls() if c in ('join', 'pair')])
        self.assertNotIn('familiar://join#', p.stdout)

    def test_running_engine_is_left_to_core_when_package_has_engines_module(self):
        # 探测到在跑的引擎：安装包带 pam/model/engines.py（Core 自己登记）→ 不写 provider；旧安装包没有 → 仍按旧办法写进 config.toml
        self.assert_success(self.run_install())
        det = self.repo / 'core/scripts/detect_engines.sh'
        det.parent.mkdir(parents=True, exist_ok=True)
        det.write_text('echo \'{"engines":[{"kind":"ollama","base_url":"http://127.0.0.1:11434/v1","models":["qwen2.5:7b"],"state":"running"}],'
                       '"has_nvidia":false,"gpu_info":null}\'\n')
        models = lambda: [c for c in self.calls() if c.startswith('models:')][-1]
        p = self.run_install('--fresh')
        self.assert_success(p)
        self.assertIn('--engine-url http://127.0.0.1:11434/v1 --engine-model qwen2.5:7b --engine-kind ollama', models())
        mod = self.repo / 'core/src/pam/model/engines.py'
        mod.parent.mkdir(parents=True, exist_ok=True)
        mod.touch()
        p = self.run_install('--fresh')
        self.assert_success(p)
        self.assertIn('--no-engine', models())
        self.assertNotIn('--engine-url', models())
        self.assertIn('Core 启动后自动接上', p.stdout)


if __name__ == '__main__':
    unittest.main(verbosity=2)
PY
