// 运行环境的一层包装：平台、家目录、环境变量、调外部命令、HTTP、等待、杀进程都从这里走，测试里整套换成假的（假 HOME、假 PATH、假服务）。
// 生产用 makeCtx()；测试用 makeCtx({ platform, home, env, ... }) 覆盖。
import { spawnSync, spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import * as nodePath from 'node:path'
import { detectLang } from './i18n.mjs'

// 命令一律按 ctx.env.PATH 找（Node 在 POSIX 上可能改用父进程的 PATH，测试里就会摸到真实系统命令）。带路径的原样用。
function resolveCmd(cmd, env) {
  if (/[\\/]/.test(cmd)) return cmd
  const win = process.platform === 'win32'
  const exts = win ? ['', '.exe', '.cmd', '.bat'] : ['']
  for (const d of String(env.PATH ?? env.Path ?? '').split(win ? ';' : ':')) {
    if (!d) continue
    for (const e of exts) { const p = nodePath.join(d, cmd + e); if (existsSync(p)) return p }
  }
  return null
}

export function makeCtx(over = {}) {
  const env = over.env ?? { ...process.env }
  const platform = over.platform ?? process.platform
  const home = over.home ?? (platform === 'win32' ? env.USERPROFILE : env.HOME) ?? process.env.HOME
  const lines = []
  const ctx = {
    platform,
    env,
    home,
    uid: over.uid ?? (typeof process.getuid === 'function' ? process.getuid() : 0),
    user: over.user ?? env.USER ?? env.USERNAME ?? env.LOGNAME ?? '',
    lang: over.lang ?? detectLang(env),
    // 生产在 Windows 上命令要带 .exe；测试里假命令没有后缀
    exeSuffix: over.exeSuffix ?? (process.platform === 'win32' ? '.exe' : ''),
    out: over.out ?? ((s) => process.stdout.write(s + '\n')),
    err: over.err ?? ((s) => process.stderr.write(s + '\n')),
    write: over.write ?? ((s) => process.stdout.write(s)),
    lines,
    dry: !!over.dry,
    fetch: over.fetch ?? globalThis.fetch,
    sleep: over.sleep ?? ((ms) => new Promise((r) => setTimeout(r, ms))),
    kill: over.kill ?? ((pid, sig) => process.kill(pid, sig)),
    isTty: over.isTty ?? (() => !!process.stdin.isTTY),
    prompt: over.prompt ?? defaultPrompt,
    promptHidden: over.promptHidden ?? defaultPromptHidden,
    readLine: over.readLine ?? defaultReadLine,
    cmd(name) { return name + ctx.exeSuffix },
    /** 同步执行外部命令：{ code, stdout, stderr }；找不到命令 code=127。PATH 取 ctx.env.PATH */
    run(cmd, args = [], opts = {}) {
      cmd = resolveCmd(cmd, opts.env ?? env)
      if (!cmd) return { code: 127, stdout: '', stderr: 'command not found' }
      const r = spawnSync(cmd, args, { env: opts.env ?? env, encoding: 'utf8', timeout: opts.timeout ?? 60000, input: opts.input, cwd: opts.cwd, windowsHide: true })
      if (r.error) return { code: r.error.code === 'ENOENT' ? 127 : 126, stdout: '', stderr: String(r.error.message ?? r.error) }
      return { code: r.status ?? (r.signal ? 128 : 1), stdout: r.stdout ?? '', stderr: r.stderr ?? '' }
    },
    /** 流式执行：每行 stdout 回调 onLine（同时原样写到终端）；返回退出码 */
    stream(cmd, args, opts = {}) {
      return new Promise((resolve) => {
        cmd = resolveCmd(cmd, opts.env ?? env)
        if (!cmd) { opts.onLine?.('__spawn_error__ command not found'); return resolve(127) }
        const child = spawn(cmd, args, { env: opts.env ?? env, stdio: ['inherit', 'pipe', 'inherit'], windowsHide: true, cwd: opts.cwd })
        let buf = ''
        child.stdout.on('data', (d) => {
          const s = d.toString()
          if (opts.echo !== false) process.stdout.write(s)
          buf += s
          let i
          while ((i = buf.indexOf('\n')) >= 0) { opts.onLine?.(buf.slice(0, i)); buf = buf.slice(i + 1) }
        })
        child.on('error', (e) => { opts.onLine?.(`__spawn_error__ ${e.message}`); resolve(127) })
        child.on('close', (code) => { if (buf) opts.onLine?.(buf); resolve(code ?? 1) })
      })
    },
    /** 在 PATH 里找命令，找不到再试 hints 里的绝对路径；都没有返回 null */
    which(name, hints = []) {
      const sep = platform === 'win32' ? ';' : ':'
      for (const d of String(env.PATH ?? '').split(sep)) {
        if (!d) continue
        const p = nodePath.join(d, name + ctx.exeSuffix)
        if (existsSync(p)) return p
      }
      return hints.find((h) => existsSync(h)) ?? null
    },
    ...over.extra,
  }
  return ctx
}

async function defaultPrompt(q) {
  const { createInterface } = await import('node:readline')
  const rl = createInterface({ input: process.stdin, output: process.stdout })
  return new Promise((res) => rl.question(q, (a) => { rl.close(); res(a) }))
}

/** 输入口令：终端里不回显 */
async function defaultPromptHidden(q) {
  const { createInterface } = await import('node:readline')
  const { Writable } = await import('node:stream')
  let muted = false
  const sink = new Writable({ write(chunk, enc, cb) { if (!muted) process.stdout.write(chunk, enc); cb() } })
  const rl = createInterface({ input: process.stdin, output: sink, terminal: true })
  return new Promise((res) => {
    process.stdout.write(q)
    muted = true
    rl.question('', (a) => { muted = false; process.stdout.write('\n'); rl.close(); res(a) })
  })
}

/** 一行口令最多读多少个字符（再多就不是口令了；读到这么多就停，不会把一个无限长的管道读爆） */
export const MAX_LINE_CHARS = 1024

/**
 * 从流里读第一行（不含行尾的 \r\n）。读到换行立刻返回；流先结束就返回已读到的内容（没有换行也算）；空输入返回 ''。
 * 最多读 max + 1 个字符：返回值比 max 长就说明输入超长，由调用方拒绝，这里不截断。
 * 不用 readline：它在「读到一行后立刻 close」时，close 事件会在 Node 不同版本里先于 / 晚于 line 触发，结果被覆盖成空串（Node 24 上永远读到空）。
 */
export function readFirstLine(stream, max = MAX_LINE_CHARS) {
  return new Promise((res, rej) => {
    let buf = ''
    let done = false
    const finish = (v) => {
      if (done) return
      done = true
      stream.off('data', onData); stream.off('end', onEnd); stream.off('close', onEnd); stream.off('error', onErr)
      try { stream.pause() } catch { /* 没有 pause 的流不用管 */ }
      res(v)
    }
    const onErr = (e) => { if (!done) { done = true; rej(e) } }
    const onEnd = () => finish(buf.replace(/\r$/, ''))
    const onData = (chunk) => {
      buf += typeof chunk === 'string' ? chunk : chunk.toString('utf8')
      if (buf.charCodeAt(0) === 0xfeff) buf = buf.slice(1) // Windows PowerShell 管道带的 BOM
      const i = buf.indexOf('\n')
      if (i >= 0) return finish(buf.slice(0, i).replace(/\r$/, ''))
      if (buf.length > max) finish(buf)
    }
    if (typeof stream.setEncoding === 'function') stream.setEncoding('utf8') // 多字节字符被切在两个块之间也不会乱
    stream.on('data', onData); stream.on('end', onEnd); stream.on('close', onEnd); stream.on('error', onErr)
    stream.resume?.()
  })
}

/** 从标准输入读一行（--stdin 或没有终端时） */
async function defaultReadLine() {
  return readFirstLine(process.stdin)
}
