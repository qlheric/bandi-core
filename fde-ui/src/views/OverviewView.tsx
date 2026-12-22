import {
  EMPTY_GATES,
  EmptyState,
  GATE_PHASE_TEXT,
  gateItemClass,
  gateMetrics,
  gatePhase,
  GateRow,
  goLiveLabel,
  Panel,
} from '../components/shared'
import type { EngagementDetail, EngagementSummary, Evidence, Gates } from '../types'

export function OverviewView({
  detail,
  summary,
  coverage,
  validEvidence,
  onArd,
  onEvidence,
}: {
  detail: EngagementDetail
  summary: EngagementSummary | null
  coverage: number
  validEvidence: Evidence[]
  onArd: () => void
  onEvidence: () => void
}) {
  const openAcs = detail.acceptance.filter((item) => !item.covered)
  const invalid = detail.evidence.filter((item) => item.invalidated_by)
  const overdueIds = detail.readiness.emergency_post_review_overdue
  const gates: Gates = detail.gates ?? EMPTY_GATES
  const handoverPhase = gatePhase(gates.handover)
  return (
    <div className="overview">
      <section className="command">
        <div className="command__beam" />
        <div className="command__main">
          <span className="command__label">NEXT HUMAN DECISION</span>
          <h2>{summary?.next_action ?? '补齐项目基线'}</h2>
          <p>
            {openAcs.length
              ? `还有 ${openAcs.length} 条 AC 没有可核证据；先补证据，再谈上线。`
              : '所有 AC 已有有效证据；检查 GoLivePacket 和 Handover 后进入签字。'}
          </p>
          <div className="command__actions">
            <button type="button" onClick={onArd}>查看需求契约</button>
            <button type="button" onClick={onEvidence}>检查证据链</button>
          </div>
        </div>
        <div className="command__ring">
          <span>{coverage}%</span>
          <small>AC READY</small>
        </div>
      </section>

      <div className="overview__grid">
        <Panel title="ACCEPTANCE READINESS" kicker="CONTRACT / AC">
          <div className="ac-list">
            {detail.acceptance.map((ac) => (
              <div className={`ac ${ac.covered ? 'is-covered' : ''}`} key={ac.ac_id}>
                <span className="ac__id">{ac.ac_id}</span>
                <div>
                  <b>{ac.statement}</b>
                  <small>{ac.verification}</small>
                </div>
                <span className={`ac__state ${ac.covered ? 'ok' : 'gap'}`}>
                  {ac.covered ? 'EVIDENCED' : 'GAP'}
                </span>
              </div>
            ))}
            {!detail.acceptance.length && (
              <EmptyState title="AC 还没锁定" body="先完成 ARD 的验收标准，否则不能正式构建。" />
            )}
          </div>
        </Panel>

        <Panel title="EVIDENCE BUS" kicker="CHAIN OF CUSTODY">
          <div className="stat-line">
            <span>VALID</span>
            <b>{String(validEvidence.length).padStart(2, '0')}</b>
            <span>INVALIDATED</span>
            <b className="is-warn">{String(invalid.length).padStart(2, '0')}</b>
          </div>
          <div className="evidence-mini">
            {detail.evidence.slice(0, 4).map((evidence) => (
              <div className={evidence.invalidated_by ? 'is-invalid' : ''} key={evidence.evidence_id}>
                <span>{evidence.kind.toUpperCase()}</span>
                <b>{evidence.ref}</b>
                <small>{evidence.ac_ids.join(' / ')}</small>
              </div>
            ))}
            {!detail.evidence.length && <p className="note">还没有证据。先跑门禁/eval，再把引用挂到 AC。</p>}
          </div>
        </Panel>

        <Panel title="GATE / SHADOW" kicker="PROOF, NOT DEMO">
          <div className="gate-strip">
            <div><span>ARD</span><b>{detail.ard?.status === 'locked' ? 'LOCKED' : 'DRAFT'}</b></div>
            <div><span>EVAL</span><b>{validEvidence.some((e) => e.kind === 'eval') ? '已关联' : '未验证'}</b></div>
            <div><span>SHADOW</span><b>{validEvidence.some((e) => e.kind === 'shadow') ? '已关联' : '未验证'}</b></div>
            <div><span>SIGN-OFF</span><b>{detail.readiness.client_approved ? 'SIGNED' : 'WAITING'}</b></div>
          </div>
          <div className="gate-list">
            <GateRow label="Discovery" gate={gates.discovery} metrics={gateMetrics('discovery', gates)} />
            <GateRow label="岗位能力" gate={gates.capability} metrics={gateMetrics('capability', gates)} />
            <GateRow label="交接演练" gate={gates.handover} metrics={gateMetrics('handover', gates)} />
          </div>
          <p className="note">可进入运营（readiness.ready）：{detail.readiness.ready ? '是' : '否'}</p>
          {detail.readiness.emergency_overdue && (
            <p className="warning">
              紧急变更复盘逾期（涉及 {overdueIds.length ? overdueIds.join('、') : '—'}）：
              客户已签认且已放行不撤销；阻止进入 Operate 与下一次 release publish，
              请先用 cr post-review 登记复盘后恢复。
            </p>
          )}
          {invalid.length > 0 && (
            <p className="warning">变更后有 {invalid.length} 条旧证据失效；必须重新验证，不能直接上线。</p>
          )}
        </Panel>

        <Panel title="HANDOVER" kicker="CUSTOMER CAN RUN IT">
          <ul className="checklist">
            <li className={detail.packet ? 'is-ok' : ''}>GoLivePacket</li>
            <li>
              Runbook / 回滚
              {validEvidence.some((e) => e.kind === 'runbook') ? '（已关联，未验证）' : ''}
            </li>
            <li className={detail.readiness.client_approved ? 'is-ok' : ''}>
              客户 owner 签字（{goLiveLabel(detail.readiness.go_live_state)}）
            </li>
            <li className={gateItemClass(gates.handover)}>
              交接恢复演练（{GATE_PHASE_TEXT[handoverPhase]}）
              {handoverPhase === 'none' && '：未开始 / 未生成'}
              {handoverPhase === 'corrupt' && '：门禁文件损坏'}
              {handoverPhase === 'blocked' && gates.handover && (
                <>
                  {gates.handover.missing_actions?.length
                    ? `：缺动作 ${gates.handover.missing_actions.join('、')}`
                    : `：${gates.handover.blocked_reasons.join('、') || '门禁未通过'}`}
                  {typeof gates.handover.evidence_count === 'number'
                    ? ` · ${gates.handover.evidence_count} 条证据`
                    : ''}
                </>
              )}
              {handoverPhase === 'ready' && gates.handover?.latest_version != null &&
                ` · v${gates.handover.latest_version}`}
            </li>
          </ul>
        </Panel>
      </div>
    </div>
  )
}
