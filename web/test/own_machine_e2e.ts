// 干什么：own_machine_e2e.sh 的客户端一侧——用真的 web 代码（lib/ownMachine + CoreClient + NoiseSocket）走 join → wait → adopt → 经中继连上。
// 怎么跑：由 web/test/own_machine_e2e.sh 打包后调用；参数 <relay> <code 输出文件> <core http>（登录用，见脚本头说明）。
// 需要：node ≥ 22（全局 WebSocket / fetch）。
import './env-stub'
import { writeFileSync } from 'node:fs'
import { customEntry, saveCustomEntry } from '../src/lib/bridge'
import { CoreClient } from '../src/lib/client'
import { adopt, installCommand, join, waitReady } from '../src/lib/ownMachine'

const [relay, codeFile, coreHttp] = process.argv.slice(2)
const t0 = Date.now()
const log = (s: string) => console.log(`[${((Date.now() - t0) / 1000).toFixed(1)}s] ${s}`)

const j = await join(relay)
log(`join → ${j.code}（${j.expires_in} s 有效）；安装命令：${installCommand(j.code)}`)
writeFileSync(codeFile, j.code)
const w = await waitReady(j.code, Date.now() + 120_000, relay)
if (w.status !== 'ready') throw new Error('wait ' + w.status)
log(`wait → ready host_id=${w.host_id} pubkey=${w.pubkey ? '有' : '无'}`)
const e = await adopt(w.host_id, w.pubkey, relay)
log(`adopt → 自选入口 ${customEntry()?.url}`)

// 登录：经中继没有 HTTP 登录（待定，见脚本头），这里在本机直接拿令牌；base 故意给一个连不上的出厂入口，验证自选入口排在前面
for (let i = 0; i < 120; i++) { try { if ((await fetch(coreHttp + '/v1/health')).ok) break } catch { /* Core 还在起 */ } await new Promise((res) => setTimeout(res, 500)) }
const r = await (await fetch(coreHttp + '/v1/auth/login', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ node_id: 'own-machine-e2e', platform: 'web' }) })).json()
const c = new CoreClient({ ...r, roster: [], base: 'http://127.0.0.1:9', node_id: 'own-machine-e2e', saved_at: Date.now() })
const opened: string[] = []
const WS = (globalThis as any).WebSocket
;(globalThis as any).WebSocket = class extends WS { constructor(u: string) { super(u); opened.push(u) } }
c.start()
const until = Date.now() + 20_000
while (!c.info.coreId && Date.now() < until) await new Promise((res) => setTimeout(res, 50))
if (!c.info.coreId) throw new Error(`没连上：${c.info.state} ${opened.join(',')}`)
log(`切换 → 首个连接 ${opened[0]}，hello_ok core_id=${c.info.coreId}`)
if (!opened[0].startsWith(relay.replace(/^http/, 'ws') + '/h/' + w.host_id)) throw new Error('第一条连接不是自选入口')
const s = await c.request('core.status')
log(`经中继 core.status ok role=${s.role} relay_ok=${s.relay_ok}`)
c.stop()
await saveCustomEntry(null)
console.log('OWN_MACHINE_E2E_OK')
process.exit(0)
