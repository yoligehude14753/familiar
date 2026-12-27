// Shared node command contract for Windows / Linux desktop nodes.
// Commands mirror the macOS NodeCommands names so Core's computer / clipboard tools work unchanged.
export type NodePermissionKey =
  | 'computer_control'
  | 'clipboard_read'
  | 'clipboard_write'
  | 'system_run'
  | 'files_read'
  | 'files_write'

export type NodePermissionState = 'granted' | 'denied'

export interface NodeCommandSpec {
  name: string
  description: string
  params_schema: Record<string, unknown>
  timeout_ms: number
}

export interface NodeCommandContext {
  signal: AbortSignal
  timeoutMs: number
  sessionId?: string
}

export interface NodeCommandModule {
  specs(): NodeCommandSpec[]
  permissions(): Record<'computer_control' | 'clipboard_read' | 'clipboard_write' | 'system_run' | 'files_read' | 'files_write', 'granted' | 'denied'>
  run(command: string, params: Record<string, unknown>, ctx: NodeCommandContext): Promise<unknown>
  /** Optional startup probe: modules may expose a subset of executable commands. */
  advertised?(): string[]
}

export class NodeCommandError extends Error {
  readonly outcome: 'not_sent' | 'unknown'
  constructor(public code: string, message?: string, outcome: 'not_sent' | 'unknown' = 'not_sent') {
    super(message || code)
    this.name = 'NodeCommandError'
    this.outcome = outcome
  }
}

export function toNodeCommandError(e: unknown, fallbackCode = 'unknown'): NodeCommandError {
  if (e instanceof NodeCommandError) return e
  if (e && typeof e === 'object') {
    const code = typeof (e as { code?: unknown }).code === 'string' && (e as { code: string }).code
      ? (e as { code: string }).code : fallbackCode
    const message = typeof (e as { message?: unknown }).message === 'string' ? (e as { message: string }).message : String(e)
    const outcome = (e as { outcome?: unknown }).outcome === 'unknown' ? 'unknown' : 'not_sent'
    return new NodeCommandError(code, message, outcome)
  }
  return new NodeCommandError(fallbackCode, String(e ?? fallbackCode))
}

export const COMPUTER_COMMANDS = [
  'computer.screenshot',
  'computer.click',
  'computer.move',
  'computer.drag',
  'computer.scroll',
  'computer.type',
  'computer.key',
  'computer.window.list',
  'computer.window.focus',
  'computer.read_screen',
  'computer.find_element',
] as const

export const CLIPBOARD_COMMANDS = ['clipboard.get', 'clipboard.set'] as const

export const ALL_NODE_COMMANDS = [...COMPUTER_COMMANDS, ...CLIPBOARD_COMMANDS] as const

const obj = (properties: Record<string, unknown>, required: string[] = []): Record<string, unknown> => ({
  type: 'object',
  properties,
  ...(required.length ? { required } : {}),
  additionalProperties: false,
})

const NUM = { type: 'number' }
const STR = { type: 'string' }
const INT = { type: 'integer' }
const BOOL = { type: 'boolean' }

/** Canonical command specs advertised by Windows / Linux nodes (timeout 120s matches macOS computer commands). */
export const NODE_COMMAND_SPECS: Record<string, NodeCommandSpec> = {
  'computer.screenshot': {
    name: 'computer.screenshot',
    description: 'Capture the screen (optionally a rectangle) and return PNG base64 with width/height.',
    params_schema: obj({ x: NUM, y: NUM, width: NUM, height: NUM }),
    timeout_ms: 120_000,
  },
  'computer.click': {
    name: 'computer.click',
    description: 'Click the mouse at screen coordinates (left/right/middle, optional double).',
    params_schema: obj({ x: NUM, y: NUM, button: STR, double: BOOL }, ['x', 'y']),
    timeout_ms: 120_000,
  },
  'computer.move': {
    name: 'computer.move',
    description: 'Move the mouse pointer to screen coordinates.',
    params_schema: obj({ x: NUM, y: NUM }, ['x', 'y']),
    timeout_ms: 120_000,
  },
  'computer.drag': {
    name: 'computer.drag',
    description: 'Drag the mouse from (x1, y1) to (x2, y2).',
    params_schema: obj({ x1: NUM, y1: NUM, x2: NUM, y2: NUM, button: STR }, ['x1', 'y1', 'x2', 'y2']),
    timeout_ms: 120_000,
  },
  'computer.scroll': {
    name: 'computer.scroll',
    description: 'Scroll at screen coordinates in a direction.',
    params_schema: obj({ x: NUM, y: NUM, direction: STR, amount: INT }, ['x', 'y', 'direction']),
    timeout_ms: 120_000,
  },
  'computer.type': {
    name: 'computer.type',
    description: 'Type Unicode text into the focused control.',
    params_schema: obj({ text: STR }, ['text']),
    timeout_ms: 120_000,
  },
  'computer.key': {
    name: 'computer.key',
    description: 'Press a key or key combination (e.g. return, cmd+c, ctrl+shift+t).',
    params_schema: obj({ keys: STR }, ['keys']),
    timeout_ms: 120_000,
  },
  'computer.window.list': {
    name: 'computer.window.list',
    description: 'List visible top-level windows.',
    params_schema: obj({}),
    timeout_ms: 120_000,
  },
  'computer.window.focus': {
    name: 'computer.window.focus',
    description: 'Focus an application window by title/app name.',
    params_schema: obj({ app: STR }, ['app']),
    timeout_ms: 120_000,
  },
  'computer.read_screen': {
    name: 'computer.read_screen',
    description: 'Read the accessibility tree of the foreground window (or a specific app).',
    params_schema: obj({ app: STR, x: NUM, y: NUM, max_depth: INT, screenshot: BOOL }),
    timeout_ms: 120_000,
  },
  'computer.find_element': {
    name: 'computer.find_element',
    description: 'Find an accessible UI element by text/role and return its center coordinates.',
    params_schema: obj({ text: STR, role: STR, app: STR, limit: INT }, ['text']),
    timeout_ms: 120_000,
  },
  'clipboard.get': {
    name: 'clipboard.get',
    description: 'Read the system clipboard text.',
    params_schema: obj({}),
    timeout_ms: 10_000,
  },
  'clipboard.set': {
    name: 'clipboard.set',
    description: 'Write text to the system clipboard.',
    params_schema: obj({ text: STR }, ['text']),
    timeout_ms: 10_000,
  },
}
