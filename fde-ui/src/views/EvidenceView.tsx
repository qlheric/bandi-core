import { useState } from 'react'
import { promoteTaskToEvidence } from '../api'
import {
  effectivePacketStatus,
  EmptyState,
  errorText,
  goLiveLabel,
  Panel,
} from '../components/shared'
import type { EngagementDetail } from '../types'

export function EvidenceView({ detail, onChanged }: { detail: EngagementDetail; onChanged?: () => void }) {
  const [promoteBusy, setPromoteBusy] = useState('')
  const [promoteErr, setPromoteErr] = useState('')
  const [promoteMsg, setPromoteMsg] = useState('')
  const packet = detail.packet
  const readiness = detail.readiness
  const effective = effectivePacketStatus(packet?.status, readiness)
  const validEvidence = detail.evidence.filter((e) => !e.invalidated_by)
  const linkedTasks = detail.linked_tasks ?? []

  const onPromoteTask = (taskId: string) => {
    if (promoteBusy) return
    setPromoteBusy(taskId)
    setPromoteErr('')
    setPromoteMsg('')
    promoteTaskToEvidence(detail.engagement.engagement_id, taskId)
      .then((res) => {
        setPromoteMsg(`已将任务 ${taskId} 转为内部证据 ${res.evidence.evidence_id}（visibility=internal，不自动发布）`)
        onChanged?.()
      })
      .catch((cause: unknown) => setPromoteErr(errorText(cause)))
      .finally(() => setPromoteBusy(''))
  }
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
        <Panel title="LINKED TASKS" kicker="BANDI EXECUTION TRACE">
          {promoteErr && <p className="admin-error">转证据失败：{promoteErr}</p>}
          {promoteMsg && <p className="admin-ok">{promoteMsg}</p>}
          {linkedTasks.length > 0 ? (
            <div className="admin-table">
              {linkedTasks.map((task) => {
                const promotable = (task.status === 'done' || task.status === 'verified') && task.ac_ids.length > 0
                return (
                  <div className="admin-row" key={task.task_id}>
                    <div className="admin-row__main">
                      <b>{task.title || task.task_id}</b>
                      <small>
                        状态 {task.status} · AC {task.ac_ids.join(' / ') || '未绑定'}
                        {task.artifact_hash ? ` · SHA ${task.artifact_hash.slice(0, 12)}` : ''}
                      </small>
                      <code>{task.task_id}</code>
                    </div>
                    <button
                      className="admin-btn"
                      type="button"
                      disabled={!promotable || promoteBusy === task.task_id}
                      onClick={() => onPromoteTask(task.task_id)}
                    >
                      {promoteBusy === task.task_id ? '转换中…' : '转为内部证据'}
                    </button>
                  </div>
                )
              })}
            </div>
          ) : (
            <p className="note">尚无绑定到该 Engagement 的班底任务。</p>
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
