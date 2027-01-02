import { useEffect, useId, useRef, useState } from 'react'
import type React from 'react'
import { askFdeCopilot, askPortfolioCopilot } from '../api'
import type { CopilotAnswer, CopilotSuggestedAction } from '../api'
import { SlideOverSheet } from './SlideOverSheet'
import { errorText } from './shared'

const DEFAULT_PROMPTS: Array<{ id: string; label: string; question: string }> = [
  { id: 'blockers', label: '现在卡在哪？', question: '当前项目卡在哪些门禁或阻塞项？下一步最应该做什么？' },
  { id: 'acceptance', label: '哪些 AC 缺证据', question: '列出尚未覆盖或已过时的验收标准（AC）与缺口' },
  { id: 'draft_summary', label: '生成进度简报', question: '帮我生成一段面向业务方和老板的中文进度汇报摘要' },
  { id: 'handover_audit', label: '离线验签命令', question: '交接包和离线验签准备好了吗？给出 bandi-edge 验签命令' },
  { id: 'readonly_scan', label: '可用只读工具', question: '当前项目有哪些允许使用的只读扫描和沙箱工具？' },
]

export function FdeCopilotDrawer({
  open,
  engagementId,
  customer,
  onClose,
  onNavigate,
  onOpenDrawer,
  onNotify,
}: {
  open: boolean
  engagementId: string
  customer: string
  onClose: () => void
  onNavigate: (view: 'overview' | 'ard' | 'evidence' | 'admin') => void
  onOpenDrawer?: (drawer: 'readonly_tools' | 'quick_wizard') => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const inputId = useId()
  const [scope, setScope] = useState<'engagement' | 'portfolio'>('engagement')
  const [question, setQuestion] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [history, setHistory] = useState<CopilotAnswer[]>([])
  const reqSeqRef = useRef(0)
  const activeEidRef = useRef(engagementId)
  activeEidRef.current = engagementId

  useEffect(() => {
    reqSeqRef.current += 1
    setBusy(false)
    setQuestion('')
    setErr('')
    setHistory([])
  }, [engagementId])

  const runAsk = (text: string) => {
    const clean = text.trim()
    if (!clean || busy || (scope === 'engagement' && !engagementId)) return
    const targetEid = engagementId
    const targetScope = scope
    const seq = ++reqSeqRef.current
    setBusy(true)
    setErr('')
    const timeoutId = window.setTimeout(() => {
      if (reqSeqRef.current === seq) {
        reqSeqRef.current += 1
        setBusy(false)
        setErr('副驾诊断响应超时，请稍后重试。')
      }
    }, 15_000)
    const req =
      targetScope === 'portfolio'
        ? askPortfolioCopilot(clean).then((res) => ({
            copilot: {
              schema_version: res.copilot.schema_version,
              engagement_id: 'portfolio',
              engine: res.copilot.engine,
              llm_required: res.copilot.llm_required,
              data_level: `组合(${res.copilot.projects_count}项)`,
              intent: res.copilot.intent,
              write_action_blocked: res.copilot.write_action_blocked,
              question_scrubbed: res.copilot.question_scrubbed,
              answer: res.copilot.answer,
              citations: res.copilot.citations,
              suggested_actions: [],
              quick_prompts: [],
              actor: res.copilot.actor,
              answered_at: res.copilot.answered_at,
            } satisfies CopilotAnswer,
          }))
        : askFdeCopilot(targetEid, clean)
    req
      .then((res) => {
        if (reqSeqRef.current !== seq || (targetScope === 'engagement' && activeEidRef.current !== targetEid)) return
        setHistory((prev) => [res.copilot, ...prev].slice(0, 12))
        setQuestion('')
      })
      .catch((cause: unknown) => {
        if (reqSeqRef.current !== seq || (targetScope === 'engagement' && activeEidRef.current !== targetEid)) return
        setErr(errorText(cause))
      })
      .finally(() => {
        window.clearTimeout(timeoutId)
        if (reqSeqRef.current === seq) {
          setBusy(false)
        }
      })
  }

  const onSubmit = (event: React.FormEvent) => {
    event.preventDefault()
    runAsk(question)
  }

  const onTriggerAction = (act: CopilotSuggestedAction) => {
    if (act.drawer === 'readonly_tools' || act.drawer === 'quick_wizard') {
      onClose()
      onOpenDrawer?.(act.drawer)
      return
    }
    onClose()
    onNavigate(act.target_view)
    if (act.requires_human_confirm) {
      onNotify?.('info', `已跳转至对应工位：${act.label}（高危写动作需人工显式确认）`)
    }
  }

  const copySummary = (text: string) => {
    if (!navigator.clipboard) {
      onNotify?.('info', '当前浏览器不支持剪贴板直写，请手动选中复制。')
      return
    }
    navigator.clipboard
      .writeText(text)
      .then(() => onNotify?.('ok', '已复制诊断答复到剪贴板'))
      .catch(() => {
        /* 剪贴板权限拒绝时静默提示 */
        onNotify?.('info', '无法写入剪贴板，请手动复制文本')
      })
  }

  return (
    <SlideOverSheet
      open={open}
      busy={busy}
      title="离线确定性 FDE 副驾"
      kicker={`${customer || engagementId} · 确定性规则引擎 · 气隙内网无 LLM 可用 · R3 只读守卫`}
      testId="sheet-fde-copilot"
      width="lg"
      onClose={onClose}
    >
      <div className="copilot-shell" data-testid="fde-copilot-panel">
        <div className="ops-actions mb-xs" role="group" aria-label="副驾作用域">
          <button
            type="button"
            className={`admin-btn ${scope === 'engagement' ? 'admin-btn--primary' : ''}`}
            onClick={() => setScope('engagement')}
            data-testid="copilot-scope-engagement"
          >
            当前项目（{customer || engagementId || '未选'}）
          </button>
          <button
            type="button"
            className={`admin-btn ${scope === 'portfolio' ? 'admin-btn--primary' : ''}`}
            onClick={() => setScope('portfolio')}
            data-testid="copilot-scope-portfolio"
          >
            跨项目全局组合
          </button>
        </div>
        <div className="copilot-prompts" role="group" aria-label="快捷诊断问题">
          {DEFAULT_PROMPTS.map((item) => (
            <button
              key={item.id}
              type="button"
              className="ghost-btn copilot-chip"
              disabled={busy}
              onClick={() => runAsk(item.question)}
              data-testid={`copilot-quick-${item.id}`}
            >
              {item.label}
            </button>
          ))}
        </div>

        <form className="admin-form mt-sm" onSubmit={onSubmit} data-testid="copilot-form">
          <div className="admin-field">
            <label htmlFor={inputId}>输入中文问题（查门禁 / 验收缺口 / 写简报 / 查工具）</label>
            <textarea
              id={inputId}
              rows={2}
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="例如：当前卡在哪些门禁？或：帮我生成一段给客户看的进度说明"
              maxLength={1200}
              disabled={busy}
            />
          </div>
          <div className="admin-row__actions">
            <button
              type="submit"
              className="admin-btn admin-btn--primary"
              disabled={busy || !question.trim()}
              data-testid="copilot-submit-btn"
            >
              {busy ? '诊断中…' : '立即诊断（纯只读）'}
            </button>
            <span className="muted mono">不连公网 LLM · 绝不绕过人工签认</span>
          </div>
        </form>

        {err && (
          <p className="admin-error mt-sm" role="alert">
            诊断失败：{err}
          </p>
        )}

        <div className="copilot-feed mt-md" aria-live="polite" data-testid="copilot-feed">
          {history.length === 0 ? (
            <div className="copilot-empty">
              <p className="note">
                点击上方任意快捷问题，或输入中文提问。副驾直接读取当前项目的真实门禁、验收标准、证据指纹与只读工具策略，句句附出处且在断网环境同样可用。
              </p>
            </div>
          ) : (
            history.map((item, idx) => (
              <article
                key={`${item.answered_at}-${idx}`}
                className={`copilot-card ${item.write_action_blocked ? 'is-guard' : ''}`}
                data-testid="copilot-answer-card"
              >
                <header className="row-between">
                  <span className="mono muted">
                    意图：{item.intent} · 密级 {item.data_level}
                    {item.write_action_blocked ? ' · R3 写拦截' : ''}
                  </span>
                  <button
                    type="button"
                    className="ghost-btn"
                    onClick={() => copySummary(item.answer)}
                  >
                    复制答复
                  </button>
                </header>
                <pre className="copilot-answer">{item.answer}</pre>
                {item.citations.length > 0 && (
                  <div className="copilot-citations" aria-label="引用出处">
                    {item.citations.map((c, cIdx) => (
                      <span key={`${c.kind}-${c.ref}-${cIdx}`} className="pill">
                        {c.kind}: <b>{c.ref}</b>
                      </span>
                    ))}
                  </div>
                )}
                {item.suggested_actions.length > 0 && (
                  <div className="copilot-actions">
                    {item.suggested_actions.map((act) => (
                      <button
                        key={act.action_id}
                        type="button"
                        className={act.requires_human_confirm ? 'admin-btn admin-btn--primary' : 'admin-btn'}
                        onClick={() => onTriggerAction(act)}
                        data-testid={`copilot-action-${act.action_id}`}
                      >
                        {act.label}
                        {act.requires_human_confirm ? '（需人工确认）' : ''}
                      </button>
                    ))}
                  </div>
                )}
              </article>
            ))
          )}
        </div>
      </div>
    </SlideOverSheet>
  )
}
