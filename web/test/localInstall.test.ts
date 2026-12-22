// 干什么：「在这台电脑上运行」的分步进度（T-324）：每步标记、预计时间只在没做完的步骤上，失败时分流页留一句人话，原始报错在「查看详情」里。
// 怎么跑（web/ 下）：npx rolldown test/localInstall.test.ts --file /tmp/localInstall.test.mjs --platform node && node --test /tmp/localInstall.test.mjs
// 需要：web/node_modules。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { LOCAL_FAIL_CODES, LOCAL_STEPS, PREPARE_EXPECT_MIN, etaText, failDetail, failLine, localFailCode, localFailText, phaseText, resumeLine, stepMarks, usedText } from '../src/lib/localInstall'

test('步骤和壳一致，每步都有预计时间', () => {
  assert.deepEqual(LOCAL_STEPS.map((s) => s.id), ['prepare', 'start', 'wait'])
  assert.ok(LOCAL_STEPS.every((s) => s.eta && s.label))
})

test('标记：之前的打勾、当前在跑或失败、之后没开始；没有进度全是没开始', () => {
  assert.deepEqual(stepMarks(null), ['todo', 'todo', 'todo'])
  assert.deepEqual(stepMarks({ step: 'start', state: 'running' }), ['done', 'run', 'todo'])
  assert.deepEqual(stepMarks({ step: 'wait', state: 'failed', error: 'x' }), ['done', 'done', 'bad'])
  assert.deepEqual(stepMarks({ step: 'wait', state: 'done' }), ['done', 'done', 'done'])
})

test('失败留一句人话、不带原始报错；原始报错只在详情里；在跑或成功不留', () => {
  const bad = { step: 'start' as const, state: 'failed' as const, error: 'Start-Process: exit 1' }
  assert.equal(failLine(bad), '这台电脑上的 Familiar 没能启动，再点一次试试。')
  assert.equal(failDetail(bad), 'Start-Process: exit 1')
  assert.match(failLine({ step: 'prepare', state: 'failed', error: 'x', kind: 'network' })!, /连着网|没连上网/)
  assert.match(failLine({ step: 'wait', state: 'failed' })!, /没准备好/)
  assert.equal(failDetail({ step: 'wait', state: 'failed' }), null)
  for (const s of ['prepare', 'start', 'wait'] as const) assert.doesNotMatch(failLine({ step: s, state: 'failed', error: 'RAW' })!, /RAW/)
  assert.equal(failLine({ step: 'start', state: 'running' }), null)
  assert.equal(failLine(null), null)
})

test('准备运行环境在跑：显示已下载多少 + 已用多久（不再挂假分钟区间）；过了预计时间改说网络慢；别的步骤和壳没给 since 时照旧', () => {
  const since = 1_000_000
  const p = { step: 'prepare' as const, state: 'running' as const, bytes: 3 * 1048576, since }
  assert.equal(etaText('prepare', p, since + 60_000), '已下载 3.0 MB · 已用 1 分 00 秒')
  assert.equal(etaText('prepare', p, since + (PREPARE_EXPECT_MIN + 7) * 60_000), `网络较慢，还在下载：已下载 3.0 MB · 已用 ${PREPARE_EXPECT_MIN + 7} 分钟`)
  assert.equal(etaText('prepare', { step: 'prepare', state: 'running' }, since), '第一次约 2–5 分钟')
  assert.equal(etaText('start', p, since + 60_000), '约 5 秒')
  // BUG-26/37：在跑的时候只按真实进度说，预计区间只在「还没开始跑 / 壳没给开始时间」时出现
  for (const bytes of [0, 1024, 5 * 1048576]) assert.doesNotMatch(etaText('prepare', { ...p, bytes, phase: 'python' }, since + 30_000), /第一次约/)
})

test('还没有字节进度时不写「已下载 0.0 MB」，写这会儿在做什么和已用多久（11-15 sunny：前 5 分钟都是 0.0 MB，像卡死）', () => {
  const since = 1_000_000
  const run = (phase?: 'tool' | 'python' | 'deps' | 'config', bytes = 0) => ({ step: 'prepare' as const, state: 'running' as const, bytes, since, phase })
  assert.equal(etaText('prepare', run('python'), since + 125_000), '正在下载运行环境 · 已用 2 分 05 秒')
  assert.equal(etaText('prepare', run('deps'), since + 9_000), '正在安装依赖 · 已用 9 秒')
  assert.equal(etaText('prepare', run(), since + 3_000), '正在准备 · 已用 3 秒')
  for (const ph of [undefined, 'tool', 'python', 'deps', 'config'] as const) assert.doesNotMatch(etaText('prepare', run(ph), since + 30_000), /0\.0 MB/)
  assert.equal(etaText('prepare', run('python'), since + (PREPARE_EXPECT_MIN + 2) * 60_000 + 5_000), `网络较慢，还在进行：正在下载运行环境 · 已用 ${PREPARE_EXPECT_MIN + 2} 分 05 秒`)
  assert.equal(etaText('prepare', run('python', 5 * 1048576), since + 30_000), '已下载 5.0 MB · 已用 30 秒', '有字节进度时照旧显示')
  assert.equal([undefined, 'tool', 'python', 'deps', 'config'].map((x) => phaseText(x as never)).filter((x, i, a) => a.indexOf(x) === i).length, 5)
  assert.equal(usedText(59_000), '59 秒')
  assert.equal(usedText(61_000), '1 分 01 秒')
})

const f = (kind?: 'network' | 'files' | 'disk' | 'port' | 'other', online = true) => failLine({ step: 'prepare', state: 'failed', error: 'x', kind }, online)!

test('失败按原因说：文件被占用 / 目录被清掉、磁盘满、端口被占都不再说成「网络不稳」（11-15 sunny：清数据重装报「网络不通」）', () => {
  assert.match(f('files'), /占着|清掉/)
  assert.doesNotMatch(f('files'), /网络/)
  assert.match(f('disk'), /磁盘空间/)
  assert.doesNotMatch(f('disk'), /网络/)
  assert.doesNotMatch(f('other'), /网络/)
  assert.match(f('other'), /查看详情/)
  // 端口被别的程序占着（壳的 kind=port，BUG-27）：以前落进「网络不稳」，用户跑去查网络
  assert.match(f('port'), /端口/)
  assert.doesNotMatch(f('port'), /网络/)
  assert.equal(new Set(['files', 'disk', 'other', 'port', 'network'].map((k) => f(k as 'files'))).size, 5)
  for (const k of ['files', 'disk', 'other', 'port', 'network'] as const) assert.doesNotMatch(f(k), /Core|中继|token/)
})

// V5 真机 Linux 断网首装（_verify_evidence/V5/shots/02-click-setup-local.png）：断的是「取安装工具」（uv），
// 界面却说「网络不稳」。没网和有网但是没下下来，是两种处境、两个动作，不能再合成一句。
test('没网和「有网但没下下来」分开说：断网说先连上网，有网指向代理 / 防火墙 / 下载地址', () => {
  const off = f('network', false)
  const on = f('network', true)
  assert.match(off, /没连上网/)
  assert.match(off, /连上网后再点一次/)
  assert.doesNotMatch(off, /网络不稳|连着网/)
  assert.match(on, /连着网/)
  assert.match(on, /代理|防火墙|安全软件/)
  assert.doesNotMatch(on, /没连上网|网络不稳/)
  assert.notEqual(off, on)
  // 旧壳不带 kind：也按有没有网分流（同样不再用一句笼统的话盖住）
  assert.equal(f(undefined, false), off)
  assert.equal(f(undefined, true), on)
  // 别的类别不看有没有网：文件被占 / 磁盘满跟网无关，断网也照旧说那件事
  for (const k of ['files', 'disk', 'port', 'other'] as const) assert.equal(f(k, false), f(k, true))
})

test('错误码和文案收在一处（lib/localInstallError.ts）：每一码一句、互不重复、steps 各自对上', () => {
  const seen = new Set<string>()
  for (const code of LOCAL_FAIL_CODES) {
    const line = localFailText(code)
    assert.ok(line.trim(), `${code} 没有文案`)
    assert.ok(!seen.has(line), `${code} 和别人共用同一句：${line}`)
    seen.add(line)
  }
  // 错误码是从壳给的类别 + 有没有网 + 哪一步推出来的（不是猜报错原文）
  assert.equal(localFailCode({ step: 'prepare', kind: 'network' }, false), 'offline')
  assert.equal(localFailCode({ step: 'prepare', kind: 'network' }, true), 'download')
  assert.equal(localFailCode({ step: 'start' }, false), 'start')
  assert.equal(localFailCode({ step: 'wait' }, false), 'wait')
  assert.equal(localFailCode({ step: 'prepare', kind: 'files', error: 'EEXIST: file already exists' }), 'files_blocked')
  assert.equal(localFailCode({ step: 'prepare', kind: 'files', error: 'os error 32' }), 'files_in_use')
  // 万一以后有人往 TEXT 里加码却漏了壳的类别：默认落到 other，不会静默说成网络
  assert.equal(localFailCode({ step: 'prepare', kind: 'other' }, false), 'other')
})

test('上次安装被打断、这次自动接着装：进度那一行说「正在继续」，平常的安装不说', () => {
  assert.match(resumeLine(true)!, /上次的安装没装完，正在继续/)
  assert.equal(resumeLine(false), null)
  assert.doesNotMatch(resumeLine(true)!, /Core|中继|同步|数据空间|token/i)
})

test('failLine: a file blocking the install folder gets its own next step (not the generic "files in use" or "other" text)', () => {
  const blocked = failLine({ step: 'prepare', state: 'failed', kind: 'files', error: "EEXIST: file already exists, mkdir 'C:\\Users\\a\\.pam-solo\\runtime'" })!
  assert.match(blocked, /同名的文件/)
  assert.match(blocked, /重启电脑/)
  assert.doesNotMatch(blocked, /EEXIST|runtime|Core|token|中继/)
  const busy = failLine({ step: 'prepare', state: 'failed', kind: 'files', error: 'os error 32' })!
  assert.match(busy, /正被别的程序占着/)
  assert.notEqual(blocked, busy)
})
