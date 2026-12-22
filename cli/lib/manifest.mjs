// 读共享清理清单（cli/data/uninstall-manifest.json，源头是 core/src/pam/data/uninstall_manifest.json，sync-data.mjs 同步）并展开变量。
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import * as nodePath from 'node:path'

const DATA = nodePath.join(nodePath.dirname(fileURLToPath(import.meta.url)), '..', 'data')

export function loadManifest(file = nodePath.join(DATA, 'uninstall-manifest.json')) {
  return JSON.parse(readFileSync(file, 'utf8'))
}

export const dataFile = (name) => nodePath.join(DATA, name)

/** ~ 和 ${VAR} 展开；同 core/src/pam/datalife/uninstall_exec.py expand */
export function expand(ctx, s) {
  const e = ctx.env
  let out = String(s)
  if (out === '~' || out.startsWith('~/')) out = ctx.home + out.slice(1)
  const table = {
    HOME: ctx.home,
    XDG_CONFIG_HOME: e.XDG_CONFIG_HOME || nodePath.join(ctx.home, '.config'),
    TMP: e.TMP || e.TEMP || e.TMPDIR || '/tmp',
    SYS_APPS: e.FAMILIAR_SYS_APPS || '/Applications',
    SYS_TMP: e.FAMILIAR_SYS_TMP || '/tmp',
    APPDATA: e.APPDATA || '',
    LOCALAPPDATA: e.LOCALAPPDATA || '',
    USERPROFILE: e.USERPROFILE || '',
  }
  for (const [k, v] of Object.entries(table)) out = out.split('${' + k + '}').join(v)
  return out
}

export const stepsFor = (m, platform) => m.steps.filter((s) => s.platforms.includes(platform))
