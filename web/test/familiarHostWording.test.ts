// 干什么：把「Familiar 主机」这类半成品措辞钉死在 web 源码之外（用户实机反馈 + reviewer 2026-12-16 §3.1）。
//   ① web/src 全量（含注释、css）不许再出现「Familiar 主机」这四个字的组合；「主机管理员」同理；
//   ② 备份与重置 / 恢复 / 重置 / 报告 / 法律与隐私 这些页的用户可见文案（t('…') 字面量）里不许出现内部词
//      主机 / Core / 中继 / 本机核 / 配对码 / 服务端 / token（docs/design/glossary.md 的禁用口径）；
//   ③ en.ts 的英文侧也不许写成 "Familiar host"（数据源分组早就统一成 "Familiar on this computer"）；
//   ④ 数据存储位置、设置页现名「备份与重置」钉成快照，改词时来这里改，别悄悄漂回去。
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

test('web/src 全量扫：禁止把 Agent Computer 改成内部称呼（含注释与 css）', () => {
  const hits: string[] = []
  for (const f of SRC) {
    const src = readFileSync(f, 'utf8')
    src.split('\n').forEach((line, i) => {
      // 组件也有直接写出的英文。只查引号内的文本，保留协议类型名。
      const renamed = /['"`][^'"`]*\bHosts?\b[^'"`]*['"`]/.test(line)
      if (renamed || /主控\s*主机|Familiar 主机|主机管理员/.test(line)) hits.push(`${f.slice(WEB.length + 1)}:${i + 1}: ${line.trim()}`)
    })
  }
  assert.deepEqual(hits, [], '产品名用 Agent Computer，数据位置用「这台电脑」')
})

test('备份与重置 / 恢复 / 报告 / 法律页的用户可见文案里没有内部词', () => {
  const files = [
    'src/pages/DataControls.tsx',
    'src/lib/dataOps.ts',
    'src/lib/legal.ts',
    'src/lib/tourPreview.ts',
    'src/lib/sources.ts',
    'src/pages/DataSources.tsx',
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
  assert.doesNotMatch(en, /\bHosts?\b/)
  assert.doesNotMatch(en, /Familiar host/i)
  assert.doesNotMatch(en, /host administrator/i)
  // 中文 key 也别留着这一版说法，否则改词时英文跟着回退
  assert.doesNotMatch(en, /Familiar 主机/)
})

test('报告的日志、保存位置和上传失败时的留档都指向这台电脑', () => {
  const src = rd('src/pages/DataControls.tsx')
  assert.equal(src.match(/t\('附上这台电脑最近的运行记录'\)/g)?.length, 2)
  assert.match(src, /t\('如需排查，请把报告编号交给帮你排查的人。'\)/)
  assert.doesNotMatch(src, /仅保存在|不会外发|请妥善保管/)
  assert.match(src, /t\('报告已保存到这台电脑'\)/)
  assert.match(src, /r\.upload_status === 'failed'.*t\('上传没成功，报告已保存在这台电脑上'\).*retry: true, local: true/)
})

test('导入、恢复、重置、删除和磁盘空间使用「这台电脑」', () => {
  const want = [
    '用之前下载的 .zip 替换当前数据。Familiar 会先在这台电脑上自动备份。',
    '替换前会先在这台电脑上自动备份当前数据。登录的设备、服务和权限设置不受影响。',
    '重置前会自动备份。已登录的设备、服务、权限、模型和连接设置都会保留。',
    '的备份会从这台电脑上删除，删除后无法用它恢复。',
    'Familiar 占用 {0}，这台电脑还剩 {1}',
  ]
  const copy = copyLiterals('src/pages/DataControls.tsx').map((x) => x.text)
  for (const line of want) assert.ok(copy.some((x) => x.includes(line)), `备份/恢复/重置页少了一句：${line}`)
  const src = rd('src/pages/DataControls.tsx')
  assert.equal(src.match(/\{restoreNote\}/g)?.length, 2)
  assert.ok(src.includes("choice === 'restore_backup' ? [ui.body[0], restoreNote] : ui.body"))
  assert.ok(rd('src/lib/dataOps.ts').includes("t('覆盖前会在这台电脑上自动备份当前数据。已登录的设备、服务和权限设置不受影响。')"))
  assert.ok(rd('src/lib/legal.ts').includes("t('聊天、记忆和文件保存在你自己的电脑上。')"))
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

  // ② Android 独立资源快照
  const zh = read(ZH, 'strings_data.xml') + read(ZH, 'strings_recovery.xml')
  const en = read(EN, 'strings_data.xml') + read(EN, 'strings_recovery.xml')
  for (const [id, chinese, english] of [
    ['dc_import_desc', '用之前下载的压缩包恢复数据。', 'Restore your data from a downloaded ZIP file.'],
    ['dc_import_body2', '恢复前，Familiar 会在这台电脑上自动备份当前数据。已登录的设备、服务和权限设置不受影响。', 'Familiar backs up your current data on this computer before restoring. Signed-in devices, services and permissions will stay the same.'],
    ['dc_reset_keep', '重置前，Familiar 会在这台电脑上自动备份数据，保留 30 天。已登录的设备、服务、权限、模型和连接设置不受影响。', 'Before resetting, Familiar backs up your data on this computer and keeps it for 30 days. Signed-in devices, services, permissions, models and connection settings will stay the same.'],
    ['ri_privacy', '报告包含应用版本、机型和系统信息。', 'The report includes the app version, phone model and system information.'],
    ['rcv_confirm_restore_2', '覆盖前，Familiar 会在这台电脑上自动备份当前数据。已登录的设备、服务和权限设置不受影响。', 'Familiar backs up your current data on this computer before replacing it. Signed-in devices, services and permissions will stay the same.'],
  ]) {
    assert.ok(zh.includes('<string name="' + id + '">' + chinese + '</string>'), id)
    assert.ok(en.includes('<string name="' + id + '">' + english + '</string>'), id)
  }
})
