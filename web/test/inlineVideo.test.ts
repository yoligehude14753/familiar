// 干什么：视频成果原地播放（docs/design/inline-video.md）的纯逻辑——哪些文件内嵌播放；一条消息有成片时其余文件卡怎么折叠、折叠行数字怎么算。
// 怎么跑（仓库根）：web/test/run_all.sh inlineVideo
// 需要：web/node_modules；不连 Core。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { foldCount, isInlineVideo, isVideoCard, splitProcess } from '../src/lib/inlineVideo'

const file = (name: string, over: Record<string, unknown> = {}) => ({ kind: 'file', presentation_id: 'p_' + name, data: { artifact_id: 'a_' + name, name, ...over } })

test('内嵌播放的只有 mp4 / m4v / mov / webm（要有地址）；mkv、avi、音频、图片不算', () => {
  for (const n of ['x.mp4', 'X.MP4', 'a.m4v', 'a.mov', 'a.webm']) assert.equal(isInlineVideo({ artifact_id: 'a', name: n }), true, n)
  assert.equal(isInlineVideo({ artifact_id: 'a', ext: 'mp4' }), true)
  for (const n of ['x.mkv', 'x.avi', 'x.mp3', 'x.jpg', 'README']) assert.equal(isInlineVideo({ artifact_id: 'a', name: n }), false, n)
  assert.equal(isInlineVideo({ name: 'x.mp4' }), false) // 没有可取的地址
  assert.equal(isInlineVideo(null), false)
  assert.equal(isInlineVideo({ path: 'outputs/卡点成片/成片.mp4', file_id: 'f1' }), true) // 只有 path 也能认后缀
})

test('消息里有成片：其余文件卡（json / md / jpg / docx / 清单卡）全进折叠，成片和非文件卡原样留着，相对顺序不变', () => {
  const ps = [file('scan.json'), file('成片15秒.mp4'), file('plan.md'), file('接触表.jpg', { viewer: 'image' }), file('署名.docx'), { kind: 'image', data: { images: [] } },
    file('README'), { kind: 'file', data: { viewer: 'bundle', count: 7 } }, { kind: 'option', data: {} }]
  const { keep, fold } = splitProcess(ps)
  assert.deepEqual(keep.map((p) => p.kind + ':' + (p.data?.name ?? '')), ['file:成片15秒.mp4', 'image:', 'option:'])
  assert.deepEqual(fold.map((p) => p.data?.name ?? 'bundle'), ['scan.json', 'plan.md', '接触表.jpg', '署名.docx', 'README', 'bundle'])
  assert.equal(foldCount(fold), 5 + 7) // 清单卡按它背后的 7 个算
})

test('多个成片都内嵌；没有成片就什么都不折叠（单独的 docx / jpg 照旧是文件卡 / 图片）', () => {
  const two = splitProcess([file('a.mp4'), file('b.webm'), file('log.json')])
  assert.deepEqual(two.keep.map((p) => p.data.name), ['a.mp4', 'b.webm'])
  assert.equal(two.fold.length, 1)
  const none = [file('报告.docx'), file('图.jpg', { viewer: 'image' }), file('clip.mkv')]
  const r = splitProcess(none)
  assert.equal(r.keep.length, 3); assert.equal(r.fold.length, 0)
  assert.equal(isVideoCard(file('x.mkv')), false)
  assert.equal(isVideoCard({ kind: 'image', data: { name: 'x.mp4', artifact_id: 'a' } }), false) // 只认文件卡
})

test('折叠数至少算 1：清单卡没给 count 也不会写成 0 个', () => {
  assert.equal(foldCount([{ kind: 'file', data: { viewer: 'bundle' } }]), 1)
  assert.equal(foldCount([]), 0)
})
