import { useCallback, useEffect, useId, useRef, useState } from 'react'
import type React from 'react'

export interface ConfirmDialogRequest {
  mode: 'confirm' | 'prompt'
  title: string
  kicker?: string
  description: string
  confirmLabel?: string
  cancelLabel?: string
  tone?: 'accent' | 'danger'
  inputLabel?: string
  inputPlaceholder?: string
  defaultValue?: string
}

interface PendingDialog extends ConfirmDialogRequest {
  resolve: (result: string | boolean | null) => void
}

/**
 * 统一原生 <dialog> 确认与原因输入弹窗（替代浏览器原生 window.confirm / window.prompt）：
 * - 遵循 Modern Web Guidance：showModal() 顶层模态、Esc 关闭、overscroll-behavior: contain；
 * - 不碰 localStorage / 外链 / console。
 */
export function ActionConfirmModal({
  request,
  onConfirm,
  onCancel,
}: {
  request: ConfirmDialogRequest | null
  onConfirm: (value?: string) => void
  onCancel: () => void
}) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const cancelBtnRef = useRef<HTMLButtonElement>(null)
  const titleId = useId()
  const [text, setText] = useState('')
  const open = request !== null

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (request) {
      setText(request.defaultValue ?? '')
      if (!dialog.open) {
        dialog.showModal()
      }
      const timer = window.setTimeout(() => {
        if (request.mode === 'prompt') {
          inputRef.current?.focus()
          inputRef.current?.select()
        } else if (request.tone === 'danger') {
          cancelBtnRef.current?.focus()
        }
      }, 20)
      return () => window.clearTimeout(timer)
    }
    if (dialog.open) {
      dialog.close()
    }
  }, [request])

  const handleClose = () => {
    const dialog = dialogRef.current
    if (dialog) dialog.returnValue = ''
    if (open) onCancel()
  }

  const handleSubmit = (ev: React.FormEvent) => {
    ev.preventDefault()
    if (!request) return
    if (request.mode === 'prompt') {
      onConfirm(text)
    } else {
      onConfirm()
    }
  }

  return (
    <dialog
      ref={dialogRef}
      className={`auth-dialog ${request?.tone === 'danger' ? 'auth-dialog--danger' : ''}`}
      aria-labelledby={titleId}
      onClose={handleClose}
    >
      {request && (
        <>
          <div className="auth-dialog__head">
            <div>
              <span className="auth-dialog__kicker">
                {request.kicker || 'BANDI // ACTION CONFIRMATION'}
              </span>
              <h1 id={titleId} className="auth-dialog__title">
                {request.title}
              </h1>
            </div>
            <button
              type="button"
              className="ghost-btn auth-dialog__close"
              onClick={() => dialogRef.current?.close()}
              aria-label="关闭确认弹窗"
            >
              关闭
            </button>
          </div>
          <p className="auth-dialog__desc">
            {request.description}
          </p>
          <form className="auth-dialog__form" onSubmit={handleSubmit}>
            {request.mode === 'prompt' && (
              <label className="auth-dialog__field">
                <span>
                  {request.inputLabel || '请输入说明'}
                </span>
                <input
                  ref={inputRef}
                  type="text"
                  value={text}
                  onChange={(ev) => setText(ev.target.value)}
                  placeholder={request.inputPlaceholder || ''}
                  autoComplete="off"
                />
              </label>
            )}
            <div className="auth-dialog__actions">
              <div className="auth-dialog__actions-right">
                <button
                  ref={cancelBtnRef}
                  type="button"
                  className="ghost-btn"
                  onClick={() => dialogRef.current?.close()}
                >
                  {request.cancelLabel || '取消'}
                </button>
                <button
                  type="submit"
                  className={`metal-btn ${request.tone === 'danger' ? 'auth-dialog__clear' : 'metal-btn--accent'}`}
                >
                  {request.confirmLabel || '确认执行'}
                </button>
              </div>
            </div>
          </form>
        </>
      )}
    </dialog>
  )
}

/** React Hook：以 Promise 方式唤起原生 <dialog> 确认或输入弹窗。 */
export function useConfirmDialog() {
  const [pending, setPending] = useState<PendingDialog | null>(null)
  const pendingRef = useRef<PendingDialog | null>(null)

  const settle = useCallback((result: string | boolean | null) => {
    const cur = pendingRef.current
    pendingRef.current = null
    setPending(null)
    if (cur) cur.resolve(result)
  }, [])

  useEffect(() => {
    return () => {
      if (pendingRef.current) {
        const cur = pendingRef.current
        pendingRef.current = null
        cur.resolve(cur.mode === 'prompt' ? null : false)
      }
    }
  }, [])

  const confirmAction = useCallback((opts: Omit<ConfirmDialogRequest, 'mode'>): Promise<boolean> => {
    if (pendingRef.current) {
      const prev = pendingRef.current
      pendingRef.current = null
      prev.resolve(prev.mode === 'prompt' ? null : false)
    }
    return new Promise<boolean>((resolve) => {
      const next: PendingDialog = {
        ...opts,
        mode: 'confirm',
        resolve: (value) => resolve(Boolean(value)),
      }
      pendingRef.current = next
      setPending(next)
    })
  }, [])

  const promptAction = useCallback((opts: Omit<ConfirmDialogRequest, 'mode'>): Promise<string | null> => {
    if (pendingRef.current) {
      const prev = pendingRef.current
      pendingRef.current = null
      prev.resolve(prev.mode === 'prompt' ? null : false)
    }
    return new Promise<string | null>((resolve) => {
      const next: PendingDialog = {
        ...opts,
        mode: 'prompt',
        resolve: (value) => resolve(typeof value === 'string' ? value : null),
      }
      pendingRef.current = next
      setPending(next)
    })
  }, [])

  return {
    confirmAction,
    promptAction,
    modalProps: {
      request: pending,
      onConfirm: (val?: string) => settle(pendingRef.current?.mode === 'prompt' ? (val ?? '') : true),
      onCancel: () => settle(pendingRef.current?.mode === 'prompt' ? null : false),
    },
  }
}
