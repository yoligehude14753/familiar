// 验证构建机的 Python 选择与两个打包入口的只读预演。
// 在 windows 下运行 node --test test/build-profile.test.mjs。
// 需要 Node 和能运行 profiles/compile.py 的 Python 3。
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { cpSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { loadProfile, resolvePython } from '../scripts/build_win.mjs'

test('Windows 仅装 py.exe 时用 py -3，其他解释器按构建机顺序选择', () => {
  const calls = []
  const probe = available => (exe, args) => {
    calls.push(exe)
    if (exe === 'py') assert.equal(args[0], '-3')
    return { status: exe === available ? 0 : 1 }
  }
  assert.deepEqual(resolvePython('win32', {}, probe('py')), ['py', '-3'])
  assert.deepEqual(resolvePython('win32', {}, probe('python3')), ['python3'])
  assert.deepEqual(resolvePython('linux', {}, probe('python')), ['python'])
  assert.deepEqual(calls, ['py', 'py', 'python', 'python3', 'python3', 'python'])
  const path = 'C:\\Program Files\\Python\\python.exe'
  assert.deepEqual(resolvePython('win32', { PYTHON: path }, probe(path)), [path])
  assert.throws(() => resolvePython('win32', { PYTHON: path }, probe('py')), /Python 3/)
})

for (const platform of ['win', 'linux']) {
  test(`build_${platform} --dry-run 不创建配置产物，也不读取或覆盖旧产物`, t => {
    const root = mkdtempSync(join(tmpdir(), 'build profile-'))
    t.after(() => rmSync(root, { recursive: true, force: true }))
    for (const file of [
      'VERSION', 'windows/package.json', 'windows/scripts/build_win.mjs', 'windows/scripts/build_linux.mjs',
      'scripts/lib/build_env.mjs', 'profiles/compile.py', 'profiles/open.toml',
      'core/src/pam/data/config_table.json', 'core/src/pam/modules/REGISTRY.toml', 'core/src/pam/prompts/policies',
    ]) cpSync(new URL('../../' + file, import.meta.url), join(root, file), { recursive: true })
    const preview = () => {
      const args = [`windows/scripts/build_${platform}.mjs`, '--profile', 'open', '--dry-run']
      const r = spawnSync(process.execPath, args, { cwd: root, encoding: 'utf8' })
      assert.equal(r.status, 0, r.stderr)
      return JSON.parse(r.stdout.match(/build_info\s+variant=(.+)/)[1])
    }
    const out = join(root, 'profiles', 'out')
    const first = preview()
    assert.equal(existsSync(out), false)
    const compiled = loadProfile('open', root)
    assert.equal(first.appId, compiled.windows.zh.app_id)
    assert.ok(existsSync(join(out, 'open.env')))
    for (const file of ['open.json', 'open.env']) writeFileSync(join(out, file), 'stale')
    assert.deepEqual(preview(), first)
    for (const file of ['open.json', 'open.env']) assert.equal(readFileSync(join(out, file), 'utf8'), 'stale')
  })
}
