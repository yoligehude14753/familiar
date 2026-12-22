// 壳给网页的能力列表：含 mic（Windows 网页录音，语音输入走 Core）；不含 dictation（壳不内置识别引擎）
import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { execModeConfirmation } from "../dist/exec-mode-confirmation.js";
import { shellCapabilities } from "../dist/capabilities.js";

test("capabilities always include mic, with or without the bundled Core", () => {
  assert.ok(shellCapabilities(false).includes("mic"));
  assert.ok(shellCapabilities(true).includes("mic"));
});

test("capabilities never claim a native dictation engine", () => {
  assert.equal(shellCapabilities(true).includes("dictation"), false);
});

test("local-Core capabilities only come with the bundled Core", () => {
  assert.equal(shellCapabilities(false).includes("local_core"), false);
  assert.deepEqual(shellCapabilities(true).slice(-4), ["local_core", "own_familiar", "keep_awake", "login_item"]);
});

test('full access confirmations are durable and scoped to the current host and owner', (t) => {
  for (const bundled of [false, true]) assert.ok(shellCapabilities(bundled).includes('exec_mode_confirmation'))
  const dir = mkdtempSync(join(tmpdir(), 'familiar-confirm-'))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const path = join(dir, 'exec-mode-confirmations.json')
  const session = { base: 'https://example.org', host_id: 'host-A', owner_id: 'owner-A', token: 'secret' }
  const key = 'pam.execMode.full.["host-A","owner-A"]'
  const other = { ...session, owner_id: 'owner-B' }
  const otherKey = 'pam.execMode.full.["host-A","owner-B"]'
  for (const invalid of [null, other, { ...session, host_id: 'host-B' }, { ...session, owner_id: '' }]) {
    assert.equal(execModeConfirmation(path, invalid, key, true).ok, false)
    assert.equal(execModeConfirmation(path, invalid, key, false).ok, false)
  }
  assert.deepEqual(execModeConfirmation(path, session, key, false), { ok: true, confirmed: false })
  assert.deepEqual(execModeConfirmation(path, session, key, true), { ok: true })
  const file = JSON.parse(readFileSync(path, 'utf8'))
  assert.equal(file.length, 1)
  assert.match(file[0], /^[0-9a-f]{64}$/)
  assert.equal(execModeConfirmation(path, other, otherKey, false).confirmed, false)
  assert.equal(execModeConfirmation(path, other, otherKey, true).ok, true)
  assert.equal(execModeConfirmation(path, session, key, false).confirmed, true)
  assert.equal(execModeConfirmation(path, other, otherKey, false).confirmed, true)
})

test('a failed write cannot be acknowledged as a saved confirmation', (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'familiar-confirm-'))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  writeFileSync(join(dir, 'blocked'), '')
  const result = execModeConfirmation(join(dir, 'blocked', 'record.json'),
    { base: '', host_id: 'a', owner_id: 'b' }, 'pam.execMode.full.["a","b"]', true)
  assert.deepEqual(result, { ok: false, error: 'write_failed' })
})
