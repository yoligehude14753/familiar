// 干什么：i18n 构建期门禁（scripts/check_i18n.py）的回归——真跑一遍脚本，断言仓库当前是 0 缺译；
// 再在临时目录里造一份「代码用了字典里没有的 key」的假工程，断言脚本能真的拦住（退出码 1），
// 免得门禁哪天退化成永远返回 0 的摆设（UI 根治 spec §5.1 / T-I18N-01）。
// 怎么跑（web/ 下）：bash test/run_all.sh check_i18n
// 需要：python3（脚本只用标准库）；不连 Core，不碰 DOM、不 import 任何 src 代码。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { existsSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'

// run_all.sh 默认在 web/ 下跑；万一从仓库根跑，也能定位到 web/
const web = existsSync('src/i18n/en.ts') ? process.cwd() : resolve('web')
const root = dirname(web)
const script = join(web, 'scripts', 'check_i18n.py')
const python = process.env.PYTHON ?? 'python3'

function run(checker: string, projectRoot: string, args: string[] = []) {
  return spawnSync(python, [checker, '--root', projectRoot, ...args], { encoding: 'utf8', timeout: 120000 })
}

test('仓库当前 0 缺译：check_i18n.py 退出码 0', { skip: !existsSync(script) }, () => {
  const r = run(script, root, ['--json'])
  assert.equal(r.status, 0, `check_i18n.py 失败：\n${r.stdout}\n${r.stderr}`)
  const report = JSON.parse(r.stdout)
  assert.equal(report.ok, true)
  assert.deepEqual(report.missing, [], '不应该有缺译')
  assert.equal(report.placeholderErrors.length, 0, '不应该有占位符错配')
  assert.ok(report.dictKeys > 0 && report.usedKeys > 0, '字典与调用点都该解析出内容')
})

test('孤儿 key 只 warning：不带 --strict-orphans 时不阻断，带了才非零', { skip: !existsSync(script) }, () => {
  const loose = run(script, root)
  assert.equal(loose.status, 0, loose.stdout)
  assert.match(loose.stdout, /孤儿 key/, '报告里要能看到孤儿 key 的计数')
})

test('门禁能真的拦住：缺译 / @@ 键 / 占位符越界都退非零', { skip: !existsSync(script) }, () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-i18n-gate-'))
  try {
    mkdirSync(join(dir, 'web/src/i18n'), { recursive: true })
    mkdirSync(join(dir, 'web/src/pages'), { recursive: true })
    writeFileSync(join(dir, 'web/src/i18n/en.ts'), [
      'export const en: Record<string, string> = {',
      "  '过程': 'Steps',",
      "  '个数 {0}': '{0} {1}',",
      '}',
      '',
    ].join('\n'))
    writeFileSync(join(dir, 'web/src/pages/a.tsx'), [
      "import { t } from '../lib/i18n'",
      "export const A = () => <div>{t('过程')}{t('没有这条')}{t('过程@@nope')}{t('个数 {0}', 3)}</div>",
      '',
    ].join('\n'))
    const r = run(script, dir)
    assert.equal(r.status, 1, `应该被拦下来：\n${r.stdout}`)
    assert.match(r.stdout, /缺译 key '没有这条'/)
    assert.match(r.stdout, /缺译 \+ @@ 语境键 '过程@@nope'/)
    assert.match(r.stdout, /占位符越界 key '个数 \{0\}'/)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})
