import { EmptyState, Panel } from '../components/shared'
import type { EngagementDetail } from '../types'

export function ArdView({ detail }: { detail: EngagementDetail }) {
  const ard = detail.ard
  if (!ard) {
    return <EmptyState title="ARD 尚未生成" body="先完成 Discovery，再锁定问题、范围、非目标和 AC。" />
  }
  return (
    <div className="ard-grid">
      <Panel
        title={`ARD v${ard.version}`}
        kicker="REQUIREMENT CONTRACT"
        action={<span className={`status-chip status-chip--${ard.status}`}>{ard.status.toUpperCase()}</span>}
      >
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
