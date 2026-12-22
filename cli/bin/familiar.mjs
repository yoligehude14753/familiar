#!/usr/bin/env node
// familiar：npx @yoliyoli/familiar install / npx @yoliyoli/familiar uninstall / npx @yoliyoli/familiar owner set-passphrase / reset-passphrase / recovery-code。参数解析 + 分发，逻辑在 lib/。
import { makeCtx } from '../lib/ctx.mjs'
import { t } from '../lib/i18n.mjs'
import { installCommand } from '../lib/install.mjs'
import { uninstallCommand } from '../lib/uninstall.mjs'
import { ownerCommand } from '../lib/owner.mjs'

export function parseArgs(argv) {
  const o = { cmd: '', fresh: false, noQr: false, yes: false, keepData: false, dry: false, json: false, relayUrl: '', op: '', stdin: false, dataDir: '', passthrough: [], help: false }
  const rest = [...argv]
  while (rest.length) {
    const a = rest.shift()
    if (a === '--') { o.passthrough = rest.splice(0); break }
    else if (a === '--fresh') o.fresh = true
    else if (a === '--no-qr') o.noQr = true
    else if (a === '--yes' || a === '-y') o.yes = true
    else if (a === '--keep-data') o.keepData = true
    else if (a === '--dry-run') o.dry = true
    else if (a === '--json') o.json = true
    else if (a === '--relay-url') o.relayUrl = rest.shift() ?? ''
    else if (a.startsWith('--relay-url=')) o.relayUrl = a.slice('--relay-url='.length)
    else if (a === '--stdin') o.stdin = true
    else if (a === '--data-dir') o.dataDir = rest.shift() ?? ''
    else if (a.startsWith('--data-dir=')) o.dataDir = a.slice('--data-dir='.length)
    else if (a === '-h' || a === '--help') o.help = true
    else if (!o.cmd && !a.startsWith('-')) o.cmd = a
    else if (o.cmd === 'owner' && !o.op && !a.startsWith('-')) o.op = a
    else o.unknown = a
  }
  return o
}

export async function main(argv, ctx = makeCtx()) {
  const major = Number(process.versions.node.split('.')[0])
  if (major < 18) { ctx.err(t(ctx.lang, 'err.node', { v: process.versions.node })); return 2 }
  const o = parseArgs(argv)
  if (o.help || !o.cmd) { ctx.out(t(ctx.lang, 'usage')); return o.help ? 0 : 2 }
  if (o.unknown) { ctx.err(t(ctx.lang, 'err.unknown', { cmd: o.unknown })); ctx.err(t(ctx.lang, 'usage')); return 2 }
  if (o.cmd === 'install') return installCommand(ctx, o)
  if (o.cmd === 'uninstall') return uninstallCommand(ctx, o)
  if (o.cmd === 'owner') return ownerCommand(ctx, o)
  ctx.err(t(ctx.lang, 'err.unknown', { cmd: o.cmd }))
  ctx.err(t(ctx.lang, 'usage'))
  return 2
}

import { fileURLToPath } from 'node:url'
import { realpathSync } from 'node:fs'
const self = process.argv[1] ? realpathSync(process.argv[1]) : ''
if (self === realpathSync(fileURLToPath(import.meta.url))) {
  main(process.argv.slice(2)).then((c) => process.exit(c), (e) => { console.error(e?.stack ?? e); process.exit(1) })
}
