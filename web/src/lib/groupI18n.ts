// Familiar Group 的文案表（T-131 / T-132）：角色、结论、严重度、四轴、标记、19 个错误码 -> 用户能读懂的一句话。
// 为什么单独一份：7 个页面共用同一套叫法（「检视（通过/存疑/不通过）」「私有（不分享）」「阻断/主要/提示」），
// 写在一处才不会两个页面说两种话；也让禁用词检查只盯这一个文件 + 各页面里 t('…') 的字面量。
// 文案红线（Group 计划 §3.5 / docs/design/glossary.md）：不出现版本控制动作（commit / branch / merge / repo / stage /
// rebase）与内部实现词（禁用词表就是 web/src/lib/group.ts 的 BANNED_WORDS，含英文与中文两套）。底层进程说「本机」或
// 「这台电脑」，云侧说「那台机器」，两边对齐说「两端一致」——用日常词，不造新词、不改语义。
// 本文件连注释在内都不写这些词，所以词表门禁不需要为它开任何白名单；文案本身全部走 t() 字面量，
// 构建期由 vite 的 i18n 插件换成目标语言。
import { t } from './i18n'
import type { Axis, ChangeOp, EvidenceType, IterationVisibility, MemberStatus, ProjectKind, ReviewEnvelopeState, Role, Severity, Verdict } from './group'

/** 项目里的身份只有三种说法（REV-02：六档收敛成 read / write 两档 + 项目拥有者）
 *  为什么不再有「管理者 / 参与编辑 / 只做检视 / 访客」：它们之间没有真实差别，
 *  真正的分界只有「能不能改」和「能不能管成员」，多出来的档位只是给人被监视的感觉。 */
export function roleLabel(r: Role | null | undefined): string {
  switch (r) {
    case 'owner': return t('拥有者')
    case 'write': return t('能改')
    case 'read': return t('只能看')
    default: return t('成员')
  }
}

/** 身份的第二行说明（邀请入口要给被邀请的人讲清能给什么权限） */
export function roleHint(r: Role): string {
  switch (r) {
    case 'owner': return t('项目归他，成员和设置也归他管')
    case 'write': return t('能改项目里的文件、能记版本、能发起检视')
    case 'read': return t('能看、能发起检视，不改文件；成员管理归拥有者')
  }
}

/** 三档结论：通过 / 存疑 / 不通过 */
export function verdictLabel(v: Verdict | null | undefined): string {
  switch (v) {
    case 'pass': return t('通过')
    case 'suspect': return t('存疑')
    case 'fail': return t('不通过')
    default: return t('未检视')
  }
}

/** 结论的底色（components/ui.tsx 的 chip 修饰） */
export const verdictTone = (v: Verdict | null | undefined): string =>
  v === 'pass' ? 'ok' : v === 'fail' ? 'bad' : v === 'suspect' ? 'warn' : ''

/** 三档严重度：阻断 / 主要 / 提示（blocker / major / minor） */
export function severityLabel(s: Severity | null | undefined): string {
  switch (s) {
    case 'blocker': return t('阻断')
    case 'major': return t('主要')
    case 'minor': return t('提示')
    default: return t('提示')
  }
}

/** 报告分节标题：结论 -> 阻断 -> 主要 -> 提示 -> 建议动作（T-142/§9.4） */
export function severitySection(s: Severity): string {
  switch (s) {
    case 'blocker': return t('阻断项')
    case 'major': return t('主要问题')
    case 'minor': return t('提示与建议')
  }
}

export const severityTone = (s: Severity): string => (s === 'blocker' ? 'bad' : s === 'major' ? 'warn' : '')

/** 检视任务流的六态 + 「还没检视过」：报告页与这一版页面说同一套话（状态词来自后端，不在前端另起叫法）。
 *  `done` 是「出了结论」，此时 review 才有内容；failed / timeout / cancelled 是「跑完了但没有报告」。 */
export function reviewStateLabel(s: ReviewEnvelopeState | null | undefined): string {
  switch (s) {
    case 'queued': return t('排队中')
    case 'running': return t('正在检视')
    case 'done': return t('已完成')
    case 'failed': return t('检视失败')
    case 'timeout': return t('检视超时')
    case 'cancelled': return t('已取消')
    default: return t('未检视')
  }
}

/** reviewStateLabel 的底色：出结论才算成；跑炸了是 bad；超时是 warn；在跑 / 没检视不着色 */
export const reviewStateTone = (s: ReviewEnvelopeState | null | undefined): string =>
  s === 'done' ? 'ok' : s === 'failed' ? 'bad' : s === 'timeout' ? 'warn' : ''

/** 跑完了却没有报告时的标题与说明（三种态各说各的，不合并成一句「出错了」） */
export function reviewStoppedText(s: ReviewEnvelopeState | null | undefined): { title: string; text: string } | null {
  switch (s) {
    case 'cancelled':
      return { title: t('检视已取消'), text: t('这次没有生成报告。回到这一版可以重新发起检视。') }
    case 'timeout':
      return { title: t('检视超时'), text: t('这一轮等太久了，没有拿到完整结论。回到这一版可以重新发起。') }
    case 'failed':
      return { title: t('检视失败'), text: t('这次没跑完，没有生成报告。回到这一版可以重新发起。') }
    default: return null
  }
}

/** 检视四轴 */
export function axisLabel(a: Axis | null | undefined): string {
  switch (a) {
    case 'context_sufficiency': case 'context_gap': return t('上下文够不够')
    case 'data_provenance': return t('数字有没有出处')
    case 'constraint_drift': return t('有没有偏离当时的约束')
    case 'workaround_detection': return t('有没有绕过去')
    default: return t('其他')
  }
}

/** 引用类型：一条问题必须落到「文件第几行的那句话」或「查过但查不到」 */
export function evidenceLabel(e: EvidenceType | null | undefined): string {
  switch (e) {
    case 'file_quote': return t('文件原文')
    case 'source_absent': return t('查过，没有出处')
    case 'did_not_read': return t('这个文件没读过')
    case 'session_quote': return t('会话原文')
    case 'tool_call': return t('工具调用')
    case 'ledger_row': return t('当时的记录')
    case 'diff': return t('前后两版差异')
    default: return t('引用')
  }
}

/** 文件变更类型 */
export function changeOpLabel(op: ChangeOp | null | undefined): string {
  switch (op) {
    case 'add': return t('新增')
    case 'modify': return t('修改')
    case 'delete': return t('删除')
    case 'rename': return t('改名')
    default: return t('改动')
  }
}

/** 两线对比里一条交付物的变化（added / deleted / modified）：说法和「改动了哪些文件」保持一致 */
export function compareChangeLabel(change: 'added' | 'deleted' | 'modified' | null | undefined): string {
  switch (change) {
    case 'added': return t('新增')
    case 'deleted': return t('删除')
    case 'modified': return t('修改')
    default: return t('改动')
  }
}

/** 重跑预填里一个输入文件现在还是不是当时那份（fork.py 的 SHA_STATUSES） */
export function shaStatusLabel(status: 'match' | 'changed' | 'missing' | null | undefined): string {
  switch (status) {
    case 'match': return t('还是当时那份')
    case 'changed': return t('后来改过')
    case 'missing': return t('现在没有这份')
    default: return t('没法核对')
  }
}

/** shaStatusLabel 的底色（命中 fill-* 那三档） */
export const shaStatusTone = (status: 'match' | 'changed' | 'missing' | null | undefined): string =>
  status === 'match' ? 'ok' : status === 'changed' ? 'warn' : status === 'missing' ? 'bad' : ''

/** 这个输入文件重跑时用哪份：沿用当时版本（pinned）/ 使用最新版（latest） */
export function inputModeLabel(mode: 'pinned' | 'latest' | null | undefined): string {
  return mode === 'latest' ? t('使用最新版') : t('沿用当时版本')
}

/** 迭代可见性：项目内全共享 / 打包时已隐去敏感内容（单会话私有已下线） */
export function visibilityLabel(v: IterationVisibility | null | undefined): string {
  switch (v) {
    case 'redacted': return t('已隐去敏感内容')
    default: return t('项目内全共享')
  }
}

export function memberStatusLabel(s: MemberStatus | null | undefined): string {
  switch (s) {
    case 'suspended': return t('已暂停')
    case 'left': return t('已离开')
    case 'invited': return t('待加入')
    default: return t('正常')
  }
}

export function projectKindLabel(k: ProjectKind | null | undefined): string {
  switch (k) {
    case 'finance': return t('合规与财务')
    case 'code': return t('研发')
    case 'research': return t('研究')
    case 'mixed': return t('混合')
    default: return t('项目')
  }
}

/** 上下文里的中文说明（输入文件有没有还在） */
export const inputStateLabel = (present: boolean | undefined) => (present === false ? t('当时文件已不在') : t('当时读到'))

/**
 * 账本 flags[] 与 external_actions 合成出来的「⚠️」标记。
 * 约定：`external_unauthorized:<kind>:<count>` 是 flagsOf() 自己拼的，其余是后端原样给的字符串。
 * 认不出来的标记不硬编意思，照原样显示，别把不确定的事说成确定的。
 */
export function flagLabel(flag: string): string {
  if (!flag) return ''
  const m = /^external_unauthorized:([^:]*):(\d+)$/.exec(flag)
  if (m) return t('⚠️ 外部检索 {0} 次（未授权）', Number(m[2]) || 0)
  const n = /^external_search:(\d+)$/.exec(flag)
  if (n) return t('⚠️ 外部检索 {0} 次', Number(n[1]) || 0)
  switch (flag) {
    case 'unsourced_number': return t('有数字未注明来源')
    // 账本里真实写的是这两个键（core/src/pam/iteration/renderer.py 的 _FLAG_TEXT 同一批）：
    // 只映射 unsourced_number 时它们会原样吐英文键名 —— 访客看到的是 `external_unverified`。
    case 'external_unverified': return t('有数字未注明来源')
    case 'context_gap': return t('缺少核对所需的上下文')
    case 'no_inputs': return t('缺少原始资料')
    case 'backfilled': return t('历史补记')
    case 'redacted': return t('已隐去敏感内容')
    default: return t('需要核对')
  }
}

/** 无权限态（页面切整页说明，不显示裸错误码）：这些码不是「坏了」，是「这件事轮不到你」 */
export function isNoPermission(code: string | null | undefined): boolean {
  return code === 'project_forbidden' || code === 'role_insufficient' || code === 'member_suspended'
    || code === 'member_left' || code === 'wrong_team' || code === 'wrong_core' || code === 'module_disabled'
}

/** 只读链接失效（404）：链接过期或被撤销 */
export function isLinkGone(code: string | null | undefined): boolean {
  return code === 'not_found' || code === 'expired' || code === 'gone'
}

/**
 * 19 个标准错误码 -> 「发生了什么 + 下一步做什么」（§3.4：每个码都要有中英文可读提示与建议）。
 * 页面只拿一句话上屏；这里不出现错误码本身，也不出现后端原文。
 */
export function groupErrorText(code: string | null | undefined): string {
  switch (code) {
    case 'project_not_found': case 'not_found': return t('这个项目不在了，可能已经被删掉或换了位置。')
    case 'project_forbidden': return t('你不在这个项目里，看不到它的内容。可以让拥有者把你加进来。')
    case 'role_insufficient': return t('你现在只能看这个项目，这件事要有改动权限才能做。')
    case 'member_suspended': return t('这个成员已被暂停，恢复后才能继续。')
    case 'member_left': return t('这个成员已经离开团队，他的旧登录已经失效。')
    case 'invite_expired': return t('这条邀请链接过期了，让拥有者重新发一条。')
    case 'invite_used': return t('这条邀请链接已经用过了，让拥有者重新发一条。')
    case 'wrong_team': return t('这个账号属于另一个团队，在这台 Familiar 上用不了。')
    case 'wrong_core': return t('这个账号绑在另一台 Familiar 上，先在那台上退出，再来这里。')
    case 'ledger_busy': return t('正在记这一版，稍等一下再试。')
    case 'ledger_corrupt': return t('有一版记录坏了，能看的部分先显示，稍后会自动修复。')
    case 'bundle_blocked_sensitive': return t('这次要发出去的内容里有像密钥的东西，先拦下了。去那几条会话里处理后再发。')
    case 'bundle_too_large': return t('内容太大了，超过单次上限，先删掉一些大文件再发。')
    case 'sync_partial': return t('只传过去一部分，网络恢复后会接着传完。')
    case 'disk_full': return t('Agent Computer 空间不足，请到设置 › 备份与重置 › 自动备份查看占用。')
    case 'review_timeout': return t('这次检视等太久了，已经拿到的部分结论还在，可以再发起一次。')
    case 'review_budget_exceeded': return t('今天的检视额度用完了，明天再发起，或先只跑规则检查。')
    case 'module_disabled': return t('这个功能现在是关着的，打开后再试。')
    case 'schema_too_new': return t('这些内容是新版本的 Familiar 写的，这一版界面只能只读打开。先升级 Familiar 再改。')
    case 'mount_violation': return t('检视碰到项目目录以外的文件，被拦下了。')
    case 'expired': case 'gone': return t('这条只读链接已经失效了。')
    case 'bad_shape': return t('这部分没加载出来，稍后再试。')
    default: return t('出了点问题，再试一次。')
  }
}

/** 常用句子：7 个页面复用，避免同一句在七个地方各写一遍 */
export const GL = {
  back: t('返回'),
  retry: t('重试@@加载'),
  loading: t('正在加载…'),
  readOnlyLink: t('只读链接'),
  viewSession: t('查看原会话'),
  startReview: t('发起检视'),
  rerun: t('从这一版重跑'),
  upload: t('上传'),
  members: t('成员'),
  timeline: t('时间线'),
  deliverables: t('交付物'),
  summary: t('摘要'),
  prompt: t('当时的指令'),
  inputs: t('当时用的文件'),
  changes: t('改动了哪些文件'),
  review: t('检视'),
  noReview: t('这一版还没检视'),
  noneYet: t('还没有内容'),
  more: t('再看 20 条'),
  // 从这一版重跑与两线对比（FIX-12）
  rerunBySuggestion: t('按建议改指令重跑'),
  compare: t('两线对比'),
  compareEntry: t('并排看两条线的差别'),
}
