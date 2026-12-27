// 在真实 Chromium 中用产品 CoreClient 连临时 Core，上传 PNG 和文件，断线重连后按字节读回。
// 由同目录 shell_transport.py 编译到独立页面并调用，直连和中继使用隔离浏览器上下文。
// 依赖仓库 Web 模块和浏览器原生 WebSocket、File、Canvas。
import { CoreClient } from '../../web/src/lib/client'
import { joinWithLink } from '../../web/src/lib/join'
import { uploadResumable } from '../../web/src/lib/resumable'
import type { StoredSession } from '../../web/src/lib/bridge'

async function runTransport({base, session, link, extra, switchTo}: {base: string, extra: boolean, session?: StoredSession, link?: string, switchTo?: string}) {
  const sockets: WebSocket[] = []
  const closes: number[] = []
  let activeBase = base
  const fetch = window.fetch.bind(window)
  window.fetch = (input, init) => {
    const url = input instanceof Request ? input.url : String(input)
    if (!url.startsWith(activeBase + '/')) return Promise.reject(new TypeError('该线路已断开'))
    return fetch(input, init)
  }
  window.WebSocket = class extends WebSocket {
    constructor(url: string | URL, protocols?: string | string[]) {
      if (String(url) !== activeBase.replace(/^http/, 'ws') + '/v1/noise') throw new Error('不允许从其他入口建立连接')
      super(url, protocols)
      sockets.push(this)
      this.addEventListener('close', e => closes.push(e.code))
    }
  }
  const auth = link ? await joinWithLink(link) : session!
  if (auth.base !== base) throw new Error('绑定到了意外地址')
  const client = new CoreClient(auth)
  const rpc = (method: string) => client.request(method).catch(e => {
    throw new Error(`${method}: ${e.code ?? e.message}`)
  })
  let connections = 0
  client.on(frame => { if (frame.event === '_connected') connections++ })
  const ready = async () => {
    const deadline = Date.now() + 15_000
    while (!['connected', 'local'].includes(client.info.state) || sockets.at(-1)?.readyState !== WebSocket.OPEN) {
      if (Date.now() > deadline) throw new Error(`连接超时 ${client.info.state} ${client.info.error ?? ''} ${sockets.length} ${closes.join(',')}`)
      await new Promise(resolve => setTimeout(resolve, 50))
    }
    if (client.viaRelay() !== (!!link || activeBase !== base) || client.info.coreId !== 'shell-e2e') throw new Error('实际走的线路或主机不对')
    await rpc('core.status')
  }
  client.start()
  await ready()
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = 8
  canvas.getContext('2d')!.fillRect(1, 1, 5, 5)
  const png = await new Promise<Blob>(resolve => canvas.toBlob(b => resolve(b!), 'image/png'))
  const files = [new File([png], '测试.png', {type: 'image/png'}), new File(['文件\n'.repeat(32000)], '测试.txt', {type: 'text/plain'})]
  const uploaded: {file: File, id: string}[] = []
  for (const file of files) {
    const r = await uploadResumable(client, file)
    if (!r.ok) throw new Error(`上传 ${file.name} 失败 ${r.err}`)
    uploaded.push({file, id: r.att.file_id})
  }
  const before = sockets.length, start = Date.now()
  if (switchTo) activeBase = switchTo
  sockets.at(-1)!.close(4000, 'e2e reconnect')
  await ready()
  if (sockets.length <= before || connections < 2) throw new Error('未完成重新握手')
  const reconnectMs = Date.now() - start
  if (switchTo) {
    // 验证切换后新上传也走当前中继，避免只修读路径。
    const r = await uploadResumable(client, files[0])
    if (!r.ok) throw new Error('直连切中继后新上传失败')
    uploaded.push({file: files[0], id: r.att.file_id})
  }
  for (const {file, id} of uploaded) {
    const r = await client.httpFetchAuth('/v1/files/' + encodeURIComponent(id)).catch(e => {
      throw new Error(`读取 ${file.name} 失败，WS=${client.viaRelay() ? '中继' : '直连'}，HTTP=${client.usesRelayHttp() ? '中继' : '直连'}，${e.message}`)
    })
    if (!r.ok) throw new Error(`读回 ${file.name} 返回 ${r.status}`)
    const got = new Uint8Array(await r.arrayBuffer()), expected = new Uint8Array(await file.arrayBuffer())
    if (got.length !== expected.length || got.some((b, i) => b !== expected[i])) throw new Error(`${file.name} 内容不一致`)
    if (file.type === 'image/png') (await createImageBitmap(new Blob([got]))).close()
  }
  const pair = async () => (await rpc('devices.pairing.create') as {link: string}).link
  const invitations = link || switchTo ? {} : {link: await pair(), ...(extra ? {extraLink: await pair()} : {})}
  // 附件验收使用已完成引导的临时账户，否则引导会在选择文件时自动跳到数据源页。
  if (extra && !link && !switchTo) {
    const state = await rpc('onboarding.complete')
    if (state.completed !== true) throw new Error('测试账号未完成引导')
  }
  if (!link && !switchTo) await rpc('relay.enable')
  client.stop()
  return {bytes: uploaded.map(({file}) => file.size), reconnectMs, sockets: sockets.length, ...invitations}
}
Object.assign(window, {runTransport})
