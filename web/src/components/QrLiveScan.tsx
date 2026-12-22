// 扫码加入的实时取景（lib/qrScan.ts）：getUserMedia 开后置相机，BarcodeDetector 连续认二维码（浏览器没有它就用 jsQR 抽帧认），
// 认到加入链接就经加入控制器（lib/joinController.ts）发起加入，不用拍照。
// 底部三个入口一律都在：[相册]（隐藏的 <input type="file" accept="image/*">，选二维码截图 → decodeQrFromFile 识别）+
// [粘贴加入链接] + [取消]。相机被拒、没有相机、页面不是 https 的局域网地址开不了相机时，照样能用相册和粘贴完成加入。
// 扫码 / 相册 / 粘贴共用这一次取景的作用域：点取消 / 卸载就关掉它，之后才回来的剪贴板读取或识别结果都不会再发起加入；同时到的两个只有第一个算。
// 关掉 / 卸载 / 认到时一律停掉相机。
// 认到了但控制器没接这次加入（已有一次加入在进行 / 已经成功）时给一句可见提示，不静默丢掉。
import { useEffect, useRef, useState } from 'react'
import { t } from '../lib/i18n'
import { Dialog } from './ui'
import { Icon } from './Icon'
import { pasteJoinLink, type JoinController, type JoinScope } from '../lib/joinController'
import { cameraFailureOf, cameraUnavailableReason, classifyScan, createQrDetector, decodeQrFromFile, scanHint, stopMediaStream, type CameraFailure, type ScanHint } from '../lib/qrScan'

const DETECT_INTERVAL_MS = 250

type ScanState = { phase: 'starting' } | { phase: 'scanning' } | { phase: 'unsupported' } | { phase: 'failed'; failure: CameraFailure }

function failureText(failure: CameraFailure): string {
  switch (failure) {
    case 'denied': return t('没有相机权限，拍不了码。可以在浏览器地址栏旁的网站设置里允许使用相机，再点「重新扫码」；也可以点「相册」选一张二维码截图，或粘贴加入链接。')
    case 'no_camera': return t('这台设备上没找到可用的相机，点「相册」选一张二维码截图，或粘贴加入链接。')
    case 'busy': return t('相机被别的应用占用了，关掉它后点「重新扫码」；也可以点「相册」选一张二维码截图，或粘贴加入链接。')
    case 'insecure': return t('这个页面不是 https 打开的，浏览器不让用相机。点「相册」选一张二维码截图，或粘贴加入链接。')
    default: return t('相机没能打开，可以点「重新扫码」再试；也可以点「相册」选一张二维码截图，或粘贴加入链接。')
  }
}

function hintText(hint: ScanHint): string {
  if (hint === 'foreign') return t('这个二维码不是 Familiar 的加入码，请扫电脑「添加手机或电脑」页里的那个')
  if (hint === 'paste') return t('还没识别到？离近一点、让二维码占满框，也可以点「相册」选截图，或点「粘贴加入链接」')
  return t('把二维码放进框里，会自动识别')
}

export function QrLiveScan({ controller, onJoinStarted, onPasteManually, onClose }: {
  /** 页面的加入控制器：认到 / 粘贴到的链接只能经它发起加入 */
  controller: JoinController
  /** 加入已由这次取景发起（认到 / 相册识别 / 从剪贴板读到）：页面关掉取景、显示「正在连接」 */
  onJoinStarted: (link: string) => void
  /** 剪贴板读不到时：关掉取景，让用户在输入框里手动粘贴 */
  onPasteManually: () => void
  onClose: () => void
}) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const [scanState, setScanState] = useState<ScanState>({ phase: 'starting' })
  const [hint, setHint] = useState<ScanHint>('none')
  const [attempt, setAttempt] = useState(0)
  const [albumBusy, setAlbumBusy] = useState(false)
  const [albumMsg, setAlbumMsg] = useState('')
  /** 识别成功了、但控制器没接这次加入（已有一次加入在进行 / 已经成功）：必须说一句，不能静静什么都不发生 */
  const [busyNote, setBusyNote] = useState('')
  const onJoinStartedRef = useRef(onJoinStarted)
  onJoinStartedRef.current = onJoinStarted
  const scopeRef = useRef<JoinScope | null>(null)
  /** 相册识别完之前取景已经关了 / 取消过：迟到的结果不再发起加入 */
  const albumSeq = useRef(0)

  // 作用域的 effect 要排在相机 effect 前面：React 按声明顺序跑 effect，相机 effect 里要拿到它
  useEffect(() => {
    const scope = controller.openScope()
    scopeRef.current = scope
    return () => { scope.close(); if (scopeRef.current === scope) scopeRef.current = null }
  }, [controller])

  useEffect(() => {
    const scope = scopeRef.current
    let live = true
    let stream: MediaStream | null = null
    let timer: ReturnType<typeof setInterval> | undefined
    let detecting = false
    let foreignSeenAt: number | null = null
    const stopCamera = () => { if (timer) clearInterval(timer); timer = undefined; stopMediaStream(stream); stream = null }

    const start = async () => {
      setScanState({ phase: 'starting' }); setHint('none'); setBusyNote('')
      const unavailable = cameraUnavailableReason()
      if (unavailable) { setScanState({ phase: 'failed', failure: unavailable }); return }
      const detector = await createQrDetector()
      if (!live) return
      if (!detector) { setScanState({ phase: 'unsupported' }); return }
      try {
        stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false })
      } catch (error) {
        if (live) setScanState({ phase: 'failed', failure: cameraFailureOf(error) })
        return
      }
      if (!live) { stopCamera(); return }
      const video = videoRef.current
      if (!video) { stopCamera(); setScanState({ phase: 'failed', failure: 'other' }); return }
      video.srcObject = stream
      try { await video.play() } catch { /* muted + playsInline 下 autoplay 会自己起来 */ }
      if (!live) { stopCamera(); return }
      setScanState({ phase: 'scanning' })
      // 「久扫不到」从画面出来才开始算：等权限弹窗、开相机的时间不算
      const scanningStartedAt = Date.now()
      timer = setInterval(() => {
        const now = Date.now()
        setHint(scanHint(now - scanningStartedAt, foreignSeenAt, now))
        if (detecting || video.readyState < 2) return
        detecting = true
        detector.detect(video).then((codes) => {
          if (!live || !scope || scope.signal.aborted) return
          for (const code of codes) {
            const hit = classifyScan(code.rawValue)
            if (hit.kind === 'join') {
              live = false; stopCamera()
              // 认到了但控制器没接（已有一次加入在进行 / 已经成功）：说一句，别让用户以为码扫坏了
              if (scope.request(hit.link)) onJoinStartedRef.current(hit.link)
              else setBusyNote(t('正在加入，请稍候…'))
              return
            }
            foreignSeenAt = Date.now()
          }
        }).catch(() => { /* 这一帧认不了，下一帧再来 */ }).finally(() => { detecting = false })
      }, DETECT_INTERVAL_MS)
    }

    void start()
    return () => { live = false; stopCamera() }
  }, [attempt])

  const pasteFromClipboard = async () => {
    const scope = scopeRef.current
    if (!scope) return
    setBusyNote('')
    const pasted = await pasteJoinLink(scope)
    if (pasted.result === 'joining' && pasted.link) onJoinStartedRef.current(pasted.link)
    else if (pasted.result === 'no_link') onPasteManually()
    // scope.request 返回 false：已有一次加入在进行 / 已经成功（pasteJoinLink 折成 'ignored'）。同样要看得见
    else if (pasted.result === 'ignored') setBusyNote(t('正在加入，请稍候…'))
  }

  /** [相册]：选一张二维码截图（微信 / 相册里的图）→ 长边 ≤1600 解码，原图 + 反色各认一次。
   *  相机开不了（被拒 / 非 https / 没相机 / 浏览器不认码）时这是唯一能完成加入的路，所以无条件渲染。 */
  const pickFromAlbum = async (file: File | null | undefined) => {
    if (!file) return
    const scope = scopeRef.current
    if (!scope) return
    const seq = ++albumSeq.current
    setAlbumBusy(true); setAlbumMsg(t('正在识别这张图…'))
    try {
      const text = await decodeQrFromFile(file)
      if (seq !== albumSeq.current || scope.signal.aborted) return
      const hit = classifyScan(text)
      if (hit.kind === 'join') {
        if (scope.request(hit.link)) { onJoinStartedRef.current(hit.link); return }
        setBusyNote(t('正在加入，请稍候…')); return
      }
      setAlbumMsg(!text
        ? t('这张图里没找到二维码。换一张清楚点的截图，或点「粘贴加入链接」。')
        : t('这张图里的二维码不是 Familiar 的加入码，请选电脑「添加手机或电脑」页那张二维码的截图。'))
    } catch {
      if (seq === albumSeq.current) setAlbumMsg(t('这张图读不出来，换一张试试，或点「粘贴加入链接」。'))
    } finally { if (seq === albumSeq.current) setAlbumBusy(false) }
  }

  // 先关作用域再通知页面：取消之后、页面卸掉取景之前回来的剪贴板读取 / 相册识别也不算数
  const cancel = () => { albumSeq.current += 1; scopeRef.current?.close(); onClose() }

  const failed = scanState.phase === 'failed' || scanState.phase === 'unsupported'
  return (
    <Dialog title={t('扫电脑上的二维码')} variant="scan-join" onClose={cancel}>
      <div className="qr-scan">
        {/* 失败时只藏起来不卸掉：点「重新扫码」时 effect 立刻要拿到 video */}
        <div className="qr-scan-view" hidden={failed}>
          <video ref={videoRef} className="qr-scan-video" muted playsInline autoPlay aria-hidden="true" />
          <div className="qr-scan-frame" aria-hidden="true" />
        </div>
        <p className="t-body qr-scan-note" role="status">
          {scanState.phase === 'unsupported' ? t('这个浏览器不支持实时识别二维码，点「相册」选一张二维码截图，或粘贴加入链接。')
            : scanState.phase === 'failed' ? failureText(scanState.failure)
            : scanState.phase === 'starting' ? t('正在打开相机…')
            : hintText(hint)}
        </p>
        {albumMsg && <p className="t-caption qr-scan-album-msg" role="status">{albumMsg}</p>}
        {busyNote && <p className="t-caption qr-scan-album-msg" role="status">{busyNote}</p>}
        {/* 相册入口：accept="image/*" 只挑图，不弹相机（capture 不给，iOS 上才会走「照片图库」） */}
        <input ref={fileRef} type="file" accept="image/*" className="qr-scan-file" style={{ display: 'none' }} aria-hidden="true" tabIndex={-1}
          onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ''; void pickFromAlbum(f) }} />
        <div className="qr-scan-actions">
          {scanState.phase === 'failed' && scanState.failure !== 'insecure' && scanState.failure !== 'no_camera' && (
            <button className="btn" onClick={() => setAttempt((count) => count + 1)}><Icon name="retry" size={16} />{t('重新扫码')}</button>
          )}
          <button className="btn" disabled={albumBusy} onClick={() => fileRef.current?.click()}><Icon name="image" size={16} />{albumBusy ? t('正在识别…') : t('相册')}</button>
          <button className={failed ? 'btn primary' : 'btn'} onClick={() => void pasteFromClipboard()}><Icon name="link" size={16} />{t('粘贴加入链接')}</button>
          <button className="btn ghost" onClick={cancel}>{t('取消')}</button>
        </div>
      </div>
    </Dialog>
  )
}
