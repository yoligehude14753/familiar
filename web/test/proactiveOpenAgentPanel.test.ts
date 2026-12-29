// 干什么：「设置 › 主动消息 › 在聊天里调整」点下去要打开右侧 mili 的 AgentPanel（头像/蛋壳衣橱/记忆/说话方式/身份/关于你），
//   而不是只跳主聊天。回归点：ProactiveSettings 保留草稿预填，并写入一次性 sessionStorage 标记 + 派发 pam:open-agent-panel；
//   TopBar 监听事件、挂载时消费标记并立刻清掉（覆盖 go('chat') 后 TopBar 才挂载、事件先丢的情况）。
// 怎么跑（web/ 下）：bash test/run_all.sh proactiveOpenAgentPanel
// 需要：web/node_modules；源码契约检查，不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

const read = (...p: string[]) => readFileSync(join(process.cwd(), ...p), 'utf8')
const proactive = read('src', 'pages', 'ProactiveSettings.tsx')
const topbar = read('src', 'components', 'TopBar.tsx')

test('在聊天里调整：仍写主聊天草稿，并写一次性打开面板标记、跳聊天后派发打开面板与聚焦事件', () => {
  assert.ok(proactive.includes("sessionStorage.setItem('pam.draft.' + MAIN, PREFILL)"), '保留草稿预填')
  assert.ok(proactive.includes("sessionStorage.setItem('pam.open_agent_panel', '1')"), '写一次性标记')
  const click = proactive.slice(proactive.indexOf("t('在聊天里调整')") - 500, proactive.indexOf("t('在聊天里调整')") + 100)
  assert.ok(click.includes("go('chat')"), '照旧跳主聊天')
  assert.ok(click.includes("pam:open-agent-panel"), '派发打开面板事件')
  assert.ok(click.includes("pam:focus-composer"), '仍派发聚焦输入框事件')
  assert.ok(/setTimeout\s*\(\s*\(\)\s*=>\s*\{[\s\S]*pam:open-agent-panel[\s\S]*pam:focus-composer[\s\S]*\}\s*,\s*80\s*\)/.test(click),
    '两个事件都在 80ms 定时器里派发（同样覆盖面板刚挂载的时序）')
  assert.ok(proactive.indexOf("sessionStorage.setItem('pam.open_agent_panel', '1')") < proactive.indexOf("go('chat')"), '先写标记再跳转，避免错过挂载检查')
})

test('TopBar：监听 pam:open-agent-panel，挂载时消费一次性标记并立刻清掉，随后打开右侧 AgentPanel', () => {
  assert.ok(topbar.includes("addEventListener('pam:open-agent-panel'"), '监听全局打开面板事件')
  assert.ok(topbar.includes("removeEventListener('pam:open-agent-panel'"), '卸载时移除监听')
  assert.ok(topbar.includes("sessionStorage.getItem('pam.open_agent_panel')"), '挂载时检查一次性标记')
  assert.ok(topbar.includes("sessionStorage.removeItem('pam.open_agent_panel')"), '读到后立刻清掉标记')
  assert.ok(/const onOpen\s*=\s*\(\)\s*=>\s*setPanel\(true\)/.test(topbar), '事件处理打开面板')
  assert.ok(/if\s*\(open\)\s*setPanel\(true\)/.test(topbar), '挂载读到标记也打开面板')
  assert.ok(topbar.includes('{panel && <AgentPanel'), '面板仍是右侧 mili 的 AgentPanel')
})

test('主动消息页不再重复偏好摘要，聊天调整入口保留；宽屏由设置侧栏负责返回', () => {
  assert.ok(!proactive.includes('s.noted_preferences') && !proactive.includes('showAll') && !proactive.includes("t('mili 记下的偏好')"), '不再把偏好摘要重复画在底部')
  assert.ok(proactive.includes("t('在聊天里调整')"), '聊天调整入口保留')
  assert.match(proactive, /const wide = useSettingsDirectory\(\)/)
  assert.match(proactive, /\{wide \? <span aria-hidden \/> : <button className="set-back"/)
  assert.match(proactive, /setTimeout\(\(\) => setExpiryTick/)
})
