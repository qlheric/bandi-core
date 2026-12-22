import {
  effectivePacketStatus,
  EmptyState,
  goLiveLabel,
  Panel,
} from '../components/shared'
import type { EngagementDetail } from '../types'

export function EvidenceView({ detail }: { detail: EngagementDetail }) {
  const packet = detail.packet
  const readiness = detail.readiness
  const effective = effectivePacketStatus(packet?.status, readiness)
  const validEvidence = detail.evidence.filter((e) => !e.invalidated_by)
  return (
    <div className="evidence-grid">
      <Panel title="EVIDENCE CHAIN" kicker={`${detail.evidence.length} ARTIFACTS`}>
        {detail.evidence.length ? (
          <div className="timeline">
            {detail.evidence.map((item) => (
              <article className={`timeline__item ${item.invalidated_by ? 'is-invalid' : ''}`} key={item.evidence_id}>
                <span className="timeline__node" />
                <div>
                  <header>
                    <b>{item.kind.toUpperCase()}</b>
                    <code>{item.evidence_id}</code>
                    {item.invalidated_by && <span className="chip chip--red">INVALIDATED</span>}
                  </header>
                  <p>{item.ref}</p>
                  <footer>
                    <span>AC {item.ac_ids.join(' / ')}</span>
                    <span>{item.sha256 ? item.sha256.slice(0, 12) : 'NO HASH'}</span>
                  </footer>
                </div>
              </article>
            ))}
          </div>
        ) : (
          <EmptyState title="证据链为空" body="跑一次门禁/eval/shadow，把可核引用挂到 AC。" />
        )}
      </Panel>

      <div className="evidence-side">
        <Panel title="GO-LIVE PACKET" kicker="SIGN-OFF">
          {packet ? (
            <>
              <div className={`packet-status packet-status--${effective}`}>{effective.toUpperCase()}</div>
              <ul className="packet-list">
                <li><span>Evidence</span><b>{packet.evidence_ids.length}</b></li>
                <li><span>客户 AC 批准</span><b>{readiness.ac_approved}/{readiness.ac_total}</b></li>
                <li><span>客户 Go-Live 双签</span><b>{goLiveLabel(readiness.go_live_state)}</b></li>
                <li><span>FDE 准备状态</span><b>{effective === 'draft' ? 'draft' : 'ready'}</b></li>
              </ul>
            </>
          ) : (
            <EmptyState title="未生成上线包" body="AC 和证据齐了，再生成 GoLivePacket。" />
          )}
        </Panel>
        <Panel title="HANDOVER TRIAD" kicker="CUSTOMER OWNS IT">
          <ul className="checklist">
            <li>
              Runbook 实测
              {validEvidence.some((e) => e.kind === 'runbook') ? '（已关联，未验证）' : '（未验证）'}
            </li>
            <li className={readiness.client_approved ? 'is-ok' : ''}>
              客户 owner 签字（{goLiveLabel(readiness.go_live_state)}）
            </li>
            <li>
              培训 / 独立操作
              {validEvidence.some((e) => e.kind === 'training') ? '（已关联，未验证）' : '（未验证）'}
            </li>
            <li>回滚演练</li>
          </ul>
        </Panel>
      </div>
    </div>
  )
}
