import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { groupRecentDevices, hardwareRows, staleNameGroups, taskStatusText, taskTimestamp } from '../src/lib/devices'
import { DEFAULT_PINNED, devicesNavCurrent, mainBar, navCurrent, reorderPinned, visibleMainTabs } from '../src/lib/tabOrder'
import { defaultBack } from '../src/lib/router'

test('hardwareRows formats real Mac unified memory, daheng 2x5090D and Windows mixed GPUs without fake numbers', () => {
  const mac = hardwareRows({
    ram_total_gb: 24,
    disk_total_gb: 926.4,
    disk_free_gb: 33.5,
    chip: 'Apple M4',
    cpu_cores: 10,
    unified_memory: true,
  })
  assert.deepEqual(mac.map((r) => r.label), ['内存', '硬盘', '芯片'])
  assert.match(mac[0].value, /24 GB.*统一内存/)
  assert.ok(!mac[0].value.includes('未上报'))
  assert.match(mac[1].value, /33\.5 GB 可用 \/ 926\.4 GB/)
  assert.equal(mac[2].value, 'Apple M4 · 10 线程')

  const daheng = hardwareRows({
    ram_total_gb: 1133.3,
    ram_avail_gb: 974.5,
    disk_total_gb: 3526.7,
    disk_free_gb: 435.8,
    chip: 'AMD EPYC 9355 32-Core Processor',
    cpu_cores: 128,
    gpus: [
      { name: 'NVIDIA GeForce RTX 5090 D', vram_total_gb: 31.8, vram_used_gb: 30.2 },
      { name: 'NVIDIA GeForce RTX 5090 D', vram_total_gb: 31.8, vram_used_gb: 24.0 },
    ],
    unified_memory: false,
  })
  assert.equal(daheng.find((r) => r.label === '芯片')?.value, 'AMD EPYC 9355 32-Core Processor · 128 线程')
  const gpuRow = daheng.find((r) => r.label === '显卡与显存')
  assert.ok(gpuRow)
  assert.match(gpuRow.value, /RTX 5090 D · 30\.2 GB \/ 31\.8 GB/)
  assert.match(gpuRow.value, /RTX 5090 D · 24 GB \/ 31\.8 GB/)

  const win = hardwareRows({
    ram_total_gb: 31.4,
    ram_avail_gb: 16.8,
    gpus: [
      { name: 'GameViewer Virtual Display Adapter' },
      { name: 'Intel(R) Arc(TM) Graphics', vram_total_gb: 2 },
    ],
  })
  const winGpu = win.find((r) => r.label === '显卡与显存')
  assert.ok(winGpu)
  assert.equal(winGpu.value, 'GameViewer Virtual Display Adapter；Intel(R) Arc(TM) Graphics · 2 GB')
  assert.deepEqual(hardwareRows(null), [])
})

test('groupRecentDevices collapses duplicate same-name offline records while keeping online/newest and unnamed rows visible', () => {
  const { primary, folded } = groupRecentDevices([
    { node_id: 'k20-new', name: 'Xiaomi Redmi K20 Pro', online: true, last_seen_at: 200 },
    { node_id: 'k20-old-1', name: 'Xiaomi Redmi K20 Pro', online: false, last_seen_at: 100 },
    { node_id: 'sunny-new', name: 'sunny_friend', online: false, last_seen_at: 180 },
    { node_id: 'sunny-old', name: 'sunny_friend', online: false, last_seen_at: 90 },
    { node_id: 'anon-1', name: '', online: false, last_seen_at: 80 },
    { node_id: 'anon-2', name: '', online: false, last_seen_at: 70 },
  ])
  assert.deepEqual(primary.map((d) => d.node_id), ['k20-new', 'sunny-new', 'anon-1', 'anon-2'])
  assert.equal(folded.length, 2)
  assert.deepEqual(folded[0].devices.map((d) => d.node_id), ['k20-old-1'])
  assert.deepEqual(folded[1].devices.map((d) => d.node_id), ['sunny-old'])

  const stale = staleNameGroups([
    { node_id: 'a1', name: 'Old Box', online: false },
    { node_id: 'a2', name: 'Old Box', online: false },
  ])
  assert.equal(stale.length, 1)
  assert.equal(stale[0].devices.length, 2)
})

test('桌面、底栏、快捷键和滑动共用可见顺序，设备只补空位，支持拖动', () => {
  const tabs = (pinned: string[], off = '') => visibleMainTabs(mainBar(pinned, p => p !== off)).map(n => n.page)
  const four = [...DEFAULT_PINNED, 'memory']
  assert.deepEqual(tabs(four), ['chat', 'feed', 'goals', 'devices', 'memory'])
  assert.deepEqual(tabs(four, 'goals'), ['chat', 'feed', 'memory', 'devices'])
  const full = [...four, 'skills']
  assert.deepEqual(tabs(full), full)
  assert.deepEqual(tabs(full, 'feed'), ['chat', 'goals', 'devices', 'memory', 'skills'])
  const moved = ['devices', 'chat', 'goals', 'memory']
  assert.deepEqual(tabs(reorderPinned(four, moved), 'feed'), moved)
  assert.deepEqual(tabs(['chat', 'devices', 'devices', 'feed']), ['chat', 'devices', 'feed'])
  assert.equal(navCurrent('devices', 'settings', new URLSearchParams('p=devices')), true)
})

test('top-level devices nav, back routing, task formatting, and zero banned jargon', () => {
  assert.equal(devicesNavCurrent('devices', new URLSearchParams()), true)
  assert.equal(devicesNavCurrent('settings', new URLSearchParams('p=devices')), true)
  assert.equal(devicesNavCurrent('chat', new URLSearchParams()), false)
  assert.deepEqual(defaultBack({ page: 'devices', q: { d: 'mac-1' } }), { page: 'devices' })
  assert.equal(taskStatusText('running'), '运行中')
  assert.equal(taskStatusText('queued'), '排队中')
  assert.match(taskTimestamp({ task_id: 't1', title: 'x', status: 'running', started_at: 1735370000 }) || '', /^\d{2}-\d{2} \d{2}:\d{2}$/)

  const sidebar = readFileSync('src/components/Sidebar.tsx', 'utf8')
  const app = readFileSync('src/App.tsx', 'utf8')
  const devicesPage = readFileSync('src/pages/Devices.tsx', 'utf8')
  const modelsPage = readFileSync('src/pages/Models.tsx', 'utf8')
  assert.ok(sidebar.includes('nav.map((n, i)') && sidebar.includes('openTab(n.page)') && !sidebar.includes("open('devices')"))
  assert.ok(app.includes('visibleMainTabs(mb)') && app.includes('nav={NAV}') && app.includes('NAV.map((n)'))
  assert.ok(app.includes('nav(NAV[+e.key - 1].page)') && app.includes('nav(NAV[j].page)') && !app.includes("nav('devices')"))
  assert.ok(app.includes("case 'devices': return <DevicesPage id={route.q.get('d')} standalone />"))
  assert.ok(devicesPage.includes("<small>{t('Agent Computer')}</small>"), '页顶卡片显示产品名')
  assert.ok(devicesPage.includes("paired ? familyOf(device) : t('Agent Computer')"), '详情页类型显示产品名')
  for (const banned of ['Worker ID', '物理资源 ID', '指纹', '脱敏', '并发占用', 'SUBAGENT']) {
    assert.ok(!devicesPage.includes(banned), `Devices.tsx must not contain user-visible jargon: ${banned}`)
  }
  assert.doesNotMatch(devicesPage, /cpu_half|model_concurrency|max_concurrency|运行名额|t\('就绪'\)/)
  for (const label of ['空闲', '离线', '忙碌', '运行中 {0}', '排队中 {0}']) {
    assert.ok(devicesPage.includes(`t('${label}'`), label)
  }
  assert.ok(devicesPage.includes('!nameLow.includes(kindLow)'), 'Codex / Claude / DSH 不重复渲染冗余类型后缀')
  assert.match(modelsPage, /const showStatusChip = newContract && s\.enabled !== false && av !== 'ready' && av !== 'disabled' && !!statusWord/, 'Models.tsx 统一控制错误徽标与副文案不重复')
  assert.match(modelsPage, /newContract && !showStatusChip && av !== 'ready' && av !== 'disabled' && statusWord/, '已展示错误徽标时不再在下方重复渲染同一句 statusWord')
})
