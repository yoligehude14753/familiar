#!/usr/bin/env python3
# 干什么：隔离验证发版配置优先级、目标状态、主机 profile（PAM_BUILD_PROFILE 两档 / 非法值 / 脚本不再硬编码老主机）和 full_pytest 的实际执行。
# 怎么跑：python3 -I ~/Documents/pam-muse-ref/tools/test_release_config.py
# 需要：bash、git；命令桩与状态仅写临时目录，不连接远端。
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parent
OPS = TOOLS.parent.parent   # ops/

# 主机 profile 的权威值表（Phase 2 §3.2）：改这里等于改契约，改之前先想清楚远端那台是不是真有这个路径。
PROFILES = {
    'heyi': {
        'PAM_BUILD_HOST': 'heyi-far',
        'PAM_REMOTE_REPO': '/home/ai/work/fg-wts/v2',
        'PAM_REMOTE_BUILD_ROOT': '/home/ai/pam-build',
        'PAM_NODE_BIN': '/usr/bin',
        'PAM_ANDROID_SDK': '/home/ai/android-sdk',
        'PAM_REMOTE_JDK': '/home/ai/jdk17',
        'PAM_REMOTE_CHROME': '/home/ai/.cache/ms-playwright/chromium_headless_shell-1248/'
                              'chrome-headless-shell-linux64/chrome-headless-shell',
    },
    'daheng': {
        'PAM_BUILD_HOST': 'ai@192.168.199.118',
        'PAM_REMOTE_REPO': '/home/ai/pam-android-build/repo',
        'PAM_REMOTE_BUILD_ROOT': '/home/ai/pam-android-build',
        'PAM_NODE_BIN': '/home/ai/pam-android-build/tools/node/bin',
        'PAM_ANDROID_SDK': '/home/ai/pam-android-build/tools/sdk',
        'PAM_REMOTE_JDK': '/home/ai/pam-android-build/tools/jdk-17.0.21+9',
        'PAM_REMOTE_CHROME': '/home/ai/.cache/ms-playwright/chromium_headless_shell-1248/'
                              'chrome-headless-shell-linux64/chrome-headless-shell',
    },
}
# 运行路径上必须统一走 profile 的脚本（相对 ops/）；文档/历史注释不算
PROFILE_CONSUMERS = ('release/tools/remote_test.sh', 'release/tools/release_daheng_build.sh',
                     'release/tools/daheng_android.sh', 'release/tools/daheng_test.sh',
                     'release/tools/merge_gate.sh', 'release/tools/full_pytest.sh',
                     'release/tools/release_now.sh', 'inspiration_site.sh')
# 这些脚本在发布链路上一定要 release_env.sh 的完整环境（PATH / gh 凭证 / ERR trap），不是只拿 profile
FULL_ENV_CONSUMERS = ('release/tools/release_now.sh',)
# 降级标记：旁边没有 release_env.sh（单文件拷贝 / core/tests 的临时目录）时必须退回迁移前的默认值，
# 那些默认值里当然还会有老主机和老路径——只允许出现在标了这一串的行上，其它地方仍然是硬编码违规。
LEGACY_MARKER = 'legacy-default'


class RemoteTestScriptTests(unittest.TestCase):
    """remote_test.sh 不能把每次 pytest 的临时目录留在 /tmp/pytest-of-ai 里（daheng 磁盘告警的根因）。"""

    def test_syntax_and_basetemp(self):
        script = TOOLS / 'remote_test.sh'
        self.assertEqual(subprocess.run(['/bin/bash', '-n', str(script)], capture_output=True).returncode, 0)
        text = script.read_text('utf-8')
        self.assertIn('--basetemp=$REMOTE_PYTEST_TMP', text)
        self.assertIn('/tmp/pamt-$(printf %s "$SLUG" | cksum', text)  # 校验和命名：短，不超 unix socket 路径上限
        # 清理不再是脚本末尾的一行 rm，而是内联 ops/lib/basetemp_guard.sh 的自清理（trap 在退出/被杀时按 pytest 退出码清）
        self.assertIn('pamt_finish()', text)                                    # 自清理函数存在
        self.assertRegex(text, r"trap 'pamt_finish .*' EXIT")                   # 且挂在 EXIT 上（含 ssh 断开）
        self.assertIn('/pamt-?*', text)                                         # 白名单前缀：只清 /tmp/pamt-* /tmp/pt-* 等
        self.assertIn('/pt-?*', text)
        self.assertIn('.pam-keep-fail', text)                                   # 失败保留现场……
        self.assertIn('[ "$d" != "$bt" ] && [ -f "$d/.pam-keep-fail" ]', text)  # ……全机只留最近 1 份（其余带标记的删）
        self.assertNotIn('rm -rf "$REMOTE_PYTEST_TMP"', text)                   # 不再靠"走到最后一行"才删

    def test_basetemp_path_is_short_for_any_branch(self):
        out = subprocess.run(['/bin/bash', '-c', 'SLUG=$(printf "x%.0s" {1..60}); echo "/tmp/pamt-$(printf %s "$SLUG" | cksum | cut -d" " -f1)"'],
                             capture_output=True, text=True).stdout.strip()
        # 路径 + /popen-gw127/ + pytest 截断到 30 字符的测试目录名 + socket 文件名，要在 108 字节以内
        self.assertLess(len(out) + len('/popen-gw127/') + 31 + 40, 108, out)


class BuildProfileTests(unittest.TestCase):
    """主机 profile 是唯一解析层（Phase 2 §3.2）：两档取值、默认档、非法值、只拿 profile 时不改 PATH/trap、脚本不留老主机硬编码。"""

    def run_bash(self, command, **env):
        base = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(Path.home())}
        return subprocess.run(['/bin/bash', '-c', f'source "{TOOLS / "release_env.sh"}"; {command}'],
                              env={**base, **env}, text=True, errors='replace', capture_output=True)

    def test_each_profile_resolves_its_own_host_and_paths(self):
        for profile, expected in PROFILES.items():
            with self.subTest(profile=profile):
                result = self.run_bash('env', PAM_BUILD_PROFILE=profile)
                self.assertEqual(result.returncode, 0, result.stderr)
                values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
                self.assertEqual(values['PAM_BUILD_PROFILE'], profile)
                for key, want in expected.items():
                    self.assertEqual(values[key], want, f'{profile}:{key}')

    def test_default_profile_is_heyi(self):
        result = self.run_bash('printf "%s " "$PAM_BUILD_PROFILE" "$PAM_BUILD_HOST" "$PAM_REMOTE_REPO"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ['heyi', PROFILES['heyi']['PAM_BUILD_HOST'],
                                                 PROFILES['heyi']['PAM_REMOTE_REPO']])

    def test_invalid_profile_exits_2_without_falling_back(self):
        for value in ('bogus', 'HeYi', 'heyi ', 'Daheng'):
            with self.subTest(value=value):
                result = self.run_bash('printf survived', PAM_BUILD_PROFILE=value)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertIn('PAM_BUILD_PROFILE=' + value, result.stderr)
                self.assertIn('heyi | daheng', result.stderr)

    def test_profile_only_leaves_path_and_err_trap_alone(self):
        result = self.run_bash('printf "%s|%s|%s" "$PATH" "$PAM_BUILD_HOST" "$(trap -p ERR)"',
                               PAM_ENV_PROFILE_ONLY='1')
        self.assertEqual(result.returncode, 0, result.stderr)
        path, host, err_trap = result.stdout.split('|')
        self.assertEqual(path, '/usr/bin:/bin:/usr/sbin:/sbin')   # 只看 profile：不改进程 PATH
        self.assertEqual(host, PROFILES['heyi']['PAM_BUILD_HOST'])
        self.assertEqual(err_trap, '')                            # 也不装 release_env 的 ERR trap
        # 默认（不设开关）才接管 PATH：发版脚本要的 rsync 包装 / gh / fnm node 都在 PATH 里
        result = self.run_bash('printf "%s" "$PATH"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('pam-muse-ref/tools/bin', result.stdout)

    def test_remote_test_degrades_to_pre_migration_defaults(self):
        """core/tests/test_ops_scripts.py 把 remote_test.sh 单文件拷到临时目录跑：那里没有 release_env.sh。"""
        text = (TOOLS / 'remote_test.sh').read_text('utf-8')
        self.assertIn("_LEGACY_REMOTE_PATH='$HOME/.local/bin:", text)   # 单引号：$HOME 留给远端展开
        self.assertIn('REMOTE_PATH="${REMOTE_PATH:-$_LEGACY_REMOTE_PATH}"', text)
        self.assertIn("_LEGACY_REMOTE_CHROME='$HOME/.cache/ms-playwright", text)
        self.assertIn('${PAM_BUILD_HOST:-ai@192.168.199.118}', text)    # 降级主机（uv / node 都在那些 PATH 目录里，缺了就跑不动）
        self.assertIn('${PAM_REMOTE_REPO:-~/personal-ai-muse}', text)   # 拷底的最终兜底

    def test_scripts_take_host_from_profile_not_hardcoded(self):
        env_text = (TOOLS / 'release_env.sh').read_text('utf-8')
        for host in ('heyi-far', 'ai@192.168.199.118', 'work/fg-wts/v2', 'pam-android-build'):
            self.assertIn(host, env_text)   # 老主机与老路径只允许出现在 profile 这一处
        for name in PROFILE_CONSUMERS:
            with self.subTest(script=name):
                text = (OPS / name).read_text('utf-8')
                self.assertIn('release_env.sh', text, name)          # 统一 source 解析层
                if name not in FULL_ENV_CONSUMERS:
                    self.assertIn('PAM_ENV_PROFILE_ONLY=1', text, name)  # 只拿 profile，不带副作用
                else:
                    self.assertNotIn('PAM_ENV_PROFILE_ONLY=1', text, name)  # 发版主体要完整环境
                # 降级：必须有 "[[ -f … ]]" 的守卫（缺文件不许死；用 if / || 形式，set -e 下裸 && 会直接退出）
                guards = [line for line in text.splitlines()
                          if '[[ -f ' in line and ('release_env' in line or '_ENV' in line)]
                self.assertTrue(guards, f'{name}：缺 [[ -f … release_env.sh ]] 降级守卫')
                code = [line for line in text.splitlines() if not line.lstrip().startswith('#')]
                for bad in ('ai@192.168.199.118', 'pam-android-build'):
                    offenders = [line.strip() for line in code if bad in line and LEGACY_MARKER not in line]
                    self.assertEqual(offenders, [], f'{name}：{bad} 只允许出现在标了 {LEGACY_MARKER} 的降级行')
        # health-check.sh 跑在被监控主机自己身上，运行期不查主机，也就不 source profile；只要求不留老主机
        text = (OPS / 'monitor/health-check.sh').read_text('utf-8')
        self.assertNotIn('ai@192.168.199.118', text)


class ReleaseConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.tools = self.home / 'Documents/pam-muse-ref/tools'
        self.tools.mkdir(parents=True)
        for name in ('release_env.sh', 'release_auto.sh', 'full_pytest.sh'):
            shutil.copy2(TOOLS / name, self.tools / name)
        (self.home / '.pam/logs').mkdir(parents=True)
        self.env = {'HOME': str(self.home), 'PATH': '/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin',
                    'LANG': 'en_US.UTF-8', 'FULL_PYTEST_RERUN': '0'}

    def run_shell(self, command, **env):
        return subprocess.run(['/bin/bash', '-euo', 'pipefail', '-c', command],
                              env={**self.env, **env}, text=True, errors='replace', capture_output=True)

    def load(self, **env):
        result = self.run_shell('source "$HOME/Documents/pam-muse-ref/tools/release_env.sh"; '
                                'release_load_config; env', **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)

    def test_defaults_and_child_exports(self):
        values = self.load()
        self.assertEqual(values['PAM_RELEASE_TARGETS'], 'daheng')
        # 部署目标的 SSH 主机不再写死，落在主机 profile 上（默认档 heyi）
        self.assertEqual(values['PAM_BUILD_PROFILE'], 'heyi')
        self.assertEqual(values['HEYI_HOST'], PROFILES['heyi']['PAM_BUILD_HOST'])
        self.assertEqual(values['HOST'], values['HEYI_HOST'])
        self.assertEqual(values['REMOTE_HOST'], values['HEYI_HOST'])
        self.assertEqual(values['PAM_DEPLOY_GROUP'], '0')
        self.assertEqual(values['STAMP'], str(self.home / '.pam/release/daheng/.last_release'))
        self.assertEqual(values['RELEASE_MARKER'], str(self.home / '.pam/release/daheng/release-unverified'))

    def test_environment_over_file_over_defaults(self):
        (self.home / '.pam/release.env').write_text(
            'HEYI_HOST=file-host\nPAM_MVP_PROFILE=file-profile\n'
            'STAMP=/file/stamp\nRELEASE_MARKER=/file/marker\nPAM_DEPLOY_GROUP=1\nFORCE_CLIENTS=0\nFORCE_BIG=0\n')
        values = self.load(HEYI_HOST='explicit-host', STAMP='/explicit/stamp', PAM_DEPLOY_GROUP='0',
                           FORCE_CLIENTS='1', FORCE_BIG='1')
        self.assertEqual(values['HEYI_HOST'], 'explicit-host')
        self.assertEqual(values['HOST'], 'explicit-host')
        self.assertEqual(values['STAMP'], '/explicit/stamp')
        self.assertEqual(values['PAM_DEPLOY_GROUP'], '0')
        self.assertEqual(values['FORCE_CLIENTS'], '1')
        self.assertEqual(values['FORCE_BIG'], '1')
        self.assertEqual(values['PAM_MVP_PROFILE'], 'file-profile')
        self.assertEqual(values['RELEASE_MARKER'], '/file/marker')

    def test_apply_is_idempotent_and_preserves_other_settings(self):
        config = self.home / '.pam/release.env'
        config.write_text('# keep\nPAM_MVP_PROFILE=existing\n')
        command = 'bash "$HOME/Documents/pam-muse-ref/tools/release_env.sh" --apply'
        first = self.run_shell(command)
        self.assertEqual(first.returncode, 0, first.stderr)
        before = config.read_bytes()
        modified = config.stat().st_mtime_ns
        second = self.run_shell(command)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(before, config.read_bytes())
        self.assertEqual(modified, config.stat().st_mtime_ns)
        self.assertIn('PAM_MVP_PROFILE=existing', config.read_text())
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.home / '.pam/release/daheng/.last_release').exists())
        self.assertFalse((self.home / '.pam/release/daheng/release-unverified').exists())

    def test_apply_persists_final_sha_for_child_scripts(self):
        repo, _, _ = self.setup_pytest()
        sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], env=self.env, text=True).strip()
        result = self.run_shell('bash "$HOME/Documents/pam-muse-ref/tools/release_env.sh" --apply', RELEASE_REF=sha)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.load()['RELEASE_REF'], sha)
        self.assertIn('RELEASE_REF=' + sha, (self.home / '.pam/release.env').read_text())
        self.assertEqual(self.load(RELEASE_REF='b' * 40)['RELEASE_REF'], 'b' * 40)

    def test_release_ref_rejects_moving_and_short_refs_before_apply(self):
        config = self.home / '.pam/release.env'
        config.write_text('# existing configuration\n')
        before = config.read_bytes()
        for value in ('main', 'refs/heads/main', 'origin/main', '45c080a2'):
            with self.subTest(value=value):
                result = self.run_shell('bash "$HOME/Documents/pam-muse-ref/tools/release_env.sh" --apply', RELEASE_REF=value)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(before, config.read_bytes())

    def test_auto_missing_final_sha_waits_without_side_effects(self):
        state = self.home / '.pam/release/daheng'
        state.mkdir(parents=True)
        marker = state / 'release-unverified'
        marker.write_text('daheng previous current\n')
        with (self.tools / 'release_env.sh').open('a') as stream:
            stream.write('\nrelease_preflight() { touch "$HOME/unexpected-preflight"; exit 99; }\n')
        (self.tools / 'release_rollback.sh').write_text('#!/bin/bash\ntouch "$HOME/unexpected-rollback"\n')
        result = self.run_shell('bash "$HOME/Documents/pam-muse-ref/tools/release_auto.sh"', WT='/does/not/exist')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('RELEASE_WAITING_FINAL_SHA', result.stdout)
        self.assertFalse((self.home / 'unexpected-preflight').exists())
        self.assertFalse((self.home / 'unexpected-rollback').exists())
        self.assertTrue(marker.exists())

    def test_auto_loads_target_state_before_rollback_and_stamp(self):
        repo, _, path = self.setup_pytest()
        sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], env=self.env, text=True).strip()
        state = self.home / '.pam/release/daheng'
        state.mkdir(parents=True)
        (state / '.last_release').write_text(sha + '\n')
        (self.home / '.pam/release-unverified').write_text('heyi old previous\n')
        (self.home / '.pam/release.env').write_text(
            'STAMP=' + str(state / '.last_release') + '\n'
            'RELEASE_MARKER=' + str(state / 'release-unverified') + '\n')
        (self.home / '.pam/gate.env').write_text('GATE_BASE=local\n')
        with (self.tools / 'release_env.sh').open('a') as stream:
            stream.write('\nrelease_preflight() { :; }\n')
        (self.tools / 'release_rollback.sh').write_text(
            '#!/bin/bash\nprintf rollback > "$HOME/unexpected-rollback"; exit 1\n')
        (self.tools / 'release_now.sh').write_text(
            '#!/bin/bash\nprintf release > "$HOME/unexpected-release"; exit 1\n')
        result = self.run_shell('bash "$HOME/Documents/pam-muse-ref/tools/release_auto.sh"',
                                WT=str(repo), PATH=path, PAM_RELEASE_LOCKED='1', RELEASE_REF=sha)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('NO_NEW_COMMITS ' + sha, result.stdout)
        self.assertFalse((self.home / 'unexpected-rollback').exists())
        self.assertFalse((self.home / 'unexpected-release').exists())

    def test_auto_pins_configured_sha_when_main_advances(self):
        repo, _, path = self.setup_pytest()
        sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], env=self.env, text=True).strip()
        (repo / 'VERSION').write_text('0.3.1\n')
        subprocess.run(['git', '-C', str(repo), 'add', 'VERSION'], check=True, env=self.env)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        'commit', '-qm', 'version'], check=True, env=self.env)
        final = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], env=self.env, text=True).strip()
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        'commit', '--allow-empty', '-qm', 'next batch'], check=True, env=self.env)
        (self.home / '.pam/release.env').write_text('RELEASE_REF=' + final + '\n')
        (self.home / '.pam/gate.env').write_text('GATE_BASE=local\n')
        with (self.tools / 'release_env.sh').open('a') as stream:
            stream.write('\nrelease_preflight() { :; }\n')
        (self.tools / 'release_now.sh').write_text(
            '#!/bin/bash\nprintf "%s\\n" "$RELEASE_REF" "$(git rev-parse HEAD)" > "$HOME/release-selected"\n')
        result = self.run_shell('bash "$HOME/Documents/pam-muse-ref/tools/release_auto.sh"',
                                WT=str(repo), PATH=path, PAM_RELEASE_LOCKED='1')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.home / 'release-selected').read_text().splitlines(), [final, final])
        self.assertNotEqual(final, sha)

    def test_now_reads_persisted_final_sha_before_released_check(self):
        repo, _, path = self.setup_pytest()
        sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], env=self.env, text=True).strip()
        state = self.home / '.pam/release/daheng'
        state.mkdir(parents=True)
        (state / '.last_release').write_text(sha + '\n')
        (self.home / '.pam/release.env').write_text('RELEASE_REF=' + sha + '\n')
        (self.home / '.pam/gate.env').write_text('GATE_BASE=local\n')
        shutil.copy2(TOOLS / 'release_now.sh', self.tools / 'release_now.sh')
        result = self.run_shell('bash "$HOME/Documents/pam-muse-ref/tools/release_now.sh"',
                                WT=str(repo), PATH=path, PAM_RELEASE_LOCKED='1')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('NO_NEW_COMMITS ' + sha, result.stdout)
        self.assertFalse((state / 'release-unverified').exists())

    def test_daheng_direct_deploy_exports_node_and_listener(self):
        source = (TOOLS / 'release_now.sh').read_text()
        start = source.index('if [[ "$PAM_RELEASE_TARGETS" == daheng ]]')
        end = source.index('\n# MVP profile', start)
        # _PAM_DIRECT 在脚本第 9 行（if 块之外）定义；片段不含它，脚本的 set -u 下会 unbound
        direct = source[source.index('[[ "${PAM_SSH_DIRECT:-}"'):].splitlines()[0]
        self.assertIn('_PAM_DIRECT=', direct)
        command = ('first_error() { exit 2; }; ' + direct + '; ' + source[start:end] +
                   '\nbash -c \'printf "%s\\n" "$PAM_NODE_ID" "$PAM_TAILNET_IP"\'')
        # 主机来自 profile：这段里只剩标了 legacy-default 的降级默认，没有裸硬编码的比较
        block = source[start:end]
        bare = [line for line in block.splitlines() if 'ai@192.168.199.118' in line and LEGACY_MARKER not in line]
        self.assertEqual(bare, [])
        self.assertIn('PAM_BUILD_HOST', block)
        env = dict(PAM_RELEASE_TARGETS='daheng', RELEASE_REF='a' * 40,
                   PAM_BUILD_HOST='build-host', HEYI_HOST='build-host')
        result = self.run_shell(command, **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['daheng', '100.118.107.41'])
        result = self.run_shell(command, PAM_TAILNET_IP='100.64.0.2', **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['daheng', '100.64.0.2'])
        result = self.run_shell(command, PAM_NODE_ID='heyi', **env)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        # 主机不是 profile 那台：拒绝（原先是写死 IP 的 `==` 断言，现在是和 profile 比）
        result = self.run_shell(command, **{**env, 'HEYI_HOST': 'other-host'})
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_release_branches_empty_match_is_success(self):
        source = (TOOLS / 'release_now.sh').read_text()
        start = source.index('REL_BRANCHES=')
        end = source.index('\nfor b in ', start)
        (self.home / '.pam/logs/merge-gate.log').write_text('2026-11-09 12:00:00 CHECK main\n')
        result = self.run_shell('PREV_SHA=; ' + source[start:end] + '\n[[ -z \"$REL_BRANCHES\" ]]')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_release_branches_accepts_local_gate_trailing_annotation(self):
        repo, _, path = self.setup_pytest()
        sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], env=self.env, text=True).strip()
        source = (TOOLS / 'release_now.sh').read_text()
        start = source.index('REL_BRANCHES=')
        end = source.index('\nfor b in ', start)
        (self.home / '.pam/logs/merge-gate.log').write_text(
            '2026-11-09 12:00:00 MERGED claude/batch-one → main ' + sha[:8] + '（本机，origin 由 main_sync 后台同步）\n'
            '2026-11-09 12:01:00 MERGED claude/batch-two → main ' + sha[:8] + '\n')
        result = self.run_shell('cd "$TEST_REPO"; PREV_SHA=; ' + source[start:end] +
                                '\n[[ "$REL_BRANCHES" == "claude/batch-one claude/batch-two " ]]',
                                TEST_REPO=str(repo), PATH=path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_force_clients_selects_all_android_and_macos_archives(self):
        source = (TOOLS / 'release_now.sh').read_text()
        start = source.index('SEND_ANDROID=0; SEND_MACOS=0')
        end = source.index('\n# manifest：', start)
        ota = self.home / 'build/ota'
        ota.mkdir(parents=True)
        output = self.home / 'build/ota-send'
        output.mkdir()
        names = ('android-cn.apk', 'android-global.apk', 'macos-zh.zip', 'macos-en.zip')
        for name in names:
            (ota / name).write_text('fixture')
        # 片段末尾是 `[[ -f core-src.zip ]] && cp ...`：zip 不存在时整段退出码为 1，但脚本里它不是最后一句、
        # 不影响后续执行；这里补一个 `:` 让退出码只反映选包是否成功
        result = self.run_shell('cd "$HOME"; plat_changed() { return 1; }; ' + source[start:end] + '\n:',
                                FORCE_CLIENTS='1', OTA_SEND=str(output))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sorted(p.name for p in output.iterdir()), sorted(names))

    def test_ota_selection_does_not_defer_without_speed(self):
        source = (TOOLS / 'release_now.sh').read_text()
        start = source.index('SEND_ANDROID=0; SEND_MACOS=0')
        end = source.index('\n# PAM_ANDROID_REMOTE', start)  # 只截"选哪些端"这几行，不含后面拷包（用 OTA_SEND）
        result = self.run_shell('plat_changed() { return 0; }; ' + source[start:end] +
                                '\n[[ $SEND_ANDROID == 1 && $SEND_MACOS == 1 ]]',
                                HEYI_HOST='ai@192.168.199.118', FORCE_CLIENTS='0')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for old in ('upload_kbps()', 'pick_heyi_host()', 'PICK_KBPS', '/dev/urandom'):
            self.assertNotIn(old, source)

    def test_post_deploy_health_uses_ssh_localhost_and_checks_core_id(self):
        source = (TOOLS / 'release_now.sh').read_text()
        start = source.index('post_deploy_ok=true')
        end = source.index('\nif ! $post_deploy_ok;', start)
        snippet = source[start:end]
        stub = '''
step() { shift 2; "$@"; }
ssh() {
  printf '%s\n' "$*" > "$HOME/health-call"
  printf '{"ok":true,"core_id":"%s","core_version":{"sha":"%s"},"web_version":{"sha":"%s"}}\n' "$TEST_CORE_ID" "$TEST_CORE_SHA" "$TEST_WEB_SHA"
}
export -f ssh
PREV_SHA=; TOOLS=/nonexistent
'''
        env = dict(PAM_RELEASE_CORE_URL='', HEYI_HOST='ai@192.168.199.118', PAM_RELEASE_TARGETS='daheng',
                   RELEASE_REF='a' * 40, HEAD_SHA='a' * 40, TEST_CORE_SHA='a' * 8, TEST_WEB_SHA='a' * 8)
        result = self.run_shell(stub + snippet + '\n$post_deploy_ok', TEST_CORE_ID='daheng', **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        call = (self.home / 'health-call').read_text()
        self.assertIn('ai@192.168.199.118', call)
        self.assertIn('http://127.0.0.1:18810/v1/health', call)
        result = self.run_shell(stub + snippet + '\n$post_deploy_ok', TEST_CORE_ID='heyi', **env)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        for key in ('TEST_CORE_SHA', 'TEST_WEB_SHA'):
            with self.subTest(mismatch=key):
                result = self.run_shell(stub + snippet + '\n$post_deploy_ok',
                                        TEST_CORE_ID='daheng', **{**env, key: 'b' * 8})
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_mac_acceptance_blocks_deploy_and_reuses_built_archive(self):
        import hashlib
        source = (TOOLS / 'release_now.sh').read_text()
        start = source.index('if [[ "$PAM_RELEASE_TARGETS" == daheng && $SEND_MACOS == 1 ]]')
        end = source.index('\n# 部署单独跑', start)
        self.assertLess(source.index('step build-ota'), start)
        self.assertLess(source.index('RELEASE_RESULT=DRY_RUN_OK'), start)
        self.assertLess(end, source.index('step stage '))
        repo = self.home / 'release-worktree'
        ota = repo / 'build/ota'
        ota.mkdir(parents=True)
        output = repo / 'build/ota-send'
        output.mkdir()
        archive = ota / 'macos-zh.zip'
        receipt = output / '.mac-accepted'
        digest = hashlib.sha256(b'one signed archive\n').hexdigest()
        stub = '''
first_error() { exit 1; }
sleep() {
  case "$TEST_ACCEPTANCE" in
    accepted) printf '%s %s\\n' "$HEAD_SHA" "$TEST_DIGEST" > "$OTA_SEND/.mac-accepted" ;;
    wrong-ref) printf '%s %s\\n' wrong "$TEST_DIGEST" > "$OTA_SEND/.mac-accepted" ;;
    failed) printf 'FAILED\\n' > "$OTA_SEND/.mac-accepted" ;;
    modified) printf 'changed\\n' >> "$WT/build/ota/macos-zh.zip"; printf '%s %s\\n' "$HEAD_SHA" "$TEST_DIGEST" > "$OTA_SEND/.mac-accepted" ;;
    upload-mismatch) printf 'changed\\n' >> "$OTA_SEND/macos-zh.zip"; printf '%s %s\\n' "$HEAD_SHA" "$TEST_DIGEST" > "$OTA_SEND/.mac-accepted" ;;
  esac
}
printf 'build\\n' > "$HOME/build-calls"
printf 'one signed archive\\n' > "$WT/build/ota/macos-zh.zip"
cp "$WT/build/ota/macos-zh.zip" "$OTA_SEND/macos-zh.zip"
'''
        for mode in ('accepted', 'wrong-ref', 'failed', 'modified', 'upload-mismatch', 'timeout'):
            with self.subTest(acceptance=mode):
                deployed = self.home / 'deployed'
                deployed.unlink(missing_ok=True)
                receipt.write_text('a' * 40 + ' ' + digest + '\n')
                result = self.run_shell(stub + source[start:end] +
                                        '\nprintf deployed > "$HOME/deployed"',
                                        WT=str(repo), OTA_SEND=str(output), HEAD_SHA='a' * 40,
                                        PAM_RELEASE_TARGETS='daheng', SEND_MACOS='1', TEST_DIGEST=digest,
                                        TEST_ACCEPTANCE=mode, PAM_RELEASE_MAC_WAIT='0' if mode == 'timeout' else '10')
                self.assertEqual(result.returncode, 0 if mode == 'accepted' else 1,
                                 result.stdout + result.stderr)
                self.assertEqual(deployed.exists(), mode == 'accepted')
                self.assertEqual((self.home / 'build-calls').read_text().splitlines(), ['build'])
                self.assertIn('MAC_ACCEPTANCE_WAIT', result.stdout)
                if mode == 'accepted':
                    self.assertIn('MAC_ACCEPTANCE_OK', result.stdout)
                    self.assertEqual(archive.read_bytes(), (output / archive.name).read_bytes())
                else:
                    self.assertNotIn('MAC_ACCEPTANCE_OK', result.stdout)

    def test_mac_install_verifies_signatures_and_preserves_baseline(self):
        source = (TOOLS / 'release_now.sh').read_text()
        start = source.index('  install_mac() {')
        end = source.index('\n  export -f install_mac', start)
        unpack = self.home / 'unpacked'
        unpack.mkdir()
        stub = '''
mktemp() { printf '%s\\n' "$HOME/unpacked"; }
osascript() { :; }
sleep() { :; }
ditto() { printf 'ditto %s\\n' "$*" >> "$HOME/install-calls"; }
rm() { printf 'rm %s\\n' "$*" >> "$HOME/install-calls"; }
open() { printf 'open %s\\n' "$*" >> "$HOME/install-calls"; }
codesign() {
  printf 'codesign %s\\n' "$*" >> "$HOME/install-calls"
  case "$TEST_SIGN_FAIL:$*" in
    source:*unpacked/Familiar.app|installed:*/Applications/Familiar.app) return 1 ;;
  esac
  return 0
}
'''
        for fail in ('source', 'installed', 'none'):
            with self.subTest(signature=fail):
                calls = self.home / 'install-calls'
                calls.unlink(missing_ok=True)
                result = self.run_shell(stub + source[start:end] + '\ninstall_mac', TEST_SIGN_FAIL=fail)
                text = calls.read_text()
                self.assertNotIn('Familiar 完整版.app', text)
                self.assertIn('codesign --verify --deep --strict ' + str(unpack / 'Familiar.app'), text)
                self.assertEqual(result.returncode, 0 if fail == 'none' else 1, result.stdout + result.stderr)
                if fail == 'source':
                    self.assertNotIn('rm -rf /Applications/Familiar.app', text)
                else:
                    self.assertIn('codesign --verify --deep --strict /Applications/Familiar.app', text)
                if fail != 'none':
                    self.assertNotIn('open ', text)

    def test_cleanup_is_limited_to_release_worktree_apps(self):
        source = (TOOLS / 'release_now.sh').read_text()
        start = source.index('# 仅清本轮发版工作区')
        end = source.index('\n# 线上冒烟', start)
        result = self.run_shell('rm() { printf "%s\\n" "$*"; }; ' + source[start:end],
                                WT=str(self.home / 'release-worktree'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # 两个 glob：带中间目录的（-bin-only 产物）和直接在 build/ 下的
        self.assertEqual(result.stdout.strip(),
                         '-rf ' + str(self.home / 'release-worktree/macos/build/*/*.app')
                         + ' ' + str(self.home / 'release-worktree/macos/build/*.app'))
        self.assertNotIn('cleanup_local.sh', source)
        self.assertNotIn('/Applications/', source[start:end])

    def setup_pytest(self, fail=False):
        repo = self.home / 'repo'
        (repo / 'core').mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', str(repo)], check=True, env=self.env)
        (repo / 'core/example.py').write_text('pass\n')
        subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True, env=self.env)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        'commit', '-qm', 'fixture'], check=True, env=self.env)
        bin_dir = self.home / 'bin'
        bin_dir.mkdir()
        uv = bin_dir / 'uv'
        uv.write_text('''#!/bin/bash
printf '%s\n' "$*" >> "$HOME/uv-calls"
''' + ('echo "FAILED tests/test_example.py::test_fail"; exit 1\n' if fail else 'echo "3 passed in 0.01s"\n'))
        lockf = bin_dir / 'lockf'
        lockf.write_text('''#!/bin/bash
if [[ "$1" == -s ]]; then shift 4; else shift; fi
exec "$@"
''')
        for file in (uv, lockf):
            file.chmod(0o755)
        status = self.home / 'Documents/pam-muse-ref/status'
        status.mkdir()
        sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], env=self.env, text=True).strip()
        (status / '.full_pytest_passed').write_text(sha + '\n')
        return repo, status, str(bin_dir) + ':' + self.env['PATH']

    def test_local_executes_despite_old_false_pass_stamp(self):
        repo, status, path = self.setup_pytest()
        result = self.run_shell('bash "$HOME/Documents/pam-muse-ref/tools/full_pytest.sh" "$TEST_REPO"',
                                TEST_REPO=str(repo), PATH=path, FULL_PYTEST_WHERE='local')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('run pytest', (self.home / 'uv-calls').read_text())
        self.assertIn('3 passed', (repo / 'build/verify/core-pytest-full.log').read_text())
        self.assertTrue((status / '.full_pytest_all_passed').exists())

    def test_local_failure_does_not_cache_pass(self):
        repo, status, path = self.setup_pytest(fail=True)
        result = self.run_shell('bash "$HOME/Documents/pam-muse-ref/tools/full_pytest.sh" "$TEST_REPO"',
                                TEST_REPO=str(repo), PATH=path, FULL_PYTEST_WHERE='local')
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.home / 'uv-calls').exists())
        self.assertFalse((status / '.full_pytest_all_passed').exists())

    def test_remote_full_scope_overrides_mvp(self):
        repo, status, path = self.setup_pytest()
        (self.tools / 'remote_test.sh').write_text('''#!/bin/bash
printf '%s\n' "$REMOTE_SCOPE $REMOTE_HOST $*" > "$HOME/remote-calls"
mkdir -p "$HOME/remote-log"; echo "3 passed in 0.01s" > "$HOME/remote-log/core-pytest.log"
echo "REMOTE_TEST PASS 1s $HOME/remote-log"
''')
        result = self.run_shell('bash "$HOME/Documents/pam-muse-ref/tools/full_pytest.sh" "$TEST_REPO"',
                                TEST_REPO=str(repo), PATH=path, FULL_PYTEST_WHERE='daheng',
                                REMOTE_SCOPE='mvp', REMOTE_HOST='test-daheng')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.home / 'remote-calls').read_text().strip(), 'all test-daheng core')
        self.assertTrue((status / '.full_pytest_all_passed').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
