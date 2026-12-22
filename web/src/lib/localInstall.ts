// 「在这台电脑上运行」（Windows 壳的本机核，壳 bridge localcore.install / localcore.progress）的分步进度：步骤名、预计时间、给人看的失败说明和原始报错。
// 步骤同 windows/src/local-core.ts LocalStep。纯函数，测试：web/test/localInstall.test.ts
import { t } from './i18n'
import { localFailCode, localFailText, type FailKind } from './localInstallError'

/** 失败类别（壳给的 FailKind）和「按哪一条说人话」的错误码都收在 lib/localInstallError.ts：一处真源，中英都在那里对 */
export type { FailKind, LocalFailCode } from './localInstallError'
export { LOCAL_FAIL_CODES, localFailCode, localFailText } from './localInstallError'

export type LocalStep = 'prepare' | 'start' | 'wait'
/** bytes / since：准备运行环境期间壳每几秒带上已下载的字节数和这一步开始的时间（毫秒） */
/** 装不上的原因（壳按报错原文分类，windows/src/local-core.ts classifyFailure）：network 下载没下完；files 文件夹被占用 / 刚被清掉；disk 磁盘满了；port 端口被占；other 其余。旧壳不带 */
/** 准备运行环境里这会儿在做哪一小步（壳 windows/src/local-core.ts LocalPhase）：取下载工具 / 下载 Python / 装依赖 / 收尾。旧壳不带 */
export type LocalPhase = 'tool' | 'python' | 'deps' | 'config'
export interface LocalProgress { step: LocalStep; state: 'running' | 'done' | 'failed'; error?: string; kind?: FailKind; bytes?: number; since?: number; phase?: LocalPhase
  /** 壳回显的真实子阶段（等就绪那段）：「正在初始化数据库…」「数据库就绪，正在启动服务…」（localcore.progress 的 note） */
  note?: string }

/** 第一次准备运行环境的预计上限（分钟）：过了就换成「网络较慢，还在下载」，不再报一个已经不对的时间 */
export const PREPARE_EXPECT_MIN = 5

export const LOCAL_STEPS: { id: LocalStep; label: string; eta: string }[] = [
  { id: 'prepare', label: t('准备运行环境'), eta: t('第一次约 2–5 分钟') },
  { id: 'start', label: t('启动这台电脑上的 Familiar'), eta: t('约 5 秒') },
  { id: 'wait', label: t('等它就绪'), eta: t('约 10–30 秒') },
]

export type Mark = 'done' | 'run' | 'bad' | 'todo'
/** 每一步的标记：当前步之前的打勾，当前步在跑 / 失败，之后的还没开始 */
export function stepMarks(p: LocalProgress | null): Mark[] {
  const cur = p ? LOCAL_STEPS.findIndex((s) => s.id === p.step) : -1
  return LOCAL_STEPS.map((_, i) => (cur < 0 ? 'todo' : i < cur ? 'done' : i > cur ? 'todo' : p!.state === 'failed' ? 'bad' : p!.state === 'done' ? 'done' : 'run'))
}

/** 在做哪一小步的叫法：没有字节进度时说这个，让人知道没卡住 */
export function phaseText(phase: LocalPhase | undefined): string {
  switch (phase) {
    case 'tool': return t('正在取安装工具')
    case 'python': return t('正在下载运行环境')
    case 'deps': return t('正在安装依赖')
    case 'config': return t('正在收尾')
    default: return t('正在准备')
  }
}

/** 已用时间：「2 分 05 秒」 */
export function usedText(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000))
  return s < 60 ? t('{0} 秒', s) : t('{0} 分 {1} 秒', Math.floor(s / 60), String(s % 60).padStart(2, '0'))
}

/** 步骤右边那一列：在跑的「准备运行环境」——下到了字节就写已下载多少；还没有字节进度（取工具、下 Python、装依赖那几分钟量不到）
 *  不写「已下载 0.0 MB」（11-15 sunny：前 5 分钟都是 0.0 MB，像卡死），写这会儿在做什么和已用多久；超过预计时间改说网络慢。
 *  BUG-26/37：壳给了 since 就按**真实**进度说（已下载多少 / 在做什么 + 已用多久），不再往前面挂「第一次约 2–5 分钟」那种
 *  越跑越假的预计区间——那个区间只在还没开始跑、什么都没有的时候说。 */
export function etaText(step: LocalStep, p: LocalProgress | null, now: number): string {
  const s = LOCAL_STEPS.find((x) => x.id === step)!
  // 壳在「等就绪」那段会推真实阶段（coreStageNote 认 STEP:db-init / db-ready / serving）；
  // 有就显示它，别一直晾着「约 10–30 秒」——慢机器上建库要好几分钟，用户会以为卡死。
  if (step === 'wait' && p?.step === 'wait' && p.state === 'running' && p.note) return p.note
  if (step !== 'prepare' || p?.step !== 'prepare' || p.state !== 'running' || p.since == null) return s.eta
  const mb = ((p.bytes ?? 0) / 1048576).toFixed(1)
  const min = Math.floor((now - p.since) / 60000)
  const slow = min >= PREPARE_EXPECT_MIN
  const used = usedText(now - p.since)
  if ((p.bytes ?? 0) > 0) return slow ? t('网络较慢，还在下载：已下载 {0} MB · 已用 {1} 分钟', mb, min) : t('已下载 {0} MB · 已用 {1}', mb, used)
  const doing = `${phaseText(p.phase)} · ${t('已用 {0}', usedText(now - p.since))}`
  return slow ? t('网络较慢，还在进行：{0}', doing) : doing
}

/** 失败时分流页上留的那一句：按哪一步没成说人话；壳给的原始报错放进 failDetail，点「查看详情」才看到。
 *  online：这台电脑现在有没有网（navigator.onLine !== false，FirstOpen 的 RunHere 给的）。
 *  以前不分有网没网，一律「网络不稳」：断网首装（V5 Linux 真机）真正该说的是「先连上网」。
 *  文字和错误码都在 lib/localInstallError.ts，这里只按步骤转一道（start / wait 两句也在那张表里） */
export function failLine(p: LocalProgress | null, online = true): string | null {
  if (!p || p.state !== 'failed') return null
  return localFailText(localFailCode(p, online))
}

/** 上次安装中途被打断（Familiar 被关 / 电脑重启）、这次自动接着装时，进度那一行上说一声；不是接着装的返回 null（用平常那句） */
export function resumeLine(resumed: boolean): string | null {
  return resumed ? t('上次的安装没装完，正在继续（已下载的不用重下）。装好会自动打开。') : null
}

export function failDetail(p: LocalProgress | null): string | null {
  return p?.state === 'failed' && p.error ? p.error : null
}
