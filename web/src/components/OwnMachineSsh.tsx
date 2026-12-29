// OwnMachine SSH 向导（React）：Mac / Android 原生壳声明 ownmachine.ssh.start 时用这一套界面替代已退役的 SwiftUI / Compose 原生页。
// 表单（host / user / port / 密钥或密码）→ 6 步安装进度（onOwnMachine 推送 + 状态快照）→ 引擎检测 / 安装 / 模型接入 → 就绪。
// 所有状态由 lib/ownMachineSsh.ts 归一（兼容 Mac 完整快照与 Android 部分进度）；原生只做 SSH / 安装 / 引擎服务。
import { useCallback, useEffect, useRef, useState } from 'react'
import { isAndroidShell } from '../lib/bridge'
import { go } from '../lib/core'
import { t } from '../lib/i18n'
import { Icon } from './Icon'
import { FailDetails, toast } from './ui'
import {
  candidateTitle, emptySshForm, emptySshStatus, engineDisplayName, engineModelLabel,
  enginePlanButtonText, engineStateText, formFromPending, formReady, friendlySshError, isHostFingerprintMismatch,
  isNeedPassword, mergeSshEvent, modelLinkText, normalizeSshErrorCode, sshCancel, sshContinueWithoutModel, sshEngineCancel,
  sshEngineInstall, sshEnginePlan, sshEngineSkip, sshEngineStart, sshFinish, sshForgetPending, sshModelLink,
  sshModelTest, sshRetry, sshStart, sshStatus, sshSubmitPassword, sshTrustHostKey, sshStepEstimates, sshStepLabels,
  subscribeOwnMachineSsh, type SshCandidate, type SshForm, type SshFriendlyError,
  type SshModelLink, type SshModelTestResult, type SshStatus,
} from '../lib/ownMachineSsh'

function noop() { /* 测试 / 只读展示用空操作 */ }

function ErrorBlock({ err, className = '' }: { err: SshFriendlyError | null | undefined; className?: string }) {
  if (!err) return null
  return (
    <div className={`om-ssh-alert ${className}`} role="alert">
      <p className="t-body om-bad">{err.line}</p>
      {err.detail ? <FailDetails detail={err.detail} /> : null}
    </div>
  )
}

function StepList({ status, failed }: { status: SshStatus; failed: boolean }) {
  const labels = sshStepLabels()
  const estimates = sshStepEstimates()
  return (
    <ol className="om-ssh-steps" aria-label={t('安装进度')}>
      {labels.map((label, i) => {
        const done = i < status.step || (i === status.step && status.stepState === 'done')
        const current = i === status.step
        const bad = current && failed
        return (
          <li key={label} className={`om-ssh-step${current ? ' current' : ''}`}>
            <span className="om-ssh-step-mark" aria-hidden="true">{bad ? '✗' : done ? '✓' : '•'}</span>
            <span className="om-ssh-step-text">
              <span className={current ? 't-body' : 't-caption'}>{label}</span>
              {current && !done && !bad ? <span className="t-caption">{estimates[i]}</span> : null}
              {current && !bad ? <span className="om-ssh-bar" aria-hidden="true"><i /></span> : null}
            </span>
            <span className="t-caption">{bad ? t('出错') : done ? t('已完成') : current ? t('进行中') : t('未开始')}</span>
          </li>
        )
      })}
    </ol>
  )
}

function PasswordPrompt({ busy, error, onSubmit }: { busy: boolean; error: SshFriendlyError | null; onSubmit: (password: string) => void }) {
  const [pw, setPw] = useState('')
  return (
    <form className="om-ssh-form om-ssh-prompt" onSubmit={(e) => { e.preventDefault(); if (pw && !busy) onSubmit(pw) }}>
      <p className="t-body">{t('这台设备不能免密登录这台服务器，请输入密码。')}</p>
      <div className="om-ssh-field">
        <label className="t-caption" htmlFor="om-ssh-progress-password">{t('登录密码')}</label>
        <input id="om-ssh-progress-password" className="form-input" type="password" value={pw} disabled={busy}
          autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false}
          aria-label={t('登录密码')} placeholder={t('登录密码')}
          onChange={(e) => setPw(e.target.value)} />
        <span className="t-caption om-ssh-hint">{t('密码只用于这次安装，不会被保存。')}</span>
      </div>
      {error ? <ErrorBlock err={error} /> : null}
      <div className="om-ssh-actions">
        <button type="submit" className="btn primary" disabled={!pw || busy}>{busy ? t('正在验证…') : t('用这个密码继续')}</button>
      </div>
    </form>
  )
}

function ManualModelForm({ busy, defaultUrl, defaultModel, result, onSubmit }: {
  busy: boolean; defaultUrl: string; defaultModel: string; result: SshModelTestResult | null; onSubmit: (key: string, model: string) => void
}) {
  const [url, setUrl] = useState(defaultUrl)
  const [model, setModel] = useState(defaultModel)
  const canTest = !!url.trim() && !!model.trim() && !busy
  return (
    <div className="om-ssh-manual">
      <div className="om-ssh-field">
        <label className="t-caption" htmlFor="om-ssh-manual-url">{t('服务器地址')}</label>
        <input id="om-ssh-manual-url" className="form-input" value={url} disabled={busy} placeholder="http://127.0.0.1:11434/v1"
          autoCapitalize="none" autoCorrect="off" spellCheck={false} onChange={(e) => setUrl(e.target.value)} />
      </div>
      <div className="om-ssh-field">
        <label className="t-caption" htmlFor="om-ssh-manual-model">{t('模型名称')}</label>
        <input id="om-ssh-manual-model" className="form-input" value={model} disabled={busy} placeholder="qwen3"
          autoCapitalize="none" autoCorrect="off" spellCheck={false} onChange={(e) => setModel(e.target.value)} />
      </div>
      <div className="om-ssh-actions">
        <button type="button" className="btn" disabled={!canTest} onClick={() => onSubmit(url.trim(), model.trim())}>
          {busy ? t('测试中...') : t('测试并完成')}
        </button>
      </div>
      {result && !result.ok ? (
        <div className="om-ssh-alert" role="alert">
          {result.error ? <p className="t-caption om-bad">{result.error}</p> : null}
          {result.checks.filter((c) => !c.ok && (!result.error || c.detail !== result.error)).map((c, i) => (
            <p key={`${c.name}-${i}`} className="t-caption om-bad">{t('{0}：{1}', c.name || t('检查'), c.detail || t('没通过'))}</p>
          ))}
        </div>
      ) : null}
    </div>
  )
}

function ModelLinkBlock({ link, busy, blocked, onLink }: { link: SshModelLink; busy: boolean; blocked?: boolean; onLink: (candidate?: SshCandidate | null) => void }) {
  if (link.state === 'idle') return null
  if (link.state === 'linking') {
    return (
      <div className="om-ssh-row" role="status">
        <span className="om-ssh-spinner" aria-hidden="true" />
        <span className="t-body grow">{modelLinkText(link)}</span>
      </div>
    )
  }
  if (link.state === 'choose' && link.candidates && link.candidates.length > 0) {
    return (
      <div className="om-ssh-list">
        <p className="t-caption om-ssh-hint">{t('局域网里找到这些引擎，点「接上」就用它：')}</p>
        {link.candidates.map((c) => (
          <div key={c.base_url} className="om-ssh-engine">
            <div className="om-ssh-row">
              <span className="grow om-ssh-engine-name">
                <span className="t-body">{candidateTitle(c)}</span>
                {c.model ? <span className="t-caption">{c.model}</span> : null}
              </span>
              <button type="button" className="btn sm" disabled={!!busy || blocked} onClick={() => onLink(c)}>{t('接上')}</button>
            </div>
          </div>
        ))}
      </div>
    )
  }
  if (link.state === 'failed') {
    return (
      <div className="om-ssh-alert" role="alert">
        <p className="t-caption om-bad">{link.reason && link.reason !== t('模型还没接上') ? t('模型还没接上：{0}', link.reason) : t('模型还没接上')}</p>
        <div className="om-ssh-actions">
          <button type="button" className="btn sm" disabled={!!busy || blocked} onClick={() => onLink()}>{t('再试一次')}</button>
        </div>
      </div>
    )
  }
  return null
}

function EngineInstallBlock({ status, busy, onPlan, onInstall, onCancel }: {
  status: SshStatus; busy: string | null; onPlan: () => void; onInstall: () => void; onCancel: () => void
}) {
  const { enginePlan: plan, engineInstall: install, detect } = status
  if (!detect?.has_gpu && install.state === 'idle' && !plan) return null
  if (install.state === 'running') {
    return (
      <div className="om-ssh-engine">
        <div className="om-ssh-row" role="status">
          <span className="om-ssh-spinner" aria-hidden="true" />
          <span className="t-body grow">{t('正在安装推理引擎，下载期间可以放着不管')}</span>
        </div>
        {install.last ? <p className="t-caption om-ssh-hint">{install.last}</p> : null}
        <div className="om-ssh-actions">
          <button type="button" className="btn sm" disabled={busy === 'engine-cancel'} onClick={onCancel}>{t('取消安装')}</button>
        </div>
      </div>
    )
  }
  if (install.state === 'done') {
    const models = install.models ?? []
    return <p className="t-body">{models.length ? t('推理引擎已装好，模型 {0}', models.join('、')) : t('推理引擎已装好')}</p>
  }
  if (install.state === 'failed') {
    return (
      <div className="om-ssh-alert" role="alert">
        <p className="t-caption om-bad">{t('安装没成功：{0}', install.error || t('安装失败，请重试'))}</p>
        <div className="om-ssh-actions">
          <button type="button" className="btn sm" disabled={!!busy} onClick={onInstall}>{t('重试')}</button>
        </div>
      </div>
    )
  }
  if (!detect?.has_gpu) return null
  if (!plan) {
    return (
      <div className="om-ssh-actions">
        <button type="button" className="btn sm" disabled={!!busy} onClick={onPlan}>{t('检查能否安装推理引擎')}</button>
      </div>
    )
  }
  if (!plan.ok) {
    return <p className="t-caption om-ssh-hint">{plan.unavailable_text || t('这台机器现在不能安装推理引擎')}</p>
  }
  const detail = plan.text
    ? t('{0}，显存 {1} GB。{2}装好开机自动启动。', plan.gpu, plan.vram_gb, plan.text)
    : t('{0}，显存 {1} GB；装 Strata 并下载 {2}，装好开机自动启动', plan.gpu, plan.vram_gb, plan.label)
  return (
    <div className="om-ssh-engine">
      <div className="om-ssh-actions">
        <button type="button" className="btn" disabled={!!busy} onClick={onInstall}>{enginePlanButtonText(plan)}</button>
      </div>
      <p className="t-caption om-ssh-hint">{detail}</p>
    </div>
  )
}

function EnginesBody({ status, busy, actionError, modelTestResult, onEngineStart, onEngineSkip, onEnginePlan, onEngineInstall,
  onEngineCancel, onModelLink, onModelTest, onOpenModelSettings, onClose, onRetryLoad, loading, loadError }: SharedProps & {
    onEngineStart: (key: string) => void; onEngineSkip: (key: string) => void; onEnginePlan: () => void;
    onEngineInstall: () => void; onEngineCancel: () => void; onModelLink: (candidate?: SshCandidate | null) => void;
    onModelTest: (key: string, model: string) => void; onOpenModelSettings: () => void
  }) {
  const detect = status.detect
  const engines = detect?.engines ?? []
  const guide = detect?.guide?.kind ?? (engines.length === 0 ? 'no_engine' : '')
  const noWeights = guide === 'no_weights' ? (engines.find((e) => e.base_url) ?? engines[0]) : null
  const firstRunning = engines.find((e) => (status.engineStates[e.key] ?? e.state) === 'running' && e.base_url)
  const manualDefaultUrl = noWeights?.base_url || firstRunning?.base_url || ''
  const manualDefaultModel = noWeights ? (noWeights.models[0] ?? noWeights.selected_model ?? noWeights.model_hint ?? '') : (firstRunning ? engineModelLabel(firstRunning) : '')
  const infoParts = detect ? [
    detect.os,
    t('{0} 核', detect.cpu_cores),
    t('{0} GB 内存', detect.mem_gb),
    t('{0} GB 可用', detect.disk_free_gb),
    detect.gpu_info || '',
  ].filter((x) => !!x) : []
  return (
    <div className="om-ssh">
      {loading ? <p className="t-caption" role="status">{t('正在读取安装状态…')}</p> : null}
      <ErrorBlock err={loadError} />
      {loadError && onRetryLoad ? <div className="om-ssh-actions"><button type="button" className="btn sm" onClick={onRetryLoad}>{t('重试@@加载')}</button></div> : null}
      {infoParts.length ? <p className="t-caption om-ssh-hint">{infoParts.join(' · ')}</p> : null}
      {noWeights ? (
        <div className="om-ssh-list">
          <p className="t-body">{t('检测到 {0}，但没找到模型权重，请手动填写模型名', engineDisplayName(noWeights.kind))}</p>
          {noWeights.base_url ? <p className="t-caption om-ssh-hint">{noWeights.base_url}</p> : null}
        </div>
      ) : engines.length === 0 ? (
        <div className="om-ssh-list">
          <p className="t-body">{t('这台机器上没有推理引擎')}</p>
          <p className="t-caption om-ssh-hint">{t('可以直接用模型来源的 API key，或朋友共享的共享算力链接，不用填地址和模型名。')}</p>
        </div>
      ) : (
        <div className="om-ssh-list">
          {engines.map((e) => {
            const state = status.engineStates[e.key] ?? (e.state === 'running' ? 'running' : 'stopped')
            const st = engineStateText(state)
            return (
              <div key={e.key} className="om-ssh-engine">
                <div className="om-ssh-row">
                  <span className="grow om-ssh-engine-name">
                    <span className="t-body">{engineDisplayName(e.kind)}</span>
                    <span className="t-caption">{engineModelLabel(e)}</span>
                    <span className={`t-caption om-ssh-state ${st.kind}`}>{st.kind === 'starting' ? <span className="om-ssh-spinner" aria-hidden="true" /> : null}{st.text}</span>
                  </span>
                  <div className="om-ssh-actions">
                    {st.kind === 'running' ? null : st.kind === 'starting' ? null : (
                      <>
                        <button type="button" className="btn sm" disabled={!!busy} onClick={() => onEngineStart(e.key)}>{t('启动')}</button>
                        {st.kind === 'stopped' ? <button type="button" className="btn sm" disabled={!!busy} onClick={() => onEngineSkip(e.key)}>{t('暂不')}</button> : null}
                      </>
                    )}
                  </div>
                </div>
              </div>
            )
          })}
        </div>
      )}
      <ModelLinkBlock link={status.modelLink} busy={!!busy} onLink={onModelLink} />
      <EngineInstallBlock status={status} busy={busy} onPlan={onEnginePlan} onInstall={onEngineInstall} onCancel={onEngineCancel} />
      <details className="dev-steps" open={!!noWeights}>
        <summary>{t('手动填引擎地址')}<Icon name="expand" size={16} /></summary>
        <ManualModelForm busy={busy === 'model-test'} defaultUrl={manualDefaultUrl} defaultModel={manualDefaultModel}
          result={modelTestResult} onSubmit={onModelTest} />
      </details>
      <ErrorBlock err={actionError} />
      <div className="om-ssh-actions">
        <button type="button" className="btn primary" disabled={!!busy} onClick={onOpenModelSettings}>{t('先跳过，用 API key 或共享算力链接')}</button>
        {onClose ? <button type="button" className="btn" disabled={!!busy} onClick={onClose}>{t('收起')}</button> : null}
      </div>
    </div>
  )
}

function ReadyBody({ status, busy, actionError, onModelLink, onOpenModelSettings, onFinish, onClose, loading, loadError, onRetryLoad }: SharedProps & {
  onModelLink: (candidate?: SshCandidate | null) => void
  onOpenModelSettings: () => void; onFinish: () => void
}) {
  const linked = status.modelLink
  const linking = linked.state === 'linking'
  const rows: [string, string][] = []
  if (status.modelReady == null && !loading && !linking) rows.push([t('模型'), t('未验证')])
  const browser = status.browser
  if (browser?.status === 'failed') rows.push([t('云电脑'), browser.reason || t('不可用')])
  if (browser?.status === 'unverified') rows.push([t('云电脑'), browser.reason ? t('未验证：{0}', browser.reason) : t('未验证')])
  return (
    <div className="om-ssh">
      {loading ? <p className="t-caption" role="status">{t('正在读取安装状态…')}</p> : null}
      <ErrorBlock err={loadError} />
      {loadError && onRetryLoad ? <div className="om-ssh-actions"><button type="button" className="btn sm" onClick={onRetryLoad}>{t('重试@@加载')}</button></div> : null}
      <div className="om-ssh-ready-head">
        <h3 className="t-card-title">{status.modelReady === true ? t('已就绪') : t('已连接')}</h3>
      </div>
      {rows.length > 0 ? <div className="om-ssh-checks">
        {rows.map(([label, value]) => (
          <div key={label} className="om-ssh-check">
            <span className="t-body">{label}</span>
            <span className="t-caption om-ssh-check-val">{value}</span>
          </div>
        ))}
      </div> : null}
      {status.modelReady === false ? (
        <div className="om-ssh-prompt">
          <p className="t-caption om-ssh-hint">
            {status.shareAvailable
              ? t('还没有可用的模型。填一个模型来源的 API key，或者输入朋友分享的共享算力链接，就能开始。')
              : t('还没有可用的模型。填一个模型来源的 API key 就能开始。')}
          </p>
          <div className="om-ssh-actions">
            <button type="button" className="btn primary" disabled={!!busy} onClick={onOpenModelSettings}>
              {status.shareAvailable ? t('填 API key 或输入共享算力链接') : t('填 API key')}
            </button>
            {status.canAutoSetup === true && linked.state === 'idle' ? (
              <button type="button" className="btn" disabled={!!busy} onClick={() => onModelLink()}>{t('让 Familiar 帮我配')}</button>
            ) : null}
          </div>
        </div>
      ) : null}
      {status.modelReady !== true && (status.canAutoSetup || linked.state === 'failed')
        ? <ModelLinkBlock link={linked} busy={!!busy} onLink={onModelLink} /> : null}
      <ErrorBlock err={actionError} />
      <div className="om-ssh-actions">
        <button type="button" className="btn primary" disabled={!!busy} onClick={onFinish}>{t('开始使用')}</button>
        {onClose ? <button type="button" className="btn" disabled={!!busy} onClick={onClose}>{t('收起')}</button> : null}
      </div>
    </div>
  )
}

interface SharedProps {
  status: SshStatus
  busy: string | null
  actionError: SshFriendlyError | null
  modelTestResult: SshModelTestResult | null
  loading?: boolean
  loadError?: SshFriendlyError | null
  onRetryLoad?: () => void
  onClose?: () => void
  onCancel?: () => void
  onRetry?: () => void
  onTrustHostKey?: () => void
  onBackToForm?: () => void
  onForgetReset?: () => void
}

export interface OwnMachineSshViewProps extends SharedProps {
  form: SshForm
  onFormChange: (patch: Partial<SshForm>) => void
  onSubmit: () => void
  onPasswordSubmit: (password: string) => void
  formError?: SshFriendlyError | null
  passwordError?: SshFriendlyError | null
  keyAuth?: boolean
  onEngineStart?: (key: string) => void
  onEngineSkip?: (key: string) => void
  onEnginePlan?: () => void
  onEngineInstall?: () => void
  onEngineCancel?: () => void
  onModelLink?: (candidate?: SshCandidate | null) => void
  onModelTest?: (key: string, model: string) => void
  onOpenModelSettings?: () => void
  onFinish?: () => void
}

/** 纯展示版：给单测（SSR）直接塞状态看表单 / 进度 / 密码挑战 / 引擎 / 就绪 / 错误文案；OwnMachineSsh 负责接原生桥。 */
export function OwnMachineSshView(p: OwnMachineSshViewProps) {
  const { status, form, busy, formError, passwordError, actionError } = p
  const keyAuth = p.keyAuth !== false
  const needPassword = isNeedPassword(status.error?.code) || isNeedPassword(formError?.code) || isNeedPassword(passwordError?.code)
  const auth = needPassword ? 'password' : form.auth
  const pending = status.pending
  const labels = sshStepLabels()
  if (status.phase === 'installing') {
    const statusErr = status.error ? friendlySshError(status.error) : null
    const err = statusErr ?? (needPassword ? friendlySshError('need_password') : actionError)
    const fp = status.hostKeyChanged || (status.error ? isHostFingerprintMismatch(status.error.code) : false)
    return (
      <div className="om-ssh">
        <div className="om-ssh-title-row">
          <h3 className="t-card-title">{t('正在安装 Familiar')}</h3>
          {p.onClose ? <button type="button" className="btn ghost sm" disabled={!!busy} onClick={p.onClose}><Icon name="back" size={16} />{t('收起')}</button> : null}
        </div>
        <StepList status={status} failed={!!err || status.stepState === 'error'} />
        {status.reconnecting && !err ? <p className="t-caption om-ssh-hint" role="status">{t('和服务器的连接断了，安装还在服务器上跑，正在重连…')}</p> : null}
        {needPassword ? <PasswordPrompt busy={busy === 'password'} error={passwordError ?? statusErr} onSubmit={(pw) => p.onPasswordSubmit(pw)} /> : null}
        {err && !needPassword ? (
          <div className="om-ssh-alert" role="alert">
            <p className="t-body om-bad">{err.line}</p>
            {err.detail ? <FailDetails detail={err.detail} /> : null}
            {fp ? (
              <>
                <p className="t-caption om-ssh-hint">{t('如果没有重装系统，请先向服务商核对服务器身份。')}</p>
                <div className="om-ssh-actions">
                  <button type="button" className="btn primary" disabled={!!busy} onClick={p.onTrustHostKey ?? noop}>{t('这是我重装的，继续')}</button>
                  <button type="button" className="btn" disabled={!!busy} onClick={p.onBackToForm ?? noop}>{t('不是，回去改')}</button>
                </div>
              </>
            ) : (
              <div className="om-ssh-actions">
                <button type="button" className="btn primary" disabled={!!busy} onClick={p.onRetry ?? noop}>{t('重试')}</button>
                <button type="button" className="btn" disabled={!!busy} onClick={p.onBackToForm ?? noop}>{t('返回表单')}</button>
              </div>
            )}
          </div>
        ) : null}
        <ErrorBlock err={actionError} />
        <div className="om-ssh-actions">
          <button type="button" className="btn" disabled={!!busy} onClick={p.onCancel ?? noop}>{busy === 'cancel' ? t('正在取消…') : t('取消安装')}</button>
          {p.onClose ? <button type="button" className="btn ghost" disabled={!!busy} onClick={p.onClose}>{t('收起')}</button> : null}
        </div>
      </div>
    )
  }
  // 旧壳的测试失败只在动作回复中，后续浏览器自检推送不会携带它。
  const modelProps = actionError?.code === 'model_test_failed' || actionError?.code === 'model_link_failed'
    ? { ...p, actionError: null, status: { ...status, modelLink: { state: 'failed' as const, reason: actionError.line } } }
    : p
  if (status.phase === 'engines') {
    return <EnginesBody {...modelProps} onClose={p.onClose}
      onEngineStart={p.onEngineStart ?? noop} onEngineSkip={p.onEngineSkip ?? noop}
      onEnginePlan={p.onEnginePlan ?? noop} onEngineInstall={p.onEngineInstall ?? noop}
      onEngineCancel={p.onEngineCancel ?? noop} onModelLink={p.onModelLink ?? noop}
      onModelTest={p.onModelTest ?? noop} onOpenModelSettings={p.onOpenModelSettings ?? noop} />
  }
  if (status.phase === 'ready') {
    return <ReadyBody {...modelProps} onClose={p.onClose}
      onModelLink={p.onModelLink ?? noop}
      onOpenModelSettings={p.onOpenModelSettings ?? noop} onFinish={p.onFinish ?? noop} />
  }
  const displayError = needPassword ? (passwordError ?? formError ?? friendlySshError(status.error ?? 'need_password')) : formError
  const canSubmit = formReady({ ...form, auth }) && !busy
  return (
    <div className="om-ssh">
      <div className="om-ssh-title-row">
        <h3 className="t-card-title">{t('把 Familiar 装到你自己的机器上')}</h3>
        {p.onClose ? <button type="button" className="btn ghost sm" disabled={!!busy} onClick={p.onClose}><Icon name="back" size={16} />{t('收起')}</button> : null}
      </div>
      <p className="t-caption om-ssh-hint">{t('填上你平时登录这台服务器的地址和账号，Familiar 会帮你装好并连上。')}</p>
      {p.loading ? <p className="t-caption" role="status">{t('正在读取安装状态…')}</p> : null}
      <ErrorBlock err={p.loadError} />
      {p.loadError && p.onRetryLoad ? <div className="om-ssh-actions"><button type="button" className="btn sm" onClick={p.onRetryLoad}>{t('重试@@加载')}</button></div> : null}
      {pending && !needPassword ? (
        <div className="om-ssh-resume">
          <p className="t-body">{t('上次装到「{0}」这一步时 App 被关掉了，安装可能还在服务器上接着跑。填上密码接着装，已经装好的部分不会重装。', labels[pending.step] ?? labels[0])}</p>
          <button type="button" className="link-btn t-caption" disabled={!!busy} onClick={p.onForgetReset ?? noop}>{t('不用了，重新填')}</button>
        </div>
      ) : null}
      <ErrorBlock err={displayError} />
      {needPassword ? <p className="t-caption om-ssh-hint">{t('这台设备不能用密钥登录它，请填密码。')}</p> : null}
      <form className="om-ssh-form" onSubmit={(e) => { e.preventDefault(); if (canSubmit) p.onSubmit() }}>
        <div className="om-ssh-field">
          <label className="t-caption" htmlFor="om-ssh-host">{t('服务器地址')}</label>
          <input id="om-ssh-host" className="form-input" value={form.host} disabled={!!busy} placeholder={t('root@203.0.113.10')}
            autoCapitalize="none" autoCorrect="off" spellCheck={false} aria-label={t('服务器地址')}
            onChange={(e) => p.onFormChange({ host: e.target.value })} />
          <span className="t-caption om-ssh-hint">{t('可以直接粘贴 ssh user@host；~/.ssh/config 里的名字也行')}</span>
        </div>
        <div className="om-ssh-grid">
          <div className="om-ssh-field">
            <label className="t-caption" htmlFor="om-ssh-user">{t('用户名（可不填）')}</label>
            <input id="om-ssh-user" className="form-input" value={form.user} disabled={!!busy} placeholder="root"
              autoCapitalize="none" autoCorrect="off" spellCheck={false} aria-label={t('用户名（可不填）')}
              onChange={(e) => p.onFormChange({ user: e.target.value })} />
          </div>
          <div className="om-ssh-field">
            <label className="t-caption" htmlFor="om-ssh-port">{t('端口（可不填）')}</label>
            <input id="om-ssh-port" className="form-input" value={form.port} disabled={!!busy} inputMode="numeric" placeholder="22"
              aria-label={t('端口（可不填）')} onChange={(e) => p.onFormChange({ port: e.target.value })} />
          </div>
        </div>
        {keyAuth && !needPassword ? (
          <div className="om-ssh-field">
            <span className="t-caption">{t('登录方式')}</span>
            <div className="om-ssh-auth" role="radiogroup" aria-label={t('登录方式')}>
              <button type="button" role="radio" aria-checked={auth === 'key'} className={`btn sm${auth === 'key' ? ' primary' : ''}`}
                disabled={!!busy} onClick={() => p.onFormChange({ auth: 'key', password: '' })}>{t('SSH 密钥')}</button>
              <button type="button" role="radio" aria-checked={auth === 'password'} className={`btn sm${auth === 'password' ? ' primary' : ''}`}
                disabled={!!busy} onClick={() => p.onFormChange({ auth: 'password' })}>{t('密码登录')}</button>
            </div>
          </div>
        ) : null}
        {auth === 'password' ? (
          <div className="om-ssh-field">
            <label className="t-caption" htmlFor="om-ssh-password">{t('登录密码')}</label>
            <input id="om-ssh-password" className="form-input" type="password" value={form.password} disabled={!!busy}
              autoComplete="off" autoCapitalize="none" autoCorrect="off" spellCheck={false} aria-label={t('登录密码')}
              placeholder={t('登录密码')} onChange={(e) => p.onFormChange({ password: e.target.value })} />
            <span className="t-caption om-ssh-hint">{t('密码只用于这次安装，不会被保存。')}</span>
          </div>
        ) : (
          <p className="t-caption om-ssh-hint">{t('用这台设备已配好的 SSH 密钥登录；密钥登录不了时会提示你填密码。')}</p>
        )}
        <ErrorBlock err={actionError} />
        <div className="om-ssh-actions">
          <button type="submit" className="btn primary" disabled={!canSubmit || !!busy}>
            {busy === 'start' ? t('正在连接服务器…') : busy === 'password' ? t('正在验证…') : needPassword ? t('用这个密码继续') : t('开始配置')}
          </button>
          {p.onClose ? <button type="button" className="btn" disabled={!!busy} onClick={p.onClose}>{t('收起')}</button> : null}
        </div>
      </form>
    </div>
  )
}

function findFallbackEngine(status: SshStatus): SshCandidate | null {
  const detect = status.detect
  if (!detect) return null
  const running = detect.engines.find((e) => (status.engineStates[e.key] ?? e.state) === 'running' && !!e.base_url)
  if (!running) return null
  return {
    name: engineDisplayName(running.kind),
    host: (() => { try { return new URL(running.base_url).host } catch (e) { console.warn('[pam] Invalid engine URL:', running.base_url, e); return running.base_url } })(),
    base_url: running.base_url,
    model: engineModelLabel(running),
  }
}

/** 接原生壳的容器：挂载时读 ownmachine.ssh.status、订阅 onOwnMachine 推送；所有动作走 lib/ownMachineSsh.ts。 */
export function OwnMachineSsh({ onClose }: { onClose?: () => void }) {
  const keyAuth = !isAndroidShell()
  const [form, setForm] = useState<SshForm>(() => emptySshForm(keyAuth ? 'key' : 'password'))
  const [status, setStatus] = useState<SshStatus>(() => emptySshStatus())
  const statusRef = useRef<SshStatus>(status)
  const formRef = useRef<SshForm>(form)
  formRef.current = form
  const mounted = useRef(true)
  const prefilled = useRef(false)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<SshFriendlyError | null>(null)
  const [formError, setFormError] = useState<SshFriendlyError | null>(null)
  const [passwordError, setPasswordError] = useState<SshFriendlyError | null>(null)
  const [actionError, setActionError] = useState<SshFriendlyError | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [modelTestResult, setModelTestResult] = useState<SshModelTestResult | null>(null)

  const applyStatus = useCallback((next: SshStatus) => {
    statusRef.current = next
    if (mounted.current) setStatus(next)
    if (isNeedPassword(next.error?.code)) {
      if (mounted.current) setForm((f) => (f.auth === 'password' ? f : { ...f, auth: 'password' }))
    }
    if (next.pending && !prefilled.current && next.phase === 'form') {
      prefilled.current = true
      const f = formRef.current
      if (!f.host && !f.user && !f.port && !f.password) {
        const pre = formFromPending(next.pending, keyAuth ? 'key' : 'password')
        formRef.current = pre
        if (mounted.current) setForm(pre)
      }
    }
  }, [keyAuth])

  const refreshStatus = useCallback(async () => {
    const r = await sshStatus()
    if (!mounted.current) return
    if (r.ok) {
      setLoadError(null)
      applyStatus(r.status)
      if (!isNeedPassword(r.status.error?.code)) setPasswordError(null)
    } else {
      setLoadError(friendlySshError(r.error))
    }
    setLoading(false)
  }, [applyStatus])

  useEffect(() => {
    mounted.current = true
    const off = subscribeOwnMachineSsh((raw) => {
      const next = mergeSshEvent(statusRef.current, raw)
      applyStatus(next)
      if (isNeedPassword(next.error?.code)) {
        setForm((f) => (f.auth === 'password' ? f : { ...f, auth: 'password' }))
      } else if (!isNeedPassword(next.error?.code)) {
        setPasswordError(null)
      }
    })
    void refreshStatus()
    return () => { mounted.current = false; off() }
  }, [applyStatus, refreshStatus])

  const fail = (e: unknown) => {
    setActionError(friendlySshError({ code: 'unknown', message: e instanceof Error ? e.message : String(e) }))
  }

  const updateForm = (patch: Partial<SshForm>) => {
    const need = isNeedPassword(statusRef.current.error?.code) || isNeedPassword(formError?.code)
    setForm((f) => ({ ...f, ...patch }))
    if (!need) setFormError(null)
    if ('host' in patch || 'user' in patch || 'port' in patch) setActionError(null)
  }

  const submit = async () => {
    if (busy) return
    setFormError(null); setActionError(null)
    const current = formRef.current
    const need = isNeedPassword(statusRef.current.error?.code) || isNeedPassword(formError?.code)
    if (need) { await submitPassword(current.password); return }
    if (!formReady(current)) { setFormError(friendlySshError('bad_input')); return }
    setBusy('start')
    try {
      const r = await sshStart(current)
      if (!mounted.current) return
      if (r.ok) {
        setForm((f) => ({ ...f, password: '' }))
        setFormError(null); setPasswordError(null)
        applyStatus(r.status)
      } else {
        if (r.status) applyStatus(r.status)
        const fe = friendlySshError(r.error)
        if (isNeedPassword(fe.code)) {
          if (!r.status) applyStatus({ ...statusRef.current, phase: 'form', error: { code: 'need_password', ...(r.error.message ? { message: r.error.message } : {}) } })
          setFormError(fe)
          setPasswordError(fe)
        } else {
          setFormError(fe)
        }
      }
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const submitPassword = async (password: string) => {
    if (busy) return
    setFormError(null); setPasswordError(null); setActionError(null)
    if (!password || /[\r\n]/.test(password)) { setFormError(friendlySshError('bad_input')); return }
    setBusy('password')
    try {
      const r = await sshSubmitPassword({ ...formRef.current, auth: 'password' }, password)
      if (!mounted.current) return
      if (r.ok) {
        setForm((f) => ({ ...f, auth: 'password', password: '' }))
        setFormError(null); setPasswordError(null)
        applyStatus(r.status)
      } else {
        if (r.status) applyStatus(r.status)
        const fe = friendlySshError(r.error)
        if (isNeedPassword(fe.code) && !r.status) {
          applyStatus({ ...statusRef.current, phase: 'form', error: { code: 'need_password', ...(r.error.message ? { message: r.error.message } : {}) } })
        }
        setFormError(fe)
        setPasswordError(fe)
      }
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const cancel = async () => {
    if (busy) return
    setBusy('cancel'); setActionError(null)
    try {
      const r = await sshCancel('install')
      if (!mounted.current) return
      if (!r.ok) { setActionError(friendlySshError(r.error)); return }
      const next = r.status
        ? (normalizeSshErrorCode(r.status.error?.code) === 'cancelled' ? { ...r.status, error: null } : r.status)
        : { ...statusRef.current, phase: 'form' as const, step: 0, stepState: 'running' as const, error: null, reconnecting: false }
      applyStatus(next)
      setFormError(null); setPasswordError(null)
      toast(t('已取消'), { tone: 'ok' })
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const retry = async () => {
    if (busy) return
    setBusy('retry'); setActionError(null)
    try {
      const r = await sshRetry()
      if (!mounted.current) return
      if (!r.ok) { if (r.status) applyStatus(r.status); setActionError(friendlySshError(r.error)); return }
      if (r.status) applyStatus(r.status)
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const trustHostKey = async () => {
    if (busy) return
    setBusy('trust'); setActionError(null)
    try {
      const r = await sshTrustHostKey()
      if (!mounted.current) return
      if (!r.ok) { if (r.status) applyStatus(r.status); setActionError(friendlySshError(r.error)); return }
      if (r.status) applyStatus(r.status)
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const backToForm = async (clearAll: boolean) => {
    if (busy) return
    setBusy('forget'); setActionError(null)
    try {
      const r = await sshForgetPending()
      if (!mounted.current) return
      if (!r.ok) { setActionError(friendlySshError(r.error)); return }
      const next = r.status
        ? { ...r.status, error: null, pending: null }
        : { ...statusRef.current, phase: 'form' as const, error: null, pending: null, step: 0, stepState: 'running' as const, reconnecting: false }
      applyStatus(next)
      setFormError(null); setPasswordError(null); setActionError(null)
      if (clearAll) {
        const f = emptySshForm(keyAuth ? 'key' : 'password')
        formRef.current = f
        setForm(f)
      }
      prefilled.current = false
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const enginePlan = async () => {
    if (busy) return
    setBusy('engine-plan'); setActionError(null)
    try {
      const r = await sshEnginePlan()
      if (!mounted.current) return
      if (!r.ok) { if (r.status) applyStatus(r.status); setActionError(friendlySshError(r.error)); return }
      const base = r.status ?? statusRef.current
      applyStatus({ ...base, enginePlan: r.plan ?? base.enginePlan })
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const engineInstall = async () => {
    if (busy) return
    setBusy('engine-install'); setActionError(null)
    try {
      const r = await sshEngineInstall()
      if (!mounted.current) return
      if (!r.ok) { if (r.status) applyStatus(r.status); setActionError(friendlySshError(r.error)); return }
      if (r.status) applyStatus(r.status)
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const engineCancel = async () => {
    if (busy) return
    setBusy('engine-cancel'); setActionError(null)
    try {
      const r = await sshEngineCancel()
      if (!mounted.current) return
      if (!r.ok) { if (r.status) applyStatus(r.status); setActionError(friendlySshError(r.error)); return }
      if (r.status) applyStatus(r.status)
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const engineStart = async (key: string) => {
    if (busy) return
    setBusy('engine-start'); setActionError(null)
    try {
      const r = await sshEngineStart(key)
      if (!mounted.current) return
      if (!r.ok) { if (r.status) applyStatus(r.status); setActionError(friendlySshError(r.error)); return }
      if (r.status) applyStatus(r.status)
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const engineSkip = async (key: string) => {
    if (busy) return
    setBusy('engine-skip'); setActionError(null)
    try {
      const r = await sshEngineSkip(key)
      if (!mounted.current) return
      if (!r.ok) { if (r.status) applyStatus(r.status); setActionError(friendlySshError(r.error)); return }
      if (r.status) applyStatus(r.status)
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const modelLink = async (candidate?: SshCandidate | null) => {
    if (busy) return
    setBusy('model-link'); setActionError(null); setModelTestResult(null)
    try {
      const fallback = candidate ?? findFallbackEngine(statusRef.current)
      const r = await sshModelLink(candidate ?? null, fallback)
      if (!mounted.current) return
      if (r.status) applyStatus(r.status)
      if (!r.ok) { setActionError(friendlySshError(r.error)); return }
      if (r.result) setModelTestResult(r.result)
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const modelTest = async (key: string, model: string) => {
    if (busy) return
    if (!key.trim() || !model.trim()) { setActionError(friendlySshError('bad_input')); return }
    setBusy('model-test'); setActionError(null); setModelTestResult(null)
    try {
      const r = await sshModelTest(key.trim(), model.trim())
      if (!mounted.current) return
      if (!r.ok) {
        if (r.status) applyStatus(r.status)
        if (r.result) setModelTestResult(r.result)
        else setActionError(friendlySshError(r.error))
        return
      }
      setModelTestResult(r.result)
      if (r.status) applyStatus(r.status)
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const finish = async () => {
    if (busy) return
    setBusy('finish'); setActionError(null)
    try {
      const r = await sshFinish()
      if (!mounted.current) return
      if (!r.ok) { setActionError(friendlySshError(r.error)); return }
      if (onClose) onClose()
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  const openModelSettings = async () => {
    if (busy) return
    setBusy('model-settings'); setActionError(null)
    try {
      if (statusRef.current.phase === 'engines') {
        const next = await sshContinueWithoutModel()
        if (!mounted.current) return
        if (next) {
          if (next.ok) applyStatus(next.status)
          else setActionError(friendlySshError(next.error))
          return
        }
      }
      const r = await sshFinish()
      if (!mounted.current) return
      if (!r.ok) { setActionError(friendlySshError(r.error)); return }
      if (onClose) onClose()
      go('settings', { p: 'model', s: 'new' })
    } catch (e) {
      fail(e)
    } finally {
      if (mounted.current) setBusy(null)
    }
  }

  return (
    <OwnMachineSshView
      status={status} form={form} onFormChange={updateForm} onSubmit={() => void submit()}
      onPasswordSubmit={(pw) => void submitPassword(pw)}
      formError={formError} passwordError={passwordError} actionError={actionError}
      loading={loading} loadError={loadError} onRetryLoad={() => { setLoading(true); void refreshStatus() }}
      busy={busy} keyAuth={keyAuth} modelTestResult={modelTestResult}
      onClose={onClose} onCancel={() => void cancel()} onRetry={() => void retry()}
      onTrustHostKey={() => void trustHostKey()} onBackToForm={() => void backToForm(false)}
      onForgetReset={() => void backToForm(true)}
      onEngineStart={(k) => void engineStart(k)} onEngineSkip={(k) => void engineSkip(k)}
      onEnginePlan={() => void enginePlan()} onEngineInstall={() => void engineInstall()}
      onEngineCancel={() => void engineCancel()} onModelLink={(c) => void modelLink(c)}
      onModelTest={(k, m) => void modelTest(k, m)} onOpenModelSettings={() => void openModelSettings()}
      onFinish={() => void finish()}
    />
  )
}

export default OwnMachineSsh
