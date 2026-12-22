// 干什么：壳读地址的唯一来源 familiar.env（src/familiar-env.ts）：数据目录里的文件 > 安装包里的默认文件（同一份内容的两个位置），没写用内置默认；
//   内置默认和配置表一致；构建出的默认 familiar.env（scripts/lib/build_env.mjs）和 Core 的生成结果逐字相同。
// 怎么跑（windows/ 下）：npx tsc && node --test test/familiar-env.test.mjs
// 需要：windows/node_modules；python3（对照 Core 的生成结果）；不连网。
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { DEFAULT_SITE, parseEnv, readFamiliarEnv, updateSitesFrom } from '../dist/familiar-env.js'
import { DOWNLOAD_SITES } from '../dist/update.js'
import { buildEnv } from '../../scripts/lib/build_env.mjs'

const repo = fileURLToPath(new URL('../../', import.meta.url))
const table = JSON.parse(readFileSync(join(repo, 'core/src/pam/data/config_table.json'), 'utf8'))
const tv = (n) => table.groups.flatMap((g) => g.vars).find((x) => x.name === n)
const tmp = () => mkdtempSync(join(tmpdir(), 'familiar-env-win-'))

test('parseEnv: comments, export, quotes, blank value', () => {
  assert.deepEqual(parseEnv('# c\nA=1\nexport B="x y"\n  C = \'z\'\nD=\n\nbad line\n'), { A: '1', B: 'x y', C: 'z', D: '' })
})

test('readFamiliarEnv: data dir file wins as a whole; no data dir file reads the packaged default; neither = empty', () => {
  const home = tmp(), rt = tmp()
  try {
    assert.deepEqual(readFamiliarEnv(home, rt), {})
    mkdirSync(join(rt, 'core'))
    writeFileSync(join(rt, 'core', 'familiar.env'), 'PAM_SITE_URL=https://pkg.example\nPAM_SHARE_RELAY_URL=https://share-pkg.example\n')
    assert.equal(readFamiliarEnv(home, rt).PAM_SITE_URL, 'https://pkg.example')
    writeFileSync(join(home, 'familiar.env'), 'PAM_SITE_URL=https://mine.example\n')
    assert.deepEqual(readFamiliarEnv(home, rt), { PAM_SITE_URL: 'https://mine.example' }, 'the data dir copy is the one source once it exists')
  } finally { rmSync(home, { recursive: true, force: true }); rmSync(rt, { recursive: true, force: true }) }
})

test('update sites: PAM_UPDATE_SITES, else site + mirror, else the built-in default', () => {
  assert.deepEqual(updateSitesFrom({}), DOWNLOAD_SITES, 'unwritten = the built-in list update.ts uses')
  assert.deepEqual(updateSitesFrom({ PAM_SITE_URL: 'https://mine.example' }), ['https://mine.example/', DOWNLOAD_SITES[1]])
  assert.deepEqual(updateSitesFrom({ PAM_UPDATE_SITES: 'https://a.example, https://b.example/ ftp://x' }), ['https://a.example/', 'https://b.example/'])
  assert.deepEqual(updateSitesFrom({ PAM_UPDATE_SITES: 'ftp://x' }), DOWNLOAD_SITES, 'nothing valid = default')
})

test('built-in defaults equal the config table', () => {
  assert.equal(DEFAULT_SITE, tv('PAM_SITE_URL').default)
  // 备用下载站（旧 edge1）已下线，配置表里 PAM_UPDATE_SITES 的默认只剩站点引用；壳里「站点 + 备用站」那条兜底（updateSitesFrom 的 DOWNLOAD_SITES）仍留着，见上面 update sites 那条。
  assert.equal(tv('PAM_UPDATE_SITES').default, '${PAM_SITE_URL}', '更新站默认只有 ${PAM_SITE_URL}，不再拼第二条')
})

test('default familiar.env built by node is byte-identical to Core\'s generator (with and without a build file)', () => {
  const d = tmp()
  try {
    const [exe, pre] = process.platform === 'win32' ? ['py', ['-3']] : ['python3', []] // Windows 没有 python3 命令
    const py = (extra = []) => spawnSync(exe, [...pre, '-X', 'utf8', '-m', 'pam.conf.config_table', 'env', ...extra], { cwd: join(repo, 'core/src'), encoding: 'utf8' }).stdout.replace(/\r\n/g, '\n') // Windows 上 print 写 CRLF
    assert.equal(buildEnv(repo, { FAMILIAR_ENV_FILE: join(d, 'none') }).defaultEnvText().length > 100, true)
    const f = join(d, 'b.env')
    writeFileSync(f, 'PAM_SITE_URL=https://mine.example\nPAM_RELAY_JOIN_TOKEN=test-token-1\n')
    assert.equal(buildEnv(repo, { FAMILIAR_ENV_FILE: f }).defaultEnvText(), py(['--from', f]))
    assert.throws(() => { writeFileSync(f, 'PAM_SITE_URL=http://insecure.example\n'); buildEnv(repo, { FAMILIAR_ENV_FILE: f }).get('PAM_SITE_URL') }, /https/)
    writeFileSync(f, 'NOT_IN_TABLE=1\n')
    assert.throws(() => buildEnv(repo, { FAMILIAR_ENV_FILE: f }), /不在配置表里/)
  } finally { rmSync(d, { recursive: true, force: true }) }
})
