import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, writeFileSync, existsSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { logFile, logLine, openLog } from '../dist/exit-log.js'

test('exit log: one line per event with time and pid; console warnings go there too; rolls over at 1 MB', () => {
  const dir = join(mkdtempSync(join(tmpdir(), 'familiar-log-')), 'logs')
  logLine('before open is dropped')
  openLog(dir)
  assert.equal(logFile(), join(dir, 'familiar.log'))
  logLine('quit requested:', 'tray menu')
  console.warn('Failed to start local core:', new Error('boom'))
  const lines = readFileSync(logFile(), 'utf8').trim().split('\n')
  assert.equal(lines.length >= 2, true)
  assert.match(lines[0], new RegExp(`^\\d{4}-\\d\\d-\\d\\d \\d\\d:\\d\\d:\\d\\d\\.\\d{3} \\[${process.pid}\\] quit requested: tray menu$`))
  assert.match(lines[1], /\] warn Failed to start local core: Error: boom/)
  assert.ok(!readFileSync(logFile(), 'utf8').includes('before open'))
  writeFileSync(logFile(), 'x'.repeat(1024 * 1024 + 1))
  logLine('after rollover')
  assert.ok(existsSync(`${logFile()}.1`))
  assert.match(readFileSync(logFile(), 'utf8'), /after rollover\n$/)
})
