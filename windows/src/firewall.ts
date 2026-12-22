// 给本机核放行入站（Windows Defender 防火墙）。`lan_auto = true` 之后核会绑本机私网地址，而入站默认被拦：
// 手机 / 别的电脑连不上、壳和页面却看不到任何错误（只在对面表现为「连不上」）。规则只对私有网络、只对这一个端口、
// 只对**实跑的那个 python.exe**（不按程序名放行整个 python）。
//
// beta28 P1（`beta28/L2-llmin.md` 的「fbb149d8 复验」§6，证据 `beta28/llmin-shots/fbb/ab-lan.txt`）在这里定案：
//  1) 参数集：`Get-NetFirewallRule -DisplayName X -Direction Inbound` 在 PowerShell 5.1 上必报 AmbiguousParameterSet
//     （-DisplayName 与 -Direction 不属同一参数集）→ 删重复规则从不生效（规则从 4 条涨到 5 条），自检永远假阴性 exit 1。
//     llmin 实测：`ParameterBindingException … FullyQualifiedErrorId : AmbiguousParameterSet,Get-NetFirewallRule`。
//     现在一律 `Get-NetFirewallRule -DisplayName $name -ErrorAction Stop | Where-Object { $_.Direction -eq 'Inbound' }`
//     （Stop + 一次重试，查询失败与「0 条规则」分开：见 FirewallState 的三态）
//     （取 / 改 / 自检同一口径；建规则时 New-NetFirewallRule 的 -Direction 是它自己的参数集，照旧）。
//  2) 程序路径：起核用的是 `runtime\envs\<hash>\Scripts\python.exe`，但它是 uv 的**跳板**（274424 字节的 python.exe，
//     pyvenv.cfg 里 `home` 指向 `runtime\python\cpython-3.12-windows-x86_64-none`），真正 serve 的进程是
//     `home\python.exe`，而 `cpython-3.12-windows-x86_64-none` 又是指向 `cpython-3.12.16-windows-x86_64-none` 的 Junction。
//     llmin A/B（同机、同端口、Block 规则全关）：-Program 写成跳板路径 → 对面连不上；写成 Junction 别名路径 → 连不上；
//     写成 **Junction 解开后的真实路径** → 一次就通。防火墙比的是进程镜像的规范化路径，所以这里必须先解真实路径再写。
//  3) Block 压 Allow：用户点过防火墙弹窗「取消」会留下两条 python.exe 的入站 Block（TCP/UDP Query User…），
//     Windows 的 Block 优先于 Allow（Allow 规则的 edge 覆盖需要 IPsec 认证，这里用不了），所以我们不擅自删用户的规则：
//     告警 + 给出「设置 › 网络 › Windows 防火墙 › 允许应用通过防火墙」里勾 Familiar 的可操作提示。
//  4) llmin 已确认：用户那条 Block 的 -Program 和我们的 Allow 写的是**同一条真实路径**
//     （…\runtime\python\cpython-3.12.16-windows-x86_64-none\python.exe）。所以「把 Allow 的 program 改成实跑的 python」
//     只是必要条件、不是充分条件——Block 优先，program 再对也连不进来。产品侧能做的只有：把规则写对 + 告警 + 指路，
//     连通性最后一步必须用户在「允许应用通过防火墙」里勾 Familiar（或删掉那条 Block）才能恢复。
//
// 封板 RC P1（真机 Win11 家庭版复现，`familiar.log:13-18` 原文）：干净机器首装一条规则都没建出来 → 局域网连不上 18820。
//  根因：PS 5.1 里 `Get-NetFirewallRule -DisplayName Familiar -ErrorAction Stop` 在「规则不存在」时**同样抛错**
//  （「找不到任何"DisplayName"属性等于"Familiar"的 MSFT_NetFirewallRule 对象」/ 英文机上是
//  `No MSFT_NetFirewallRule objects found with property 'DisplayName' equal to 'Familiar'`），
//  这错被当成「查询失败」→ 三态里的 unknown → 什么都不建 → 整轮结束 Count = 0。修法三层（缺一不可）：
//   1) 查询改成「枚举 + 过滤」：`Get-NetFirewallRule -ErrorAction Stop | Where-Object { DisplayName -eq … -and Direction -eq 'Inbound' }`，
//      空结果就是空数组、不抛错——不再靠错误文本判断「到底有没有规则」；
//   2) 万一仍然抛了（别的 PS 版本 / 别的本地化措辞）：`classifyFirewallQueryError` 把**明确的 empty-result 措辞**
//      判成 missing（等价于「查询成功、0 条」），Access denied / 模块缺失 / CIM 报错**仍然** unknown——
//      不为了让日志变绿把所有错误都当「没有规则」（那和上一轮自检假阴性是同一类错误，只是方向相反）；
//   3) New / Set 之后在同一个脚本里复查一次（AssertMine：名字 + Inbound + Allow + 程序 + 端口都对得上），
//      复查不到就 Fail（stderr + exit 1）——自证写在实现里，不是只写在测试里。
import { existsSync, readFileSync, realpathSync, statSync } from 'node:fs'
import * as path from 'node:path'

/** 防火墙规则名（Get / New / Set 都按它找同一条；用户在「高级安全 Windows Defender 防火墙」里看到的就是这个名字） */
export const FIREWALL_RULE_NAME = 'Familiar'

/** 用户能照做的那一步（日志 / 页面共用这句原话） */
export const FIREWALL_ALLOW_APP_HINT = '设置 › 网络 › Windows 防火墙 › 允许应用通过防火墙'

/** 显式开关：设成 1 才允许删掉**指向我们自己 python 的**入站 Block 规则（默认不动用户的规则） */
export const FIREWALL_DROP_BLOCK_ENV = 'FAMILIAR_FIREWALL_DROP_BLOCK'

const STATE_BEGIN = '<<<familiar-firewall-state>>>'
const STATE_END = '<<<familiar-firewall-end>>>'
/** 合并成一次 powershell 之后，同一个进程里会打两份状态：改之前的（判该做什么、给日志用）和改之后的（自检用） */
const AFTER_BEGIN = '<<<familiar-firewall-after>>>'
const AFTER_END = '<<<familiar-firewall-after-end>>>'

/** 一条防火墙规则（只带我们判断需要的字段；由 Get-NetFirewallRule + 两个 filter 拼出来） */
export interface FirewallRuleInfo {
  instanceId: string
  displayName: string
  direction: string // Inbound / Outbound
  action: string // Allow / Block
  enabled: boolean
  profile: string // Private / Public / Domain / Any / 组合
  program: string // 空 = 任何程序
  localPort: string // 空 / Any = 任何端口；多端口用逗号分隔
}

/** 这一轮要放行的对象：规则名、实跑解释器的真实路径、端口 */
export interface FirewallWant { name: string; program: string; port: number }

/**
 * 机器上现在的状态（取一次 Get-NetFirewallRule 的结果）。三态：
 *  - `error` 有值 = **查询本身失败**（CIM 抖动 / 组策略 / NetSecurity 模块），我们不知道规则在不在 → 什么都不能动，结论给 unknown；
 *  - `error` 为空、`rules` 空 = 查询成功、确实没有规则 → missing，可以建；
 *  - `error` 为空、`rules` 有 = 照常判定。
 *  llmin 实测：`Get-NetFirewallRule -DisplayName Familiar -ErrorAction SilentlyContinue` 有过一次瞬时返回 0 条
 *  （同一秒严格重查是 1 条）。把「查不到」当成「没有规则」就是上一轮自检假阴性的同一类错误，所以这里必须分开。
 *  封板 RC P1 补一个正交的维度：`emptyResult` = 这次的 `error` 文本是**明确的 empty-result 措辞**
 *  （PS 5.1 在 -DisplayName 查询 0 条时抛的那句），按「查询成功、0 条」处理；原始文本留在 `note` 里给日志。
 *  真错误（拒绝访问 / 模块缺失 / CIM 报错）照旧只有 `error`，谁都别想把它降级成 missing。
 */
export interface FirewallState {
  rules: FirewallRuleInfo[]
  blocks: FirewallRuleInfo[]
  error?: string
  /** error 文本命中 empty-result 措辞 → true：等价于「查询成功、0 条规则」，该建就建 */
  emptyResult?: boolean
  /** 被降级成 emptyResult 的原始错误文本（只进日志，不参与判断） */
  note?: string
}

/** 纯函数算出来的动作：留哪条、删哪些、建不建、哪些 Block 压着我们、给用户说什么 */
export interface FirewallPlan {
  /** 留下的那条（程序 + 端口都对得上；没有就新建） */
  keep?: FirewallRuleInfo
  /** 同名同向里多余 / 对不上的（程序换过、端口换过、以前参数集 bug 攒下的重复） */
  remove: FirewallRuleInfo[]
  /** keep 需要 Set 一遍（没开 / 不是 Allow / 不是私有网络） */
  set: boolean
  /** 一条都不留，得 New */
  create: boolean
  /** 正在压着我们的入站 Block 规则（用户的规则，不改） */
  blocks: FirewallRuleInfo[]
  /** 只有显式开关打开时才删的 Block 规则 */
  removeBlocks: FirewallRuleInfo[]
  /** 要写进日志的告警 / 提示（含「允许应用通过防火墙」那句） */
  warnings: string[]
}

const norm = (p: string): string => p.trim().replace(/^\\\\\?\\/, '').replace(/\//g, '\\').toLowerCase()
const isInbound = (d: string): boolean => d.trim().toLowerCase() === 'inbound'
const isAllow = (a: string): boolean => a.trim().toLowerCase() === 'allow'
const isBlock = (a: string): boolean => a.trim().toLowerCase() === 'block'
const portList = (s: string): string[] => s.split(',').map((x) => x.trim()).filter((x) => x && x.toLowerCase() !== 'any')

/** 把 PowerShell 的 ConvertTo-Json 输出读回来（单元素数组会被序列化成对象，这里一律摊平） */
function arr(v: unknown): unknown[] {
  if (v === null || v === undefined || v === '') return []
  return Array.isArray(v) ? v : [v]
}

function rule(v: unknown): FirewallRuleInfo {
  const o = (v ?? {}) as Record<string, unknown>
  const s = (k: string) => (typeof o[k] === 'string' ? o[k] as string : String(o[k] ?? ''))
  const b = o.enabled
  return {
    instanceId: s('instanceId'),
    displayName: s('displayName'),
    direction: s('direction'),
    action: s('action'),
    enabled: typeof b === 'boolean' ? b : String(b ?? '').toLowerCase() === 'true',
    profile: s('profile'),
    program: s('program'),
    localPort: s('localPort'),
  }
}

/** 从 powershell 的 stdout 里取出状态（两行标记之间那段 JSON）；看不懂就返回 null，调用方记一行原因，不静默当成功 */
export function parseFirewallState(stdout: string): FirewallState | null {
  const a = stdout.indexOf(STATE_BEGIN)
  const b = stdout.indexOf(STATE_END)
  if (a < 0 || b < a) return null
  return parseStateJson(stdout.slice(a + STATE_BEGIN.length, b).trim())
}

/** 合并脚本（firewallEnsureScript）里第二份状态：改完之后的那一份，自检用它。
 *  单独一套标记，是因为同一个进程里两份 JSON 都要读回来（改之前判该做什么 / 改之后判成了没有） */
export function parseFirewallAfterState(stdout: string): FirewallState | null {
  const a = stdout.indexOf(AFTER_BEGIN)
  const b = stdout.indexOf(AFTER_END)
  if (a < 0 || b < a) return null
  return parseStateJson(stdout.slice(a + AFTER_BEGIN.length, b).trim())
}

function parseStateJson(text: string): FirewallState | null {
  try {
    const o = JSON.parse(text) as Record<string, unknown>
    const error = typeof o.error === 'string' ? o.error.trim() : ''
    return demoteEmptyResult({ rules: arr(o.rules).map(rule), blocks: arr(o.blocks).map(rule), ...(error ? { error } : {}) })
  } catch { return null }
}

/** parseFirewallState 的反向：把一份状态写成「powershell 会打出来的样子」（测试 / 手搓复现用） */
export function formatFirewallState(state: FirewallState): string {
  return [STATE_BEGIN, JSON.stringify({ rules: state.rules, blocks: state.blocks, error: state.error ?? '' }), STATE_END].join('\n')
}

/** 同上，写的是合并脚本里第二份状态（改完之后那一份，自检看它） */
export function formatFirewallAfterState(state: FirewallState): string {
  return [AFTER_BEGIN, JSON.stringify({ rules: state.rules, blocks: state.blocks, error: state.error ?? '' }), AFTER_END].join('\n')
}

// ---- 「规则不存在」vs「真错误」----

/** 只有这几种措辞算「明确的 empty-result」：PS 5.1 在 -DisplayName / -AssociatedNetFirewallRule 查不到东西时抛的原话 */
const EMPTY_RESULT_WORDS: RegExp[] = [
  /找不到任何[\s\S]*对象/,                                   // 找不到任何"DisplayName"属性等于"Familiar"的 MSFT_NetFirewallRule 对象
  /没有找到任何[\s\S]*对象/,
  /No\s+MSFT_NetFirewallRule\s+objects?\s+found/i,           // No MSFT_NetFirewallRule objects found with property 'DisplayName' …
  /No\s+matching\s+MSFT_NetFirewallRule/i,
  /Cannot\s+find\s+any\s+MSFT_NetFirewallRule/i,
]

/** 真错误：权限 / 模块 / 参数集 / CIM。命中这些**永远**是 unknown，哪怕文本里还夹着上面那些词 */
const REAL_ERROR_WORDS: RegExp[] = [
  /access\s+is\s+denied|拒绝访问|0x80070005|E_ACCESSDENIED|administrator|管理员|权限|elevation|提升/i,
  /AmbiguousParameterSet|ParameterBinding|NamedParameterNotFound|CannotConvertArgument/i,
  /CommandNotFound|not\s+recogni[sz]ed|无法将|未安装|missing|module|模块|policy|策略/i,
  /CIM|WMI|HRESULT|0x8[0-9a-f]{7}|RPC|远程过程调用|超时|timeout/i,
]

/** 一次查询失败该怎么算：`missing` = 规则不存在（该建就建）；`unknown` = 查询真的坏了（不删、不建、不 Set） */
export type FirewallQueryFailure = 'missing' | 'unknown'

/**
 * 把 PowerShell 的错误文本分成两类（P1 根因就在这里错了一次）：
 *  - 命中 empty-result 措辞 → missing（PS 5.1 的 -DisplayName 查询在 0 条时抛的就是这个，不是故障）；
 *  - 其余（拒绝访问 / NetSecurity 模块缺失 / 组策略 / CIM 抖动 / 参数集歧义）→ unknown。
 * 真错误优先：文本里同时出现两种词时按 unknown 算，宁可让用户重试，也不拿「0 条」去建规则。
 */
export function classifyFirewallQueryError(message: string): FirewallQueryFailure {
  const m = (message ?? '').trim()
  if (!m) return 'unknown'
  if (REAL_ERROR_WORDS.some((re) => re.test(m))) return 'unknown'
  if (EMPTY_RESULT_WORDS.some((re) => re.test(m))) return 'missing'
  return 'unknown'
}

/** 状态 → 状态：error 文本是 empty-result 措辞时，把 error 摘掉、标 emptyResult（保留 blocks 与原始文本） */
export function demoteEmptyResult(state: FirewallState): FirewallState {
  if (!state.error) return state
  if (classifyFirewallQueryError(state.error) !== 'missing') return state
  const { error, ...rest } = state
  return { ...rest, rules: [], emptyResult: true, note: error }
}

/**
 * 从规则列表算出该做什么（纯函数，脚本只负责 IO）。口径：
 *  - 「我们的规则」= 同名（DisplayName = $name）且 Direction = Inbound；
 *  - 能留的只有一条：程序 = 实跑的真实路径、端口含本次端口、Action = Allow；其余同名同向的全删（幂等：重复跑只剩 1 条）；
 *  - 同 program 的入站 Block 是用户的规则：只告警 + 给可操作提示，默认不删（显式开关打开才删）。
 */
export function planFirewall(state: FirewallState, want: FirewallWant, opts: { dropBlocks?: boolean } = {}): FirewallPlan {
  // 查不到状态：不删、不建、不 Set（拿「0 条」去建规则 / 删旧规则都是在赌），只让用户过一会儿再试一次
  if (state.error) {
    return {
      remove: [], set: false, create: false, blocks: [], removeBlocks: [],
      warnings: [`familiar-firewall: 查不到防火墙规则的状态（${state.error}）——已重试一次仍失败。这次不改任何规则，也不当作「没有规则」处理；过一会儿再点一次「在这台电脑上运行」。`],
    }
  }
  const warnings: string[] = []
  // P1：PS 5.1 对「0 条」抛的是 empty-result 错误，已在 parseFirewallState 里降级成「查询成功、0 条」。
  // 这里留一行日志，真机上 familiar.log 能直接看到走的是哪条分支（不是静默当没有规则）。
  if (state.emptyResult) {
    warnings.push(`familiar-firewall: 查询按「0 条规则」处理（PowerShell 原文：${state.note ?? ''}）——这不是查询失败，接着建规则。`)
  }
  const mineName = want.name.trim().toLowerCase()
  const wantProgram = norm(want.program)
  const mine = state.rules.filter((r) => isInbound(r.direction) && r.displayName.trim().toLowerCase() === mineName)
  const fits = (r: FirewallRuleInfo) => norm(r.program) === wantProgram && portList(r.localPort).includes(String(want.port)) && isAllow(r.action)
  const keep = mine.find(fits)
  const remove = keep ? mine.filter((r) => r.instanceId !== keep.instanceId) : mine.slice()
  const blocks = state.blocks.filter((r) => isInbound(r.direction) && isBlock(r.action) && r.enabled && norm(r.program) === wantProgram)
  const keepOk = !!keep && keep.enabled && isAllow(keep.action) && /private/i.test(keep.profile)
  if (blocks.length) {
    const named = blocks.map((r) => `「${r.displayName || r.instanceId}」(${r.program})`).join('、')
    warnings.push(`Familiar 的入站规则被 Block 规则压住：${named}。Windows 的 Block 优先于 Allow，手机 / 别的电脑仍然连不进来。`)
    warnings.push(`处理办法：在「${FIREWALL_ALLOW_APP_HINT}」里把 Familiar 勾上，或删掉上面那条 Block 规则。`)
  }
  if (opts.dropBlocks && blocks.length) {
    warnings.push(`已按 ${FIREWALL_DROP_BLOCK_ENV}=1 删掉指向 Familiar 这个 python 的 ${blocks.length} 条入站 Block 规则（显式开关，默认不动用户的规则）。`)
  }
  return {
    keep, remove,
    set: !!keep && !keepOk,
    create: !keep,
    blocks,
    removeBlocks: opts.dropBlocks ? blocks.slice() : [],
    warnings,
  }
}

/** 自检（纯函数）：规则在不在、开没开、是不是当前 exe、有没有被 Block 压着——每种结论都要说清是哪种，不是一句「退出码 1」 */
export type FirewallVerdictCode = 'ok' | 'unknown' | 'missing' | 'wrong-program' | 'wrong-port' | 'disabled' | 'not-allow' | 'duplicate' | 'blocked'
export interface FirewallVerdict { ok: boolean; code: FirewallVerdictCode; message: string }

export function firewallVerdict(state: FirewallState, want: FirewallWant): FirewallVerdict {
  // 查询失败 ≠ 规则缺失（llmin 实测过一次瞬时 0 条）：结论是 unknown + 让用户重试，不能报 missing
  if (state.error) {
    return {
      ok: false, code: 'unknown',
      message: `查不到防火墙规则的状态（${state.error}），已重试一次仍失败：这次不下「规则缺失」的结论，过一会儿再点一次「在这台电脑上运行」`,
    }
  }
  const mineName = want.name.trim().toLowerCase()
  const wantProgram = norm(want.program)
  const mine = state.rules.filter((r) => isInbound(r.direction) && r.displayName.trim().toLowerCase() === mineName)
  if (!mine.length) return { ok: false, code: 'missing', message: `没有找到名为 ${want.name} 的入站规则` }
  const sameProgram = mine.filter((r) => norm(r.program) === wantProgram)
  if (!sameProgram.length) {
    const got = mine.map((r) => r.program || '(任何程序)').join('、')
    return { ok: false, code: 'wrong-program', message: `入站规则指向的不是实跑的那个 python：规则里是 ${got}，应该是 ${want.program}` }
  }
  const samePort = sameProgram.filter((r) => portList(r.localPort).includes(String(want.port)))
  if (!samePort.length) {
    const got = sameProgram.map((r) => r.localPort || '(任何端口)').join('、')
    return { ok: false, code: 'wrong-port', message: `入站规则放行的不是 ${want.port} 端口：规则里是 ${got}` }
  }
  const on = samePort.find((r) => r.enabled)
  if (!on) return { ok: false, code: 'disabled', message: `入站规则 ${want.port} 存在但没启用` }
  if (!isAllow(on.action)) return { ok: false, code: 'not-allow', message: `入站规则的动作是 ${on.action || '(空)'}，不是 Allow` }
  const blocks = state.blocks.filter((r) => isInbound(r.direction) && isBlock(r.action) && r.enabled && norm(r.program) === wantProgram)
  if (blocks.length) {
    const named = blocks.map((r) => `「${r.displayName || r.instanceId}」`).join('、')
    return { ok: false, code: 'blocked', message: `规则在、也启用了、也指向 ${want.program}，但被入站 Block 规则 ${named} 压住（Block 优先于 Allow）` }
  }
  if (samePort.length > 1) return { ok: false, code: 'duplicate', message: `同名同向的入站规则还剩 ${samePort.length} 条（应该是 1 条）` }
  return { ok: true, code: 'ok', message: `入站 ${want.port} 已放行（程序 ${want.program}，仅私有网络）` }
}

// ---- 真实路径 ----

export interface RealPathDeps {
  realpath?: (p: string) => string
  exists?: (p: string) => boolean
  size?: (p: string) => number
  read?: (p: string) => string
}

/** 解释器路径 → 实跑进程的规范化路径。返回 program（要写进 -Program 的那个）和 via（原来的路径） */
export interface ProgramResolution { program: string; via: string; changed: boolean }

const defaultRealpath = (p: string): string => { try { return realpathSync.native(p) } catch { return p } }
const defaultSize = (p: string): number => { try { return statSync(p).size } catch { return -1 } }

/**
 * 把「起核用的解释器路径」解成实跑进程的规范化路径：
 *  1) 绝对化 + realpath（Junction / 符号链接 / 硬链接链都跟进到底）；
 *  2) uv 建的 venv 里 `Scripts\python.exe` 是**跳板**：它自己不是实跑的那个进程，真正 serve 的是
 *     `pyvenv.cfg` 的 `home` 下的 python.exe（llmin 实测：Scripts\python.exe 274424 字节 → 子进程 104952 字节的
 *     `home\python.exe`，sys.base_prefix 也是 home）。所以再跳一层，并对 home 出来的 python.exe 再取一次真实路径。
 *  判据（两条都对得上才跳，别把真·拷贝型 venv 跳错）：`home\python.exe` 存在，且 pyvenv.cfg 里有 uv 的记号（`uv = …`）
 *  或跳板和 home 的 python.exe 体积不一样（跳板一定不是同一个文件）。
 */
export function resolveCoreProgram(raw: string, deps: RealPathDeps = {}): ProgramResolution {
  const realpath = deps.realpath ?? defaultRealpath
  const exists = deps.exists ?? existsSync
  const size = deps.size ?? defaultSize
  const read = deps.read ?? ((p: string) => readFileSync(p, 'utf8'))
  const win = path.win32
  // 只对 Windows 形状的路径用 win32 语义（`path.win32.isAbsolute('/var/x')` 也是 true，会把 posix 路径改成反斜杠）
  const windowsLike = (p: string) => /^[A-Za-z]:[\\/]/.test(p) || p.startsWith('\\\\')
  const absolute = (p: string) => (windowsLike(p) ? win.normalize(p) : process.platform === 'win32' ? win.resolve(p) : p)
  const via = raw
  let program = realpath(absolute(raw))
  const py = win.basename(program)
  if (py === 'python.exe' || py === 'python') {
    const venvRoot = win.dirname(win.dirname(program)) // …\Scripts\python.exe → …\（venv 根）
    const cfg = win.join(venvRoot, 'pyvenv.cfg')
    if (exists(cfg)) {
      let home = ''
      try {
        const m = /^\s*home\s*=\s*(.+)$/mi.exec(read(cfg))
        if (m) home = m[1].trim()
      } catch { /* 读不到就当没有 venv */ }
      const marker = /^\s*uv\s*=/mi.test((() => { try { return read(cfg) } catch { return '' } })())
      if (home) {
        const candidate = realpath(win.join(home, py))
        const differs = program.toLowerCase() !== candidate.toLowerCase()
        const shim = differs && exists(candidate) && (marker || size(candidate) !== size(program))
        if (shim) program = candidate
      }
    }
  }
  const changed = program.trim().toLowerCase() !== absolute(via).trim().toLowerCase()
  return { program, via, changed }
}

// ---- PowerShell 脚本（只负责 IO）----

const q = (s: string): string => s.replace(/'/g, "''")

/**
 * Inspect / Apply 共用的 PS 助手（两处必须同一口径：查的时候按 A、建完复查按 B 就是上一轮踩的坑）。
 *  - Row：一条规则 → 我们判断要的字段；
 *  - Mine：**枚举 + 过滤**出「同名 + Inbound」。关键点：不再给 `Get-NetFirewallRule` 传 -DisplayName，
 *    因为 PS 5.1 在 0 条时不是返回空值而是抛错（P1 根因）；枚举全表 + Where-Object 的空结果就是空数组。
 *    -ErrorAction Stop 只留在「枚举本身」上：CIM 抖动 / 权限 / 模块缺失照样抛出去，不被吞成 0 条。
 *  - AssertMine：建完复查「名字 + Inbound + Allow + 程序（真实路径）+ 端口」都对得上，返回 $true / $false。
 */
function scriptHelpers(): string {
  return [
    'function Row($r) {',
    '  $a=@(Get-NetFirewallApplicationFilter -AssociatedNetFirewallRule $r -ErrorAction Stop)',
    '  $p=@(Get-NetFirewallPortFilter -AssociatedNetFirewallRule $r -ErrorAction Stop)',
    '  return [pscustomobject]@{ instanceId=[string]$r.InstanceID; displayName=[string]$r.DisplayName; direction=[string]$r.Direction;',
    '    action=[string]$r.Action; enabled=([string]$r.Enabled -eq "True"); profile=[string]$r.Profile;',
    '    program=[string](@($a|Select-Object -First 1).Program); localPort=(@($p|Select-Object -First 1).LocalPort) -join "," }',
    '}',
    'function Mine([string]$n) {',
    '  $want=([string]$n).Trim()',
    '  $all=@(Get-NetFirewallRule -ErrorAction Stop | Where-Object { [string]$_.Direction -eq "Inbound" })',
    '  return @($all | Where-Object { ([string]$_.DisplayName).Trim() -eq $want })',
    '}',
    'function AssertMine([string]$n, [string]$program, [string]$port) {',
    '  $want=(RealPath $program)',
    '  foreach ($r in @(Mine $n)) {',
    '    if ([string]$r.Action -ne "Allow") { continue }',
    '    $row=(Row $r)',
    '    $prog=[string]$row.program',
    '    if (-not $prog) { continue }',
    '    if ((RealPath $prog) -ne $want) { continue }',
    '    $ports=@(([string]$row.localPort).Split(",") | ForEach-Object { $_.Trim() })',
    '    if ($ports -contains $port) { return $true }',
    '  }',
    '  return $false',
    '}',
  ].join('\n')
}

/** 取状态的主体：枚举本身走 -ErrorAction Stop，出任何错都往上抛给外面那一次重试（CIM 抖动不能被不然地吞成「0 条规则」）；
 *  「0 条」不再经过错误通道——Mine 的空结果就是空数组（P1）。 */
function gatherFn(): string {
  return [
    'function Gather {',
    '  $rows=@()',
    '  foreach ($r in @(Mine $name)) { $rows+=(Row $r) }',
    '  $blocks=@()',
    '  $want=(RealPath $program)',
    '  foreach ($af in @(Get-NetFirewallApplicationFilter -ErrorAction Stop)) {',
    '    $prog=[string]$af.Program',
    '    if (-not $prog) { continue }',
    "    if ($prog -notmatch '[\\\\/]python(d)?\\.exe$') { continue }",
    '    if ((RealPath $prog) -ne $want) { continue }',
    '    foreach ($r in @($af | Get-NetFirewallRule -ErrorAction Stop)) {',
    "      if ([string]$r.Direction -ne 'Inbound') { continue }",
    "      if ([string]$r.Action -ne 'Block') { continue }",
    '      $blocks+=(Row $r)',
    '    }',
    '  }',
    "  return [pscustomobject]@{ rules=@($rows); blocks=@($blocks); error='' }",
    '}',
  ].join('\n')
}

/** CIM 抖动只重试一次（llmin 实测：同一秒里静默重查是 0 条、严格重查是 1 条）：重试后还失败就报 unknown，
 *  绝不把「查不到」当成「没有规则」——那正是上一轮自检假阴性的同一类错误。结果放在 $state */
function gatherRetryFn(): string {
  return [
    '$state=$null',
    'try { $state=Gather }',
    'catch {',
    '  $err=[string]$_.Exception.Message',
    "  if (-not $err) { $err='Get-NetFirewallRule failed' }",
    '  Start-Sleep -Milliseconds 300',
    '  try { $state=Gather }',
    '  catch {',
    '    $err2=[string]$_.Exception.Message',
    "    if (-not $err2) { $err2='Get-NetFirewallRule failed' }",
    '    $state=[pscustomobject]@{ rules=@(); blocks=@(); error=($err + " + " + $err2) }',
    '  }',
    '}',
  ].join('\n')
}

/** 把一份状态按标记打成 JSON（两行标记之间、单行 Compress）：调用方 parseFirewallState 读回来 */
function emitFn(): string {
  return [
    'function Emit($s, [string]$begin, [string]$end) {',
    '  [Console]::Out.WriteLine($begin)',
    '  [Console]::Out.WriteLine((ConvertTo-Json -InputObject ([pscustomobject]@{ rules=@($s.rules); blocks=@($s.blocks); error=[string]$s.error }) -Depth 5 -Compress))',
    '  [Console]::Out.WriteLine($end)',
    '}',
  ].join('\n')
}

function stateTail(): string {
  return [
    gatherFn(),
    emitFn(),
    gatherRetryFn(),
    `Emit $state '${STATE_BEGIN}' '${STATE_END}'`,
  ].join('\n')
}


/** 解析 junction / 符号链接：GetFullPath 只做字面规范化，所以再按 .Target 一路跟到底（llmin 实测 Get-Item 走到
 *  junction 里的文件时会带出最终 Target） */
function realPathFn(): string {
  return [
    'function RealPath([string]$p) {',
    '  $cur=[System.IO.Path]::GetFullPath($p)',
    '  for ($i=0; $i -lt 8; $i++) {',
    '    $it=Get-Item -LiteralPath $cur -Force -ErrorAction SilentlyContinue',
    '    if (-not $it) { break }',
    '    if (-not $it.Target) { break }',
    '    $nxt=[System.IO.Path]::GetFullPath([string]($it.Target -join ""))',
    '    if ($nxt -eq $cur) { break }',
    '    $cur=$nxt',
    '  }',
    '  return $cur',
    '}',
  ].join('\n')
}

/** 取状态（只读）：同名入站规则 + 压着同一个程序的入站 Block 规则，JSON 走 stdout */
export function firewallInspectScript(program: string, name: string = FIREWALL_RULE_NAME): string {
  return [
    "function Fail([string]$m) { [Console]::Error.WriteLine($m); exit 1 }",
    `$name='${q(name)}'`,
    `$program='${q(program)}'`,
    "if (-not (Get-Command -Name Get-NetFirewallRule -ErrorAction SilentlyContinue)) { Fail 'familiar-firewall: Get-NetFirewallRule not available (NetSecurity module missing or blocked by policy)' }",
    realPathFn(),
    scriptHelpers(),
    stateTail(),
  ].join('\n')
}

/** 改（删重复 / Set 一遍 / New / 可选删 Block），再把改完的状态打一遍 JSON 当自检；失败一律 Fail（stderr + exit 1） */
export function firewallApplyScript(plan: FirewallPlan, want: FirewallWant): string {
  const ids = (rs: FirewallRuleInfo[]) => rs.map((r) => `'${q(r.instanceId)}'`).join(',')
  return [
    "function Fail([string]$m) { [Console]::Error.WriteLine($m); exit 1 }",
    `$name='${q(want.name)}'`,
    `$program='${q(want.program)}'`,
    `$port='${q(String(want.port))}'`,
    `$keepId='${q(plan.keep?.instanceId ?? '')}'`,
    `$removeIds=@(${ids(plan.remove)})`,
    `$dropIds=@(${ids(plan.removeBlocks)})`,
    "if (-not (Get-Command -Name New-NetFirewallRule -ErrorAction SilentlyContinue)) { Fail 'familiar-firewall: New-NetFirewallRule not available (Windows Firewall / NetSecurity module missing or blocked by policy)' }",
    realPathFn(),
    scriptHelpers(),
    'try { $mine=@(Mine $name) }',
    'catch { Fail ("familiar-firewall: " + $_.Exception.Message) }',
    '$gone=@()',
    'foreach ($r in $mine) {',
    '  if ($removeIds -notcontains [string]$r.InstanceID) { continue }',
    '  try { $r | Remove-NetFirewallRule -ErrorAction Stop } catch { $gone+=$_.Exception.Message }',
    '}',
    'if ($dropIds.Count) {',
    '  try { $all=@(Get-NetFirewallRule -ErrorAction Stop) } catch { Fail ("familiar-firewall: " + $_.Exception.Message) }',
    '  foreach ($id in $dropIds) {',
    '    $t=@($all | Where-Object { [string]$_.InstanceID -eq $id })',
    '    if ($t.Count) { try { $t | Remove-NetFirewallRule -ErrorAction Stop } catch { $gone+=$_.Exception.Message } }',
    '  }',
    '}',
    'try {',
    '  $keep=@(Mine $name | Where-Object { [string]$_.InstanceID -eq $keepId }) | Select-Object -First 1',
    '  if ($keep) { $keep | Set-NetFirewallRule -Action Allow -Profile Private -Enabled True -ErrorAction Stop }',
    '  else { New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Profile Private -Program $program -Protocol TCP -LocalPort $port -ErrorAction Stop | Out-Null }',
    '} catch { Fail ("familiar-firewall: " + $_.Exception.Message) }',
    // 自证（P1 要求写进实现，不只写在测试里）：建完 / Set 完再查一次，名字 + Inbound + Allow + 程序 + 端口都对得上才算成；
    // 复查不到就 Fail（stderr + exit 1）——调用方会把它记成 verdict=unknown，而不是「写了就是放行了」。
    'if (-not (AssertMine $name $program $port)) {',
    '  $seen=@(Mine $name)',
    '  Fail ("familiar-firewall: 规则写完后复查不到（name=" + $name + " / Inbound / Allow / program=" + $program + " / port=" + $port + " / 复查到 " + $seen.Count + " 条）——按未放行处理")',
    '}',
    "if ($gone.Count) { [Console]::Error.WriteLine('familiar-firewall-warn: could not remove ' + $gone.Count + ' stale rule(s): ' + ($gone -join ' / ')) }",
    stateTail(),
  ].join('\n')
}

// ---- 合并成一次 powershell（P2：两次规则操作 15s → 3s）----
//
// 以前放行入站是**两个** powershell 进程：先 inspect（取状态、由 planFirewall 算该做什么），再 apply（照算出来的动作改）。
// 冷启动一次 powershell + NetSecurity 模块加载实测 5–7 s，两次就是 10–15 s，而首装那一段用户就盯着页面等。
// 现在合成一次：同一个进程里「取状态 → 打一份 → 照同一套口径改 → 再取状态 → 再打一份」。
//
// 口径怎么保证不分叉（这是这个文件一直在防的那类错误）：
//  * **说什么话**只在 JS 里：日志 / 告警 / 结论全部由 planFirewall(before) 与 firewallVerdict(after) 产出，
//    PS 只搬「做什么」（删哪类、建不建、要不要 Set、要不要删 Block），不产出任何面向用户的话；
//  * **成没成**只看 after 状态的 firewallVerdict（它是权威自检，PS 里还多一道 AssertMine 复查）；
//  * 「做什么」的那几条判据只在这里写一次（Fits / keep / remove / set / create / dropBlocks），与 planFirewall 逐条对齐：
//    能留的 = 同名 + Inbound + Allow + 程序真实路径对得上 + 端口含本次端口；其余同名同向的全删；
//    能留但没开 / profile 不是 Private → Set 一遍；一条都没有 → New；Block 只在 FAMILIAR_FIREWALL_DROP_BLOCK=1 时删。
//  真出了分歧（PS 改的和 JS 算的不一样），after 的 verdict 会对不上 → 记 verdict=<code>，不会静默当成「放行了」。
//
// 查询失败（CIM / 权限 / 模块缺失）时 after 与 before 都是同一份 error：脚本在拿到 error 之后**不动任何规则**、
// 直接退出 0，让 JS 按 unknown 记一句「这次不改任何规则」。这与 planFirewall([]) 的语义一致。
export function firewallEnsureScript(want: FirewallWant, opts: { dropBlocks?: boolean } = {}): string {
  const program = q(want.program)
  const port = q(String(want.port))
  return [
    "function Fail([string]$m) { [Console]::Error.WriteLine($m); exit 1 }",
    `$name='${q(want.name)}'`,
    `$program='${program}'`,
    `$port='${port}'`,
    `$dropBlocks='${opts.dropBlocks ? '1' : '0'}'`,
    "if (-not (Get-Command -Name Get-NetFirewallRule -ErrorAction SilentlyContinue)) { Fail 'familiar-firewall: Get-NetFirewallRule not available (NetSecurity module missing or blocked by policy)' }",
    "if (-not (Get-Command -Name New-NetFirewallRule -ErrorAction SilentlyContinue)) { Fail 'familiar-firewall: New-NetFirewallRule not available (Windows Firewall / NetSecurity module missing or blocked by policy)' }",
    realPathFn(),
    scriptHelpers(),
    gatherFn(),
    emitFn(),
    gatherRetryFn(),
    `Emit $state '${STATE_BEGIN}' '${STATE_END}'`,
    // 取状态就失败：不删、不建、不 Set（拿「0 条」去建规则 / 删旧规则都是在赌），第二段照原样再打一份，JS 按 unknown 记
    "if ([string]$state.error) { Emit $state '" + AFTER_BEGIN + "' '" + AFTER_END + "'; exit 0 }",
    '$want=(RealPath $program)',
    '$mine=@(Mine $name)',
    // Fits：同名 + Allow + 程序真实路径对得上 + 端口含本次端口（planFirewall 的 fits）
    '$keep=$null',
    'foreach ($r in $mine) {',
    "  if ([string]$r.Action -ne 'Allow') { continue }",
    '  $row=(Row $r)',
    '  $prog=[string]$row.program',
    '  if (-not $prog) { continue }',
    '  if ((RealPath $prog) -ne $want) { continue }',
    '  $ports=@(([string]$row.localPort).Split(",") | ForEach-Object { $_.Trim() })',
    '  if ($ports -notcontains $port) { continue }',
    '  $keep=$r',
    '  break',
    '}',
    // keep 是不是已经“开 + Allow + 私有网络”：是就不用 Set（planFirewall 的 keepOk）
    '$keepOk=$false',
    'if ($keep) {',
    '  $keepOk = (([string]$keep.Enabled) -eq "True") -and (([string]$keep.Action) -eq "Allow") -and (([string]$keep.Profile) -match "Private")',
    '}',
    // 删多余的同名同向（重复 / 程序换过 / 端口换过）：只留 keep 那一条
    '$gone=@()',
    'foreach ($r in $mine) {',
    '  if ($keep -and [string]$r.InstanceID -eq [string]$keep.InstanceID) { continue }',
    '  try { $r | Remove-NetFirewallRule -ErrorAction Stop } catch { $gone+=$_.Exception.Message }',
    '}',
    // 显式开关打开时才删「指向我们自己这个 python」的入站 Block（默认不动用户的规则）
    'if ($dropBlocks -eq "1") {',
    '  try { $all=@(Get-NetFirewallRule -ErrorAction Stop) } catch { Fail ("familiar-firewall: " + $_.Exception.Message) }',
    '  foreach ($r in $all) {',
    "    if ([string]$r.Direction -ne 'Inbound') { continue }",
    "    if ([string]$r.Action -ne 'Block') { continue }",
    '    $row=(Row $r)',
    '    $prog=[string]$row.program',
    '    if (-not $prog) { continue }',
    '    if ((RealPath $prog) -ne $want) { continue }',
    '    try { $r | Remove-NetFirewallRule -ErrorAction Stop } catch { $gone+=$_.Exception.Message }',
    '  }',
    '}',
    'try {',
    '  if ($keep) {',
    '    if (-not $keepOk) { $keep | Set-NetFirewallRule -Action Allow -Profile Private -Enabled True -ErrorAction Stop }',
    '  } else {',
    '    New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Profile Private -Program $program -Protocol TCP -LocalPort $port -ErrorAction Stop | Out-Null',
    '  }',
    '} catch { Fail ("familiar-firewall: " + $_.Exception.Message) }',
    // 自证（P1 要求写进实现）：写完再复查一遍，名字 + Inbound + Allow + 程序真实路径 + 端口都对得上才算成
    'if (-not (AssertMine $name $program $port)) {',
    '  $seen=@(Mine $name)',
    '  Fail ("familiar-firewall: 规则写完后复查不到（name=" + $name + " / Inbound / Allow / program=" + $program + " / port=" + $port + " / 复查到 " + $seen.Count + " 条）——按未放行处理")',
    '}',
    "if ($gone.Count) { [Console]::Error.WriteLine('familiar-firewall-warn: could not remove ' + $gone.Count + ' stale rule(s): ' + ($gone -join ' / ')) }",
    gatherRetryFn(),
    `Emit $state '${AFTER_BEGIN}' '${AFTER_END}'`,
  ].join('\n')
}
