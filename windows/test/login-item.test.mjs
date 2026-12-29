import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { APP_LOGIN_ARGS, KEEPER_LOGIN_ARGS, LoginItem, appLoginOn, appEntryFile, keeperEntryFile } from '../dist/login-item.js'

const EXE = 'C:\\Users\\a\\AppData\\Local\\Programs\\Familiar\\Familiar.exe'
const KEEPER = 'com.yoliyoli.familiar.core'

/** 假的 Run 键：name → {path, args}；set 和 Electron 一样按 name 写 / 删（没给 name 的是 Familiar 本体） */
function fakeRun(initial = {}) {
  const run = new Map(Object.entries(initial))
  return {
    run,
    api: {
      list: () => [...run].map(([name, v]) => ({ name, scope: 'user', enabled: true, ...v })),
      set: (o) => {
        const name = o.name || 'Familiar'
        if (o.openAtLogin) run.set(name, { path: o.path, args: o.args })
        else run.delete(name)
      },
    },
  }
}

const both = () => ({ Familiar: { path: EXE, args: APP_LOGIN_ARGS }, [KEEPER]: { path: EXE, args: KEEPER_LOGIN_ARGS } })

test('on follows the real Run entries, not a flag: the app entry present and not disabled in Windows startup apps', () => {
  assert.equal(appLoginOn([{ name: 'Familiar', path: EXE, args: ['--hidden'], scope: 'user', enabled: true }], EXE), true)
  assert.equal(appLoginOn([{ name: 'Familiar', path: EXE.toLowerCase(), args: ['--hidden'], scope: 'user' }], EXE), true, 'path compare ignores case')
  assert.equal(appLoginOn([{ name: 'Familiar', path: EXE, args: ['--hidden'], scope: 'user', enabled: false }], EXE), false, 'switched off in Task Manager')
  assert.equal(appLoginOn([{ name: KEEPER, path: EXE, args: ['--core-keeper'], scope: 'user', enabled: true }], EXE), false, 'the keeper alone is not the app')
  assert.equal(appLoginOn([{ name: 'Familiar', path: 'D:\\other\\Familiar.exe', args: ['--hidden'], scope: 'user' }], EXE), false)
  assert.equal(appLoginOn([], EXE), false)
})

test('turning it off removes both Run entries; turning it on registers both again', () => {
  const f = fakeRun(both())
  let marked = 0
  const li = new LoginItem(f.api, EXE, KEEPER, () => true, () => { marked++ }, { platform: 'win32' })
  assert.deepEqual(li.get(), { hosting: true, on: true })
  assert.deepEqual(li.set(false), { ok: true, hosting: true, on: false })
  assert.equal(f.run.size, 0, 'nothing is left to start at login, keeper included')
  assert.deepEqual(li.set(true), { ok: true, hosting: true, on: true })
  assert.deepEqual([...f.run.keys()].sort(), [KEEPER, 'Familiar'].sort())
  assert.deepEqual(f.run.get('Familiar').args, ['--hidden'])
  assert.deepEqual(f.run.get(KEEPER).args, ['--core-keeper'])
  assert.equal(marked, 2, 'every switch marks the one-time registration as done so it is never silently re-added')
})

test('not hosting (only connected to someone else’s server, or an unpackaged dev run): no switch, nothing touched', () => {
  const f = fakeRun()
  const li = new LoginItem(f.api, EXE, KEEPER, () => false)
  assert.deepEqual(li.get(), { hosting: false, on: false })
  assert.equal(li.set(true).ok, false)
  assert.equal(f.run.size, 0)
})

test('a registry error is reported as not ok instead of throwing into the page', () => {
  const f = fakeRun(both())
  const li = new LoginItem({ ...f.api, set: () => { throw new Error('denied') } }, EXE, KEEPER, () => true, undefined, { platform: 'win32' })
  assert.equal(li.set(false).ok, false)
})

// sunny 真机（Electron 43.8.6，app.getLoginItemSettings({path}).launchItems 的原样输出）：Run 值是 `"…\\Familiar.exe" --hidden` / `--core-keeper`，args 却恒为 []。
const SUNNY_EXE = 'C:\\Users\\anyut\\AppData\\Local\\Programs\\Familiar\\Familiar.exe'
const sunnyItems = (over = {}) => [
  { name: 'com.yoliyoli.familiar.core', path: SUNNY_EXE, args: [], scope: 'user', enabled: true },
  { name: 'com.yoliyoli.familiar', path: SUNNY_EXE, args: [], scope: 'user', enabled: true, ...over },
]

test('real Electron 43 shape (args always empty): reads on, as the Run key says', () => {
  assert.equal(appLoginOn(sunnyItems(), SUNNY_EXE, KEEPER), true, 'this was always false before: args never contained --hidden')
  assert.equal(appLoginOn(sunnyItems(), SUNNY_EXE.toUpperCase(), KEEPER), true, 'path case does not matter')
  assert.equal(appLoginOn(sunnyItems({ enabled: false }), SUNNY_EXE, KEEPER), false, 'switched off in Task Manager › Startup apps')
})

test('real shape: the keeper entry alone does not make the app switch on (matched by name, not by args)', () => {
  assert.equal(appLoginOn(sunnyItems().slice(0, 1), SUNNY_EXE, KEEPER), false)
  assert.equal(appLoginOn([], SUNNY_EXE, KEEPER), false)
  assert.equal(appLoginOn(sunnyItems(), 'D:\\other\\Familiar.exe', KEEPER), false)
})

test('real shape end to end: switch reads on, turns off, comes back on', () => {
  // Electron 43 把 args 丢了：假 Run 键也按这个形状回读
  const run = new Map([['com.yoliyoli.familiar', SUNNY_EXE], [KEEPER, SUNNY_EXE]])
  const api = {
    list: () => [...run].map(([name, path]) => ({ name, path, args: [], scope: 'user', enabled: true })),
    set: (o) => {
      const name = o.name || 'com.yoliyoli.familiar'
      if (o.openAtLogin) run.set(name, o.path || SUNNY_EXE)
      else run.delete(name)
    },
  }
  const li = new LoginItem(api, SUNNY_EXE, KEEPER, () => true, undefined, { platform: 'win32' })
  assert.deepEqual(li.get(), { hosting: true, on: true })
  assert.deepEqual(li.set(false), { ok: true, hosting: true, on: false })
  assert.equal(run.size, 0)
  assert.deepEqual(li.set(true), { ok: true, hosting: true, on: true })
  assert.equal(run.size, 2)
})

test('Linux autostart keeper uses the Agent Computer name in both languages', () => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-login-item-'))
  try {
    const li = new LoginItem(fakeRun().api, '/opt/Familiar/Familiar', KEEPER, () => true, undefined, { platform: 'linux', dir })
    assert.deepEqual(li.set(true), { ok: true, hosting: true, on: true })
    const entry = readFileSync(join(dir, keeperEntryFile(KEEPER)), 'utf8')
    const comment = entry.split(/\r?\n/).find((line) => line.startsWith('Comment='))
    assert.equal(comment, 'Comment=在后台运行 Familiar Agent Computer')
    assert.match(entry, /^Name=Familiar Agent Computer$/m)
    const english = new LoginItem(fakeRun().api, '/opt/Familiar/Familiar', KEEPER, () => true, undefined, { platform: 'linux', dir, locale: 'en' })
    assert.deepEqual(english.set(true), { ok: true, hosting: true, on: true })
    const host = readFileSync(join(dir, keeperEntryFile(KEEPER)), 'utf8')
    const app = readFileSync(join(dir, appEntryFile()), 'utf8')
    assert.match(host, /^Name=Familiar Agent Computer$/m)
    assert.match(host, /^Comment=Run the Familiar Agent Computer in the background$/m)
    assert.match(app, /^Comment=Start Familiar in the system tray$/m)
    assert.doesNotMatch(app + host, /[一-鿿]/)
    assert.doesNotMatch(entry + host, /\bHost\b|常开主机/i)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})
