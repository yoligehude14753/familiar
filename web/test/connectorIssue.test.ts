// 干什么：服务页 MCP 服务的问题合成一句人话（lib/connectorIssue.ts，规则同 Android ConnectorIssue.kt）。
// 怎么跑：web/node_modules/.bin/rolldown web/test/connectorIssue.test.ts --file /tmp/pam-connectorIssue.test.cjs --platform node --format cjs && node --test /tmp/pam-connectorIssue.test.cjs
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { issueLine } from '../src/lib/connectorIssue'

test('没有问题不出句子', () => {
  assert.equal(issueLine(undefined), null)
  assert.equal(issueLine([]), null)
})

test('没启动：按原因说人话，缺依赖叫人升级', () => {
  assert.equal(issueLine([{ code: 'sdk_missing', text: "No module named 'mcp'" }]), '没启动：缺少依赖，请升级 Familiar')
  assert.equal(issueLine([{ code: 'start_failed', reason: 'command_not_found', text: 'x' }]), '没启动：找不到服务程序')
  // 这台电脑没装 uvx / uv（免费机票要它拉）：不写「找不到启动命令」这种内部话，指路到设置
  assert.equal(issueLine([{ code: 'start_failed', reason: 'runtime_missing', text: 'x' }]),
    '没启动：Agent Computer 缺少运行组件，请查看设置 › 关于 › 开发者选项')
  assert.equal(issueLine([{ code: 'start_failed', reason: 'weird', text: 'x' }]), '没启动：服务出错，详情见日志')
  assert.equal(issueLine([{ code: 'disconnected', reason: 'handshake' }]), '已断开：服务退出了或连接中断了')
})

test('工具没加载：按原因数个数，不列原话', () => {
  const dup = { code: 'dup_tool', tool: 'get-user', other: 'GetUser', text: '工具「get-user」…' }
  assert.equal(issueLine([dup, { ...dup, tool: 'b' }]), '有 2 个工具因为名字重复没加载')
  assert.equal(issueLine([dup, { code: 'tool_failed', tool: 'z' }]), '有 1 个工具因为名字重复没加载，另有 1 个没能加载')
  assert.equal(issueLine([{ code: 'tool_failed', tool: 'z' }]), '有 1 个工具没能加载')
})

test('服务名重复、没有工具', () => {
  assert.equal(issueLine([{ code: 'dup_server', other: 'my-server' }]), '没加载：和「my-server」的名字重复')
  assert.equal(issueLine([{ code: 'no_tools' }]), '没加载：这个服务没有提供任何工具')
})

test('起不来比工具问题优先；旧 Core 的字符串也不崩', () => {
  assert.equal(issueLine([{ code: 'dup_tool' }, { code: 'sdk_missing' }]), '没启动：缺少依赖，请升级 Familiar')
  assert.equal(issueLine(['something odd']), '有问题，详情见日志')
})
