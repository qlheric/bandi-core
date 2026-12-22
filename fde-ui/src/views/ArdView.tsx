import { useState } from 'react'
import { lockArd } from '../api'
import { EmptyState, errorText, Panel } from '../components/shared'
import type { EngagementDetail } from '../types'

export function ArdView({ detail, onChanged }: { detail: EngagementDetail; onChanged?: () => void }) {
  const [lockBusy, setLockBusy] = useState(false)
  const [lockErr, setLockErr] = useState('')
  const ard = detail.ard
  if (!ard) {
    return <EmptyState title="ARD 尚未生成" body="先完成 Discovery，再用 scripts/fde.py ard-create 生成需求契约。" />
  }
  const onLock = () => {
    if (lockBusy || ard.status !== 'draft') return
    if (!window.confirm(`确认锁定 ARD v${ard.version}？锁版后可作为客户发布候选基线。`)) return
    setLockBusy(true)
    setLockErr('')
    lockArd(detail.engagement.engagement_id, ard.version)
      .then(() => onChanged?.())
      .catch((cause: unknown) => setLockErr(errorText(cause)))
      .finally(() => setLockBusy(false))
  }
  return (
    <div className="ard-grid">
      <Panel
        title={`ARD v${ard.version}`}
        kicker="REQUIREMENT CONTRACT"
        action={
          <div className="admin-row__actions">
            <span className={`status-chip status-chip--${ard.status}`}>{ard.status.toUpperCase()}</span>
            {ard.status === 'draft' && (
              <button className="admin-btn admin-btn--primary" type="button" onClick={onLock} disabled={lockBusy}>
                {lockBusy ? '锁定中…' : '锁定 AC/DoD'}
              </button>
            )}
          </div>
        }
      >
        {lockErr && <p className="admin-error">锁定失败：{lockErr}</p>}
        <div className="ard-block">
          <span>PROBLEM</span>
          <p>{ard.problem}</p>
        </div>
        <div className="ard-block">
          <span>SCOPE</span>
          <p>{ard.scope}</p>
        </div>
        <div className="ard-split">
          <div>
            <span>NON-GOALS</span>
            <ul>{ard.non_goals.map((item) => <li key={item}>{item}</li>)}</ul>
          </div>
          <div>
            <span>ASSUMPTIONS</span>
            <ul>
              {ard.assumptions.map((item, index) => (
                <li key={index}>
                  {item.text} <small>{item.owner} / {item.validate_by}</small>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </Panel>

      <Panel title="ACCEPTANCE CRITERIA" kicker="AC / DEFINITION OF DONE">
        <div className="criteria">
          {detail.acceptance.map((ac) => (
            <article className={`criterion ${ac.covered ? 'is-covered' : ''}`} key={ac.ac_id}>
              <header>
                <span>{ac.ac_id}</span>
                <span className={ac.covered ? 'ok' : 'gap'}>{ac.covered ? 'COVERED' : 'GAP'}</span>
              </header>
              <b>{ac.statement}</b>
              <p>{ac.verification}</p>
              <footer>
                {ac.evidence_ids.length ? ac.evidence_ids.map((id) => <code key={id}>{id}</code>) : 'NO EVIDENCE'}
              </footer>
            </article>
          ))}
        </div>
      </Panel>
    </div>
  )
}
