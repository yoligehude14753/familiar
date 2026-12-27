// 干什么：品牌矢量图标 Web 侧生成物 / 查表（lib/brandMarks、components/BrandMark、lib/sources.sourceAgentBrand）自检。
// 怎么跑：web/test/run_all.sh brandMarks
// 需要：web/node_modules；纯函数，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { BRAND_MARKS, AGENT_BRAND_IDS, PRESET_BRAND_IDS } from '../src/lib/brandMarks.generated'
import {
  brandForAgent, brandForModel, brandForPreset, brandIdForAgent, brandIdForModel, brandIdForPreset,
  brandMark, brandMarkCount, hasBrandMark, modelSourceBrand,
} from '../src/lib/brandMarks'
import { sourceAgentBrand, sourceIcon } from '../src/lib/sources'

test('生成物 45 枚（agent 30 / model 15），每条 art 合规、无外链/脚本', () => {
  const keys = Object.keys(BRAND_MARKS)
  assert.equal(keys.length, 45)
  const agentKeys = keys.filter((k) => k.startsWith('agent:'))
  const modelKeys = keys.filter((k) => k.startsWith('model:'))
  assert.equal(agentKeys.length, 30)
  assert.equal(modelKeys.length, 15)
  assert.equal(brandMarkCount(), 45)
  assert.ok(hasBrandMark('agent', 'unknown') && hasBrandMark('model', 'unknown'))
  for (const [key, mark] of Object.entries(BRAND_MARKS)) {
    assert.ok(mark.label.trim(), `${key} 缺 label`)
    assert.match(mark.color, /^#[0-9A-Fa-f]{6}$/)
    assert.ok(mark.plate === 'light' || mark.plate === 'dark')
    assert.equal(mark.light, mark.plate === 'light')
    assert.ok(mark.art.trim(), `${key} art 为空`)
    assert.ok(Buffer.byteLength(mark.art, 'utf8') <= 4096, `${key} art 过大`)
    const low = mark.art.toLowerCase()
    for (const bad of ['<script', 'url(', '<image', 'href=', 'id=', '<style', 'currentcolor', 'class=', 'onload', 'onclick', 'http']) {
      assert.ok(!low.includes(bad), `${key} art 含禁止片段 ${bad}`)
    }
  }
})

test('unknown 兜底：认不出的 kind / brand_id 永远返回非空中性标，不抛错', () => {
  const a = brandMark('agent', 'no-such-brand')
  const m = brandMark('model', '')
  const ua = brandMark('agent', 'unknown')
  const um = brandMark('model', 'unknown')
  assert.deepEqual(a, ua)
  assert.deepEqual(m, um)
  assert.ok(a.art && m.art)
  assert.equal(a.label, 'Unknown')
  assert.equal(m.color, '#5B5B6B')
  // 两侧命名空间不串：model id 在 agent 侧落到 agent unknown
  assert.deepEqual(brandMark('agent', 'anthropic'), ua)
})

test('agent / 模型 / 预设映射与 Core 闭集一致', () => {
  assert.equal(AGENT_BRAND_IDS.claude, 'claude_code')
  assert.equal(brandIdForAgent('claude_code'), 'claude_code')
  assert.equal(brandIdForAgent('Claude-Code'), 'claude_code')
  assert.equal(brandIdForAgent('agent.claude_code.sessions'), 'claude_code')
  assert.equal(brandIdForAgent('agent_runtime:codex'), 'codex')
  assert.equal(brandIdForAgent('cursor_db'), 'cursor')
  assert.equal(brandForAgent('deepseek_harness'), 'dsh')
  assert.equal(brandIdForAgent('unknown-agent'), 'unknown')
  assert.equal(brandIdForAgent(''), 'unknown')

  assert.equal(brandIdForModel('deepseek-chat'), 'deepseek')
  assert.equal(brandIdForModel('claude-sonnet-5-5'), 'anthropic')
  assert.equal(brandIdForModel('openai/gpt-5.5'), 'openai')
  assert.equal(brandIdForModel('qwen-plus'), 'alibaba')
  assert.equal(brandIdForModel('kimi-k2-0905-preview'), 'moonshot')
  assert.equal(brandIdForModel('gpt-5.5-2026-03-05'), 'openai')
  assert.equal(brandForModel(''), 'unknown')
  assert.equal(brandIdForModel('totally-unknown-model'), 'unknown')

  assert.equal(PRESET_BRAND_IDS.bailian, 'alibaba')
  assert.equal(brandIdForPreset('bailian'), 'alibaba')
  assert.equal(brandIdForPreset('DeepSeek'), 'deepseek')
  assert.equal(brandIdForPreset('kimi'), 'moonshot')
  assert.equal(brandForPreset('custom'), 'unknown')
  assert.equal(brandIdForPreset('nope'), 'unknown')
  assert.equal(modelSourceBrand({ model: 'deepseek-chat', preset: 'custom' }), 'deepseek')
  assert.equal(modelSourceBrand({ model: '', preset: 'bailian', name: '百炼' }), 'alibaba')
  assert.equal(modelSourceBrand({ model: '', preset: 'custom', name: '我的服务' }), 'unknown')
})

test('DataSources agent 行取 agent 品牌标；非 agent 行保持原 Icon', () => {
  assert.equal(sourceAgentBrand({ platform: 'core', source: 'agent.claude_code', origin: 'agent_runtime:claude_code' }), 'claude_code')
  assert.equal(sourceAgentBrand({ platform: 'core', source: 'agent.dsh.sessions', origin: 'agent_runtime:dsh' }), 'dsh')
  assert.equal(sourceAgentBrand({ platform: 'macos', source: 'agent.codex', origin: 'agent_runtime:codex' }), 'codex')
  assert.equal(sourceAgentBrand({ platform: 'core', source: 'agent.antigravity', origin: 'agent_runtime:antigravity' }), 'antigravity')
  assert.equal(sourceAgentBrand({ platform: 'macos', source: 'mac.safari_history', origin: 'browser:mac.safari_history' }), null)
  assert.equal(sourceAgentBrand({ platform: 'android', source: 'android.contacts', origin: 'device:android.contacts' }), null)
  assert.equal(sourceIcon({ source: 'mac.safari_history', origin: 'browser:mac.safari_history' }), 'globe')
  const src = readFileSync('src/pages/DataSources.tsx', 'utf8')
  assert.ok(src.includes('sourceAgentBrand') && src.includes('<BrandMark'), 'DataSources 应渲染 agent 品牌标')
})
