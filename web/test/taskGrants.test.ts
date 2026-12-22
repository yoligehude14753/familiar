// 干什么：设置 › 权限「这件事里不再问」每行的文案（lib/taskGrants.ts）。不读钟点。
// 怎么跑：web/node_modules/.bin/rolldown web/test/taskGrants.test.ts --file /tmp/pam-taskGrants.test.cjs --platform node --format cjs && node --test /tmp/pam-taskGrants.test.cjs
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { taskGrantDetail, taskGrantTitle, type TaskGrant } from '../src/lib/taskGrants'

const base: TaskGrant = {
  grant_id: 'grt_1', effect: 'allow', what: 'phone', channel: 'app', risk: 'outbound', target: '微信', tool: 'channel:app', upload: false,
  how: 'batch', decided_where: '在手机上批准', task: { kind: 'phone', title: '给妈妈发照片', session_id: 's1' }, at: 1,
}

test('标题写对谁、什么动作', () => {
  assert.equal(taskGrantTitle(base), '在 微信 里发送')
  assert.equal(taskGrantTitle({ ...base, risk: 'destructive' }), '在 微信 里删除')
  assert.equal(taskGrantTitle({ ...base, what: 'send', channel: 'email', target: 'bob@example.com' }), '发邮件给 bob@example.com')
  assert.equal(taskGrantTitle({ ...base, what: 'web', channel: 'web', target: 'example.com', upload: true }), '在 example.com 上传')
  assert.equal(taskGrantTitle({ ...base, what: 'send', channel: 'sms', target: '', effect: 'deny' }), '一律拒绝：发短信')
})

test('第二行写怎么批的、这件事做完前有效', () => {
  assert.equal(taskGrantDetail(base), '点了「这件事里同类的都不再问」（在手机上批准） · 手机任务「给妈妈发照片」做完前有效')
  assert.equal(taskGrantDetail({ ...base, how: 'once', decided_where: '', task: { kind: 'chat', title: '', session_id: 'main' } }),
    '批准过一次，这件事里同类的不再逐条问 · 这一轮回复做完前有效')
  assert.equal(taskGrantDetail({ ...base, how: 'task', effect: 'deny', decided_where: '', task: { kind: 'browser', title: '', session_id: null } }),
    '选了「只对这个任务拒绝」 · 这个浏览器任务做完前有效')
})
