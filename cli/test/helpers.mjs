// 测试公共件：假 HOME、假 PATH（里面的 launchctl / systemctl / reg … 只记录调用）、假服务。一律在临时目录里，不碰真实系统目录，也不会找到真实的系统命令。
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync, existsSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import * as nodePath from 'node:path'
import { randomBytes } from 'node:crypto'
import { makeCtx } from '../lib/ctx.mjs'

export function sandbox(platform = 'linux') {
  const root = mkdtempSync(nodePath.join(tmpdir(), 'familiar-cli-test-'))
  const dirs = ['home', 'bin', 'apps', 'tmp', 'appdata', 'localappdata'].map((d) => { const p = nodePath.join(root, d); mkdirSync(p, { recursive: true }); return p })
  const [home, bin, apps, tmp, appdata, localappdata] = dirs
  const env = {
    HOME: home, USERPROFILE: home, USER: 'tester', PATH: bin, // PATH 里只有假命令：真实的 launchctl / systemctl / reg / security 一个都找不到
    FAMILIAR_SYS_APPS: apps, FAMILIAR_SYS_TMP: tmp, TMP: tmp, TEMP: tmp, TMPDIR: tmp, APPDATA: appdata, LOCALAPPDATA: localappdata,
    LANG: 'zh_CN.UTF-8',
  }
  const calls = nodePath.join(root, 'calls.log')
  writeFileSync(calls, '')
  const sb = {
    root, home, bin, apps, tmp, appdata, localappdata, env, calls, platform,
    /** 假命令：记录「命令 参数」到 calls.log；body 是 bash，默认退出码 1（= 没找到 / 失败） */
    fake(name, body = 'exit 1') {
      const f = nodePath.join(bin, name)
      writeFileSync(f, `#!/bin/bash\necho "${name} $*" >> "${calls}"\n${body}\n`, { mode: 0o755 })
      chmodSync(f, 0o755)
    },
    log() { return readFileSync(calls, 'utf8').split('\n').filter(Boolean) },
    ctx(over = {}) {
      const out = []
      const err = []
      const killed = []
      const { env: _ignored, ...rest } = over
      const c = makeCtx({ platform, home, env: { ...env, ...(over.env ?? {}) }, exeSuffix: '', uid: 501, user: 'tester', lang: 'zh',
        out: (s) => out.push(s), err: (s) => err.push(s), kill: (p, sig) => { if (sig !== 0) killed.push([p, sig]) }, sleep: async () => {},
        fetch: async (url) => { throw new Error('tests do not touch the network: ' + url) }, ...rest })
      c.captured = { out, err, killed }
      return c
    },
    path(...p) { return nodePath.join(home, ...p) },
    write(file, content = 'x', mode) {
      mkdirSync(nodePath.dirname(file), { recursive: true })
      writeFileSync(file, content, mode ? { mode } : undefined)
      return file
    },
  }
  return sb
}

/** 一个装好的 Familiar 数据目录：config.toml、设备密钥、远程连接令牌、数据库、日志 */
export function makeDataDir(sb, dir, { key = true, token = true, config = '[gateway]\nport = 18820\n', coreJson } = {}) {
  sb.write(nodePath.join(dir, 'config.toml'), config)
  sb.write(nodePath.join(dir, 'pam.db'), 'sqlite')
  sb.write(nodePath.join(dir, 'workspace', 'note.md'), 'hi')
  sb.write(nodePath.join(dir, 'logs', 'core.log'), 'log')
  sb.write(nodePath.join(dir, 'browser', 'profile', 'Cookies'), 'c')
  const keyBytes = randomBytes(32)
  if (key) sb.write(nodePath.join(dir, 'keys', 'noise.key'), keyBytes)
  if (token) sb.write(nodePath.join(dir, 'secrets', 'relay.token'), 'a'.repeat(64) + '\n')
  if (coreJson) sb.write(nodePath.join(dir, 'core.json'), JSON.stringify(coreJson))
  return keyBytes
}

/** 本机假服务：handler(req, body) → { status, body }；记录收到的请求 */
export async function fakeServer(handler) {
  const seen = []
  const srv = createServer((req, res) => {
    let b = ''
    req.on('data', (d) => (b += d))
    req.on('end', () => {
      const rec = { method: req.method, url: req.url, headers: req.headers, body: b }
      seen.push(rec)
      const r = handler(rec) ?? { status: 404, body: '' }
      res.writeHead(r.status, r.headers ?? { 'content-type': 'application/json' })
      res.end(r.raw ?? (typeof r.body === 'string' ? r.body : JSON.stringify(r.body ?? {})))
    })
  })
  await new Promise((r) => srv.listen(0, '127.0.0.1', r))
  return { url: `http://127.0.0.1:${srv.address().port}`, port: srv.address().port, seen, close: () => new Promise((r) => srv.close(r)) }
}

export const exists = (p) => existsSync(p)

/** 只放行 127.0.0.1 的请求（测试起的假服务），其它地址一律当没网 */
export const localFetch = (url, init) => {
  if (!/^http:\/\/127\.0\.0\.1[:/]/.test(String(url))) return Promise.reject(new Error('tests only talk to 127.0.0.1: ' + url))
  return globalThis.fetch(url, init)
}
