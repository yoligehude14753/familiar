// 在 React 提交时提前派发唯一一次 load，并分别验证漏发和非当前窗口的消息。
// 由 bash test/run_all.sh artifactView 编译后在 Chromium 执行。
// 复用实际版本预览组件，仅提供文件响应，不连接 Core。
import { Profiler } from 'react'
import { createRoot } from 'react-dom/client'
import { CoreCtx } from '../src/lib/core'
import { VersionBody } from '../src/pages/ArtifactView'

const client = {
  request: async () => ({ title: 'Report', file: { name: 'report.html', size: 80, mtime: 1 } }),
  httpFetchAuth: async () => new Response('<!doctype html><html><head></head><body>Report</body></html>'),
}
const frame = (id: string) => document.querySelector<HTMLIFrameElement>(`#${id} iframe`)
const cases = ['early', 'bridge', 'foreign']
const received = new Set<string>()
let early = false

document.addEventListener('load', e => {
  if (e.isTrusted && e.target instanceof HTMLIFrameElement) e.stopImmediatePropagation()
}, true)
window.addEventListener('message', e => {
  if (e.data?.pam !== 'preview-ready') return
  const id = cases.find(key => frame(key)?.contentWindow === e.source)
  if (id) received.add(id)
  if (received.size === cases.length) document.body.dataset.parsed = 'all'
  if (id !== 'bridge') e.stopImmediatePropagation()
}, true)
function record() {
  if (!early && frame('early')) {
    early = true
    frame('early')!.dispatchEvent(new Event('load'))
  }
  document.title = JSON.stringify(cases.map(id => {
    const f = frame(id)
    return !!f && !f.classList.contains('hidden') && !f.parentElement!.querySelector('.ap-skel')
  }))
}
createRoot(document.body).render(<CoreCtx.Provider value={client as never}>
  <Profiler id="load" onRender={record}>
    {cases.map(id => <section key={id} id={id}><VersionBody id={id} n={1} /></section>)}
  </Profiler>
</CoreCtx.Provider>)
