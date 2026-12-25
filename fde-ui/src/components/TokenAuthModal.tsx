import { useEffect, useId, useRef, useState } from 'react'
import type React from 'react'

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

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (open) {
      setValue('')
      setReveal(false)
      setLocalHint('')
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
        请输入本地控制台内部操作令牌（默认与本地控制台共用，路径为本机 <code>var/console/token</code>，也可输入管理员签发的命名操作员令牌）。
      </p>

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
