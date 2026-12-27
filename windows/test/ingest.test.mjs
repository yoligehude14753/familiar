import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, utimesSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { CursorStore, IngestError, Runner, baselineStep, obsDict, redactURL } from '../dist/ingest-core.js'
import { Bookmarks, ChromiumHistory, Reader, dayOf, sqliteAvailable, sweepLeftovers, webkit } from '../dist/ingest-browser.js'
import { FilesSource, denied, skipDir } from '../dist/ingest-files.js'
import { IngestHub, backoffKey, readOn } from '../dist/ingest-host.js'

// Windows 本机采集（src/ingest-*.ts）：浏览记录、书签、文件，和 Mac 同一套规则；假浏览器库、临时家目录、假 Core，时间全用固定的 NOW，不看真实钟点。
const NOW = Date.UTC(2026, 5, 15, 4) / 1000
const H = 3600, D = 86400

function withDir(fn) {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-ingest-'))
  return Promise.resolve(fn(dir.replace(/\\/g, '/'))).finally(() => rmSync(dir, { recursive: true, force: true }))
}

/** 一个假的 Chromium profile：urls + visits 两张表，访问时间按秒给 */
function chromium(root, profile, visits, marks) {
  const { DatabaseSync } = require('node:sqlite')
  mkdirSync(join(root, profile), { recursive: true })
  const db = new DatabaseSync(join(root, profile, 'History'))
  db.exec('CREATE TABLE urls(id INTEGER PRIMARY KEY, url TEXT, title TEXT); CREATE TABLE visits(id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER)')
  const ids = new Map()
  let vid = 0
  for (const [url, title, t] of visits) {
    if (!ids.has(url)) { ids.set(url, ids.size + 1); db.prepare('INSERT INTO urls VALUES(?,?,?)').run(ids.get(url), url, title) }
    db.prepare('INSERT INTO visits VALUES(?,?,?)').run(++vid, ids.get(url), webkit(t))
  }
  db.close()
  if (marks) writeFileSync(join(root, profile, 'Bookmarks'), JSON.stringify({ roots: { bookmark_bar: { name: '书签栏', children: marks } } }))
}
const require = (await import('node:module')).createRequire(import.meta.url)

test('URL 里像凭证的参数抹掉、[meta] 折进正文、dedup_key 稳定', () => {
  assert.equal(redactURL('https://a.com/x?token=abc&q=1'), 'https://a.com/x?token=[redacted]&q=1')
  assert.equal(redactURL('https://a.com/reset/AAAAAAAAAAAAAAAAAAAAAAAA'), 'https://a.com/reset/[redacted]')
  assert.equal(redactURL('https://a.com/x?q=1'), 'https://a.com/x?q=1')
  const d = obsDict({ kind: 'file.meta', observedAt: 12.3456, text: '~/a.pdf', rawRef: 'file://C:/Users/me/a.pdf', meta: { size: 3, name: 'a.pdf' }, entities: ['a.com'] })
  assert.equal(d.text, '~/a.pdf\n[meta] name=a.pdf; size=3')
  assert.equal(d.observed_at, 12346)
  assert.deepEqual(d.entities, [{ type: 'url', value: 'a.com' }])
  assert.equal(d.dedup_key.length, 64)
})

test('Chromium 浏览记录：一个网址一天一条带次数，增量只读新的，90 天前的由 history 从新到旧读完', { skip: !sqliteAvailable() }, async () => {
  await withDir(async (dir) => {
    const root = join(dir, 'Google/Chrome/User Data')
    chromium(root, 'Default', [
      ['https://news.example/a?token=s3cret', 'A 新闻', NOW - 2 * H],
      ['https://news.example/a?token=s3cret', 'A 新闻', NOW - 1 * H],
      ['chrome://settings', '设置', NOW - 1 * H],
      ['https://old.example/', '老页面', NOW - 200 * D],
    ])
    chromium(root, 'Profile 1', [['https://work.example/doc', '工作文档', NOW - 3 * H]])
    const src = new ChromiumHistory('chrome', root)
    assert.deepEqual(src.profiles(), ['Default', 'Profile 1'])
    const b = await src.next('backfill', {}, 200, NOW)
    assert.equal(b.more, false)
    const byUrl = Object.fromEntries(b.items.map((o) => [o.meta.url, o]))
    assert.deepEqual(Object.keys(byUrl).sort(), ['https://news.example/a?token=[redacted]', 'https://work.example/doc'])
    const a = byUrl['https://news.example/a?token=[redacted]']
    assert.equal(a.meta.visits, 2)
    assert.equal(a.rawRef.startsWith(`chrome:Default:day:${dayOf(NOW - H).key}:`), true)
    assert.ok(Math.abs(a.observedAt - (NOW - H)) < 1e-3)
    assert.ok(b.cursor['p:Default:w'] && b.cursor['p:Profile 1:w'])
    // 增量：没有新访问就什么都不发
    assert.equal((await src.next('forward', b.cursor, 200, NOW)).items.length, 0)
    // 往更早读：读到 200 天前那条，读完记 done 和进度
    const h = await src.next('history', b.cursor, 200, NOW)
    assert.deepEqual(h.items.map((o) => o.meta.url), ['https://old.example/'])
    assert.equal(h.cursor.h_state, 'done')
    assert.equal(h.cursor.h_left, '0')
    assert.equal(h.cursor.h_oldest, String(Math.round(NOW - 200 * D)))
  })
})

test('书签：全量快照 + 基线差分，删掉的发 removed', { skip: !sqliteAvailable() }, async () => {
  await withDir(async (dir) => {
    const root = join(dir, 'Microsoft/Edge/User Data')
    chromium(root, 'Default', [], [{ type: 'url', name: '路书', url: 'https://trip.example/' }, { type: 'folder', name: '工作', children: [{ type: 'url', name: '周报', url: 'https://w.example/' }] }])
    const bm = new Bookmarks([new ChromiumHistory('edge', root)])
    const first = await bm.next('backfill', {}, 200, NOW)
    assert.deepEqual(first.items.map((o) => o.text).sort(), ['周报\nhttps://w.example/\n书签栏/工作', '路书\nhttps://trip.example/\n书签栏'])
    writeFileSync(join(root, 'Default', 'Bookmarks'), JSON.stringify({ roots: { bookmark_bar: { name: '书签栏', children: [{ type: 'url', name: '路书', url: 'https://trip.example/' }] } } }))
    const second = await bm.next('forward', first.cursor, 200, NOW)
    assert.deepEqual(second.items.map((o) => o.kind), ['browser.bookmark.removed'])
    assert.equal(baselineStep([], second.cursor, 'x', 200, NOW).items.length, 1)
  })
})

function touch(p, t, body = 'x') {
  mkdirSync(p.slice(0, p.lastIndexOf('/')), { recursive: true })
  writeFileSync(p, body)
  utimesSync(p, t, t)
}

test('文件：只记文档类，AppData / 依赖目录 / 凭证目录不记，仓库只记根，成堆的图片折成一条；增量记新增和删除', async () => {
  await withDir(async (home) => {
    touch(`${home}/Documents/方案.docx`, NOW - D)
    touch(`${home}/Desktop/预算.xlsx`, NOW - 2 * D)
    touch(`${home}/Documents/~$方案.docx`, NOW - D)
    touch(`${home}/Documents/main.py`, NOW - D)
    touch(`${home}/AppData/Local/Temp/a.pdf`, NOW - D)
    touch(`${home}/proj/node_modules/x/readme.md`, NOW - D)
    touch(`${home}/.ssh/notes.txt`, NOW - D)
    touch(`${home}/Documents/Bitwarden/export.csv`, NOW - D)
    touch(`${home}/code/app/README.md`, NOW - D)
    mkdirSync(`${home}/code/app/.git`, { recursive: true })
    for (let i = 0; i < 25; i++) touch(`${home}/Pictures/shots/s${i}.png`, NOW - 3 * D)
    const fs = new FilesSource(home)
    let c = {}, items = []
    for (let i = 0; i < 10; i++) {
      const b = await fs.next('backfill', c, 200, NOW)
      items.push(...b.items); c = b.cursor
      if (!b.more) break
    }
    const texts = items.map((o) => `${o.kind} ${o.text}${o.meta.zone ? ' ' + o.meta.zone : ''}`).sort()
    assert.deepEqual(texts, [
      'file.dir_meta ~/Pictures/shots media',
      'file.dir_meta ~/code/app repo',
      'file.meta ~/Desktop/预算.xlsx',
      'file.meta ~/Documents/方案.docx',
    ])
    const doc = items.find((o) => o.text === '~/Documents/方案.docx')
    assert.equal(doc.rawRef, `file://${home}/Documents/方案.docx`)
    assert.equal(doc.meta.deep, true)
    // 增量：新建一个 PDF、删掉方案.docx、AppData 里的变动不排队
    touch(`${home}/Downloads/路书.pdf`, NOW)
    rmSync(`${home}/Documents/方案.docx`)
    fs.enqueue(`${home}/Downloads/路书.pdf`)
    fs.enqueue(`${home}\\Documents\\方案.docx`)
    fs.enqueue(`${home}/AppData/Local/x.pdf`)
    fs.enqueue(`${home}/code/app/src/x.md`)
    assert.equal(fs.pendingCount, 3)  // 仓库里的改动排仓库根
    const f = await fs.next('forward', c, 200, NOW)
    const got = f.items.map((o) => `${o.kind} ${o.text}`).sort()
    assert.deepEqual(got, ['file.dir_meta ~/code/app', 'file.meta ~/Downloads/路书.pdf', 'file.removed ~/Documents/方案.docx'])
    fs.committed(f.cursor)
    assert.equal(fs.pendingCount, 0)
    // 规则和 Mac / Core 一致的几处
    assert.equal(skipDir('AppData', true), true)
    assert.equal(skipDir('AppData', false), false)
    assert.equal(denied('C:/Users/me/AppData/Local/Google/Chrome/User Data/Default/Login Data', 'C:/Users/me'), true)
    assert.equal(denied('C:\\Users\\me\\.aws\\credentials', 'C:\\Users\\me'), true)
  })
})

test('文件：壳重启后补一次对账，只发上次增量之后改过的', async () => {
  await withDir(async (home) => {
    touch(`${home}/Documents/旧.docx`, NOW - 10 * D)
    touch(`${home}/Documents/新.docx`, NOW - H)
    const fs = new FilesSource(home)
    fs.since = NOW - 2 * H + D  // 上次增量在 2 小时前（对账再往前留一天）
    const r = await fs.next('reconcile', { rules: '4' }, 200, NOW)
    assert.deepEqual(r.items.map((o) => o.text), ['~/Documents/新.docx'])
    assert.equal(fs.since, null)
  })
})

/** 假 Core：记登记、开关、水位；publish 照 Core 的规矩——读取关着回旧水位 */
function fakeCore() {
  const core = { rows: new Map(), published: [], calls: [], params: [] }
  const control = (r) => ({ source: r.source, read_enabled: r.read_enabled, sync_enabled: r.sync_enabled, cursor: r.cursor, devices: r.devices ?? [] })
  core.call = async (method, p) => {
    core.calls.push(method)
    core.params.push([method, p])
    if (core.fail) throw new Error(core.fail)
    if (method === 'sources.register') {
      const r = core.rows.get(p.source) ?? { source: p.source, read_enabled: true, sync_enabled: true, cursor: null }
      const row = { ...r, platform: p.platform, origin_kind: p.origin_kind, state: p.state }
      core.rows.set(p.source, row)
      return { source: p.control_only ? control(row) : r }
    }
    if (method === 'sources.list') {
      const rows = [...core.rows.values()]
      return { sources: p?.control_only ? rows.map(control) : rows }
    }
    if (method === 'sources.publish') {
      const r = core.rows.get(p.source)
      if (!r) throw new Error('not_found')
      const mineOff = (r.devices ?? []).some((d) => d.device_id === p.device_id && d.read_enabled === false)
      if (!r.read_enabled || mineOff) return { added: 0, cursor: r.cursor }
      core.published.push(...p.items.map((i) => [p.source, i.kind]))
      if (p.cursor) r.cursor = p.cursor
      return { added: p.items.length, cursor: r.cursor, history: { wait_ms: 5000 } }
    }
    throw new Error('method_not_found')
  }
  return core
}

test('接 Core：按 win.* 登记（平台 windows），读取关着的不推，整源删除后清本机游标重读，旧页面不转发时退避', async () => {
  await withDir(async (home) => {
    touch(`${home}/Documents/方案.docx`, NOW - D)
    const files = new FilesSource(home)
    const store = new CursorStore(null)
    const hub = new IngestHub([new ChromiumHistory('chrome', `${home}/nope`), files], store, files, undefined, 'windows')
    hub.runner.wait = async () => {}
    const core = fakeCore()
    hub.attach(core.call)
    await hub.tick(NOW)
    assert.deepEqual([...core.rows.values()].map((r) => [r.source, r.platform, r.origin_kind, r.state]),
      [['win.chrome_history', 'windows', 'browser', 'unavailable'], ['win.fs', 'windows', 'file', 'idle']])
    assert.deepEqual(core.published, [['win.fs', 'file.meta']])
    assert.equal(store.get('files').backfill_done, '1')
    // 用户在设置里关了读取：不再推
    core.rows.get('win.fs').read_enabled = false
    hub.noteEvent('ingest.updated', { source: 'win.fs', change: 'settings' })
    files.enqueue(`${home}/Documents/方案.docx`)
    hub.runner.trigger('files')
    await hub.tick(NOW + 120)
    assert.equal(core.published.length, 1)
    // 重新打开、整源删除（Core 水位清空）：本机游标清掉，从头读回来
    Object.assign(core.rows.get('win.fs'), { read_enabled: true, cursor: null })
    hub.noteEvent('ingest.updated', { source: 'win.fs', change: 'forgotten' })
    await hub.tick(NOW + 240)
    assert.equal(core.published.length, 2)
    // 有进行中的回合：回填停在批边界
    hub.noteEvent('agent.status', { session_id: 's1', activity: 'working' })
    assert.equal(hub.runner.isBusy(), true)
    hub.noteEvent('agent.status', { session_id: 's1', activity: 'idle' })
    assert.equal(hub.runner.isBusy(), false)
    // 页面是旧版、不转发 sources.*：整体退避，不每轮重试
    const hub2 = new IngestHub([files], new CursorStore(null), null)
    const old = fakeCore(); old.fail = 'forbidden'
    hub2.attach(old.call)
    await hub2.tick(NOW)
    await hub2.tick(NOW + 15)
    assert.deepEqual(old.calls, ['sources.register'])
    assert.equal(backoffKey('bad_request', 'win.fs'), 'win.fs')
    files.unwatch()
  })
})

test('开关：control_only 控制行与本机设备行（缺单设备行代表开）', () => {
  const devs = [{ device_id: 'win-a', read_enabled: false }, { device_id: 'win-b', read_enabled: true }]
  assert.equal(readOn({ read_enabled: true, devices: devs }, 'win-a'), false)
  assert.equal(readOn({ read_enabled: true, devices: devs }, 'win-b'), true)
  assert.equal(readOn({ read_enabled: true, devices: devs }, 'win-c'), true)
  assert.equal(readOn({ read_enabled: true }, 'win-c'), true)
  assert.equal(readOn({ read_enabled: true, devices: [{ device_id: 'win-a', read_enabled: false }] }, 'win-c'), true)
  assert.equal(readOn({ read_enabled: false, devices: devs }, 'win-b'), false)
})

test('接 Core：开关查询走 control_only，单关本机设备不读不推、不反复拉列表，重开后恢复', async () => {
  await withDir(async (home) => {
    touch(`${home}/Documents/已有.docx`, NOW - D)
    const files = new FilesSource(home)
    const store = new CursorStore(null)
    const hub = new IngestHub([files], store, files)
    hub.runner.wait = async () => {}
    const core = fakeCore()
    hub.attach(core.call, () => 'win-a')
    await hub.tick(NOW)
    assert.deepEqual(core.published, [['win.fs', 'file.meta']])
    assert.ok(core.params.filter(([m]) => m === 'sources.register').every(([, p]) => p.control_only === true))
    assert.ok(core.params.filter(([m]) => m === 'sources.list').every(([, p]) => p.control_only === true))
    assert.equal(core.calls.filter((m) => m === 'sources.list').length, 1)
    // 数据源页单关这台：控制视图只回关闭设备行；不再读取/上报，后续轮次不重拉列表
    core.rows.get('win.fs').devices = [{ device_id: 'win-a', read_enabled: false }]
    hub.noteEvent('ingest.updated', { source: 'win.fs', change: 'settings' })
    touch(`${home}/Documents/新.docx`, NOW + 20)
    files.enqueue(`${home}/Documents/新.docx`)
    hub.runner.trigger('files')
    await hub.tick(NOW + 60)
    assert.equal(core.published.length, 1)
    assert.equal(core.calls.filter((m) => m === 'sources.list').length, 2)
    await hub.tick(NOW + 120)
    assert.equal(core.published.length, 1)
    assert.equal(core.calls.filter((m) => m === 'sources.list').length, 2)
    // 重开这台：本机设备行消失代表开，另一台关着不影响；补推关闭期间排队的文件
    core.rows.get('win.fs').devices = [{ device_id: 'win-b', read_enabled: false }]
    hub.noteEvent('ingest.updated', { source: 'win.fs', change: 'settings' })
    await hub.tick(NOW + 180)
    assert.equal(core.published.length, 2)
    assert.equal(core.calls.filter((m) => m === 'sources.list').length, 3)
    files.unwatch()
  })
})

test('浏览器库只读打开原库：不复制到临时目录、原库字节不变；路径里的 % # 空格照样打开（? 在 NTFS 不能当文件名）', { skip: !sqliteAvailable() }, async () => {
  await withDir(async (dir) => {
    const root = join(dir, 'Chrome %#/User Data')
    chromium(root, 'Default', [['https://a.example/', 'A', NOW - H]])
    const db = join(root, 'Default', 'History')
    const before = readFileSync(db)
    const temps = () => readdirSync(tmpdir()).filter((n) => n.startsWith('pam-ingest-')).length
    const t0 = temps()
    const b = await new ChromiumHistory('chrome', root).next('backfill', {}, 200, NOW)
    assert.deepEqual(b.items.map((o) => o.meta.url), ['https://a.example/'])
    assert.equal(temps(), t0)
    assert.deepEqual(readFileSync(db), before)
    assert.equal(existsSync(db + '-wal'), false)
    const rd = Reader.open(db)
    assert.throws(() => rd.query('DELETE FROM urls'), (e) => e instanceof IngestError && e.kind === 'failed')
    rd.close()
  })
})

test('浏览器拿着独占锁：有正在写的日志报 busy（Runner 不记错、游标不动），没在写就 immutable 读一次', { skip: !sqliteAvailable() }, async () => {
  await withDir(async (dir) => {
    const { DatabaseSync } = require('node:sqlite')
    const root = join(dir, 'User Data')
    chromium(root, 'Default', [['https://a.example/', 'A', NOW - H]])
    const db = join(root, 'Default', 'History')
    const w = new DatabaseSync(db)
    try {
      w.exec('PRAGMA journal_mode = TRUNCATE; PRAGMA locking_mode = EXCLUSIVE; BEGIN EXCLUSIVE; INSERT INTO urls VALUES(99, \'https://b.example/\', \'B\')')
      assert.throws(() => Reader.open(db), (e) => e instanceof IngestError && e.kind === 'busy')
      const src = new ChromiumHistory('chrome', root)
      const store = new CursorStore(null)
      const r = new Runner([src], store, async () => true)
      await r.runOnce(NOW)
      assert.deepEqual(store.get(src.name), {})
      assert.equal(r.status()[0].lastError, undefined)
      w.exec('COMMIT')  // 独占模式提交后锁还拿着（同 Chrome）；TRUNCATE 日志提交后长度为 0 = 没在写
      const rd = Reader.open(db)
      assert.equal(rd.immutable, true)
      assert.equal(Number(rd.query('SELECT COUNT(*) AS n FROM urls')[0].n), 2)
      rd.close()
    } finally { w.close() }
  })
})

test('启动时清掉旧版本复制快照留下的 pam-ingest-* 临时目录，别的不动', async () => {
  await withDir(async (dir) => {
    mkdirSync(join(dir, 'pam-ingest-abc'))
    writeFileSync(join(dir, 'pam-ingest-abc', 'History'), 'x')
    mkdirSync(join(dir, 'other'))
    assert.equal(sweepLeftovers(dir), 1)
    assert.deepEqual(readdirSync(dir), ['other'])
  })
})

test('Runner：Core 没收（读取已关）时游标不动', async () => {
  const src = { name: 'files', forwardS: 60, reconcileS: 7 * D, hasHistory: false, available: () => true,
                next: async (_m, c) => ({ items: [{ kind: 'file.meta', observedAt: NOW, text: '~/a.pdf', rawRef: 'file://a' }], cursor: { ...c, x: '1' }, more: false }) }
  const store = new CursorStore(null)
  const r = new Runner([src], store, async () => false)
  await r.runOnce(NOW)
  assert.deepEqual(store.get('files'), {})
  assert.equal(r.status()[0].lastError, 'core_rejected')
})
