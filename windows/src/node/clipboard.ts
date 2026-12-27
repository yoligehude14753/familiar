// Clipboard node commands: Electron clipboard.readText/writeText (injectable for plain Node tests).
import { NodeCommandContext, NodeCommandError, NodeCommandModule, NodeCommandSpec, NodePermissionState, NODE_COMMAND_SPECS } from './commands'
import { optionalElectron } from '../transport/contract'

export interface ClipboardProvider {
  readText(): string
  writeText(text: string): void
  isAvailable?(): boolean
}

type ClipboardOptions = {
  clipboard?: ClipboardProvider
  provider?: ClipboardProvider
  readText?: () => string
  writeText?: (text: string) => void
}

function electronClipboard(): ClipboardProvider | null {
  try {
    const electron = optionalElectron() as { clipboard?: ClipboardProvider } | undefined
    if (electron?.clipboard && typeof electron.clipboard.readText === 'function' && typeof electron.clipboard.writeText === 'function') {
      return electron.clipboard
    }
  } catch { /* not running inside Electron / unit test without stub */ }
  return null
}

export class ClipboardModule implements NodeCommandModule {
  private readonly provider: ClipboardProvider | null

  constructor(opts: ClipboardOptions | ClipboardProvider = {}) {
    const options = opts as ClipboardOptions
    if (options && typeof (opts as ClipboardProvider).readText === 'function' && typeof (opts as ClipboardProvider).writeText === 'function') {
      this.provider = opts as ClipboardProvider
    } else if (options.clipboard && typeof options.clipboard.readText === 'function') {
      this.provider = options.clipboard
    } else if (options.provider && typeof options.provider.readText === 'function') {
      this.provider = options.provider
    } else if (typeof options.readText === 'function' && typeof options.writeText === 'function') {
      this.provider = { readText: options.readText, writeText: options.writeText }
    } else {
      this.provider = electronClipboard() ?? fallbackClipboard()
    }
  }

  specs(): NodeCommandSpec[] {
    return [NODE_COMMAND_SPECS['clipboard.get'], NODE_COMMAND_SPECS['clipboard.set']]
  }

  advertised(): string[] {
    return this.provider ? ['clipboard.get', 'clipboard.set'] : []
  }

  permissions(): Record<'computer_control' | 'clipboard_read' | 'clipboard_write' | 'system_run' | 'files_read' | 'files_write', NodePermissionState> {
    const state: NodePermissionState = this.provider ? 'granted' : 'denied'
    return {
      computer_control: 'denied',
      clipboard_read: state,
      clipboard_write: state,
      system_run: 'denied',
      files_read: 'denied',
      files_write: 'denied',
    }
  }

  async run(command: string, params: Record<string, unknown>, _ctx: NodeCommandContext): Promise<unknown> {
    if (command !== 'clipboard.get' && command !== 'clipboard.set') {
      throw new NodeCommandError('no_command', `unknown clipboard command ${command}`)
    }
    if (!this.provider) throw new NodeCommandError('unsupported', 'clipboard is not available in this process')
    try {
      if (command === 'clipboard.get') {
        return { text: this.provider.readText() }
      }
      if (typeof params.text !== 'string') throw new NodeCommandError('bad_request', 'clipboard.set requires text')
      this.provider.writeText(params.text)
      return { ok: true }
    } catch (e) {
      if (e instanceof NodeCommandError) throw e
      throw new NodeCommandError('unknown', e instanceof Error ? e.message : String(e))
    }
  }
}

/** Plain Node fallback (unit tests / non-Electron helpers): Electron main always supplies the real clipboard above. */
function fallbackClipboard(): ClipboardProvider {
  let text = ''
  return {
    readText: () => text,
    writeText: (v: string) => { text = String(v ?? '') },
  }
}
