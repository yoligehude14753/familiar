// Local project directory mappings for the DSH Worker (node.projects.*).
// A mapping is only accepted when <root>/.familiar/project.json carries the matching project_id; roots never leave the node.
import { existsSync, mkdirSync, readFileSync, realpathSync, statSync } from 'node:fs'
import * as os from 'node:os'
import * as path from 'node:path'
import { readPrivateJson, writePrivateJson } from '../private-json'
import { optionalElectron } from '../transport/contract'

export interface ProjectMapping {
  project_id: string
  name: string
  path: string
  added_at?: number
}

export interface ProjectMetadata {
  project_id?: unknown
  name?: unknown
}

export interface ProjectMappingOptions {
  userData?: string
  file?: string
  chooseDirectory?: () => Promise<string | null> | string | null
  home?: string
  realpath?: (p: string) => string
}

const PROJECT_ID_RE = /^prj_[A-Za-z0-9_-]{1,64}$/

function expandHome(p: string, home: string): string {
  if (p === '~') return home
  if (p.startsWith('~/') || p.startsWith('~\\')) return path.join(home, p.slice(2))
  return p
}

function isAbsolutePath(p: string): boolean {
  return path.isAbsolute(p) || /^[A-Za-z]:[\\/]/.test(p) || /^\\\\[^\\/]+[\\/][^\\/]+/.test(p)
}

function readMetadata(root: string): ProjectMetadata | null {
  try {
    const text = readFileSync(path.join(root, '.familiar', 'project.json'), 'utf8')
    const parsed = JSON.parse(text) as unknown
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed as ProjectMetadata : null
  } catch {
    return null
  }
}

export class ProjectMappings {
  private readonly file: string
  private readonly opts: ProjectMappingOptions
  private items: ProjectMapping[] = []

  constructor(opts: ProjectMappingOptions | string = {}) {
    this.opts = typeof opts === 'string' ? { userData: opts } : (opts || {})
    this.file = this.opts.file ?? path.join(this.opts.userData ?? os.tmpdir(), 'project-mappings.json')
    this.load()
  }

  private load(): void {
    try {
      const raw = readPrivateJson(this.file, (v) => v, false)
      const rows = Array.isArray(raw) ? raw : (raw && typeof raw === 'object' && Array.isArray((raw as { projects?: unknown }).projects) ? (raw as { projects: unknown[] }).projects : [])
      this.items = rows.filter((r): r is ProjectMapping => !!r && typeof r === 'object'
        && typeof (r as ProjectMapping).project_id === 'string'
        && typeof (r as ProjectMapping).name === 'string'
        && typeof (r as ProjectMapping).path === 'string')
    } catch {
      this.items = []
    }
  }

  private save(): void {
    try {
      mkdirSync(path.dirname(this.file), { recursive: true })
      writePrivateJson(this.file, { v: 1, projects: this.items }, false)
    } catch (e) {
      throw new Error(`failed to save project mappings: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  list(): ProjectMapping[] {
    return this.items.map((p) => ({ ...p }))
  }

  roots(): Record<string, string> {
    const out: Record<string, string> = {}
    for (const p of this.items) out[p.project_id] = p.path
    return out
  }

  get(projectId: string): ProjectMapping | null {
    const hit = this.items.find((p) => p.project_id === projectId)
    return hit ? { ...hit } : null
  }

  private resolveRoot(root: string): string | null {
    const real = this.opts.realpath ?? ((p: string) => realpathSync(p))
    try {
      if (!isAbsolutePath(root)) return null
      const normalized = real(root)
      if (!statSync(normalized).isDirectory()) return null
      return normalized
    } catch {
      return null
    }
  }

  async choosePath(): Promise<string | null> {
    if (this.opts.chooseDirectory) return await this.opts.chooseDirectory()
    try {
      const electron = optionalElectron() as { dialog?: { showOpenDialog?: (...args: any[]) => Promise<{ canceled?: boolean; filePaths?: string[] }> }; BrowserWindow?: any } | undefined
      if (electron?.dialog?.showOpenDialog) {
        const owner = electron.BrowserWindow?.getFocusedWindow?.() ?? undefined
        const result = owner
          ? await electron.dialog.showOpenDialog(owner, { properties: ['openDirectory'] })
          : await electron.dialog.showOpenDialog({ properties: ['openDirectory'] })
        if (!result || result.canceled || !result.filePaths?.length) return null
        return result.filePaths[0]
      }
    } catch { /* plain Node */ }
    return null
  }

  async add(inputPath?: string): Promise<ProjectMapping | null> {
    let rawPath = inputPath
    if (!rawPath) {
      rawPath = await this.choosePath() ?? undefined
      if (!rawPath) return null
    }
    if (typeof rawPath !== 'string' || !rawPath.trim()) throw new Error('invalid_project')
    let expanded = expandHome(rawPath.trim(), this.opts.home ?? os.homedir())
    if (!isAbsolutePath(expanded)) {
      // Windows drive paths are accepted even when tests run on POSIX; on Windows path.resolve handles them.
      throw new Error('invalid_project')
    }
    if (process.platform !== 'win32' && /^[A-Za-z]:[\\/]/.test(expanded)) {
      // Leave as-is; resolveRoot will fail if the path does not exist on this host.
    } else {
      expanded = path.resolve(expanded)
    }
    const root = this.resolveRoot(expanded)
    if (!root) throw new Error('invalid_project')
    const meta = readMetadata(root)
    const projectId = meta && typeof meta.project_id === 'string' ? meta.project_id : ''
    if (!PROJECT_ID_RE.test(projectId)) throw new Error('invalid_project')
    const name = typeof meta?.name === 'string' && meta.name.trim() ? meta.name.trim() : path.basename(root)
    const existing = this.items.find((p) => p.project_id === projectId)
    if (existing && existing.path === root) return { ...existing }
    if (existing) existing.path = root
    else this.items.push({ project_id: projectId, name, path: root, added_at: Date.now() })
    if (existing) existing.name = name
    this.save()
    return { ...this.items.find((p) => p.project_id === projectId)! }
  }

  remove(projectId: string): boolean {
    const before = this.items.length
    this.items = this.items.filter((p) => p.project_id !== projectId)
    if (this.items.length === before) return false
    this.save()
    return true
  }

  /** Validate a root path still matches its .familiar/project.json (used before spawning work). */
  verify(projectId: string, root: string): boolean {
    try {
      const real = this.opts.realpath ?? ((p: string) => realpathSync(p))
      const normalized = real(root)
      if (!existsSync(normalized)) return false
      const meta = readMetadata(normalized)
      return !!meta && meta.project_id === projectId
    } catch {
      return false
    }
  }
}

export function isProjectId(value: unknown): value is string {
  return typeof value === 'string' && PROJECT_ID_RE.test(value)
}
