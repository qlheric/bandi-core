import { useEffect, useId, useRef, useState } from 'react'
import type React from 'react'
import { getAuthConfig } from '../api'
import type { BrowserAuthConfig } from '../api'

export interface TokenAuthModalProps {
  open: boolean
  hasStoredToken: boolean
  notice?: string
  onSubmit: (token: string) => void
  onClear?: () => void
  onDismiss: () => void
}

/**
 * 内部操作令牌认证弹窗（基于原生 <dialog> showModal）：
 * - 不触碰 localStorage，令牌存储与请求头统一委托给 api.ts；
 * - 遵循原生顶层模态语义，由浏览器管理焦点陷阱、::backdrop 与 Esc 关闭。
 */
export function TokenAuthModal({
  open,
  hasStoredToken,
  notice,
  onSubmit,
  onClear,
  onDismiss,
}: TokenAuthModalProps) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const titleId = useId()
  const [value, setValue] = useState('')
  const [reveal, setReveal] = useState(false)
  const [localHint, setLocalHint] = useState('')
  const [shakeSeq, setShakeSeq] = useState(0)
  const [authCfg, setAuthCfg] = useState<BrowserAuthConfig | null>(null)

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (open) {
      setValue('')
      setReveal(false)
      setLocalHint('')
      void getAuthConfig().then((cfg) => setAuthCfg(cfg))
      if (!dialog.open) {
        dialog.showModal()
      }
      const timer = window.setTimeout(() => inputRef.current?.focus(), 20)
      return () => window.clearTimeout(timer)
    }
    if (dialog.open) {
      dialog.close()
    }
  }, [open])

  const handleClose = () => {
    const dialog = dialogRef.current
    if (dialog) {
      dialog.returnValue = ''
    }
    if (open) {
      onDismiss()
    }
  }

  const handleSubmit = (ev: React.FormEvent) => {
    ev.preventDefault()
    const trimmed = value.trim()
    if (!trimmed) {
      setLocalHint('请先输入内部操作令牌后再连接。')
      setShakeSeq((n) => n + 1)
      inputRef.current?.focus()
      return
    }
    setLocalHint('')
    onSubmit(trimmed)
  }

  const activeError = localHint || notice || ''

  return (
    <dialog
      ref={dialogRef}
      className="auth-dialog"
      aria-labelledby={titleId}
      onClose={handleClose}
    >
      <div className="auth-dialog__head">
        <div>
          <span className="auth-dialog__kicker">BANDI // INTERNAL ACCESS GATE</span>
          <h1 id={titleId} className="auth-dialog__title">
            内部操作令牌认证
          </h1>
        </div>
        <button
          type="button"
          className="ghost-btn auth-dialog__close"
          onClick={() => dialogRef.current?.close()}
          aria-label="关闭认证弹窗"
        >
          关闭
        </button>
      </div>

      <p className="auth-dialog__desc">
        认证后将自动兑换为 <code>HttpOnly</code> 安全会话 Cookie（不在浏览器本地明文落盘）。
        可点击企业 SSO 一键登录，或粘贴控制台/命名操作员令牌（本机默认位于 <code>var/console/token</code>）。
      </p>

      {authCfg?.oidc_pkce?.enabled && (
        <div className="box-framed" style={{ marginBottom: '0.75rem' }}>
          <div className="row-between">
            <span>企业统一身份认证（OIDC Auth Code + PKCE S256）</span>
            <a className="metal-btn metal-btn--accent" href="/api/fde/auth/oidc/login" data-testid="oidc-pkce-login-btn">
              企业 SSO 登录
            </a>
          </div>
        </div>
      )}

      {activeError && (
        <p key={shakeSeq} className="auth-dialog__alert is-shake" role="alert">
          {activeError}
        </p>
      )}

      <form className="auth-dialog__form" onSubmit={handleSubmit}>
        <label className="auth-dialog__field">
          <span>内部操作令牌（X-Console-Token）</span>
          <div className="auth-dialog__input-row">
            <input
              ref={inputRef}
              type={reveal ? 'text' : 'password'}
              autoFocus
              autoComplete="off"
              spellCheck={false}
              placeholder="粘贴内部控制台或操作员令牌…"
              value={value}
              onChange={(ev) => {
                setValue(ev.target.value)
                if (localHint) setLocalHint('')
              }}
            />
            <button
              type="button"
              className="ghost-btn"
              onClick={() => setReveal((prev) => !prev)}
            >
              {reveal ? '隐藏' : '显示'}
            </button>
          </div>
        </label>

        <div className="auth-dialog__actions">
          {hasStoredToken && onClear && (
            <button
              type="button"
              className="ghost-btn auth-dialog__clear"
              onClick={onClear}
            >
              清除已存令牌
            </button>
          )}
          <div className="auth-dialog__actions-right">
            <button
              type="button"
              className="ghost-btn"
              onClick={() => dialogRef.current?.close()}
            >
              稍后处理
            </button>
            <button type="submit" className="metal-btn metal-btn--accent">
              确认并连接
            </button>
          </div>
        </div>
      </form>
    </dialog>
  )
}
