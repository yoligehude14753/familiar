// 干什么：报告问题的上传开关（D8）—— 只有配置了报告上传（reports.config.upload_configured）才露开关、默认勾选；
//   提交后按回包说清楚是「已上传」「上传没成功（可重试）」还是「只在这台电脑」；自托管不装假开关，就一行实话。
//   顺手守两条不能被顺手改掉的东西：ChatGPT 导出指引（582 行）保持原文、页面文案里不再出现「数据控制」。
// 怎么跑（web/ 下）：bash test/run_all.sh reportUpload
// 需要：web/node_modules；服务端渲染 + 假 Core，不连 Core。
import './env-stub'
import './dom-stub'
import './purify-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { createElement as h } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { ReportUploadSwitch, uploadLine } from '../src/pages/DataControls'

const rd = (p: string) => readFileSync([resolve('web', p), resolve(p)].find((x) => existsSync(x))!, 'utf8')
const src = rd('src/pages/DataControls.tsx')
const textOf = (html: string) => html.replace(/<[^>]*>/g, '')
const render = (configured: boolean, on = true) =>
  renderToStaticMarkup(h(ReportUploadSwitch, { configured, on, disabled: false, onChange: () => {} }))

test('配置了报告上传：露开关，默认勾选，说清实际上传范围', () => {
  const html = render(true)
  assert.match(html, /role="switch"/)
  assert.match(html, /aria-checked="true"/)
  const text = textOf(html)
  assert.match(text, /同步上传报告给 Familiar 团队排查/)
  assert.match(text, /上传描述、所选运行记录和附件，报告总计不超过 20 MB。/)
  assert.doesNotMatch(text, /上传失败/)
  assert.doesNotMatch(src, /记录中的已知密码和密钥会被遮盖/)
  assert.doesNotMatch(text, /不含聊天内容与密钥|脱敏|本机|这台电脑/)
})

test('自托管（没配上传）：编辑态不给假开关，也不提前宣称报告已保存', () => {
  const html = render(false)
  assert.doesNotMatch(html, /role="switch"/)
  assert.equal(textOf(html), '')
  assert.doesNotMatch(html, /报告已保存/)
})

test('回包说人话：上传了 / 上传失败可重试 / 只在这台电脑', () => {
  assert.deepEqual(uploadLine({ upload_configured: true, upload_status: 'uploaded' }, true),
    { text: '报告已上传给 Familiar 团队排查', retry: false, local: false })
  const bad = uploadLine({ upload_configured: true, upload_status: 'failed', error: 'oss http 403 stack…' }, true)
  assert.equal(bad.retry, true) // 失败给「重试上传」
  assert.equal(bad.local, true) // 报告本身还在这台电脑
  assert.equal(bad.text, '上传没成功，报告已保存在这台电脑上')
  assert.doesNotMatch(bad.text, /oss|403/, ) // Core 的原话（英文/内部细节）不上界面
  assert.deepEqual(uploadLine({ upload_configured: false }, true),
    { text: '报告已保存到这台电脑', retry: false, local: true })
  assert.deepEqual(uploadLine({ upload_configured: true, upload_status: 'skipped' }, true),
    { text: '这次没有上传，报告已保存在这台电脑上', retry: false, local: true })
  // 没勾：说清这次没传，别让用户以为传上去了
  assert.equal(uploadLine({ upload_configured: true }, false).retry, false)
  // 勾了但回包没给状态：可以再试一次
  assert.equal(uploadLine({ upload_configured: true }, true).retry, true)
})

test('开关的样子来自 reports.config，提交带上 upload，失败能重试上传', () => {
  assert.match(src, /useQuery<\{ upload_configured\?: boolean \}>\('reports\.config', \{\}\)/)
  assert.match(src, /const configured = cfg\.data\?\.upload_configured === true/)
  assert.match(src, /const \[upload, setUpload\] = useState\(true\)/)
  assert.match(src, /const asked = configured && upload/)
  assert.match(src, /upload: asked/)
  assert.match(src, /'reports\.upload', \{ report_id: reportId \}/)
  assert.match(src, /t\('重试上传'\)/)
  // 老 Core 没有这条只读路由时按「没配」处理：不出开关
  assert.match(src, /\{!cfg\.loading && <ReportUploadSwitch configured=\{configured\}/)
})

test('不顺手改坏的两处：ChatGPT 导出指引照旧、页面文案里没有「数据控制」', () => {
  assert.match(src, /在 ChatGPT 的设置 › 数据控制里导出数据，把收到的 \.zip 上传到这里。目前支持：ChatGPT。/)
  assert.doesNotMatch(src, /t\('数据控制'\)/)
  assert.match(src, /设置 › 备份与重置、报告问题/)
})
