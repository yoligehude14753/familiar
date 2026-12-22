// 干什么：把「Familiar 主机」这类半成品措辞钉死在 web 源码之外（用户实机反馈 + reviewer 2026-12-16 §3.1）。
//   ① web/src 全量（含注释、css）不许再出现「Familiar 主机」这四个字的组合；「主机管理员」同理；
//   ② 备份与重置 / 恢复 / 重置 / 报告 / 法律与隐私 这些页的用户可见文案（t('…') 字面量）里不许出现内部词
//      主机 / Core / 中继 / 本机核 / 配对码 / 服务端 / token（docs/design/glossary.md 的禁用口径）；
//   ③ en.ts 的英文侧也不许写成 "Familiar host"（数据源分组早就统一成 "Familiar on this computer"）；
//   ④ 报告页两处新说法、设置页现名「备份与重置」钉成快照，改词时来这里改，别悄悄漂回去。
// 怎么跑（web/ 下）：bash test/run_all.sh familiarHostWording
// 需要：只读仓库里的文件，不连 Core、不渲染。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
import { join, resolve } from 'node:path'

/** 仓库里 web/ 的位置：run_all.sh 可能在 web/ 也可能在仓库根跑，两种都认 */
const WEB = existsSync(resolve('web', 'src')) ? resolve('web') : resolve('.')
const rd = (p: string) => readFileSync(join(WEB, p), 'utf8')

/** 内部词（用户不该在界面上看到的那一套）：zh 规则只查中文文本里的写法，en 规则查小写英文词 */
const INTERNAL_ZH = ['主机', '中继', '本机核', '配对码', '服务端']
const INTERNAL_ANY = [/(?<![A-Za-z_])Core(?![A-Za-z_])/, /(?<![A-Za-z_])[Tt]okens?(?![A-Za-z_])/]

/** web/src 下所有要扫的文件（源码 + 样式 + 文案字典都在内） */
function srcFiles(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name)
    if (statSync(p).isDirectory()) srcFiles(p, out)
    else if (/\.(ts|tsx|css|json)$/.test(name)) out.push(p)
  }
  return out
}
const SRC = srcFiles(join(WEB, 'src'))

/** 一个文件里所有 t('…') / tr('…') 的字面量（注释里的不算：注释不是用户可见文案） */
function copyLiterals(path: string): { text: string; line: number }[] {
  const src = rd(path)
  const out: { text: string; line: number }[] = []
  const re = /(?<![A-Za-z$.])(?:t|tr)\(\s*(['"])((?:\\.|(?!\1)[^\\\n])*)\1/g
  for (const m of src.matchAll(re)) out.push({ text: m[2], line: src.slice(0, m.index).split('\n').length })
  return out
}

test('web/src 全量扫：不再出现「Familiar 主机」/「主机管理员」（含注释与 css）', () => {
  const hits: string[] = []
  for (const f of SRC) {
    const src = readFileSync(f, 'utf8')
    src.split('\n').forEach((line, i) => {
      if (line.includes('Familiar 主机') || line.includes('主机管理员')) hits.push(`${f.slice(WEB.length + 1)}:${i + 1}: ${line.trim()}`)
    })
  }
  assert.deepEqual(hits, [], '发现半成品措辞，改成「这台电脑」/「这台电脑上的 Familiar」')
})

test('备份与重置 / 恢复 / 报告 / 法律页的用户可见文案里没有内部词', () => {
  const files = [
    'src/pages/DataControls.tsx',
    'src/lib/dataOps.ts',
    'src/lib/legal.ts',
    'src/lib/tourPreview.ts',
    'src/lib/sources.ts',
  ]
  const bad: string[] = []
  for (const f of files) {
    for (const { text, line } of copyLiterals(f)) {
      for (const w of INTERNAL_ZH) if (text.includes(w)) bad.push(`${f}:${line}: [${w}] ${text}`)
      for (const re of INTERNAL_ANY) if (re.test(text)) bad.push(`${f}:${line}: [${re}] ${text}`)
    }
  }
  assert.deepEqual(bad, [])
})

test('en.ts 英文侧也不写成 "Familiar host"（数据源分组的口径是 "Familiar on this computer"）', () => {
  const en = rd('src/i18n/en.ts')
  assert.doesNotMatch(en, /Familiar host/i)
  assert.doesNotMatch(en, /host administrator/i)
  // 中文 key 也别留着这一版说法，否则改词时英文跟着回退
  assert.doesNotMatch(en, /Familiar 主机/)
})

test('报告页两处说法钉住：开关说「这台电脑」，兜底不再提「主机管理员」', () => {
  const src = rd('src/pages/DataControls.tsx')
  assert.match(src, /t\('附上这台电脑最近的运行记录'\)/)
  assert.ok(!src.includes("t('附上主机最近的运行记录')"))
  assert.match(src, /t\('如需排查，请把报告编号交给帮你排查的人。'\)/)
  // 自托管时报告只在本机：这句和「已脱敏保存到本机目录」一起出现，别再说成别人的机器
  assert.match(src, /t\('描述、附件、应用版本和系统信息仅保存在这台电脑，不会外发。'\)/)
})

test('备份 / 恢复 / 重置的三句话统一说「这台电脑」（与数据源页、3 步导览同一口径）', () => {
  const want = [
    '用之前下载的 .zip 替换现在的数据。替换前会先在这台电脑上自动备份当前数据。',
    '替换前会先在这台电脑上自动备份当前数据。登录的设备、服务和权限设置不受影响。',
    '删除前会先在这台电脑上自动备份一份。',
    '的备份会从这台电脑上删除，删除后无法用它恢复。',
    '覆盖前会先在这台电脑上自动备份当前状态。登录的设备、服务和权限设置不受影响。',
  ]
  const copy = [...copyLiterals('src/pages/DataControls.tsx'), ...copyLiterals('src/lib/dataOps.ts')].map((x) => x.text)
  for (const line of want) assert.ok(copy.some((x) => x.includes(line)), `备份/恢复/重置页少了一句：${line}`)
  // 法律与隐私：那台机器就是用户自己的电脑，不写内部词、也不用「主机」
  assert.ok(rd('src/lib/legal.ts').includes("t('聊天、记忆和文件存在你自己的电脑上，这个界面本身不保存它们。')"))
})

test('设置页现名对齐：备份与重置页的文案里没有旧名「数据控制」，ChatGPT 的原文指引照旧', () => {
  const src = rd('src/pages/DataControls.tsx')
  assert.ok(!src.includes("t('数据控制')"))
  assert.match(src, /在 ChatGPT 的设置 › 数据控制里导出数据，把收到的 \.zip 上传到这里。目前支持：ChatGPT。/)
})

/** 仓库根：从 web/ 往上找到带 android/ 的那一层（run_all.sh 可能从 web/ 或仓库根跑） */
const ROOT = (() => {
  let dir = WEB
  for (let i = 0; i < 4; i++) {
    if (existsSync(join(dir, 'android', 'app', 'src', 'main', 'res', 'values'))) return dir
    dir = resolve(dir, '..')
  }
  throw new Error('找不到仓库根（android/app/src/main/res/values）')
})()

test('android 侧同一批句子也不写「Familiar 主机」（静态读 res xml，不跑 gradle）', () => {
  const ZH = join('android', 'app', 'src', 'main', 'res', 'values')
  const EN = join('android', 'app', 'src', 'global', 'res', 'values')
  const read = (dir: string, f: string) => readFileSync(join(ROOT, dir, f), 'utf8')

  // ① 中英两侧都不许再有那一版措辞（含 en 的 "Familiar host"）
  for (const [dir, lang] of [[ZH, 'zh'], [EN, 'en']] as const) {
    for (const f of ['strings_data.xml', 'strings_recovery.xml']) {
      const xml = read(dir, f)
      assert.ok(!xml.includes('Familiar 主机'), `${lang}/${f} 还有「Familiar 主机」`)
      assert.ok(!/Familiar host/i.test(xml), `${lang}/${f} 还有 "Familiar host"`)
    }
  }

  // ② 与 web / 数据源页 / 3 步导览同一口径：那台机器就是「这台电脑」
  const zh = read(ZH, 'strings_data.xml') + read(ZH, 'strings_recovery.xml')
  const en = read(EN, 'strings_data.xml') + read(EN, 'strings_recovery.xml')
  const zhWant = [
    '替换前会先在这台电脑上自动备份当前数据。', // dc_import_desc
    '登录的设备、服务和权限设置不受影响。',      // dc_import_body2
    '删除前会先在这台电脑上自动备份一份。',      // dc_reset_keep
    '仅保存在这台电脑上，不会外发。',            // ri_privacy
    '覆盖前会先在这台电脑上自动备份当前状态。',  // rcv_confirm_restore_2
  ]
  for (const s of zhWant) assert.ok(zh.includes(s), `android zh 少了：${s}`)
  const enWant = ['on this computer first', 'A backup is kept on this computer', 'stays on this computer', 'backs up the current state on this computer']
  for (const s of enWant) assert.ok(en.includes(s), `android en 少了：${s}`)
})
