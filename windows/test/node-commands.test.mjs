// Windows / Linux node command + service tests (no real UI / no external network).
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { ClipboardModule, ComputerUseModule, NodeCommandError, NodeService, advertisedCommands, nodePermissions, probeComputerSupport, toSendKeys } from '../dist/node/index.js'

function png(width = 640, height = 480) {
  const buf = Buffer.alloc(33)
  Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]).copy(buf, 0)
  buf.writeUInt32BE(13, 8)
  buf.write('IHDR', 12, 'ascii')
  buf.writeUInt32BE(width, 16)
  buf.writeUInt32BE(height, 20)
  return buf
}

test('ClipboardModule maps get/set to injected Electron clipboard shape and validates arguments', async () => {
  let text = 'initial'
  const mod = new ClipboardModule({ readText: () => text, writeText: (v) => { text = v } })
  assert.deepEqual(mod.specs().map((s) => s.name), ['clipboard.get', 'clipboard.set'])
  assert.deepEqual(mod.advertised(), ['clipboard.get', 'clipboard.set'])
  assert.equal(mod.permissions().clipboard_read, 'granted')
  assert.equal(mod.permissions().clipboard_write, 'granted')
  const ctx = { signal: new AbortController().signal, timeoutMs: 10000 }
  assert.deepEqual(await mod.run('clipboard.get', {}, ctx), { text: 'initial' })
  assert.deepEqual(await mod.run('clipboard.set', { text: '你好，剪贴板' }, ctx), { ok: true })
  assert.equal(text, '你好，剪贴板')
  assert.deepEqual(await mod.run('clipboard.get', {}, ctx), { text: '你好，剪贴板' })
  await assert.rejects(mod.run('clipboard.set', {}, ctx), (e) => e instanceof NodeCommandError && e.code === 'bad_request')
  await assert.rejects(mod.run('clipboard.nope', {}, ctx), (e) => e instanceof NodeCommandError && e.code === 'no_command')
})

test('ClipboardModule falls back to an in-process clipboard when Electron is unavailable', async () => {
  const mod = new ClipboardModule()
  const ctx = { signal: new AbortController().signal, timeoutMs: 10000 }
  await mod.run('clipboard.set', { text: 'fallback' }, ctx)
  assert.deepEqual(await mod.run('clipboard.get', {}, ctx), { text: 'fallback' })
})

test('Linux Wayland / headless sessions are probed as unsupported instead of advertising fake success', async () => {
  const wayland = probeComputerSupport('linux', { env: { XDG_SESSION_TYPE: 'wayland', WAYLAND_DISPLAY: 'wayland-0' }, which: () => '/usr/bin/xdotool' })
  assert.equal(wayland.supported, false)
  assert.equal(wayland.code, 'unsupported')
  assert.match(wayland.message, /Wayland/i)
  const headless = probeComputerSupport('linux', { env: {}, which: () => '/usr/bin/xdotool' })
  assert.equal(headless.supported, false)
  assert.match(headless.message, /DISPLAY|X11/i)
  assert.deepEqual(advertisedCommands('linux', { env: {}, which: () => undefined }), ['clipboard.get', 'clipboard.set'])
  assert.equal(nodePermissions('linux', { env: {} }).computer_control, 'denied')

  const mod = new ComputerUseModule({ platform: 'linux', env: { XDG_SESSION_TYPE: 'wayland', WAYLAND_DISPLAY: 'wayland-0' }, which: () => undefined })
  assert.deepEqual(mod.advertised(), [])
  assert.equal(mod.permissions().computer_control, 'denied')
  assert.equal(mod.specs().length, 11)
  await assert.rejects(mod.run('computer.click', { x: 1, y: 2 }, { signal: new AbortController().signal, timeoutMs: 5000 }),
    (e) => e instanceof NodeCommandError && e.code === 'unsupported' && /Wayland/i.test(e.message))
})

test('Linux X11 ComputerUseModule drives xdotool/wmctrl/import with honest unsupported for read_screen', async () => {
  const calls = []
  const env = { DISPLAY: ':0', XDG_SESSION_TYPE: 'x11' }
  const which = (name) => ['/usr/bin/xdotool', '/usr/bin/wmctrl', '/usr/bin/import'].includes(`/usr/bin/${name}`) ? `/usr/bin/${name}` : undefined
  const run = async (cmd, args, opts) => {
    calls.push({ cmd, args, opts })
    if (cmd.endsWith('/import')) writeFileSync(args[args.length - 1], png(800, 600))
    if (cmd.endsWith('/wmctrl')) return { code: 0, stdout: '0x01 1 app Proc  My Window\n', stderr: '' }
    return { code: 0, stdout: '', stderr: '' }
  }
  const support = probeComputerSupport('linux', { env, which })
  assert.equal(support.supported, true)
  assert.equal(support.screenshotTool, 'import')
  const advertised = advertisedCommands('linux', { env, which })
  assert.ok(advertised.includes('computer.screenshot'))
  assert.ok(advertised.includes('computer.click'))
  assert.ok(advertised.includes('computer.window.list'))
  assert.equal(advertised.includes('computer.read_screen'), false)
  const mod = new ComputerUseModule({ platform: 'linux', env, which, run })
  const ctx = { signal: new AbortController().signal, timeoutMs: 5000 }
  assert.deepEqual(await mod.run('computer.click', { x: 10, y: 20, button: 'right' }, ctx), { ok: true })
  assert.ok(calls.at(-1).args.includes('mousemove'))
  assert.equal(calls.at(-1).cmd, '/usr/bin/xdotool')
  assert.deepEqual(calls.at(-1).args, ['mousemove', '--sync', '10', '20', 'click', '3'])
  calls.length = 0
  await mod.run('computer.type', { text: '你好世界' }, ctx)
  assert.deepEqual(calls.at(-1).args, ['type', '--delay', '12', '--', '你好世界'])
  calls.length = 0
  await mod.run('computer.window.list', {}, ctx)
  assert.equal(calls.at(-1).cmd, '/usr/bin/wmctrl')
  const shot = await mod.run('computer.screenshot', {}, ctx)
  assert.equal(shot.width, 800)
  assert.equal(shot.height, 600)
  assert.equal(Buffer.from(shot.png_base64, 'base64').subarray(0, 4).toString('hex'), '89504e47')
  await assert.rejects(mod.run('computer.read_screen', {}, ctx), (e) => e instanceof NodeCommandError && e.code === 'unsupported')
  await assert.rejects(mod.run('computer.click', { x: 1 }, ctx), (e) => e instanceof NodeCommandError && e.code === 'bad_request')
  // window.list app comes from /proc/<pid>/comm (numeric pid), not the host column
  const listRun = async (cmd, args) => {
    calls.push({ cmd, args })
    if (cmd.endsWith('/wmctrl')) return { code: 0, stdout: `0x01 1 ${process.pid} host My Window\n`, stderr: '' }
    return { code: 0, stdout: '', stderr: '' }
  }
  const listMod = new ComputerUseModule({ platform: 'linux', env, which, run: listRun })
  const listed = await listMod.run('computer.window.list', {}, ctx)
  assert.equal(listed.windows[0].title, 'My Window')
  assert.notEqual(listed.windows[0].app, 'Proc')
  // grim is Wayland-only and must not be advertised as an X11 screenshot tool
  const grimOnly = probeComputerSupport('linux', { env, which: (name) => (name === 'grim' ? '/usr/bin/grim' : undefined) })
  assert.equal(grimOnly.supported, false)
})

test('Windows ComputerUseModule uses PowerShell/Win32 paths and supports Unicode text + screenshot rectangle', async () => {
  const calls = []
  const env = { SystemRoot: 'C:\\Windows' }
  const which = (name) => (name === 'powershell.exe' ? 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe' : undefined)
  const run = async (cmd, args) => {
    calls.push({ cmd, args })
    if (args.at(-1)?.includes('png_base64')) {
      return { code: 0, stdout: JSON.stringify({ png_base64: png(320, 200).toString('base64'), width: 320, height: 200 }), stderr: '' }
    }
    return { code: 0, stdout: '', stderr: '' }
  }
  const mod = new ComputerUseModule({ platform: 'windows', env, which, run })
  assert.equal(mod.advertised().length, 11)
  assert.equal(mod.permissions().computer_control, 'granted')
  const ctx = { signal: new AbortController().signal, timeoutMs: 5000 }
  await mod.run('computer.click', { x: 10, y: 20, double: true }, ctx)
  assert.match(calls.at(-1).cmd, /powershell\.exe$/)
  assert.match(calls.at(-1).args.at(-1), /SetCursorPos\(10, 20\)/)
  await mod.run('computer.type', { text: '你好 Windows' }, ctx)
  const script = calls.at(-1).args.at(-1)
  assert.match(script, /FromBase64String/)
  assert.ok(script.includes(Buffer.from('你好 Windows', 'utf8').toString('base64')))
  assert.match(script, /MOUSEINPUT/)
  assert.match(script, /HARDWAREINPUT/)
  assert.match(script, /Marshal\.SizeOf\(typeof\(INPUT\)\)/)
  assert.match(script, /if \(sent != 1\)/)
  await mod.run('computer.key', { keys: 'cmd+c' }, ctx)
  assert.match(calls.at(-1).args.at(-1), /SendWait\('\^c'\)/)
  assert.equal(toSendKeys('ctrl+shift+t'), '^+t')
  assert.equal(toSendKeys('return'), '{ENTER}')
  assert.equal(toSendKeys('alt+tab'), '%{TAB}')
  const shot = await mod.run('computer.screenshot', { x: 1, y: 2, width: 30, height: 40 }, ctx)
  assert.equal(shot.width, 320)
  assert.equal(shot.height, 200)
  assert.match(calls.at(-1).args.at(-1), /CopyFromScreen/)
  assert.match(calls.at(-1).args.at(-1), /\$x = 1; \$y = 2; \$w = 30; \$h = 40/)
  // read_screen / find_element include center coordinates + read_screen can attach a screenshot
  let screenshotCalls = 0
  const runWithUia = async (cmd, args) => {
    calls.push({ cmd, args })
    const scriptText = args.at(-1) || ''
    if (scriptText.includes('CopyFromScreen')) {
      screenshotCalls++
      return { code: 0, stdout: JSON.stringify({ png_base64: png(320, 200).toString('base64'), width: 320, height: 200 }), stderr: '' }
    }
    if (scriptText.includes('UIAutomationClient')) {
      return { code: 0, stdout: JSON.stringify({ elements: [{ role: 'ControlType.Button', text: '发送', id: 'send', x: 42, y: 84, width: 10, height: 10 }] }), stderr: '' }
    }
    return { code: 0, stdout: '', stderr: '' }
  }
  const uia = new ComputerUseModule({ platform: 'windows', env, which, run: runWithUia })
  const found = await uia.run('computer.find_element', { text: '发送' }, ctx)
  assert.equal(found.elements[0].x, 42)
  assert.equal(found.elements[0].y, 84)
  const screen = await uia.run('computer.read_screen', {}, ctx)
  assert.equal(screen.elements[0].x, 42)
  assert.ok(screen.screenshot && screen.screenshot.png_base64)
  assert.equal(screenshotCalls, 1)
  const noShot = await uia.run('computer.read_screen', { screenshot: false }, ctx)
  assert.equal(noShot.screenshot, undefined)
  assert.equal(screenshotCalls, 1)
})

test('NodeService registers commands/permissions, invokes commands and exposes node.projects*', async () => {
  const calls = []
  let handlers = null
  const transport = {
    async rpc(id, method, params) { calls.push({ id, method, params }); return {} },
    setInvokeHandlers(h) { handlers = h },
  }
  const modules = [new ClipboardModule({ readText: () => 'clip', writeText: () => {} })]
  const svc = new NodeService({
    transport,
    platform: 'linux',
    nodeId: 'linux-1',
    displayName: 'Box',
    userData: '/tmp/familiar-node-test-unsupported',
    localCore: { layout: { home: '/tmp/familiar-node-test-home', runtime: '/tmp/rt', platform: 'linux' }, url: 'http://127.0.0.1:18820', bundled: false, installed: false },
    env: {},
    probe: { env: {}, which: () => undefined },
    modules,
  })
  assert.deepEqual(svc.commandNames(), ['clipboard.get', 'clipboard.set'])
  assert.equal(svc.permissions().clipboard_read, 'granted')
  await svc.start()
  const reg = calls.find((c) => c.method === 'node.register')
  assert.ok(reg)
  assert.equal(reg.params.node_id, 'linux-1')
  assert.equal(reg.params.platform, 'linux')
  assert.deepEqual(reg.params.commands.map((c) => c.name), ['clipboard.get', 'clipboard.set'])
  assert.equal(reg.params.permissions.clipboard_get, undefined)
  assert.equal(reg.params.permissions.clipboard_read, 'granted')

  assert.deepEqual(await svc.invoke('clipboard.get', {}, new AbortController().signal), { text: 'clip' })
  await assert.rejects(svc.invoke('computer.click', { x: 1, y: 2 }, new AbortController().signal), (e) => e instanceof NodeCommandError && e.code === 'unsupported')
  await assert.rejects(svc.invoke('unknown.command', {}, new AbortController().signal), (e) => e instanceof NodeCommandError && e.code === 'no_command')
  assert.ok(handlers)
  const okReply = await handlers.onInvoke({ id: 'inv1', command: 'clipboard.get', params: {} })
  assert.deepEqual(okReply, { ok: true, result: { text: 'clip' } })
  const errReply = await handlers.onInvoke({ id: 'inv2', command: 'computer.click', params: { x: 1, y: 2 } })
  assert.equal(errReply.ok, false)
  assert.equal(errReply.error.code, 'unsupported')
  await svc.stop()
})
