// 版本号格式对表：和 core/tests/test_version_format.py 读同一份 scripts/lib/version_cases.json（格式权威 scripts/lib/variant_version.py）。
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { semver } from '../scripts/build_win.mjs'

const cases = JSON.parse(readFileSync(new URL('../../scripts/lib/version_cases.json', import.meta.url), 'utf8'))

test('semver(): display versions map to the x.y.z electron-builder / NSIS accept (same table as the Python authority)', () => {
  for (const [display, want] of Object.entries(cases.semver3)) assert.equal(semver(display), want, display)
  for (const bad of cases.semver3_invalid) assert.throws(() => semver(bad), bad)
})

test('four-segment version 0.4.0.1 gives a plain 3-part semver and never a 4-part one', () => {
  assert.equal(semver('0.4.0.1'), '0.4.0')
  assert.match(semver('0.4.0.10-gov.2+470001'), /^\d+\.\d+\.\d+$/)
})
