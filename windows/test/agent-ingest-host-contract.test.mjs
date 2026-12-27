// 本机 agent 会话摄取在 Windows 壳 / 页面转发这一层的静态契约：
// 正文走 agents.ingest.plan / diff / push，本机年报计量另走 worker + aggregate；
// 状态（含 runtime_missing / local_parser_unavailable）经主进程发给页面，退出时清理子进程与待回包。
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const root = process.env.AGENT_INGEST_REPO || join(here, '..', '..')
const read = (rel) => readFileSync(join(root, rel), 'utf8')

test('agent-ingest.ts 同时接入 transcript diff/push 与 annual aggregate', () => {
  const src = read('windows/src/agent-ingest.ts')
  const remote = read('windows/src/agent-ingest-remote.ts')
  assert.match(src, /agents\.ingest\.plan/)
  assert.match(src, /agents\.ingest\.aggregate/)
  assert.match(src, /runTranscriptRound/)
  assert.match(remote, /agents\.ingest\.diff/)
  assert.match(remote, /agents\.ingest\.push/)
  assert.match(src, /pam\.agent_ingest\.local_worker/)
  assert.match(src, /PYTHONPATH/)
  assert.match(src, /runtime_missing/)
  assert.match(src, /local_parser_unavailable/)
  assert.match(src, /worker\.kill|child\.kill/)
  assert.match(src, /SIGKILL/)
})

test('agent-ingest-host / preload 接线状态与退出清理，relay 放行 transcript 与 annual RPC', () => {
  const host = read('windows/src/agent-ingest-host.ts')
  assert.match(host, /pam:agent-ingest-status/)
  assert.match(host, /will-quit/)
  assert.match(host, /runtimeSelector/)
  assert.match(host, /loop\.stop\(\)/)
  const preload = read('windows/src/preload.ts')
  assert.match(preload, /onAgentIngestStatus/)
  assert.match(preload, /pam:agent-ingest-status/)
  assert.match(preload, /onAgentRpc/)
  assert.match(preload, /agentIngestReady/)
  const relay = read('web/src/lib/agentRelay.ts')
  assert.match(relay, /agents\.ingest\.aggregate/)
  assert.match(relay, /agents\.ingest\.plan/)
  assert.match(relay, /agents\.ingest\.diff/)
  assert.match(relay, /agents\.ingest\.push/)
  assert.match(relay, /throw new Error\('offline'\)/)
})
