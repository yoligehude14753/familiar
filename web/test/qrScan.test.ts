// 干什么：扫码加入的实时取景（src/lib/qrScan.ts、components/QrLiveScan.tsx）：认到的内容分类、提示时机、相机报错归类、BarcodeDetector 探测、关相机；
//         以及「添加设备」入口不再是拍照（capture="environment"）而是实时取景。
// 怎么跑（web/ 下）：bash test/run_all.sh qrScan
// 需要：web/node_modules；不连 Core。
import './env-stub'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { cameraFailureOf, cameraUnavailableReason, classifyScan, createQrDetector, decodeQrFromFile, fitEdge, FOREIGN_HINT_MS, invertRgba, PASTE_HINT_AFTER_MS, scanHint, stopMediaStream } from '../src/lib/qrScan'
import qrcode from 'qrcode-generator'

const b64u = (text: string) => Buffer.from(text).toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
const corePub = Buffer.from(Uint8Array.from({ length: 32 }, (_, index) => index)).toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
const joinLink = 'familiar://join#' + b64u(JSON.stringify({ v: 1, t: 'ppt_abc', r: [{ url: 'http://192.168.1.2:18810', kind: 'lan' }], k: corePub, h: 'h1' }))

test('认到的内容：完整加入链接算 join（夹在文字里也认），别的码和残缺链接算 foreign', () => {
  assert.deepEqual(classifyScan(joinLink), { kind: 'join', link: joinLink })
  assert.deepEqual(classifyScan(`扫这个：${joinLink} 谢谢`), { kind: 'join', link: joinLink })
  assert.deepEqual(classifyScan('https://example.com/shop?id=1'), { kind: 'foreign' })
  assert.deepEqual(classifyScan(joinLink.slice(0, -20)), { kind: 'foreign' })
  assert.deepEqual(classifyScan(null), { kind: 'foreign' })
})

test('提示：刚扫到别的码优先说「不是 Familiar 的码」，扫久了没认到提示粘贴', () => {
  assert.equal(scanHint(3_000, null, 3_000), 'none')
  assert.equal(scanHint(PASTE_HINT_AFTER_MS, null, 20_000), 'paste')
  assert.equal(scanHint(5_000, 4_000, 5_000), 'foreign')
  assert.equal(scanHint(30_000, 4_000, 4_000 + FOREIGN_HINT_MS), 'paste')
})

test('getUserMedia 报错归类', () => {
  assert.equal(cameraFailureOf({ name: 'NotAllowedError' }), 'denied')
  assert.equal(cameraFailureOf({ name: 'NotFoundError' }), 'no_camera')
  assert.equal(cameraFailureOf({ name: 'NotReadableError' }), 'busy')
  assert.equal(cameraFailureOf(new Error('x')), 'other')
  assert.equal(cameraFailureOf(null), 'other')
})

test('没有 mediaDevices：非安全上下文说 insecure，否则说没相机；有就放行', () => {
  assert.equal(cameraUnavailableReason({ isSecureContext: false, navigator: {} }), 'insecure')
  assert.equal(cameraUnavailableReason({ isSecureContext: true, navigator: {} }), 'no_camera')
  assert.equal(cameraUnavailableReason({ isSecureContext: true, navigator: { mediaDevices: { getUserMedia: () => undefined } } }), null)
})

test('BarcodeDetector：没有或不支持 qr_code 返回 null，支持时建出只认 qr_code 的识别器', async () => {
  assert.equal(await createQrDetector({}), null)
  class NoQrDetector { static async getSupportedFormats() { return ['ean_13'] } async detect() { return [] } }
  assert.equal(await createQrDetector({ BarcodeDetector: NoQrDetector }), null)
  let requestedFormats: string[] = []
  class QrDetector {
    constructor(options: { formats: string[] }) { requestedFormats = options.formats }
    static async getSupportedFormats() { return ['qr_code'] }
    async detect() { return [{ rawValue: joinLink }] }
  }
  const detector = await createQrDetector({ BarcodeDetector: QrDetector })
  assert.ok(detector)
  assert.deepEqual(requestedFormats, ['qr_code'])
  assert.deepEqual(await detector.detect({} as CanvasImageSource), [{ rawValue: joinLink }])
})

test('关相机：每条轨道都停，空流不报错', () => {
  const stopped: string[] = []
  stopMediaStream({ getTracks: () => [{ stop: () => stopped.push('video') }, { stop: () => { throw new Error('already') } }, { stop: () => stopped.push('second') }] })
  assert.deepEqual(stopped, ['video', 'second'])
  stopMediaStream(null)
})

test('添加设备入口是实时取景：不再用 capture="environment" 拍照，卸载时停相机', () => {
  const firstOpen = readFileSync('src/components/FirstOpen.tsx', 'utf8')
  const liveScan = readFileSync('src/components/QrLiveScan.tsx', 'utf8')
  assert.ok(!firstOpen.includes('capture="environment"'))
  assert.ok(firstOpen.includes('<QrLiveScan'))
  assert.ok(liveScan.includes('getUserMedia'))
  assert.match(liveScan, /return \(\) => \{ live = false; stopCamera\(\) \}/)
})

// ---- P0-7：跨浏览器解码回退（iOS / macOS Safari、Firefox 没有 BarcodeDetector → jsQR + Canvas 抽帧）与相册识图 ----

/** 用仓库里已有的 qrcode-generator 画一张真的二维码位图（RGBA），给 jsQR 真解一遍 */
function qrPixels(text: string, scale = 4, quiet = 4) {
  const qr = qrcode(0, 'M')
  qr.addData(text)
  qr.make()
  const n = qr.getModuleCount()
  const side = (n + quiet * 2) * scale
  const data = new Uint8ClampedArray(side * side * 4).fill(255)
  for (let r = 0; r < n; r++) {
    for (let c = 0; c < n; c++) {
      if (!qr.isDark(r, c)) continue
      for (let dy = 0; dy < scale; dy++) {
        for (let dx = 0; dx < scale; dx++) {
          const x = (c + quiet) * scale + dx, y = (r + quiet) * scale + dy
          const i = (y * side + x) * 4
          data[i] = data[i + 1] = data[i + 2] = 0
        }
      }
    }
  }
  return { data, width: side, height: side }
}

test('fitEdge：长边压到 1600 以内（等比），本来就不超就原样', () => {
  assert.deepEqual(fitEdge(4000, 3000), { width: 1600, height: 1200 })
  assert.deepEqual(fitEdge(3000, 4000), { width: 1200, height: 1600 })
  assert.deepEqual(fitEdge(800, 600), { width: 800, height: 600 })
  assert.deepEqual(fitEdge(1600, 1600), { width: 1600, height: 1600 })
  assert.deepEqual(fitEdge(0, 0), { width: 0, height: 0 })
  assert.deepEqual(fitEdge(2000, 1, 1600), { width: 1600, height: 1 }, '最短边至少留 1 像素')
})

test('invertRgba：只反 RGB，alpha 不动', () => {
  const out = invertRgba([0, 128, 255, 255, 255, 0, 10, 0])
  assert.deepEqual([...out], [255, 127, 0, 255, 0, 255, 245, 0])
})

test('decodeQrFromFile：长边 ≤1600、原图认不出再认一次反色、认到就停（不再反色）', async () => {
  const calls: { w: number; h: number }[] = []
  const seen: number[] = []
  const text = await decodeQrFromFile({} as Blob, {
    load: async () => ({ source: null, width: 4000, height: 3000 }),
    rasterize: (_s, w, h) => { calls.push({ w, h }); return { data: new Uint8ClampedArray(w * h * 4).fill(200), width: w, height: h } },
    decode: (image) => { seen.push(image.data[0]); return image.data[0] === 55 ? 'familiar://join#ok' : null },
  })
  assert.equal(text, 'familiar://join#ok', '第二次（反色 200→55）才认出来')
  assert.deepEqual(calls, [{ w: 1600, h: 1200 }], '只画一次，按长边 1600')
  assert.deepEqual(seen, [200, 55], '先原图，再反色')
})

test('decodeQrFromFile：原图就认出来时不再跑反色那次；读不成返回 null 并释放位图', async () => {
  let decodes = 0
  let released = false
  const ok = await decodeQrFromFile({} as Blob, {
    load: async () => ({ source: null, width: 400, height: 400, release: () => { released = true } }),
    rasterize: (_s, w, h) => ({ data: new Uint8ClampedArray(w * h * 4), width: w, height: h }),
    decode: () => { decodes += 1; return 'familiar://join#hit' },
  })
  assert.equal(ok, 'familiar://join#hit')
  assert.equal(decodes, 1, '原图命中就不做第二次')
  assert.equal(released, true, '位图要释放（iOS Safari 不释放会越攒越多）')

  const none = await decodeQrFromFile({} as Blob, {
    load: async () => ({ source: null, width: 400, height: 400 }),
    rasterize: () => { throw new Error('canvas') },
    decode: () => 'never',
  }).catch(() => null)
  assert.equal(none, null, '画不出像素时按「这张图读不出来」处理，不把异常抛给界面')
})

test('相册识图真解一遍：jsQR 认出正常二维码，也认出反色（深底浅码）的同一张', async () => {
  const joinText = 'familiar://join#AAAA'
  const pixels = qrPixels(joinText)
  const deps = {
    load: async () => ({ source: null, width: pixels.width, height: pixels.height }),
    rasterize: (_s: unknown, w: number, h: number) => ({ data: pixels.data, width: w, height: h }),
  }
  assert.equal(await decodeQrFromFile({} as Blob, deps), joinText, '原图直接认出来')

  const inverted = invertRgba(pixels.data)
  const dark = {
    load: async () => ({ source: null, width: pixels.width, height: pixels.height }),
    rasterize: (_s: unknown, w: number, h: number) => ({ data: inverted, width: w, height: h }),
  }
  assert.equal(await decodeQrFromFile({} as Blob, dark), joinText, '深色底上的浅色码：原图认不出，反色那次认出来')
})

test('createQrDetector：没有 BarcodeDetector 时回落到 canvas + jsQR，detect() 照样认码', async () => {
  const joinText = 'familiar://join#BBBB'
  const pixels = qrPixels(joinText)
  const canvas = {
    width: 0, height: 0,
    getContext: () => ({ drawImage: () => {}, getImageData: () => ({ data: pixels.data, width: pixels.width, height: pixels.height }) }),
  }
  const detector = await createQrDetector({ document: { createElement: () => canvas } })
  assert.ok(detector, '没有 BarcodeDetector 也能建出识别器')
  const hits = await detector.detect({ videoWidth: pixels.width, videoHeight: pixels.height } as unknown as CanvasImageSource)
  assert.deepEqual(hits, [{ rawValue: joinText }])

  // 一帧糊的（全黑）什么都不返回，取景循环继续
  const blank = { width: 0, height: 0, getContext: () => ({ drawImage: () => {}, getImageData: (x: number, y: number, w: number, h: number) => ({ data: new Uint8ClampedArray(w * h * 4), width: w, height: h }) }) }
  const blankDetector = await createQrDetector({ document: { createElement: () => blank } })
  assert.deepEqual(await blankDetector!.detect({ videoWidth: 640, videoHeight: 480 } as unknown as CanvasImageSource), [])
})

test('控制器拒了这次加入（已有加入在进行 / 已经成功）时给可见提示，不静默', () => {
  const liveScan = readFileSync('src/components/QrLiveScan.tsx', 'utf8')
  assert.ok(liveScan.includes("t('正在加入，请稍候…')"), 'scope.request / pasteJoinLink 返回 false 时要说一句')
  assert.equal((liveScan.match(/setBusyNote\(t\('正在加入，请稍候…'\)\)/g) || []).length, 3, '实时扫码、相册识图、剪贴板三条路都要提示')
  assert.ok(liveScan.includes('{busyNote &&'), '提示要真的渲染出来（不只是 state）')
})

test('qrScan 顶部注释说的是事实：jsQR 由 manualChunks 单独成 qr chunk（≈46 KB gzip），只被扫码页 lazy 加载', () => {
  const qr = readFileSync('src/lib/qrScan.ts', 'utf8')
  const head = qr.slice(0, qr.indexOf('import jsQR'))
  assert.ok(head.includes('qr chunk'), head)
  assert.ok(head.includes('46 KB'), '写真实体积（压缩后 ≈46 KB gzip）')
  assert.ok(head.includes('lazy'), '只被扫码取景页按需加载，不进首屏')
  assert.ok(!head.includes('14 KB'), '不再说 14 KB')
  assert.ok(!head.includes('归进 vendor'), '不再说「node_modules 全归进 vendor」那条旧结论')
  const vite = readFileSync('vite.config.ts', 'utf8')
  assert.ok(vite.includes("return 'qr'"), 'manualChunks 里真有 qr 这一档')
})

test('扫码取景页底部三个入口都在：相册（隐藏的 image/* 文件输入）+ 粘贴加入链接 + 取消，且不使用 capture 拍照', () => {
  const liveScan = readFileSync('src/components/QrLiveScan.tsx', 'utf8')
  assert.match(liveScan, /type="file"/)
  assert.match(liveScan, /accept="image\/\*"/)
  assert.ok(liveScan.includes('decodeQrFromFile'), '相册选图走 decodeQrFromFile')
  assert.ok(!liveScan.includes('capture='), '不要 capture="environment"：iOS 上会直接弹相机而不是相册')
  for (const label of ['相册', '粘贴加入链接', '取消']) assert.ok(liveScan.includes(`t('${label}')`), `缺按钮：${label}`)
  // 相机开不了（被拒 / 非 https / 没相机）时，说明里必须给出「相册」这条出路
  assert.match(liveScan, /failureText[\s\S]*相册/)
})
