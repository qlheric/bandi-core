// 老板白话 / 技术审计双视角、诚实环境披露卡、合同条款对照、沙箱原型预览、分期里程碑签收与离线一页纸下载（按需懒加载 chunk）。
// 严守静态契约：零外部 URL、零本地持久化存储、零控制台输出、沙箱 iframe 强制 sandbox=""。

import { useState } from 'react'
import { decideMilestone, execBriefDownloadUrl, prototypePreviewUrl } from './portalExtrasApi'
import { AC_STATE, fmtTime, shortSha } from './portalHelpers'
import { Empty, Panel, StateChip } from './portalPages'
import type { PortalAct } from './portalPages'
import type {
  EngagementView,
  PortalAttestation,
  PortalMilestoneItem,
  PortalPrototypeItem,
  PortalViewMode,
  SessionView,
} from './types'

const COMPLIANCE_PROFILE_LABEL: Record<string, string> = {
  standard: '标准工程合规',
  alcoa_plus: '医药 GxP ALCOA+',
  finance_strict: '金融严监管',
}

export default function PortalBossExtras({
  view,
  session,
  attestation,
  viewMode: controlledViewMode,
  offlineMode = false,
  act,
}: {
  view: EngagementView
  session: SessionView
  attestation: PortalAttestation | null
  viewMode?: PortalViewMode
  onChangeViewMode?: (next: PortalViewMode) => void
  offlineMode?: boolean
  act: PortalAct
}) {
  const viewMode = controlledViewMode ?? 'boss_plain'
  const [previewProto, setPreviewProto] = useState<PortalPrototypeItem | null>(null)
  const [msComments, setMsComments] = useState<Record<string, string>>({})
  const [msBusy, setMsBusy] = useState('')

  const honesty = attestation?.honesty_disclosure
  const clauses = attestation?.clause_registry ?? []
  const milestones = attestation?.milestones ?? []
  const prototypes = attestation?.prototypes ?? []
  const pm = attestation?.plugin_mount
  const rc = attestation?.receipts_attestation
  const hasGovContent = Boolean(
    attestation &&
      pm &&
      rc &&
      (pm.status !== 'none' ||
        attestation.compliance_profile !== 'standard' ||
        rc.data_quality_count > 0 ||
        rc.tool_run_count > 0),
  )
  const acStatuses = view.approvals?.ac_statuses ?? {}
  const isApprover = session.role === 'client_approver'
  const isBoss = viewMode === 'boss_plain'

  const decideMs = async (ms: PortalMilestoneItem, decision: 'approved' | 'rejected') => {
    const comment = (msComments[ms.milestone_id] || '').trim()
    if (decision === 'rejected' && !comment) return
    setMsBusy(ms.milestone_id)
    const ok = await act(
      () => decideMilestone(ms.milestone_id, decision, comment),
      `阶段里程碑「${ms.title}」已${decision === 'approved' ? '确认（非合同终验）' : '退回整改'}`,
    )
    setMsBusy('')
    if (ok) {
      setMsComments((prev) => ({ ...prev, [ms.milestone_id]: '' }))
    }
  }

  return (
    <>
      {!isBoss ? (
        <Panel
          title="审计视图说明与离线简报"
          code="VIEW"
          aside={
            !offlineMode ? (
              <a
                className="btn btn-ghost"
                href={execBriefDownloadUrl()}
                download
                data-testid="portal-exec-brief-download"
              >
                下载离线决策一页纸
              </a>
            ) : undefined
          }
        >
          <ol className="small" data-testid="boss-onboarding-steps">
            <li><strong>第 1 步 · 核对诚实边界</strong>：查看下方《自测未覆盖与环境诚实披露卡》，核对已覆盖与待补测维度。</li>
            <li><strong>第 2 步 · 对照条款与成品</strong>：进入「02 验收清单」与「03 交付成果」核对每项标准与哈希指纹。</li>
            <li><strong>第 3 步 · 完成正式签收</strong>：全部认可后在「04 提意见与终验」完成最终验收确认。</li>
          </ol>
        </Panel>
      ) : (
        <details className="panel" style={{ padding: '12px 16px' }} data-testid="boss-brief-collapsible">
          <summary className="small" style={{ cursor: 'pointer', fontWeight: 700 }}>
            验收小贴士与离线一页纸简报（点击展开）
          </summary>
          <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
            <ol className="small" style={{ margin: 0, paddingLeft: 18 }} data-testid="boss-onboarding-steps">
              <li>点左侧「02 验收清单」，边看交付成品大图边逐条点「认可」或写修改意见。</li>
              <li>所有条目确认完毕后，点「04 提意见与终验」即可一步完成最终验收确认。</li>
              <li>需要详细技术记录时，可随时点击右上角「老板白话」按钮切换至审计视图。</li>
            </ol>
            {!offlineMode && (
              <div>
                <a
                  className="btn btn-ghost"
                  href={execBriefDownloadUrl()}
                  download
                  data-testid="portal-exec-brief-download"
                >
                  下载离线一页纸简报
                </a>
              </div>
            )}
          </div>
        </details>
      )}

      {honesty && (
        <Panel
          title={isBoss ? '测试覆盖说明（诚实披露）' : '自测未覆盖与环境诚实披露卡'}
          code="HON"
          aside={
            <StateChip
              state={honesty.honesty_banner_required ? 'rejected' : 'approved'}
              label={honesty.honesty_banner_required ? '部分场景待补充实测' : '核心环境均已实测'}
            />
          }
        >
          <div data-testid="portal-honesty-card">
            <p className={honesty.honesty_banner_required ? 'warn small' : 'small'} style={{ marginTop: 0 }}>
              {honesty.honesty_statement}
            </p>
            {honesty.missing_labels_zh.length > 0 && (
              <details open={!isBoss}>
                <summary className="small dim" style={{ cursor: 'pointer' }}>
                  查看尚未覆盖的 {honesty.missing_labels_zh.length} 项测试说明
                </summary>
                <ul className="small" style={{ marginTop: 6 }}>
                  {honesty.missing_labels_zh.map((label) => (
                    <li key={label}>{label}</li>
                  ))}
                </ul>
              </details>
            )}
            {honesty.self_declared_dimensions && honesty.self_declared_dimensions.length > 0 && (
              <div className="small dim" data-testid="portal-honesty-self-declared-note">
                说明：以下维度目前仅由团队人工自报，尚未经班底运行器或受信探针回执验真，暂不计入已验：
                <span>
                  {honesty.self_declared_dimensions
                    .map(
                      (dim) =>
                        ({
                          full_prod_mirror: '全量生产镜像数据',
                          cold_browser: '冷开浏览器首屏',
                          dep_lock_verified: '依赖锁文件核验',
                        }[dim] || dim),
                    )
                    .join('、')}
                </span>
              </div>
            )}
            {honesty.explicit_unverified_gaps.length > 0 && (
              <div className="small">
                <strong>团队主动申报的未验证缺口：</strong>
                <ul>
                  {honesty.explicit_unverified_gaps.map((gap) => (
                    <li key={gap}>{gap}</li>
                  ))}
                </ul>
              </div>
            )}
            {!isBoss && (
              <div className="mono small dim" data-testid="portal-honesty-tech-counts">
                客户可见有效证据 {honesty.client_valid_evidence_count ?? honesty.valid_evidence_count} 条
                {(honesty.internal_valid_evidence_count ?? 0) > 0
                  ? `（内部留痕 ${honesty.internal_valid_evidence_count} 条，合计 ${honesty.valid_evidence_count} 条）`
                  : ''}
                {' · '}运行器/探针实证 {honesty.runner_verified_count} 条 · 仅演示证据 {honesty.demo_only_count} 条
                {honesty.observed_data_scales.length > 0 ? ` · 数据规模：${honesty.observed_data_scales.join(', ')}` : ''}
                {honesty.observed_surfaces.length > 0 ? ` · 验证面：${honesty.observed_surfaces.join(', ')}` : ''}
              </div>
            )}
          </div>
        </Panel>
      )}

      {clauses.length > 0 && (
        <Panel title="合同条款 ↔ 验收项进度对照" code="CLS">
          <div className="table-wrap" data-testid="portal-clause-table">
            <table className="table">
              <thead>
                <tr>
                  <th style={{ whiteSpace: 'nowrap' }}>条款号</th>
                  <th>条款目标</th>
                  <th>关联验收项与状态</th>
                  {!isBoss && <th>阶段</th>}
                </tr>
              </thead>
              <tbody>
                {clauses.map((cl) => (
                  <tr key={cl.clause_id}>
                    <td className="mono" style={{ whiteSpace: 'nowrap' }}>{cl.clause_id}</td>
                    <td>
                      <div>{cl.title}</div>
                      {cl.summary && <div className="small dim">{cl.summary}</div>}
                    </td>
                    <td className="mono small">
                      {cl.ac_ids.map((acId) => {
                        const st = acStatuses[acId]?.state || 'pending'
                        return (
                          <span key={acId} style={{ marginRight: 8 }}>
                            {acId}（{AC_STATE[st] || st}）
                          </span>
                        )
                      })}
                      {cl.stale_ac_ids && cl.stale_ac_ids.length > 0 && (
                        <span className="warn small">（ARD 修订失效待同步：{cl.stale_ac_ids.join(', ')}）</span>
                      )}
                    </td>
                    {!isBoss && <td className="small dim">{cl.milestone || '—'}</td>}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>
      )}

      {prototypes.length > 0 && (
        <Panel title="交互原型沙箱预览（只读离线）" code="PRO">
          <div className="ac-list" data-testid="portal-prototype-list">
            {prototypes.map((proto) => (
              <div key={proto.prototype_id} className="ac-row">
                <div className="ac-id mono">{proto.prototype_id}</div>
                <div className="ac-main">
                  <div className="ac-statement">{proto.title}</div>
                  {proto.description && <div className="small dim">{proto.description}</div>}
                  <div className="mono small dim">
                    关联 AC：{(proto.linked_ac_ids || []).join(', ') || '—'} · 指纹 {shortSha(proto.sha256)}
                  </div>
                </div>
                <div className="ac-actions">
                  <button
                    type="button"
                    className="btn btn-ghost"
                    data-testid={`preview-proto-${proto.prototype_id}`}
                    onClick={() => setPreviewProto((cur) => (cur?.prototype_id === proto.prototype_id ? null : proto))}
                  >
                    {previewProto?.prototype_id === proto.prototype_id ? '收起沙箱预览' : '在安全沙箱中预览'}
                  </button>
                </div>
              </div>
            ))}
          </div>
          {previewProto && (
            <div style={{ marginTop: 12 }} data-testid="portal-prototype-sandbox-box">
              <div className="mono small dim">
                沙箱隔离预览（严禁脚本执行与外部联网）：{previewProto.title} · {shortSha(previewProto.sha256)}
              </div>
              <iframe
                sandbox=""
                referrerPolicy="no-referrer"
                title={previewProto.title}
                src={prototypePreviewUrl(previewProto.prototype_id)}
                style={{ width: '100%', height: 420, border: '1px solid #cbd5e1', borderRadius: 8, background: '#fff', marginTop: 6 }}
              />
            </div>
          )}
        </Panel>
      )}

      {milestones.length > 0 && (
        <Panel
          title="分期演示里程碑确认（阶段确认 · 非合同终验）"
          code="MLS"
          aside={<span className="badge badge-step">阶段确认（非合同终验）</span>}
        >
          <p className="small dim">
            说明：分期里程碑签认仅确认阶段演示或回款节点，<strong>不构成合同最终验收，也不会自动解锁 Go-Live 上线放行</strong>。
          </p>
          <div className="ac-list" data-testid="portal-milestone-list">
            {milestones.map((ms) => {
              const decided = ms.status === 'approved' || ms.status === 'rejected'
              const comment = msComments[ms.milestone_id] || ''
              return (
                <div key={ms.milestone_id} className={`ac-row is-${ms.status}`} data-testid={`milestone-row-${ms.milestone_id}`}>
                  <div className="ac-id mono">{ms.milestone_id}</div>
                  <div className="ac-main">
                    <div className="ac-statement">
                      {ms.title}
                      {ms.payment_ratio ? `（节点占比 ${ms.payment_ratio}）` : ''}
                    </div>
                    <div className="mono small dim">
                      关联 AC：{(ms.linked_ac_ids || []).join(', ') || '—'} · 性质：阶段确认（非合同终验）
                    </div>
                    <div className="ac-status">
                      <StateChip state={ms.status} label={AC_STATE[ms.status] || ms.status} />{' '}
                      {ms.latest?.approver && (
                        <span className="mono small dim">
                          {ms.latest.approver} · {fmtTime(ms.latest.at || '')}
                        </span>
                      )}
                    </div>
                    {ms.latest?.comment && <div className="small dim">签认意见：{ms.latest.comment}</div>}
                  </div>
                  {isApprover && !decided && (
                    <div className="ac-actions">
                      <input
                        className="input"
                        placeholder="阶段确认备注（驳回时必填原因）"
                        value={comment}
                        disabled={msBusy === ms.milestone_id}
                        onChange={(e) => setMsComments((prev) => ({ ...prev, [ms.milestone_id]: e.target.value }))}
                        maxLength={1000}
                      />
                      <div className="btn-row">
                        <button
                          type="button"
                          className="btn btn-ok"
                          disabled={msBusy === ms.milestone_id}
                          onClick={() => void decideMs(ms, 'approved')}
                        >
                          确认阶段达标
                        </button>
                        <button
                          type="button"
                          className="btn btn-bad"
                          disabled={msBusy === ms.milestone_id || !comment.trim()}
                          onClick={() => void decideMs(ms, 'rejected')}
                        >
                          退回整改
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              )
            })}
          </div>
          {milestones.length === 0 && <Empty text="暂无分期里程碑" />}
        </Panel>
      )}

      {hasGovContent && attestation && pm && rc && (
        <Panel
          title="能力包与合规治理证明"
          code="GOV"
          aside={
            <StateChip
              state={
                pm.status === 'corrupt' || rc.data_quality_blocking_count > 0 || rc.tool_run_blocking_count > 0
                  ? 'rejected'
                  : pm.status === 'active'
                    ? 'approved'
                    : 'pending'
              }
              label={
                pm.status === 'corrupt'
                  ? '挂载校验异常'
                  : pm.requires_local_only
                    ? '本地隔离锁已生效'
                    : pm.status === 'active'
                      ? '能力包已验真'
                      : '标准治理基线'
              }
            />
          }
        >
          <div className="mono small dim" style={{ marginBottom: '0.6rem' }}>
            合规口径：{COMPLIANCE_PROFILE_LABEL[attestation.compliance_profile] || attestation.compliance_profile}
            {pm.active_bundle_sha256 ? ` · 能力快照 ${shortSha(pm.active_bundle_sha256)}` : ''}
            {pm.requires_local_only ? ' · 仅本地模型隔离' : ''}
            {` · L3 独立复核：${rc.l3_acceptance ? '已签认' : '待签认'} · DBA 复核：${rc.dba_reviewed ? '已确认' : '待复核'}`}
          </div>
          {pm.status === 'corrupt' && (
            <div className="warn small" style={{ marginBottom: '0.6rem' }}>
              当前项目能力包快照完整性校验未通过，已暂停自动放行并通知交付团队核查。
            </div>
          )}
          {pm.plugins.length > 0 && (
            <ul className="todo" style={{ marginBottom: '0.6rem' }} data-testid="portal-attestation-plugins">
              {pm.plugins.map((p) => (
                <li key={`${p.plugin_id}@${p.version}`}>
                  <strong>{p.plugin_id}@{p.version}</strong>
                  {' · '}
                  <span className="mono small dim">
                    {p.plugin_kind === 'vertical' ? '行业合规包' : '工程专长包'} · sha {shortSha(p.content_sha256)} · {p.rubrics_count} 项清单
                    {p.requires_local_only ? ' · 仅本地模型执行' : ''}
                  </span>
                </li>
              ))}
            </ul>
          )}
          <div className="mono small dim" data-testid="portal-attestation-receipts">
            数据体检回执：{rc.data_quality_count} 份{rc.data_quality_blocking_count > 0 ? `（阻塞 ${rc.data_quality_blocking_count}）` : '（0 阻塞）'}
            {' · '}
            工具验真回执：{rc.verified_tool_run_count}/{rc.tool_run_count} 份
            {rc.tool_run_blocking_count > 0 ? `（阻塞 ${rc.tool_run_blocking_count}）` : '（0 阻塞）'}
          </div>
        </Panel>
      )}
    </>
  )
}
