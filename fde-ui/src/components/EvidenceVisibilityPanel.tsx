import { useState } from 'react'
import { setEvidenceVisibility } from '../api'
import { ActionConfirmModal, useConfirmDialog } from './ActionConfirmModal'
import { errorText, Panel } from './shared'
import type { EngagementDetail } from '../types'

export function EvidenceVisibilityPanel({
  engagementId,
  detail,
  onChanged,
  onReloadPreview,
  onNotify,
}: {
  engagementId: string
  detail: EngagementDetail
  onChanged: () => void
  onReloadPreview: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const [evidenceBusy, setEvidenceBusy] = useState('')
  const [evidenceErr, setEvidenceErr] = useState('')
  const [evidenceMsg, setEvidenceMsg] = useState('')
  const { confirmAction, modalProps } = useConfirmDialog()

  const onSetVisibility = (evidenceId: string, visibility: 'client' | 'internal') => {
    if (evidenceBusy) return
    const applyVisibility = () => {
      setEvidenceBusy(evidenceId)
      setEvidenceErr('')
      setEvidenceMsg('')
      setEvidenceVisibility(engagementId, evidenceId, visibility)
        .then((res) => {
          const text = `证据 ${res.evidence.evidence_id} 可见性已改为 ${res.evidence.visibility}（仅候选；需到发布面板显式发布才进入客户门户当前版本）`
          setEvidenceMsg(text)
          onNotify?.('ok', text)
          onChanged()
          onReloadPreview()
        })
        .catch((cause: unknown) => setEvidenceErr(errorText(cause)))
        .finally(() => setEvidenceBusy(''))
    }
    if (visibility === 'client') {
      void confirmAction({
        kicker: '客户可见性白名单确认',
        title: `确认将证据 ${evidenceId} 设为客户可见候选`,
        description:
          '切换为客户可见后该证据将纳入客户门户发布候选清单（仍需在发布面板显式发布才会对客户生效）。请先确认该证据不包含内部敏感信息。',
        confirmLabel: '确认设为客户可见',
        tone: 'danger',
      }).then((ok) => {
        if (ok) applyVisibility()
      })
      return
    }
    applyVisibility()
  }

  return (
    <Panel
      id="section-evidence-visibility"
      testId="panel-evidence-visibility"
      title="证据可见性白名单"
      kicker="仅改发布候选 · 不自动发布"
    >
      <ActionConfirmModal {...modalProps} />
      <p className="admin-hint">
        仅修改候选，需到发布面板显式发布才会进入客户门户当前版本；本操作不会自动发布。已失效证据不可切换。
      </p>
      {evidenceErr && <p className="admin-error">切换失败：{evidenceErr}</p>}
      {evidenceMsg && <p className="admin-ok" data-testid="evidence-visibility-ok">{evidenceMsg}</p>}
      {detail.evidence.length > 0 ? (
        <div className="admin-table">
          {detail.evidence.map((item) => {
            const vis = item.visibility ?? 'internal'
            const invalid = Boolean(item.invalidated_by)
            const busy = evidenceBusy === item.evidence_id
            return (
              <div className="admin-row" key={item.evidence_id} data-testid={`ev-vis-row-${item.evidence_id}`}>
                <div className="admin-row__main">
                  <b>
                    {item.kind.toUpperCase()} · {item.evidence_id}
                  </b>
                  <small>
                    可见性：{vis === 'client' ? '客户可见（client）' : '仅内部（internal）'}{' '}
                    {invalid ? '· 已失效' : ''} · 关联验收标准 {item.ac_ids.join(' / ')}
                  </small>
                </div>
                <div className="admin-row__actions">
                  <button
                    className={`admin-btn ${vis === 'internal' ? 'is-active' : ''}`}
                    type="button"
                    disabled={invalid || busy || vis === 'internal'}
                    onClick={() => onSetVisibility(item.evidence_id, 'internal')}
                    data-testid={`ev-vis-internal-${item.evidence_id}`}
                  >
                    设为仅内部
                  </button>
                  <button
                    className={`admin-btn ${vis === 'client' ? 'is-active' : ''}`}
                    type="button"
                    disabled={invalid || busy || vis === 'client'}
                    onClick={() => onSetVisibility(item.evidence_id, 'client')}
                    data-testid={`ev-vis-client-${item.evidence_id}`}
                  >
                    设为客户可见
                  </button>
                </div>
              </div>
            )
          })}
        </div>
      ) : (
        <p className="note">还没有证据。请先在「03 AI 工位与证据」中登记或晋升证据。</p>
      )}
    </Panel>
  )
}
