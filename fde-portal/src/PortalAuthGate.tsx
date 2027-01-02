import { useEffect, useId, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import * as api from './api'
import { activateAccount, loginWithPassword } from './portalExtrasApi'
import { extractInviteToken } from './portalHelpers'
import type { LoadedOfflinePack } from './portalOfflineMode'
import type { SessionView } from './types'

/** 首次通过一次性链接进门后的极简设密弹窗（仅输两次密码，零技术术语）。 */
export function QuickPasswordSetupModal({
  open,
  onSuccess,
  onClose,
}: {
  open: boolean
  onSuccess: () => void
  onClose: () => void
}) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const [pw1, setPw1] = useState('')
  const [pw2, setPw2] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (open) {
      setPw1('')
      setPw2('')
      setErr('')
      if (!dialog.open) dialog.showModal()
    } else if (dialog.open) {
      dialog.close()
    }
  }, [open])

  const handleSubmit = async (ev: FormEvent) => {
    ev.preventDefault()
    if (busy) return
    if (pw1.length < 12) {
      setErr('密码至少 12 位，且需同时包含字母和数字。')
      return
    }
    if (pw1 !== pw2) {
      setErr('两次输入的密码不一致，请核对后重新输入。')
      return
    }
    setBusy(true)
    setErr('')
    try {
      await activateAccount(pw1, false)
      setPw1('')
      setPw2('')
      onSuccess()
    } catch (cause) {
      setErr(cause instanceof api.PortalApiError ? cause.message : '设置密码失败，请稍后重试')
    } finally {
      setBusy(false)
    }
  }

  return (
    <dialog
      ref={dialogRef}
      className="portal-dialog"
      aria-labelledby={titleId}
      data-testid="quick-password-setup-dialog"
      onClose={() => {
        if (!busy && open) onClose()
      }}
    >
      <div className="portal-dialog-head">
        <div>
          <div className="brand-mark">设置长期登录密码</div>
          <h1 id={titleId} className="portal-dialog-title">
            花 10 秒设好密码，换电脑或手机随时可进
          </h1>
        </div>
        <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => dialogRef.current?.close()}>
          关闭
        </button>
      </div>
      <p className="portal-dialog-desc">
        一次性验收链接打开后会失效。设好密码后，下次在电脑或手机上直接输入邮箱和密码即可进入本项目，不用反复找顾问重新发链接。
      </p>
      {err && <p className="portal-dialog-err" role="alert">{err}</p>}
      <form className="form" onSubmit={(ev) => void handleSubmit(ev)} data-testid="quick-password-setup-form">
        <label>
          <span>新登录密码（至少 12 位，含字母与数字）</span>
          <input
            className="input"
            type="password"
            value={pw1}
            onChange={(e) => setPw1(e.target.value)}
            disabled={busy}
            autoComplete="new-password"
            placeholder="例如：ManjuStudio2027"
            data-testid="quick-pw-input-1"
          />
        </label>
        <label>
          <span>再次输入确认密码</span>
          <input
            className="input"
            type="password"
            value={pw2}
            onChange={(e) => setPw2(e.target.value)}
            disabled={busy}
            autoComplete="new-password"
            placeholder="再输入一遍密码"
            data-testid="quick-pw-input-2"
          />
        </label>
        <div className="portal-dialog-actions">
          <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => dialogRef.current?.close()}>
            以后再设
          </button>
          <button type="submit" className="btn btn-ok" disabled={busy || pw1.length < 12 || pw1 !== pw2} data-testid="quick-pw-submit-btn">
            {busy ? '保存中…' : '保存登录密码'}
          </button>
        </div>
      </form>
    </dialog>
  )
}

/** 客户专属验收链接 / 邀请码输入模态弹窗（原生 <dialog>，凭证仅在内存中一次性兑换）。 */
export function InviteTokenModal({
  open,
  busy,
  error,
  onSubmit,
  onClose,
}: {
  open: boolean
  busy: boolean
  error: string
  onSubmit: (token: string) => void
  onClose: () => void
}) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const titleId = useId()
  const [rawInput, setRawInput] = useState('')
  const [localError, setLocalError] = useState('')
  const [shakeSeq, setShakeSeq] = useState(0)

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (open) {
      setRawInput('')
      setLocalError('')
      if (!dialog.open) dialog.showModal()
      const timer = window.setTimeout(() => inputRef.current?.focus(), 20)
      return () => window.clearTimeout(timer)
    }
    if (dialog.open) dialog.close()
  }, [open])

  const handleClose = () => {
    const dialog = dialogRef.current
    if (dialog) dialog.returnValue = ''
    if (open) onClose()
  }

  const handleSubmit = (ev: FormEvent) => {
    ev.preventDefault()
    if (busy) return
    const token = extractInviteToken(rawInput)
    if (!token) {
      setLocalError('请粘贴交付顾问发给您的专属验收链接或邀请码。')
      setShakeSeq((n) => n + 1)
      inputRef.current?.focus()
      return
    }
    setLocalError('')
    onSubmit(token)
  }

  const shownError = localError || error

  return (
    <dialog ref={dialogRef} className="portal-dialog" aria-labelledby={titleId} onClose={handleClose}>
      <div className="portal-dialog-head">
        <div>
          <div className="brand-mark">客户专属验收入口</div>
          <h1 id={titleId} className="portal-dialog-title">
            粘贴专属验收链接或邀请码
          </h1>
        </div>
        <button type="button" className="btn btn-ghost" onClick={() => dialogRef.current?.close()} disabled={busy}>
          关闭
        </button>
      </div>
      <p className="portal-dialog-desc">
        请粘贴交付顾问发给您的专属验收链接或邀请码；验证通过后即可进入验收页面，不会在电脑里存留明文密码。
      </p>
      {shownError && (
        <p key={shakeSeq} className="portal-dialog-err is-shake" role="alert">
          {shownError}
        </p>
      )}
      <form className="form" onSubmit={handleSubmit}>
        <label>
          <span>专属验收链接或邀请码</span>
          <input
            ref={inputRef}
            className="input mono"
            type="text"
            autoFocus
            autoComplete="off"
            spellCheck={false}
            placeholder="粘贴交付顾问发给您的验收链接或邀请码"
            value={rawInput}
            onChange={(ev) => {
              setRawInput(ev.target.value)
              if (localError) setLocalError('')
            }}
            disabled={busy}
          />
        </label>
        <div className="portal-dialog-actions">
          <button type="button" className="btn btn-ghost" onClick={() => dialogRef.current?.close()} disabled={busy}>
            取消
          </button>
          <button type="submit" className="btn" disabled={busy}>
            {busy ? '正在验证…' : '验证并进入验收'}
          </button>
        </div>
      </form>
    </dialog>
  )
}

/** 门户入场门禁页：平等呈现「已有密码直登」与「首次访问粘贴链接」双入口；在桌面端额外提供离线验收包与在线直连双模式。 */
export function PortalGateSplash({
  title,
  text,
  tone,
  actionLabel,
  onRedeemed,
  onResolveError,
  onOfflinePackLoaded,
}: {
  title: string
  text: string
  tone?: 'bad'
  actionLabel: string
  actionGhost?: boolean
  onRedeemed: (session: SessionView) => void
  onResolveError: (err: unknown) => string
  onOfflinePackLoaded?: (pack: LoadedOfflinePack) => void
}) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [inviteError, setInviteError] = useState('')
  const [inlineLink, setInlineLink] = useState('')
  const [eid, setEid] = useState('')
  const [email, setEmail] = useState('')
  const [pw, setPw] = useState('')
  const [totp, setTotp] = useState('')
  const [showAdvancedTotp, setShowAdvancedTotp] = useState(false)
  const [desktopOnlineUrl, setDesktopOnlineUrl] = useState('')
  const [desktopBusy, setDesktopBusy] = useState(false)
  const [desktopErr, setDesktopErr] = useState('')
  const [isDesktop, setIsDesktop] = useState(false)

  useEffect(() => {
    let alive = true
    void import('./portalOfflineMode').then(async (mod) => {
      if (!alive) return
      const desk = mod.isDesktopRuntime()
      setIsDesktop(desk)
      if (desk) {
        const cfg = await mod.getDesktopBootConfig()
        if (alive && cfg.server_url) setDesktopOnlineUrl(cfg.server_url)
        if (alive && cfg.auto_pack_path && onOfflinePackLoaded) {
          try {
            const loaded = await mod.openOfflinePackByPath(cfg.auto_pack_path)
            if (alive) onOfflinePackLoaded(loaded)
          } catch (cause) {
            if (alive) setDesktopErr(cause instanceof Error ? cause.message : String(cause))
          }
        }
      }
    })
    return () => {
      alive = false
    }
  }, [onOfflinePackLoaded])

  const handleSubmitToken = async (token: string) => {
    setBusy(true)
    setInviteError('')
    try {
      const res = await api.redeem(token)
      setOpen(false)
      onRedeemed(res.session)
    } catch (err) {
      setInviteError(onResolveError(err))
    } finally {
      setBusy(false)
    }
  }

  const handleInlineLinkSubmit = async (ev: FormEvent) => {
    ev.preventDefault()
    if (busy) return
    const token = extractInviteToken(inlineLink)
    if (!token) {
      setInviteError('请先粘贴顾问发给您的专属验收链接或邀请码。')
      return
    }
    await handleSubmitToken(token)
  }

  const handlePasswordLogin = async (ev: FormEvent) => {
    ev.preventDefault()
    if (busy) return
    if (!eid.trim() || !email.trim() || !pw) {
      setError('请填写项目编号、受邀邮箱与登录密码。')
      return
    }
    setBusy(true)
    setError('')
    try {
      const res = await loginWithPassword(eid.trim(), email.trim(), pw, totp.trim())
      setPw('')
      setTotp('')
      onRedeemed(res.session)
    } catch (err) {
      setError(err instanceof api.PortalApiError ? err.message : onResolveError(err))
    } finally {
      setBusy(false)
    }
  }

  const handleOpenOfflinePack = async () => {
    if (desktopBusy || !onOfflinePackLoaded) return
    setDesktopBusy(true)
    setDesktopErr('')
    try {
      const mod = await import('./portalOfflineMode')
      const loaded = await mod.openOfflinePackFromDialog()
      if (loaded) onOfflinePackLoaded(loaded)
    } catch (cause) {
      setDesktopErr(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setDesktopBusy(false)
    }
  }

  const handleDesktopOnlineConnect = async (ev: FormEvent) => {
    ev.preventDefault()
    if (desktopBusy || !desktopOnlineUrl.trim()) return
    setDesktopBusy(true)
    setDesktopErr('')
    try {
      const mod = await import('./portalOfflineMode')
      await mod.saveDesktopServerUrl(desktopOnlineUrl.trim())
      await mod.openOnlinePortalInDesktop(desktopOnlineUrl.trim())
    } catch (cause) {
      setDesktopErr(cause instanceof Error ? cause.message : String(cause))
      setDesktopBusy(false)
    }
  }

  return (
    <>
      <main className="splash">
        <div className="gate-dual-shell">
          <div className={`splash-card ${tone === 'bad' ? 'is-bad' : ''}`} style={{ width: '100%' }}>
            <div className="brand-mark">班底 · 客户专属验收入口</div>
            <h1>{isDesktop ? '欢迎使用班底验收端' : title}</h1>
            <p className="small dim" style={{ marginBottom: 0 }}>
              {isDesktop
                ? '无需配置服务器：可直接打开顾问发来的离线验收包（.bandi-review.zip）看图确认并导出回执，也可输入在线验收地址直连项目。'
                : text}
            </p>
          </div>

          {isDesktop ? (
            <div className="gate-dual-grid" data-testid="desktop-dual-mode-grid">
              <section className="gate-entry-card" data-testid="desktop-offline-card">
                <h2>方式一 · 打开离线验收包（推荐 · 免联网）</h2>
                <p className="small dim" style={{ margin: 0 }}>
                  选择顾问微信发给您的 <code>.bandi-review.zip</code> 文件，自动校验防篡改指纹，断网也能高清看图并生成签收回执。
                </p>
                {desktopErr && <p className="portal-dialog-err" role="alert">{desktopErr}</p>}
                <div style={{ marginTop: 'auto', paddingTop: 10 }}>
                  <button
                    type="button"
                    className="btn btn-ok"
                    disabled={desktopBusy}
                    onClick={() => void handleOpenOfflinePack()}
                    data-testid="desktop-open-pack-btn"
                  >
                    {desktopBusy ? '正在校验验收包…' : '选择并打开验收包（.bandi-review.zip）'}
                  </button>
                </div>
              </section>

              <section className="gate-entry-card" data-testid="desktop-online-card">
                <h2>方式二 · 连接顾问在线验收服务</h2>
                <p className="small dim" style={{ margin: 0 }}>
                  粘贴顾问提供的在线验收网址（客户端仅记住服务地址，绝不保存您的登录密码）。
                </p>
                <form className="form" onSubmit={(ev) => void handleDesktopOnlineConnect(ev)}>
                  <label>
                    <span>顾问验收服务网址</span>
                    <input
                      className="input mono"
                      type="text"
                      value={desktopOnlineUrl}
                      onChange={(e) => setDesktopOnlineUrl(e.target.value)}
                      disabled={desktopBusy}
                      placeholder="粘贴顾问提供的在线验收链接"
                      data-testid="desktop-online-url-input"
                    />
                  </label>
                  <button type="submit" className="btn" disabled={desktopBusy || !desktopOnlineUrl.trim()} data-testid="desktop-online-connect-btn">
                    {desktopBusy ? '正在连接…' : '连接并打开在线验收'}
                  </button>
                </form>
              </section>
            </div>
          ) : (
            <div className="gate-dual-grid" data-testid="portal-dual-entry-grid">
              <section className="gate-entry-card" data-testid="portal-password-entry-card">
                <h2>已有密码？直接登录</h2>
                <p className="small dim" style={{ margin: 0 }}>
                  之前已经设过密码的老板，换电脑或手机可直接凭邮箱和密码进入，无需重索链接。
                </p>
                {error && <p className="portal-dialog-err" role="alert">{error}</p>}
                <form className="form" onSubmit={(ev) => void handlePasswordLogin(ev)} data-testid="portal-password-login-form">
                  <label>
                    <span>项目编号</span>
                    <input
                      className="input mono"
                      type="text"
                      value={eid}
                      onChange={(e) => setEid(e.target.value)}
                      disabled={busy}
                      placeholder="例如 eng-manju-studio"
                      autoComplete="off"
                    />
                  </label>
                  <label>
                    <span>受邀邮箱</span>
                    <input
                      className="input"
                      type="email"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      disabled={busy}
                      placeholder="您的受邀邮箱"
                      autoComplete="username"
                    />
                  </label>
                  <label>
                    <span>登录密码</span>
                    <input
                      className="input"
                      type="password"
                      value={pw}
                      onChange={(e) => setPw(e.target.value)}
                      disabled={busy}
                      placeholder="您设置好的登录密码"
                      autoComplete="current-password"
                    />
                  </label>
                  <button
                    type="button"
                    className="btn btn-ghost small"
                    style={{ alignSelf: 'flex-start', padding: '4px 10px' }}
                    data-testid="portal-password-login-toggle"
                    onClick={() => setShowAdvancedTotp((v) => !v)}
                  >
                    {showAdvancedTotp ? '收起安全验证器选项' : '已开启企业动态验证器？点击展开'}
                  </button>
                  {showAdvancedTotp && (
                    <label>
                      <span>6 位动态验证码</span>
                      <input
                        className="input mono"
                        type="password"
                        inputMode="numeric"
                        maxLength={6}
                        value={totp}
                        onChange={(e) => setTotp(e.target.value.replace(/\D/g, '').slice(0, 6))}
                        disabled={busy}
                        placeholder="未开启可留空"
                        autoComplete="one-time-code"
                      />
                    </label>
                  )}
                  <button type="submit" className="btn" disabled={busy} data-testid="portal-password-login-submit">
                    {busy ? '登录中…' : '用密码直接登录'}
                  </button>
                </form>
              </section>

              <section className="gate-entry-card" data-testid="portal-invite-entry-card">
                <h2>首次访问？用顾问新发的专属链接</h2>
                <p className="small dim" style={{ margin: 0 }}>
                  如果这是第一次打开，或旧链接已在微信里点开过，请粘贴顾问新发来的专属验收链接。
                </p>
                {inviteError && <p className="portal-dialog-err" role="alert">{inviteError}</p>}
                <form className="form" onSubmit={(ev) => void handleInlineLinkSubmit(ev)}>
                  <label>
                    <span>专属验收链接或邀请码</span>
                    <input
                      className="input mono"
                      type="text"
                      value={inlineLink}
                      onChange={(e) => {
                        setInlineLink(e.target.value)
                        if (inviteError) setInviteError('')
                      }}
                      disabled={busy}
                      placeholder="粘贴顾问发来的专属链接或邀请码"
                      autoComplete="off"
                      spellCheck={false}
                    />
                  </label>
                  <div className="btn-row">
                    <button type="submit" className="btn btn-ok" disabled={busy || !inlineLink.trim()}>
                      {busy ? '验证中…' : '验证并进入验收'}
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost"
                      onClick={() => {
                        setInviteError('')
                        setOpen(true)
                      }}
                    >
                      {actionLabel}
                    </button>
                  </div>
                </form>
              </section>
            </div>
          )}
        </div>
      </main>
      <InviteTokenModal
        open={open}
        busy={busy}
        error={inviteError}
        onSubmit={(token) => void handleSubmitToken(token)}
        onClose={() => setOpen(false)}
      />
    </>
  )
}
