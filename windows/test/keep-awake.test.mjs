import assert from 'node:assert/strict'
import { test } from 'node:test'
import { KeepAwake, holdCommand, keepAwakeOffFile, keepAwakeWanted } from '../dist/keep-awake.js'

function fakeHolders() {
  const h = { started: 0, live: 0, start() { h.started++; h.live++; return { stop() { h.live-- } } } }
  return h
}

test('only a computer running Familiar itself keeps awake, and the switch being off wins', () => {
  assert.equal(keepAwakeWanted(true, false), true, 'no off-file yet means on, without asking')
  assert.equal(keepAwakeWanted(true, true), false)
  assert.equal(keepAwakeWanted(false, false), false, 'only connecting to someone else’s server: never')
})

test('the keeper takes one holder, gives it back when switched off, uninstalled, or exiting, and restarts a holder that died', () => {
  const h = fakeHolders()
  const k = new KeepAwake(() => h.start())
  assert.equal(k.apply(true, false), true)
  assert.equal(k.apply(true, false), true)
  assert.equal(h.live, 1, 'every 10 s check does not stack holders')
  assert.equal(k.apply(true, true), false, 'switched off in settings: released on the next check')
  assert.equal(h.live, 0)
  k.apply(true, false)
  assert.equal(k.apply(false, false), false, 'local service gone: released')
  k.apply(true, false)
  k.lost(); h.live--
  assert.equal(k.apply(true, false), true, 'holder process died: started again')
  assert.equal(h.started, 4)
  k.release()
  assert.equal(h.live, 0)
})

test('a holder that cannot start does not throw out of the keeper loop', () => {
  const logs = []
  const k = new KeepAwake(() => { throw new Error('no powershell') }, (m) => logs.push(m))
  assert.equal(k.apply(true, false), false)
  assert.match(logs[0], /no powershell/)
})

test('the holder only asks the system to stay awake (screen may sleep) and waits for the keeper', () => {
  const c = holdCommand(4242)
  const script = c.args.at(-1)
  assert.equal(c.env.PAM_KEEP_AWAKE_PID, '4242')
  assert.match(script, /SetThreadExecutionState\(\[uint32\]2147483649\)/, 'ES_CONTINUOUS | ES_SYSTEM_REQUIRED, no ES_DISPLAY_REQUIRED')
  assert.match(script, /Wait-Process -Id \$env:PAM_KEEP_AWAKE_PID/)
  assert.equal(keepAwakeOffFile('C:\\Users\\a\\.pam-solo', 'win32'), 'C:\\Users\\a\\.pam-solo\\keep-awake-off')
})