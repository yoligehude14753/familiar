// 安装命令文案的唯一来源：包名是 @yoliyoli/familiar（npm 上的 familiar 是别人的 Git 工具）、命令串由常量拼、
// 旧写法能被 rewrite() 规范掉、cli 自己的文字和 package.json 都跟着这一个来源走。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import * as nodePath from 'node:path'
import {
  PACKAGE_NAME, PACKAGE_NAME_DEFAULT, INSTALL_CMD, UNINSTALL_CMD, npxCmd, rewrite, hasLegacy, resolvePackageName,
} from '../lib/install_command.mjs'
import { MESSAGES, t } from '../lib/i18n.mjs'

const CLI = nodePath.resolve(nodePath.dirname(fileURLToPath(import.meta.url)), '..')

test('包名带作用域，不是 npm 上别人的 familiar；命令名仍是 familiar', () => {
  assert.equal(PACKAGE_NAME_DEFAULT, '@yoliyoli/familiar')
  assert.match(PACKAGE_NAME, /^@[^/]+\/familiar$/)
  assert.notEqual(PACKAGE_NAME, 'familiar')
  assert.equal(INSTALL_CMD, `npx ${PACKAGE_NAME} install`)
  assert.equal(UNINSTALL_CMD, `npx ${PACKAGE_NAME} uninstall`)
  assert.equal(npxCmd('owner recovery-code'), `npx ${PACKAGE_NAME} owner recovery-code`)
  const pkg = JSON.parse(readFileSync(nodePath.join(CLI, 'package.json'), 'utf8'))
  assert.equal(pkg.name, PACKAGE_NAME_DEFAULT, 'package.json 的 name 和 install_command.mjs 必须是同一个')
  assert.deepEqual(Object.keys(pkg.bin), ['familiar'], '命令名不变：装的是新包，打的还是 familiar')
  assert.equal(pkg.publishConfig?.access, 'public', '带作用域的包不写 access=public 发布会变成私有包')
  assert.ok(!JSON.stringify(pkg).includes('npx familiar'), 'package.json 里不许再有旧命令')
})

test('产品改名只覆盖 FAMILIAR_NPM_PACKAGE，不动代码', () => {
  assert.equal(resolvePackageName({}), PACKAGE_NAME_DEFAULT)
  assert.equal(resolvePackageName({ FAMILIAR_NPM_PACKAGE: '   ' }), PACKAGE_NAME_DEFAULT)
  assert.equal(resolvePackageName({ FAMILIAR_NPM_PACKAGE: ' @other/familiar ' }), '@other/familiar')
})

test('rewrite()：旧命令被规范掉，已经对的原文不动，幂等', () => {
  const legacy = [
    'npx familiar',
    'npx familiar install',
    'npx familiar install --fresh',
    'npx familiar uninstall --yes --keep-data',
    'npx familiar owner set-passphrase --stdin',
    'npx familiar@latest install',
    '在终端里运行 `npx familiar install`。',
    'npx familiar（命令行）',
  ]
  for (const text of legacy) {
    const once = rewrite(text)
    assert.ok(once.includes(`npx ${PACKAGE_NAME}`), `${text} → ${once}`)
    assert.equal(hasLegacy(once), false, `改完不该还有旧命令：${once}`)
    assert.equal(rewrite(once), once, `rewrite 必须幂等：${once}`)
  }
  // 已经带包名的、以及名字相近的其他东西，一个字符都不动
  const already = [
    'npx @yoliyoli/familiar install',
    'npx @yoliyoli/familiar@latest install',
    'npx familiar-installer',
    'node bin/familiar.mjs',
    'npx @other/pkg install',
    'npx familiar-cli install',
  ]
  for (const text of already) assert.equal(rewrite(text), text)
})

test('rewrite()：正则字面量里的旧命令，替换时把包名的斜杠转义', () => {
  assert.equal(rewrite('/npx familiar uninstall/'), `/npx ${PACKAGE_NAME.replace('/', '\\/')} uninstall/`)
  const escaped = rewrite('/npx familiar uninstall/')
  assert.equal(new RegExp(escaped.slice(1, -1)).test(`npx ${PACKAGE_NAME} uninstall`), true, '转义后仍是能匹配新命令的合法正则')
})

test('cli 自己的文字没有手抄命令：帮助与报错都来自常量', () => {
  const usage = t('zh', 'usage') + t('en', 'usage')
  for (const cmd of [INSTALL_CMD, UNINSTALL_CMD, npxCmd('owner set-passphrase'), npxCmd('owner reset-passphrase'), npxCmd('owner recovery-code')]) {
    assert.ok(usage.includes(cmd), `帮助里缺 ${cmd}`)
  }
  assert.equal(hasLegacy(usage), false)
  for (const lang of ['zh', 'en']) {
    for (const key of ['i.script.sha.bad', 'i.fail.cat.network', 'i.fail.cat.disk', 'i.fail.cat.other']) {
      const text = t(lang, key, { got: 'x' })
      assert.ok(text.includes(`npx ${PACKAGE_NAME}`), `${lang}/${key} 里的命令不是来自常量：${text}`)
      assert.equal(hasLegacy(text), false)
    }
  }
  // 文字表里不许再出现手写的完整命令（只许出现拼装用的常量引用）
  const raw = readFileSync(nodePath.join(CLI, 'lib', 'i18n.mjs'), 'utf8')
  assert.equal(/npx\s+@?[a-z@][\w./-]*\s+(install|uninstall)/.test(raw), false, 'i18n.mjs 里还有手抄的命令串')
  for (const lang of ['zh', 'en']) assert.ok(Object.keys(MESSAGES[lang]).length > 0)
})
