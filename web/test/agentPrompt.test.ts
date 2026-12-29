// 干什么：「复制给 AI 助手，让它帮我装好」那段话的单测（lib/agentPrompt.ts）：两类用户、两种语言、带不带加入码 / 口令；
//         复制出去的是一句话 + 文档链接 + 精简步骤正文，和 site/agent-prompt/*.md 一字不差；四端生成物和来源一致（gen.py --check）。
// 怎么跑（从仓库根）：npx --prefix web rolldown web/test/agentPrompt.test.ts --file /tmp/agentPrompt.test.mjs --platform node && node --test /tmp/agentPrompt.test.mjs
// 需要：web/node_modules、python3；不依赖 React、Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { AGENT_TEXT } from '../src/lib/agentPromptText'
import { agentPrompt, docUrl } from '../src/lib/agentPrompt'

const src = (kind: string, lang: string) => readFileSync(`site/agent-prompt/${kind}.${lang}.md`, 'utf8').split('\n---\n').map((p) => p.replace(/^\n+|\n+$/g, ''))

test('文档地址：中文 ai-*.md，英文 ai-*.en.md，都在公开站点 /download 下', () => {
  assert.equal(docUrl('server', 'zh'), 'https://familiar.yoliyoli.uk/download/ai-server.md')
  assert.equal(docUrl('server', 'en'), 'https://familiar.yoliyoli.uk/download/ai-server.en.md')
  assert.equal(docUrl('join', 'zh'), 'https://familiar.yoliyoli.uk/download/ai-join.md')
  assert.equal(docUrl('join', 'en'), 'https://familiar.yoliyoli.uk/download/ai-join.en.md')
})

test('生成物与来源一致，复制的操作步骤使用当前按钮名且不暴露内部说明', () => {
  for (const kind of ['server', 'join'] as const) for (const lang of ['zh', 'en'] as const) {
    const [head, , body] = src(kind, lang)
    const text = agentPrompt(kind, lang)
    const generated = AGENT_TEXT[kind + '.' + lang]
    assert.equal(generated.head, head)
    assert.equal(generated.body, body.replace('{url}', docUrl(kind, lang)))
    assert.equal(text, head + '\n\n' + generated.body)
    assert.doesNotMatch(text, /\bHosts?\b|pam-core\.log|pam-solo|PAM_CLAIM=|Core 已就绪|\u2019/)
    assert.ok(text.includes(lang === 'en' ? 'Connect to my existing Agent Computer' : '连接我已有的 Agent Computer'))
    assert.ok(text.includes(lang === 'en' ? 'Make this computer my Agent Computer' : '将这台电脑设为我的 Agent Computer'))
    assert.ok(text.includes(docUrl(kind, lang) + ' '), '链接后面留空格，免得助手把标点当成网址')
    assert.ok(text.length > 2500 && text.length < 9000, `${kind}.${lang} 长度 ${text.length}`)
  }
  assert.match(agentPrompt('server', 'zh'), /bash -c "\$\(curl -fsSL https:\/\/familiar\.yoliyoli\.uk\/install\)"/)
  assert.match(agentPrompt('join', 'en'), /channel=en/)
})

test('设置中的说明和 SSH 错误处理不把旧提示词写进代码，即使运行时从未匹配也会进入产物', () => {
  for (const file of ['agentPrompt', 'agentPromptText', 'ownMachineSsh']) {
    assert.doesNotMatch(readFileSync('web/src/lib/' + file + '.ts', 'utf8'), /\bHosts?\b|Core 已就绪|PAM_CLAIM=|pam-solo/, file)
  }
})

test('自己有服务器：生成了安装命令就整条带上', () => {
  const cmd = `PAM_CLAIM='ab12' bash -c "$(curl -fsSL https://familiar.yoliyoli.uk/install)" -- --join J-ABCD1234`
  const withCmd = agentPrompt('server', 'zh', { command: cmd })
  assert.ok(withCmd.includes('30 分钟内有效，装好后我这边的 Familiar 页面会自己连上）：\n' + cmd + '\n\n最新版步骤在 https://familiar.yoliyoli.uk/download/ai-server.md '))
  assert.match(agentPrompt('server', 'en', { command: cmd }), /30 minutes[^\n]*\n[^\n]*J-ABCD1234\n\nThe latest steps are at https:\/\/familiar\.yoliyoli\.uk\/download\/ai-server\.en\.md /)
})

test('用别人的：口令原样放在开头那句里，空白不算有', () => {
  assert.ok(agentPrompt('join', 'zh', { have: ' FAMILIAR-7KQ2-M9XD-4HTP-R3WB ' }).startsWith('请帮我在这台电脑上装好 Familiar，并用我手里的这个连上：FAMILIAR-7KQ2-M9XD-4HTP-R3WB\n'))
  assert.equal(agentPrompt('join', 'zh', { have: '  ' }), agentPrompt('join', 'zh'))
  assert.ok(agentPrompt('join', 'en', { have: 'familiar://join#abc' }).startsWith('Please install Familiar on this computer and connect it with this: familiar://join#abc\n'))
})

test('四端生成物（web / site / Mac / Android）和 site/agent-prompt/*.md 一致', () => {
  execFileSync('python3', ['site/agent-prompt/gen.py', '--check'], { stdio: 'pipe' })
})
