// Local model / engine facts for the Windows / Linux desktop node.
// Wave 5 deliberately does not add a remote inference RPC: the Worker runs alongside the bundled local Core, whose
// engines.py / engine_win.py own discovery, plan and execution. This module only resolves local facts + the environment
// handed to the worker runtime (PAM_HOME, PYTHONPATH, local Core URL, configured style engine hints).
import { existsSync, readFileSync } from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { coreEnv, defaultHome, paths } from '../local-core'
import type { CoreLayout } from '../local-core'
import { nodePlatform, NodePlatform } from './policy'

export interface LocalCoreLike {
  layout?: CoreLayout
  url?: string
  port?: number
  bundled?: boolean
  installed?: boolean
  runtimeEnv?: () => Record<string, string>
  pythonExecutable?: () => string
  baseEnv?: Record<string, string | undefined>
}

export interface LocalModelFacts {
  platform: NodePlatform
  home: string
  runtime: string
  configPath: string
  modelEnvPath: string
  workspace: string
  coreUrl: string
  python?: string
  bundled: boolean
  installed: boolean
  engine?: {
    family?: string
    model?: string
    baseUrl?: string
    service?: string
  }
  env: Record<string, string>
}

export interface LocalModelOptions {
  platform?: string
  env?: Record<string, string | undefined>
  localCore?: LocalCoreLike
  layout?: CoreLayout
  home?: string
  runtime?: string
  nodeId?: string
  coreUrl?: string
}

function parseSimpleToml(text: string): Record<string, string> {
  const out: Record<string, string> = {}
  let section = ''
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim()
    if (!line || line.startsWith('#')) continue
    const sec = /^\[([^\]]+)\]$/.exec(line)
    if (sec) { section = sec[1].trim(); continue }
    const eq = line.indexOf('=')
    if (eq < 0) continue
    const key = line.slice(0, eq).trim()
    let val = line.slice(eq + 1).trim().replace(/\s+#.*$/, '')
    if (val.startsWith('"') && val.endsWith('"')) val = val.slice(1, -1)
    else if (val.startsWith("'") && val.endsWith("'")) val = val.slice(1, -1)
    out[section ? `${section}.${key}` : key] = val
  }
  return out
}

function parseEnvFile(text: string): Record<string, string> {
  const out: Record<string, string> = {}
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim()
    if (!line || line.startsWith('#')) continue
    const eq = line.indexOf('=')
    if (eq <= 0) continue
    const key = line.slice(0, eq).trim()
    let val = line.slice(eq + 1).trim()
    if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) val = val.slice(1, -1)
    out[key] = val
  }
  return out
}

function readText(p: string): string {
  try { return readFileSync(p, 'utf8') } catch { return '' }
}

function layoutFromOptions(o: LocalModelOptions): CoreLayout | undefined {
  if (o.layout) return o.layout
  if (o.localCore?.layout) return o.localCore.layout
  return undefined
}

export function localModelEnv(o: LocalModelOptions = {}): Record<string, string> {
  const baseEnv = o.env ?? process.env
  const layout = layoutFromOptions(o)
  if (o.localCore?.runtimeEnv) {
    const runtime = o.localCore.runtimeEnv()
    return { ...runtime }
  }
  if (layout) return coreEnv(layout, baseEnv) as Record<string, string>
  const platform = nodePlatform(o.platform ?? process.platform)
  const home = o.home ?? process.env.PAM_HOME ?? defaultHome(os.homedir(), platform === 'linux' ? 'linux' : 'win32')
  const runtime = o.runtime ?? process.env.PAM_RUNTIME_DIR ?? ''
  const env: Record<string, string> = {}
  for (const [k, v] of Object.entries(baseEnv)) if (v !== undefined) env[k] = v
  env.PAM_HOME = home
  env.PAM_NODE_ID = o.nodeId ?? (platform === 'linux' ? 'linux-solo' : 'win-solo')
  env.PAM_STANDALONE = '1'
  if (runtime) {
    const sep = process.platform === 'win32' ? ';' : ':'
    env.PAM_RUNTIME_DIR = runtime
    env.PYTHONPATH = [path.join(runtime, 'core', 'src'), path.join(runtime, 'diary', 'src')].join(sep)
  }
  env.PYTHONUTF8 = '1'
  return env
}

/** Resolve local engine / model facts from the bundled local Core layout (no network calls). */
export function resolveLocalModelFacts(o: LocalModelOptions = {}): LocalModelFacts {
  const platform = nodePlatform(o.platform ?? process.platform)
  const layout = layoutFromOptions(o)
  const env = localModelEnv({ ...o, platform, layout, env: o.env ?? process.env })
  const home = layout?.home ?? o.home ?? env.PAM_HOME ?? defaultHome(os.homedir(), platform === 'linux' ? 'linux' : 'win32')
  const runtime = layout?.runtime ?? o.runtime ?? env.PAM_RUNTIME_DIR ?? ''
  const configPath = layout ? paths(layout).config : path.join(home, 'config.toml')
  const modelEnvPath = path.join(home, 'familiar.env')
  const workspace = path.join(home, 'workspace')
  const coreUrl = o.coreUrl ?? o.localCore?.url ?? (
    layout
      ? `http://127.0.0.1:${o.localCore?.port ?? env.PAM_PORT ?? (platform === 'linux' ? 18820 : 18820)}`
      : `http://127.0.0.1:${env.PAM_PORT ?? 18820}`
  )
  const config = parseSimpleToml(readText(configPath))
  const familiar = parseEnvFile(readText(modelEnvPath))
  const engine: LocalModelFacts['engine'] = {}
  const family = config['engines.family'] ?? config['engine.family'] ?? familiar.PAM_ENGINE_FAMILY ?? ''
  const model = config['engines.model'] ?? config['engine.model'] ?? familiar.PAM_ENGINE_MODEL ?? familiar.PAM_LOCAL_MODEL ?? ''
  const baseUrl = config['engines.base_url'] ?? familiar.PAM_ENGINE_BASE_URL ?? familiar.PAM_LOCAL_MODEL_URL ?? ''
  const service = config['engines.service'] ?? familiar.PAM_ENGINE_SERVICE ?? ''
  if (family) engine.family = family
  if (model) engine.model = model
  if (baseUrl) engine.baseUrl = baseUrl
  if (service) engine.service = service

  let python: string | undefined
  if (o.localCore?.pythonExecutable) {
    try { python = o.localCore.pythonExecutable() || undefined } catch { python = undefined }
  }
  if (!python && layout) {
    const candidates = [
      path.join(env.PAM_RUNTIME_DIR ?? runtime, 'envs'),
    ]
    void candidates
  }

  return {
    platform,
    home,
    runtime,
    configPath,
    modelEnvPath,
    workspace,
    coreUrl,
    ...(python ? { python } : {}),
    bundled: o.localCore?.bundled ?? (runtime ? existsSync(path.join(runtime, 'core', 'uv.lock')) : false),
    installed: o.localCore?.installed ?? existsSync(configPath),
    ...(Object.keys(engine).length ? { engine } : {}),
    env,
  }
}

export const localModelFacts = resolveLocalModelFacts
export const detectLocalModelFacts = resolveLocalModelFacts
export const localEngineEnv = localModelEnv

/** Worker environment: local model env + worker-specific identity variables. */
export function workerRuntimeEnv(o: LocalModelOptions = {}): Record<string, string> {
  const env = localModelEnv(o)
  const facts = resolveLocalModelFacts(o)
  return {
    ...env,
    PAM_LOCAL_CORE_URL: facts.coreUrl,
    PAM_LOCAL_CORE_HOME: facts.home,
    ...(o.nodeId ? { PAM_WORKER_NODE_ID: o.nodeId } : {}),
  }
}
