import { useEffect, useId, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import * as api from './api'
import { loginWithPassword } from './portalExtrasApi'
import { extractInviteToken } from './portalHelpers'
import type { SessionView } from './types'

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
    <dialog
      ref={dialogRef}
      className="portal-dialog"
      aria-labelledby={titleId}
      onClose={handleClose}
    >
      <div className="portal-dialog-head">
        <div>
          <div className="brand-mark">客户专属验收入口</div>
          <h1 id={titleId} className="portal-dialog-title">
            请输入专属验收链接或邀请码
          </h1>
        </div>
        <button
          type="button"
          className="btn btn-ghost"
          onClick={() => dialogRef.current?.close()}
          disabled={busy}
        >
          关闭
        </button>
      </div>
      <p className="portal-dialog-desc">
        请粘贴交付顾问发给您的专属验收链接或邀请码；验证通过后即可进入专属验收页面，验证结果仅在当前浏览器窗口内生效，不会在电脑里存留密码。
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
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => dialogRef.current?.close()}
            disabled={busy}
          >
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

/** 门户入场门禁页（需要邀请 / 链接失效 / 已退出）+ 原生邀请凭证弹窗组合。 */
export function PortalGateSplash({
  title,
  text,
  tone,
  actionLabel,
  actionGhost,
  onRedeemed,
  onResolveError,
}: {
  title: string
  text: string
  tone?: 'bad'
  actionLabel: string
  actionGhost?: boolean
  onRedeemed: (session: SessionView) => void
  onResolveError: (err: unknown) => string
}) {
  const [open, setOpen] = useState(false)
  const [loginOpen, setLoginOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [eid, setEid] = useState('')
  const [email, setEmail] = useState('')
  const [pw, setPw] = useState('')
  const [totp, setTotp] = useState('')

  const handleSubmit = async (token: string) => {
    setBusy(true)
    setError('')
    try {
      const res = await api.redeem(token)
      setOpen(false)
      onRedeemed(res.session)
    } catch (err) {
      setError(onResolveError(err))
    } finally {
      setBusy(false)
    }
  }

  const handlePasswordLogin = async (ev: FormEvent) => {
    ev.preventDefault()
    if (busy) return
    if (!eid.trim() || !email.trim() || !pw) {
      setError('请填写项目编号、邮箱与个人口令。')
      return
    }
    setBusy(true)
    setError('')
    try {
      const res = await loginWithPassword(eid.trim(), email.trim(), pw, totp.trim())
      setPw('')
      setTotp('')
      setLoginOpen(false)
      onRedeemed(res.session)
    } catch (err) {
      setError(err instanceof api.PortalApiError ? `${err.message}（${err.code}）` : onResolveError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <main className="splash">
        <div className={`splash-card ${tone === 'bad' ? 'is-bad' : ''}`}>
          <div className="brand-mark">客户专属验收入口</div>
          <h1>
            {title}
          </h1>
          <p>
            {text}
          </p>
          <div className="splash-actions">
            <button
              type="button"
              className={actionGhost ? 'btn btn-ghost' : 'btn'}
              onClick={() => {
                setError('')
                setLoginOpen(false)
                setOpen(true)
              }}
            >
              {actionLabel}
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              data-testid="portal-password-login-toggle"
              onClick={() => {
                setError('')
                setLoginOpen((prev) => !prev)
              }}
            >
              {loginOpen ? '收起口令续登' : '已激活账号口令续登'}
            </button>
          </div>
          {loginOpen && (
            <form className="form" onSubmit={(ev) => void handlePasswordLogin(ev)} data-testid="portal-password-login-form">
              {error && <p className="portal-dialog-err" role="alert">{error}</p>}
              <label>
                <span>项目编号</span>
                <input className="input mono" type="text" value={eid} onChange={(e) => setEid(e.target.value)} disabled={busy} placeholder="如 eng-001" autoComplete="off" />
              </label>
              <label>
                <span>受邀邮箱</span>
                <input className="input" type="email" value={email} onChange={(e) => setEmail(e.target.value)} disabled={busy} placeholder="受邀邮箱地址" autoComplete="username" />
              </label>
              <label>
                <span>个人口令</span>
                <input className="input" type="password" value={pw} onChange={(e) => setPw(e.target.value)} disabled={busy} placeholder="已激活的 ≥12 位强口令" autoComplete="current-password" />
              </label>
              <label>
                <span>离线动态码（如已开启 TOTP）</span>
                <input className="input mono" type="password" inputMode="numeric" maxLength={6} value={totp} onChange={(e) => setTotp(e.target.value.replace(/\D/g, '').slice(0, 6))} disabled={busy} placeholder="6 位数字（未开启可留空）" autoComplete="one-time-code" />
              </label>
              <div className="splash-actions">
                <button type="submit" className="btn" disabled={busy}>
                  {busy ? '登录中…' : '口令登录进入验收'}
                </button>
              </div>
            </form>
          )}
        </div>
      </main>
      <InviteTokenModal
        open={open}
        busy={busy}
        error={error}
        onSubmit={(token) => void handleSubmit(token)}
        onClose={() => setOpen(false)}
      />
    </>
  )
}
