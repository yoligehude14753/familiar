// 「在这台电脑上运行」首装失败时给人看的那一句：错误码 + 文案的唯一真源（lib/localInstall.ts 的 failLine 只按步骤转调这里；
// 英文在 i18n/en.ts，键就是这里 t('…') 的中文原文）。以前这句散在 failLine 的几个 if 里、只有「网络不稳」一种说法，
// V5 真机 Linux 断网首装就撞在这上面：断的是「取安装工具」（uv，astral.sh），界面上却说网络不稳 —— 用户去反复查路由器，
// 而真正该做的是把网连上再点一次（_verify_evidence/V5/shots/02-click-setup-local.png）。
// 判断原则同 lib/installFail.ts：不拿报错原文猜原因。kind 由壳给（windows/src/local-core.ts classifyFailure：
// network / files / disk / port / other），「这台电脑现有没有网」由 navigator.onLine 给（web 侧唯一能核实的事实）——
// 两样凑起来才知道该说「先连上网」还是「连着网但没下下来」，不再用一句笼统的话覆盖两种完全不同的处境。
// 测试：web/test/localInstall.test.ts
import { t } from './i18n'

/** 壳给的失败类别（同 windows/src/local-core.ts 的 FailKind）：network 下载没下完；files 文件夹被占用 / 刚被清掉；
 *  disk 磁盘满了；port 端口被别的程序占着；other 其余。旧壳不带 kind */
export type FailKind = 'network' | 'files' | 'disk' | 'port' | 'other'

/** 这一句是按哪一条写的（测试、排查用；将来壳 / Core 改成回结构化错误码，也只需要在这里加映射） */
export type LocalFailCode =
  | 'offline' // 没网：这一步（取安装工具 / Python）本来就要联网
  | 'download' // 连着网，但没下下来：代理、防火墙、安全软件、下载地址连不上
  | 'files_blocked' // 安装位置上有同名文件挡着（EEXIST 一类）
  | 'files_in_use' // 文件夹被占用 / 刚被清掉
  | 'disk' // 磁盘满了
  | 'port' // 端口被别的程序占着
  | 'start' // 装好了，起不来
  | 'wait' // 起来了，没就绪
  | 'other' // 其余（要用户把「查看详情」发给我们）

/** 只用到这三样：哪一步、壳给的类别、壳给的原始报错（只用来认「同名文件挡路」这一种，不做原因猜测） */
export interface FailInput {
  step: 'prepare' | 'start' | 'wait'
  kind?: FailKind
  error?: string
}

/** 同名文件挡在文件夹的位置上（EEXIST / 文件已存在）：不是「被占用」，下一步也不一样（11-15 sunny 第三轮） */
const BLOCKED = /EEXIST|ENOTDIR|EISDIR|already exists|文件已存在|os error (17|20|183)\b/i

/** 失败 → 错误码。online：这台电脑现在有没有网（navigator.onLine，调用方给）。 */
export function localFailCode(p: FailInput, online = true): LocalFailCode {
  if (p.step === 'start') return 'start'
  if (p.step === 'wait') return 'wait'
  if (p.kind === 'files') return BLOCKED.test(p.error ?? '') ? 'files_blocked' : 'files_in_use'
  if (p.kind === 'disk') return 'disk'
  if (p.kind === 'port') return 'port'
  if (p.kind === 'other') return 'other'
  // network，以及旧壳不带 kind 的情况：都要看有没有网 —— 没网说「先连上网」，有网说「连着网但没下下来」
  return online ? 'download' : 'offline'
}

/** 错误码 → 给人看的那一句（含下一步做什么）。文案只在这里改，别在组件里再写一遍 */
const TEXT: Record<LocalFailCode, () => string> = {
  // 断网：说清断的是哪一环（取安装工具和 Python 要联网，装过一次就不再要），给一个可做的动作
  offline: () => t('这台电脑现在没连上网。第一次运行要先联网取一个安装工具和 Python（几十 MB，只下一次），断网时这一步过不去：连上网后再点一次。'),
  // 有网但没下下来：不再叫用户「检查网络」，指向真正可能的拦路者
  download: () => t('这台电脑连着网，但安装工具和 Python 没下载完。可能是代理、防火墙或安全软件拦了下载，也可能是下载地址这会儿连不上：点「再试一次」；还不行，点开下面的「查看详情」，把内容发给我们。'),
  files_blocked: () => t('安装用的位置上有个同名的文件，把安装挡住了（多半是别的程序或上次没装完留下的）。请先退出 Familiar（右下角托盘图标 › 退出），重启电脑后再点一次；还不行，点开下面的「查看详情」，把内容发给我们。'),
  files_in_use: () => t('安装用的文件夹正被别的程序占着，或刚被清掉了。请先退出 Familiar（右下角托盘图标 › 退出），等几秒再点一次；还不行就重启电脑后再试。'),
  disk: () => t('这台电脑的磁盘空间不够了。请清出至少 2 GB 空间后再点一次。'),
  port: () => t('这台电脑上要用到的端口正被别的程序占着。关掉占着它的那个程序后再点一次。'),
  start: () => t('这台电脑上的 Familiar 没能启动，再点一次试试。'),
  wait: () => t('这台电脑上的 Familiar 启动了，但一直没准备好，再点一次试试。'),
  other: () => t('这台电脑上的 Familiar 没装成。请再点一次；还不行，点开下面的「查看详情」，把内容发给我们。'),
}

/** 错误码对应的那一句 */
export function localFailText(code: LocalFailCode): string {
  return TEXT[code]()
}

/** 全部错误码（测试守着「每种码一句话、互不重复」；加条目时这里和 TEXT 一起加） */
export const LOCAL_FAIL_CODES = Object.keys(TEXT) as LocalFailCode[]
