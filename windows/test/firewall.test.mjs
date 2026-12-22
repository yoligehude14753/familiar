// 封板 RC P1（真机 Win11 家庭版复现，`familiar.log:13-18`）：干净机器首装时「Familiar」入站规则一条都没建出来，
// 局域网里别的设备连不上 18820。根因不是权限，是**判据**：PS 5.1 的 `Get-NetFirewallRule -DisplayName Familiar
// -ErrorAction Stop` 在「规则不存在」时同样抛错（「找不到任何"DisplayName"属性等于"Familiar"的 MSFT_NetFirewallRule 对象」），
// 那句被当成「查询失败」→ verdict=unknown → 该建的不建，整轮结束 Count = 0。
// 这三条分支（missing→建→复查存在 / Access denied→unknown→不建 / 已有规则→healthy→不重建）就是这次 P1 的验收面。
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { FIREWALL_RULE_NAME, allowFirewallRule } from '../dist/local-core.js'
import {
  classifyFirewallQueryError, firewallApplyScript, firewallEnsureScript, firewallInspectScript, firewallVerdict,
  formatFirewallAfterState, formatFirewallState, parseFirewallState, planFirewall,
} from '../dist/firewall.js'

const PORT = 18820
const PY = 'C:\\Users\\u\\.pam-solo\\runtime\\envs\\abc\\Scripts\\python.exe'
const WIN = { runtime: 'C:\\Program Files\\Familiar\\resources\\Core', home: 'C:\\Users\\u\\.pam-solo', platform: 'win32', port: PORT }
const want = { name: FIREWALL_RULE_NAME, program: PY, port: PORT }
/** 造一条规则（和 firewall.ts 的 FirewallRuleInfo 同形；默认就是「对的那一条」） */
const rule = (over = {}) => ({
  instanceId: '{r1}', displayName: FIREWALL_RULE_NAME, direction: 'Inbound', action: 'Allow', enabled: true,
  profile: 'Private', program: PY, localPort: String(PORT), ...over,
})
const state = (rules, blocks = [], error) => ({ rules, blocks, ...(error ? { error } : {}) })
/** powershell 正常退出 + 这段 stdout（和真脚本打出来的一样：两行标记夹一段 JSON）。
 *  P2 之后放行只剩**一次** powershell：同一份输出里先打改之前的状态、再打改之后的状态。
 *  ps(st) 是「前后一样」= 这一轮没有要改的东西；要验「建完才成」，用 ps(before, after)。 */
const ps = (before, after = before) => ({
  status: 0, stdout: `${formatFirewallState(before)}\n${formatFirewallAfterState(after)}`, stderr: '',
})

// —— 假输出：三种真机上会出现的 powershell 结果 ——
/** ① V3 真机 familiar.log:13-18 的原话：规则不存在时 PS 5.1 抛的就是这句（中文系统） */
const PS_EMPTY_ZH = '找不到任何"DisplayName"属性等于"Familiar"的 MSFT_NetFirewallRule 对象。'
/** ① 的英文系统原文（同一路径，只是本地化不同） */
const PS_EMPTY_EN = "No MSFT_NetFirewallRule objects found with property 'DisplayName' equal to 'Familiar'. Verify the value of the property and retry."
/** ② 真错误：没有管理员权限（规则建不了，也不该把「查不到」当理由） */
const PS_DENIED = 'Access is denied. (Exception from HRESULT: 0x80070005 (E_ACCESSDENIED))'

test('P1 分支一：空结果 = missing → 建规则 → 建完复查存在（不是 unknown）', async () => {
  // 判据：两段真机原文都是「明确的 empty-result 措辞」→ missing
  assert.equal(classifyFirewallQueryError(PS_EMPTY_ZH), 'missing', PS_EMPTY_ZH)
  assert.equal(classifyFirewallQueryError(PS_EMPTY_EN), 'missing', PS_EMPTY_EN)
  // 解析：error 摘掉、标 emptyResult，原文留在 note 里（日志要用，不静默）
  const parsed = parseFirewallState(formatFirewallState(state([], [], PS_EMPTY_ZH)))
  assert.equal(parsed.error, undefined, 'empty-result 不是查询失败，不该占着 error')
  assert.equal(parsed.emptyResult, true)
  assert.equal(parsed.note, PS_EMPTY_ZH, '原文留着给 familiar.log')
  assert.deepEqual(parsed.rules, [])
  // 结论 missing（以前这里是 unknown，规则一条都不建）
  assert.equal(firewallVerdict(parsed, want).code, 'missing')
  // plan：该建就建，不删任何东西
  const plan = planFirewall(parsed, want)
  assert.equal(plan.create, true)
  assert.equal(plan.set, false)
  assert.deepEqual(plan.remove, [])
  assert.match(plan.warnings.join('\n'), /按「0 条规则」处理/, '日志说清楚走的是「0 条」分支')
  // 真跑一遍 allowFirewallRule：**一次** powershell 里「取（空结果）→ 建 → 自证 → 再取」→ 自检 ok
  const calls = []
  const logs = []
  const ok = await allowFirewallRule(async (c) => {
    calls.push(c.args.join('\n'))
    return ps(state([], [], PS_EMPTY_ZH), state([rule()]))
  }, WIN, PY, {}, (m) => logs.push(m))
  assert.equal(ok, true, 'P1：规则不存在这一轮就得建出来')
  assert.equal(calls.length, 1, 'P2：取 + 建一次 powershell 做完（原来两次冷启动 10–15s）')
  assert.match(calls[0], /New-NetFirewallRule -DisplayName \$name -Direction Inbound -Action Allow -Profile Private/)
  assert.match(calls[0], /-Program \$program -Protocol TCP -LocalPort \$port/)
  assert.match(calls[0], /if \(-not \(AssertMine \$name \$program \$port\)\)/, '建完再查一次并断言存在（自证在实现里）')
  assert.match(calls[0], /复查不到/, '断言失败要 Fail（exit 1），不许「写了就算放行」')
  assert.match(logs.at(-1), /verdict=ok/)
})

test('P1 分支二：拒绝访问 / CIM / 模块缺失 / 参数集 仍然是 unknown → 不建、不改、不删', async () => {
  const real = [
    PS_DENIED,
    'The RPC server is unavailable.',
    "Get-NetFirewallRule : The term 'Get-NetFirewallRule' is not recognized as the name of a cmdlet, function, script file, or operable program.",
    'Get-NetFirewallRule : ParameterBindingException ... FullyQualifiedErrorId : AmbiguousParameterSet,Get-NetFirewallRule',
  ]
  for (const text of real) {
    assert.equal(classifyFirewallQueryError(text), 'unknown', `真错误被判成 missing 了：${text}`)
    const st = parseFirewallState(formatFirewallState(state([], [], text)))
    assert.equal(st.emptyResult, undefined, '真错误不许降级')
    assert.equal(st.error, text, '真错误原样留着')
    assert.equal(firewallVerdict(st, want).code, 'unknown')
    const plan = planFirewall(st, want)
    assert.equal(plan.create, false, '查询坏了就不建规则（0 条不能当证据）')
    assert.equal(plan.set, false)
    assert.deepEqual(plan.remove, [])
  }
  // 真机路径：只跑一次 powershell，脚本在拿到 error 之后直接退出（不删、不建、不 Set）
  const calls = []
  const logs = []
  const ok = await allowFirewallRule(async (c) => { calls.push(c); return ps(state([], [], PS_DENIED)) }, WIN, PY, {}, (m) => logs.push(m))
  assert.equal(ok, false)
  assert.equal(calls.length, 1, 'unknown 不重跑到第二次 powershell')
  assert.match(calls[0].args.join(' '), /if \(\[string\]\$state\.error\) \{ Emit \$state/, '查询失败就原样退出：这一轮不动任何规则')
  assert.match(logs.at(-1), /verdict=unknown/)
  assert.ok(!logs.at(-1).includes('verdict=missing'), '不把查询失败说成规则缺失')
})

test('P1 分支三：规则已经对了 → healthy → 不重建（幂等，一条都不写）', async () => {
  const st = state([rule()])
  const plan = planFirewall(st, want)
  assert.equal(plan.create, false)
  assert.equal(plan.set, false)
  assert.deepEqual(plan.remove, [])
  assert.deepEqual(plan.warnings, [], '没 Block、没降级：一句告警都不该有')
  assert.equal(firewallVerdict(st, want).code, 'ok')
  const calls = []
  const logs = []
  const ok = await allowFirewallRule(async (c) => { calls.push(c); return ps(st) }, WIN, PY, {}, (m) => logs.push(m))
  assert.equal(ok, true)
  assert.equal(calls.length, 1, '已经对了就只取一次状态，不白跑一次写规则')
  assert.match(logs.at(-1), /verdict=ok/)
})

test('P1 根因：取 / 自检都改成「枚举 + 过滤」，不再把 -DisplayName 交给 powershell', () => {
  const scripts = [
    firewallInspectScript(PY),
    firewallApplyScript(planFirewall(parseFirewallState(formatFirewallState(state([], [], PS_EMPTY_ZH))), want), want),
    // P2 之后放行实际用的是这一个：一次 powershell 里取 → 改 → 再取
    firewallEnsureScript(want),
  ]
  for (const s of scripts) {
    assert.ok(s.includes('function Mine([string]$n)'), '同名 + Inbound 的查询只有 Mine 一处（口径不分裂）')
    assert.ok(s.includes('function AssertMine([string]$n, [string]$program, [string]$port)'), '自证函数在取 / 建两边都可复用')
    for (const line of s.split('\n')) {
      if (!line.includes('Get-NetFirewallRule')) continue
      if (line.includes('Get-Command')) continue // 模块存在性探测：SilentlyContinue 在这里是对的

      assert.ok(!/-DisplayName\s/.test(line), `还在带 -DisplayName 查询（0 条时会抛错）：${line.trim()}`)
      assert.ok(!/-ErrorAction\s+SilentlyContinue/.test(line), `枚举不能静默（CIM 抖动必须报 unknown）：${line.trim()}`)
    }
  }
})

// P2：放行入站从「两次 powershell」合成「一次」（冷启动一次 5–7s，两次 10–15s，而首装那一段用户就盯着页面等）。
// 口径怎么不分叉：脚本只说「做什么」，说「什么话」全是 JS（planFirewall / firewallVerdict 产日志与结论）。
test('P2 单次调用：一个 powershell 里先取状态、再改、再取一次；查询坏了就原样退出、不动任何规则', () => {
  const s = firewallEnsureScript(want)
  // 一份输出两份状态：改之前（判该做什么 / 出日志）与改之后（自检）
  assert.equal(s.split('Emit $state').length - 1, 3, '三处 Emit $state：改之前、查询失败时原样再打一份、改之后')
  assert.match(s, /if \(\[string\]\$state\.error\) \{ Emit \$state/, '取状态就失败：直接退出，不删不建不 Set')
  assert.equal((s.match(/Start-Sleep -Milliseconds/g) ?? []).length, 2, '两段查询各自只重试一次（CIM 抖动），不是重试循环')
  // 写之前必须拿到参照：keep 的判据（程序真实路径 + 端口 + Allow）与 planFirewall 的 fits 同一条
  assert.match(s, /\$want=\(RealPath \$program\)/)
  assert.match(s, /\$ports -notcontains \$port/)
  // 显式开关才删 Block（默认不动用户的规则）
  assert.match(s, /if \(\$dropBlocks -eq "1"\)/)
  // Block 只在开关打开时出现在「删」的循环里，不会无条件删
  assert.ok(!/Remove-NetFirewallRule[^\n]*\n[^\n]*\$blocks/.test(s), '不是照着 blocks 列表乱删')
  // 结论永远以 after 为准：JS 侧读的是第二份标记
  assert.ok(s.includes('<<<familiar-firewall-after>>>'))
})
