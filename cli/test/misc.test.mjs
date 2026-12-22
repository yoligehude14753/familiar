// 入口、文字、清单和随包数据。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync, spawnSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import * as nodePath from 'node:path'
import { MESSAGES, detectLang, t } from '../lib/i18n.mjs'
import { UNINSTALL_CMD } from '../lib/install_command.mjs'
import { loadManifest } from '../lib/manifest.mjs'
import { parseArgs } from '../bin/familiar.mjs'
import { sandbox } from './helpers.mjs'

const CLI = nodePath.resolve(nodePath.dirname(fileURLToPath(import.meta.url)), '..')

test('zh / en 两套文字键一致；用户看得到的文字里没有内部词（Core、中继、同步、数据空间、token）', () => {
  assert.deepEqual(Object.keys(MESSAGES.zh).sort(), Object.keys(MESSAGES.en).sort())
  const banned = /core|中继|同步|数据空间|token|relay(?!-url)/i
  for (const lang of ['zh', 'en']) for (const [k, v] of Object.entries(MESSAGES[lang])) {
    // 命令行选项名 --relay-url / 环境变量名 PAM_RELAY_URL 是写给用户照抄的，不算
    const text = v.replace(/--relay-url|PAM_RELAY_URL/g, '')
    assert.doesNotMatch(text, banned, `${lang}:${k}`)
  }
})

test('每个会出现的步骤都有两种语言的标题', () => {
  const m = loadManifest()
  for (const s of m.steps) for (const lang of ['zh', 'en']) assert.ok(MESSAGES[lang]['u.title.' + s.id], `${lang} 缺 u.title.${s.id}`)
})

test('系统语言：默认中文，en 开头走英文', () => {
  assert.equal(detectLang({}), 'zh')
  assert.equal(detectLang({ LANG: 'C' }), 'zh')
  assert.equal(detectLang({ LANG: 'en_US.UTF-8' }), 'en')
  assert.equal(detectLang({ LANG: 'zh_CN.UTF-8' }), 'zh')
  assert.equal(detectLang({ LANG: 'en_US.UTF-8', FAMILIAR_LANG: 'zh' }), 'zh')
  assert.equal(t('en', 'r.removed'), 'removed')
})

test('参数解析', () => {
  assert.deepEqual({ ...parseArgs(['uninstall', '--yes', '--keep-data', '--dry-run']) }, { ...parseArgs([]), cmd: 'uninstall', yes: true, keepData: true, dry: true })
  const i = parseArgs(['install', '--fresh', '--no-qr', '--relay-url=https://r.example', '--', '--join', 'J-1'])
  assert.equal(i.fresh && i.noQr, true)
  assert.equal(i.relayUrl, 'https://r.example')
  assert.deepEqual(i.passthrough, ['--join', 'J-1'])
})

test('清单：每个步骤有 id / group / op / platforms；id 不重复；三个平台都有数据目录和开机项的步骤', () => {
  const m = loadManifest()
  const ids = m.steps.map((s) => s.id)
  assert.equal(new Set(ids).size, ids.length)
  for (const s of m.steps) { assert.ok(s.id && s.group && s.op && Array.isArray(s.platforms), s.id) }
  for (const p of ['darwin', 'linux', 'win32']) {
    assert.ok(m.steps.some((s) => s.platforms.includes(p) && s.group === 'service'), p + ' service')
    assert.ok(m.steps.some((s) => s.platforms.includes(p) && s.group === 'data'), p + ' data')
    assert.ok(m.verify[p].length >= 3, p + ' verify')
  }
  // 数据目录和用户要求的清单对得上
  const all = JSON.stringify(m.steps)
  for (const must of ['.pam-solo', '.pam-own', '${APPDATA}/Familiar', 'pam-backups', 'uk.yoliyoli.pam-solo', 'pam-core.service', 'HKCU\\\\Software\\\\Classes\\\\familiar', 'com.yoliyoli.familiar.core', 'pam_install.sh', 'code-dirs', 'dev.yoli.pam.refresh_token', 'familiar-backup.timer']) assert.ok(all.includes(must), must)
})

test('随包数据和仓库里的源头一致（node cli/scripts/sync-data.mjs --check）', () => {
  const r = spawnSync(process.execPath, [nodePath.join(CLI, 'scripts/sync-data.mjs'), '--check'], { encoding: 'utf8' })
  assert.equal(r.status, 0, r.stdout + r.stderr)
})

test('命令行入口：--help、未知命令、dry-run 用假 HOME 假 PATH 跑通（不动真实系统）', () => {
  const sb = sandbox('linux')
  const run = (...args) => spawnSync(process.execPath, [nodePath.join(CLI, 'bin/familiar.mjs'), ...args], { encoding: 'utf8', env: { ...sb.env, PATH: sb.bin + ':' + nodePath.dirname(process.execPath) } })
  assert.equal(run('--help').status, 0)
  assert.ok(run('--help').stdout.includes(UNINSTALL_CMD), '帮助里的命令来自常量，不手抄')
  assert.equal(run('bogus').status, 2)
  const d = run('uninstall', '--dry-run')
  assert.equal(d.status, 0, d.stderr)
  assert.match(d.stdout, /以下只是预览/)
  assert.match(d.stdout, /汇总/)
  const nt = run('uninstall')
  assert.equal(nt.status, 2)
  assert.match(nt.stderr, /--yes/)
})

test('package.json：bin 指向入口、Node ≥ 18、零依赖、能 npm pack', () => {
  const pkg = JSON.parse(readFileSync(nodePath.join(CLI, 'package.json'), 'utf8'))
  assert.equal(pkg.bin.familiar, 'bin/familiar.mjs')
  assert.equal(pkg.engines.node, '>=18')
  assert.equal(pkg.dependencies, undefined)
  assert.ok(pkg.files.includes('data'))
})

test('测试环境摸不到真实系统命令：PATH 里没有的命令一律「找不到」，不会落到真实的 launchctl / systemctl / reg', () => {
  const sb = sandbox('darwin')
  const ctx = sb.ctx()
  for (const c of ['launchctl', 'systemctl', 'security', 'defaults', 'ditto', 'reg.exe']) assert.equal(ctx.run(c, []).code, 127, c)
  assert.equal(ctx.which('launchctl'), null)
})
