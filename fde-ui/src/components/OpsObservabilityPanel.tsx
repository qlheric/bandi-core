import { useEffect, useRef, useState } from 'react'
import type React from 'react'
import {
  decideMcpProposal,
  downloadSupportBundleBinary,
  getA2aAgentCard,
  getMcpInvocations,
  getSystemHaStatus,
  getSystemIndexStatus,
  listTrailReviews,
  rebuildSystemIndex,
  recordTrailReview,
  runSystemBackupDrill,
  verifySystemArchiveBinary,
} from '../api'
import type { BinarySupportBundleResult } from '../api'
import { GUIDED_TOOLTIPS, type UiMode } from '../copy/plainLanguage'
import { errorText, Panel } from './shared'
import type {
  A2aAgentCard,
  ArchiveVerifyResponse,
  EngagementSummary,
  HaSystemStatus,
  McpInvocationsResponse,
  SystemBackupDrillResponse,
  SystemIndexStatusResponse,
  TrailReviewRecord,
} from '../types'

type OpsTab = 'dr' | 'mcp' | 'trail' | 'edge' | 'index'

const MAX_VERIFY_FILE_BYTES = 12 * 1024 * 1024

function triggerBlobDownload(filename: string, blob: Blob): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/**
 * v3.6.0 生产运维、全状态域零共享盘 HA 覆盖、执行层防注入态势、MCP 四眼审批、Part 11 周期留痕复核、A2A 只读名片与 Rust 边缘验真中心。
 * 严格懒加载于 GlobalGovernanceView，内部采用固定高度滚动槽位 `.ops-pane-shell` 消除 Tab 切换导致的垂直布局偏移（CLS ≈ 0）。
 */
export function OpsObservabilityPanel({
  engagements = [],
  uiMode = 'guided',
  onOpenProject,
}: {
  engagements?: EngagementSummary[]
  uiMode?: UiMode
  onOpenProject?: (engagementId: string) => void
}) {
  const [tab, setTab] = useState<OpsTab>('dr')

  // 1) HA DR & Pool
  const [haStatus, setHaStatus] = useState<HaSystemStatus | null>(null)
  const [haBusy, setHaBusy] = useState(false)
  const [haErr, setHaErr] = useState('')
  const [backupRes, setBackupRes] = useState<SystemBackupDrillResponse | null>(null)
  const [backupBusy, setBackupBusy] = useState(false)
  const [backupErr, setBackupErr] = useState('')

  // 2) MCP 2026 Audit & Four-Eyes Elicitation Proposal Approval
  const [mcpData, setMcpData] = useState<McpInvocationsResponse | null>(null)
  const [mcpBusy, setMcpBusy] = useState(false)
  const [mcpErr, setMcpErr] = useState('')
  const [mcpNote, setMcpNote] = useState('')
  const [mcpDecideBusy, setMcpDecideBusy] = useState('')
  const [mcpDecideMsg, setMcpDecideMsg] = useState('')
  const [mcpDecideErr, setMcpDecideErr] = useState('')

  // 3) Part 11 Periodic Trail Review & A2A Read-only Card
  const [trailEngId, setTrailEngId] = useState(() => engagements[0]?.engagement_id || '')
  const trailEngIdRef = useRef(trailEngId)
  const trailReqSeqRef = useRef(0)
  const [trailRows, setTrailRows] = useState<TrailReviewRecord[]>([])
  const [trailBusy, setTrailBusy] = useState(false)
  const [trailErr, setTrailErr] = useState('')
  const [trailMeaning, setTrailMeaning] = useState<'review' | 'qa_release'>('review')
  const [trailDisplayName, setTrailDisplayName] = useState('')
  const [trailNote, setTrailNote] = useState('')
  const [trailSubmitBusy, setTrailSubmitBusy] = useState(false)
  const [trailMsg, setTrailMsg] = useState('')
  const [a2aCard, setA2aCard] = useState<A2aAgentCard | null>(null)
  const [a2aBusy, setA2aBusy] = useState(false)
  const [a2aErr, setA2aErr] = useState('')

  // 4) Rust Edge Support Bundle & Offline Archive Verify (Binary Stream)
  const [sbBusy, setSbBusy] = useState(false)
  const [sbErr, setSbErr] = useState('')
  const [sbRes, setSbRes] = useState<BinarySupportBundleResult | null>(null)
  const [verifyBusy, setVerifyBusy] = useState(false)
  const [verifyErr, setVerifyErr] = useState('')
  const [verifyRes, setVerifyRes] = useState<ArchiveVerifyResponse | null>(null)

  // 5) System Index
  const [idxData, setIdxData] = useState<SystemIndexStatusResponse | null>(null)
  const [idxBusy, setIdxBusy] = useState(false)
  const [idxErr, setIdxErr] = useState('')

  useEffect(() => {
    trailEngIdRef.current = trailEngId
  }, [trailEngId])

  useEffect(() => {
    if (!trailEngId && engagements.length > 0) {
      setTrailEngId(engagements[0].engagement_id)
    }
  }, [engagements, trailEngId])

  const loadHa = () => {
    if (haBusy) return
    setHaBusy(true)
    setHaErr('')
    getSystemHaStatus()
      .then((res) => setHaStatus(res))
      .catch((cause: unknown) => setHaErr(errorText(cause)))
      .finally(() => setHaBusy(false))
  }

  const runBackup = () => {
    if (backupBusy) return
    setBackupBusy(true)
    setBackupErr('')
    runSystemBackupDrill()
      .then((res) => setBackupRes(res))
      .catch((cause: unknown) => setBackupErr(errorText(cause)))
      .finally(() => setBackupBusy(false))
  }

  const loadMcp = () => {
    if (mcpBusy) return
    setMcpBusy(true)
    setMcpErr('')
    getMcpInvocations({ limit: 40 })
      .then((res) => setMcpData(res))
      .catch((cause: unknown) => setMcpErr(errorText(cause)))
      .finally(() => setMcpBusy(false))
  }

  const handleDecideProposal = (
    proposalId: string,
    decision: 'approved' | 'rejected',
  ) => {
    if (mcpDecideBusy) return
    setMcpDecideBusy(proposalId)
    setMcpDecideErr('')
    setMcpDecideMsg('')
    decideMcpProposal(proposalId, {
      decision,
      note: mcpNote.trim() || (decision === 'approved' ? '负责人已核对并同意留痕' : '负责人审核驳回'),
    })
      .then((res) => {
        setMcpDecideMsg(
          `提案 ${res.proposal.proposal_id} 已置为 ${res.proposal.status}（mutated_delivery_state=${String(res.proposal.mutated_delivery_state)}，已写入事件哈希链）`,
        )
        setMcpNote('')
        loadMcp()
      })
      .catch((cause: unknown) => setMcpDecideErr(errorText(cause)))
      .finally(() => setMcpDecideBusy(''))
  }

  const loadTrail = (targetEid?: string) => {
    const eid = (targetEid ?? trailEngIdRef.current).trim()
    const seq = ++trailReqSeqRef.current
    if (!eid) {
      setTrailRows([])
      setTrailErr('')
      setTrailBusy(false)
      return
    }
    setTrailBusy(true)
    setTrailErr('')
    listTrailReviews(eid, 30)
      .then((res) => {
        if (trailReqSeqRef.current !== seq) return
        setTrailRows(res.reviews ?? [])
      })
      .catch((cause: unknown) => {
        if (trailReqSeqRef.current !== seq) return
        setTrailRows([])
        setTrailErr(errorText(cause))
      })
      .finally(() => {
        if (trailReqSeqRef.current === seq) setTrailBusy(false)
      })
  }

  const handleSubmitTrailReview = (ev: React.FormEvent) => {
    ev.preventDefault()
    const submitEid = trailEngIdRef.current.trim()
    if (!submitEid || trailSubmitBusy) return
    setTrailSubmitBusy(true)
    setTrailErr('')
    setTrailMsg('')
    recordTrailReview(submitEid, {
      signature_meaning: trailMeaning,
      reviewer_display_name: trailDisplayName.trim() || undefined,
      note: trailNote.trim() || '周期性核对事件哈希链与留痕无篡改',
    })
      .then((res) => {
        setTrailMsg(
          `✓ 已签认留痕复核 ${res.review.review_id}（范围 #${res.review.event_seq_from}..#${res.review.event_seq_to}，链头 ${res.review.event_head_hash.slice(0, 12)}…，regulatory_certification=false）`,
        )
        setTrailNote('')
        if (trailEngIdRef.current.trim() === submitEid) {
          loadTrail(submitEid)
        }
      })
      .catch((cause: unknown) => setTrailErr(errorText(cause)))
      .finally(() => setTrailSubmitBusy(false))
  }

  const loadA2a = () => {
    if (a2aBusy) return
    setA2aBusy(true)
    setA2aErr('')
    getA2aAgentCard()
      .then((res) => setA2aCard(res))
      .catch((cause: unknown) => setA2aErr(errorText(cause)))
      .finally(() => setA2aBusy(false))
  }

  const exportSupportBundle = () => {
    if (sbBusy) return
    setSbBusy(true)
    setSbErr('')
    downloadSupportBundleBinary({ sign: true })
      .then(({ blob, meta }) => {
        setSbRes(meta)
        triggerBlobDownload(meta.filename, blob)
      })
      .catch((cause: unknown) => setSbErr(errorText(cause)))
      .finally(() => setSbBusy(false))
  }

  const onSelectArchive = (ev: React.ChangeEvent<HTMLInputElement>) => {
    const file = ev.target.files?.[0]
    ev.target.value = ''
    if (!file) return
    if (file.size === 0 || file.size > MAX_VERIFY_FILE_BYTES) {
      setVerifyErr('归档体积须在 1 字节至 12 MiB 之间（二进制分块流式上传）')
      return
    }
    setVerifyBusy(true)
    setVerifyErr('')
    setVerifyRes(null)
    verifySystemArchiveBinary(file)
      .then((res) => setVerifyRes(res))
      .catch((cause: unknown) => setVerifyErr(errorText(cause)))
      .finally(() => setVerifyBusy(false))
  }

  const loadIndex = () => {
    if (idxBusy) return
    setIdxBusy(true)
    setIdxErr('')
    getSystemIndexStatus()
      .then((res) => setIdxData(res))
      .catch((cause: unknown) => setIdxErr(errorText(cause)))
      .finally(() => setIdxBusy(false))
  }

  const triggerRebuildIndex = () => {
    if (idxBusy) return
    setIdxBusy(true)
    setIdxErr('')
    rebuildSystemIndex()
      .then((res) => setIdxData(res))
      .catch((cause: unknown) => setIdxErr(errorText(cause)))
      .finally(() => setIdxBusy(false))
  }

  return (
    <Panel
      id="panel-ops-observability"
      kicker="OPS · V3.6"
      title="生产运维 · 全域零共享盘 HA · 防注入态势 · MCP 四眼审批与 Rust 验真中心"
      action={<span className="pill">v3.6.0 · 零布局抖动</span>}
    >
      <div className="ops-tabs" role="tablist" aria-label="生产运维工作台" data-testid="ops-observability-panel">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'dr'}
          className={`ops-tab ${tab === 'dr' ? 'is-active' : ''}`}
          onClick={() => setTab('dr')}
          data-testid="ops-tab-dr"
        >
          HA 灾备与连接池
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'mcp'}
          className={`ops-tab ${tab === 'mcp' ? 'is-active' : ''}`}
          onClick={() => {
            setTab('mcp')
            if (!mcpData && !mcpBusy) loadMcp()
          }}
          data-testid="ops-tab-mcp"
        >
          MCP 2026 四眼审批台
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'trail'}
          className={`ops-tab ${tab === 'trail' ? 'is-active' : ''}`}
          onClick={() => {
            setTab('trail')
            if (trailEngId && trailRows.length === 0 && !trailBusy) loadTrail(trailEngId)
            if (!a2aCard && !a2aBusy) loadA2a()
          }}
          data-testid="ops-tab-trail"
        >
          Part 11 留痕复核 &amp; A2A
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'edge'}
          className={`ops-tab ${tab === 'edge' ? 'is-active' : ''}`}
          onClick={() => {
            setTab('edge')
            if (!haStatus && !haBusy) loadHa()
          }}
          data-testid="ops-tab-edge"
        >
          Edge 防注入与验包
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'index'}
          className={`ops-tab ${tab === 'index' ? 'is-active' : ''}`}
          onClick={() => {
            setTab('index')
            if (!idxData && !idxBusy) loadIndex()
          }}
          data-testid="ops-tab-index"
        >
          系统索引维护
        </button>
      </div>

      <div className="ops-pane-shell">
      {tab === 'dr' && (
        <div className="ops-pane" data-testid="ops-pane-dr">
          {uiMode === 'guided' && <p className="note">{GUIDED_TOOLTIPS.ha_dr}</p>}
          <div className="ops-actions">
            <button
              type="button"
              className="admin-btn admin-btn--primary"
              disabled={backupBusy}
              onClick={runBackup}
              data-testid="ops-run-backup-btn"
            >
              {backupBusy ? '正在流式备份并做沙箱恢复演练…' : '一键备份 + 沙箱恢复演练'}
            </button>
            <button
              type="button"
              className="admin-btn"
              disabled={haBusy}
              onClick={loadHa}
              data-testid="ops-refresh-ha-btn"
            >
              {haBusy ? '检测中…' : '刷新 HA 连接池与 Edge Doctor'}
            </button>
          </div>
          <p className="note">
            无损升配与空库真恢复 CLI：<code>bandi migrate --source-data-dir &lt;dir&gt; --target-dsn-env PG_DSN</code> ·{' '}
            <code>bandi restore &lt;zip&gt; --target-dsn-env PG_DSN</code>（三道硬锁：先沙箱验真 + 目标非空拒写 + 单事务落盘）。
          </p>
          {haErr && <p className="inline-err" role="alert">{haErr}</p>}
          {haStatus && (
            <div className="ops-grid">
              <div className="ops-card">
                <strong>存储后端与连接池</strong>
                <p className="note">
                  模式：{haStatus.storage.active_backend} · Schema：{haStatus.storage.schema_version ?? '—'} · 连接池：
                  {haStatus.storage.pg_pool?.pooled
                    ? `${haStatus.storage.pg_pool.pool_size}/${haStatus.storage.pg_pool.max_size}（可用 ${haStatus.storage.pg_pool.pool_available}，等待 ${haStatus.storage.pg_pool.requests_waiting}）`
                    : 'File-First / 非池化'}
                </p>
              </div>
              <div className="ops-card">
                <strong>Rust Edge Doctor 宿主机体检</strong>
                <p className="note">
                  引擎：{haStatus.edge_doctor?.engine ?? '未启用'} · 通过 {haStatus.edge_doctor?.summary.passed ?? 0} / 告警{' '}
                  {haStatus.edge_doctor?.summary.warned ?? 0} / 失败 {haStatus.edge_doctor?.summary.failed ?? 0}
                </p>
              </div>
              {haStatus.event_broker && (
                <div className="ops-card" data-testid="ops-event-broker-card">
                  <strong>EventBroker 实时事件总线（PgBouncer 安全）</strong>
                  <div className="ops-chips">
                    <span className="pill pill--ok">传输模式：{haStatus.event_broker.mode}</span>
                    <span className="pill">活跃订阅：{haStatus.event_broker.active_subscribers}</span>
                    <span className="pill">本地推送：{haStatus.event_broker.local_publishes}</span>
                    <span className="pill">PG 通知：{haStatus.event_broker.pg_notifications_received}</span>
                  </div>
                  <p className="note">
                    通道：<code>{haStatus.event_broker.channel}</code> · 降级切换 {haStatus.event_broker.fallback_activations} 次 · 重连{' '}
                    {haStatus.event_broker.reconnects} 次
                  </p>
                </div>
              )}
              {haStatus.distributed_worker && (
                <div className="ops-card" data-testid="ops-distributed-worker-card">
                  <strong>分布式 Worker 队列与瞬时 Token 缓冲</strong>
                  <div className="ops-chips">
                    <span className={`pill ${haStatus.distributed_worker.enabled ? 'pill--ok' : ''}`}>
                      模式：{haStatus.distributed_worker.mode}
                    </span>
                    <span className="pill">最大并发：{haStatus.distributed_worker.max_workers}</span>
                    <span className="pill">排队/运行：{haStatus.distributed_worker.queued_jobs}/{haStatus.distributed_worker.running_jobs}</span>
                    <span className="pill">
                      Token 活跃流：{haStatus.distributed_worker.token_stream?.active_runs ?? 0}
                    </span>
                  </div>
                  <p className="note">
                    拉取器：{haStatus.distributed_worker.poller_running ? '运行中' : '未启用'} · 在途作业：
                    {haStatus.distributed_worker.local_inflight + haStatus.distributed_worker.poller_inflight}
                  </p>
                </div>
              )}
              {(() => {
                const cov = haStatus.ha_domain_coverage ?? haStatus.storage.ha_domain_coverage
                if (!cov) return null
                return (
                  <div className="ops-card" data-testid="ops-ha-coverage-card">
                    <strong>全域持久化状态 HA 零共享盘覆盖矩阵</strong>
                    <div className="ops-chips">
                      <span className="pill pill--ok">
                        HA 覆盖：{cov.ha_wired_domains}/{cov.total_persistent_domains}（{cov.coverage_percent}%）
                      </span>
                      <span className={`pill ${cov.zero_shared_disk_ready ? 'pill--ok' : 'pill--warn'}`}>
                        {cov.zero_shared_disk_ready ? '真·零共享盘就绪 (PG + S3)' : `当前 ${cov.storage_backend} + ${cov.blob_backend}`}
                      </span>
                      <span className="pill">
                        BlobStore 卸载域：{cov.blob_offloaded_domains.length} 项
                      </span>
                    </div>
                    <p className="note">{cov.zero_shared_disk_note}</p>
                    {cov.domains && cov.domains.length > 0 && (
                      <details className="mt-sm">
                        <summary className="note">查看 {cov.domains.length} 个状态域接线清单</summary>
                        <div className="ops-chips mt-sm">
                          {cov.domains.map((d) => (
                            <span className="pill" key={d.domain_id} title={`${d.module} (${d.kind}/${d.scope})`}>
                              {d.domain_id}{d.blob_offload ? ' · Blob' : ''}
                            </span>
                          ))}
                        </div>
                      </details>
                    )}
                  </div>
                )
              })()}
            </div>
          )}
          {backupErr && <p className="inline-err" role="alert">{backupErr}</p>}
          {backupRes && (
            <div className={`ops-verdict ${backupRes.drill.drill_passed ? 'is-ok' : 'is-bad'}`} data-testid="ops-backup-result">
              <strong>
                {backupRes.drill.drill_passed ? '✓ 备份与隔离沙箱恢复演练通过' : '✗ 恢复演练检测到损坏项'}
              </strong>
              <p className="note">
                归档：{backupRes.backup.filename} · 格式 v{backupRes.backup.format_version ?? 1}（
                {backupRes.backup.storage_backend ?? 'file'}）· {backupRes.backup.file_count} 文件 ·{' '}
                {Math.max(1, Math.round(backupRes.backup.bytes / 1024))} KiB · 恢复项目{' '}
                {backupRes.drill.restored_engagements.length} 个
              </p>
              {backupRes.backup.table_counts && Object.keys(backupRes.backup.table_counts).length > 0 && (
                <div className="ops-chips">
                  {Object.entries(backupRes.backup.table_counts).map(([tbl, cnt]) => (
                    <span className="pill" key={tbl}>
                      {tbl}: {cnt}
                    </span>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {tab === 'mcp' && (
        <div className="ops-pane" data-testid="ops-pane-mcp">
          {uiMode === 'guided' && <p className="note">{GUIDED_TOOLTIPS.mcp_approval}</p>}
          <div className="ops-actions">
            <button type="button" className="admin-btn ops-btn-stable" disabled={mcpBusy} onClick={loadMcp} data-testid="ops-refresh-mcp-btn">
              {mcpBusy ? '加载中…' : '刷新 MCP 2026 审批台'}
            </button>
            <input
              type="text"
              className="ops-inline-input"
              value={mcpNote}
              onChange={(e) => setMcpNote(e.target.value)}
              placeholder="可选：填写四眼审批批注（将写入 events.jsonl）"
              data-testid="ops-mcp-note-input"
            />
          </div>
          {mcpErr && <p className="inline-err" role="alert">{mcpErr}</p>}
          {mcpData && (
            <>
              {mcpData.protected_resource && (
                <div className="ops-card">
                  <strong>RFC 9728 OAuth 2.1 受保护资源发现</strong>
                  <div className="ops-chips">
                    <span className="pill">资源：{mcpData.protected_resource.resource}</span>
                    <span className="pill pill--ok">
                      无状态核心：{mcpData.protected_resource.stateless_core ? '已启用' : '兼容'}
                    </span>
                    <span className="pill pill--ok">
                      Elicitation 四眼审批：{mcpData.protected_resource.elicitation_supported ? '已启用' : '关闭'}
                    </span>
                    <span className="pill">内容策略：{mcpData.capture_content}</span>
                  </div>
                </div>
              )}

              <div className="ops-card">
                <strong>MCP 提案队列（共 {mcpData.proposals_count ?? 0} 条 · 仅 fde_lead / tenant_admin 且禁自批）</strong>
                {(mcpData.proposals ?? []).length === 0 ? (
                  <p className="note">当前无 MCP 提案。外部 AI 通过受控提案工具发起的请求将在此排队，绝不越权直写。</p>
                ) : (
                  <ul className="ops-list">
                    {(mcpData.proposals ?? []).map((prop) => {
                      const isPending = prop.status === 'pending_human_approval'
                      const busyThis = mcpDecideBusy === prop.proposal_id
                      return (
                        <li key={prop.proposal_id} className="ops-list__row" data-testid={`ops-mcp-row-${prop.proposal_id}`}>
                          <div>
                            <span className={`pill ${isPending ? 'pill--warn' : prop.status === 'approved' ? 'pill--ok' : 'pill--bad'}`}>
                              {isPending ? '待人审' : prop.status === 'approved' ? '已批准' : '已驳回'}
                            </span>{' '}
                            <b>{prop.engagement_id}</b> · <code>{prop.action_type}</code> · {prop.summary}
                            <div className="note">
                              发起人：{prop.requested_by} · {prop.created_at} · 未直接改动交付态
                              {prop.decided_by ? ` · 审批人：${prop.decided_by}（${prop.decided_at || ''}）` : ''}
                            </div>
                          </div>
                          <div className="ops-actions">
                            {isPending && (
                              <>
                                <button
                                  type="button"
                                  className="admin-btn admin-btn--primary"
                                  disabled={Boolean(mcpDecideBusy)}
                                  onClick={() => handleDecideProposal(prop.proposal_id, 'approved')}
                                  data-testid={`ops-mcp-approve-${prop.proposal_id}`}
                                >
                                  {busyThis ? '提交中…' : '批准'}
                                </button>
                                <button
                                  type="button"
                                  className="admin-btn admin-btn--danger"
                                  disabled={Boolean(mcpDecideBusy)}
                                  onClick={() => handleDecideProposal(prop.proposal_id, 'rejected')}
                                  data-testid={`ops-mcp-reject-${prop.proposal_id}`}
                                >
                                  驳回
                                </button>
                              </>
                            )}
                            {onOpenProject && (
                              <button
                                type="button"
                                className="admin-btn"
                                onClick={() => onOpenProject(prop.engagement_id)}
                              >
                                查看项目
                              </button>
                            )}
                          </div>
                        </li>
                      )
                    })}
                  </ul>
                )}
              </div>

              <div className="ops-card">
                <strong>最近只读工具调用留痕（NO_CONTENT，共 {mcpData.count} 条）</strong>
                {mcpData.invocations.length === 0 ? (
                  <p className="note">尚无 MCP 调用记录。</p>
                ) : (
                  <div className="table-scroll">
                    <table className="compact-table">
                      <thead>
                        <tr>
                          <th>时间</th>
                          <th>项目</th>
                          <th>工具</th>
                          <th>操作员</th>
                          <th>状态</th>
                          <th>耗时</th>
                        </tr>
                      </thead>
                      <tbody>
                        {mcpData.invocations.slice(0, 20).map((row, idx) => (
                          <tr key={`${row.ts}-${idx}`}>
                            <td>{row.ts}</td>
                            <td>{row.engagement_id || '—'}</td>
                            <td><code>{row.tool_name}</code></td>
                            <td>{row.operator_id}</td>
                            <td>{row.status}{row.error_code ? ` (${row.error_code})` : ''}</td>
                            <td>{row.duration_ms}ms</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </>
          )}
          {mcpDecideErr && <p className="inline-err" role="alert" data-testid="ops-mcp-decide-err">{mcpDecideErr}</p>}
          {mcpDecideMsg && <p className="admin-ok" data-testid="ops-mcp-decide-msg">{mcpDecideMsg}</p>}
        </div>
      )}

      {tab === 'trail' && (
        <div className="ops-pane" data-testid="ops-pane-trail">
          {uiMode === 'guided' && <p className="note">{GUIDED_TOOLTIPS.trail_review}</p>}
          <div className="ops-grid">
            <div className="ops-card">
              <strong>21 CFR Part 11 周期性留痕复核签认</strong>
              <p className="note">
                签认前实时重算 <code>events.jsonl</code> SHA-256 哈希链，断链立即 409 拒签；固定声明 <code>regulatory_certification=false</code>。
              </p>
              <form className="ops-inline-form" onSubmit={handleSubmitTrailReview}>
                <select
                  value={trailEngId}
                  onChange={(e) => {
                    const nextEid = e.target.value
                    trailEngIdRef.current = nextEid
                    setTrailEngId(nextEid)
                    setTrailRows([])
                    setTrailMsg('')
                    loadTrail(nextEid)
                  }}
                  data-testid="ops-trail-eng-select"
                >
                  <option value="">选择交付项目…</option>
                  {engagements.map((eng) => (
                    <option key={eng.engagement_id} value={eng.engagement_id}>
                      {eng.engagement_id} · {eng.customer}
                    </option>
                  ))}
                </select>
                <select
                  value={trailMeaning}
                  onChange={(e) => setTrailMeaning(e.target.value as 'review' | 'qa_release')}
                  data-testid="ops-trail-meaning-select"
                >
                  <option value="review">周期性留痕复核（review）</option>
                  <option value="qa_release">质量放行复核（qa_release）</option>
                </select>
                <input
                  type="text"
                  value={trailDisplayName}
                  onChange={(e) => setTrailDisplayName(e.target.value)}
                  placeholder="复核人署名（可选）"
                />
                <input
                  type="text"
                  value={trailNote}
                  onChange={(e) => setTrailNote(e.target.value)}
                  placeholder="复核结论摘要（必填，如：核对哈希链完整）"
                  required
                  data-testid="ops-trail-note-input"
                />
                <div className="ops-actions">
                  <button
                    type="submit"
                    className="admin-btn admin-btn--primary"
                    disabled={trailSubmitBusy || !trailEngId}
                    data-testid="ops-trail-submit-btn"
                  >
                    {trailSubmitBusy ? '验链并签认中…' : '验链并签署周期留痕复核'}
                  </button>
                  <button
                    type="button"
                    className="admin-btn"
                    disabled={trailBusy || !trailEngId}
                    onClick={() => loadTrail()}
                    data-testid="ops-trail-refresh-btn"
                  >
                    刷新记录
                  </button>
                </div>
              </form>
              {trailErr && <p className="inline-err" role="alert">{trailErr}</p>}
              {trailMsg && <p className="admin-ok" data-testid="ops-trail-result">{trailMsg}</p>}
              <div data-testid="ops-trail-list">
                {trailRows.length === 0 ? (
                  <p className="note">所选项目暂无周期留痕复核签认记录。</p>
                ) : (
                  <ul className="ops-list">
                    {trailRows.slice(0, 8).map((r) => (
                      <li key={r.review_id} className="ops-list__row">
                        <div>
                          <span className="pill pill--ok">{r.signature_meaning}</span>{' '}
                          <b>#{r.event_seq_from}..#{r.event_seq_to}</b> · {r.reviewer_display_name}（{r.reviewer_role}）
                          <div className="note">
                            链头 <code>{r.event_head_hash.slice(0, 12)}…</code> · {r.note} · {r.reviewed_at}
                          </div>
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>

            <div className="ops-card">
              <strong>A2A 只读代理发现名片（/.well-known/agent-card.json）</strong>
              <p className="note">
                仅暴露系统静态能力目录与只读任务投影入口，绝不泄露客户名/项目号/路径；Portal-only 端口物理 404。
              </p>
              <div className="ops-actions">
                <button
                  type="button"
                  className="admin-btn"
                  disabled={a2aBusy}
                  onClick={loadA2a}
                  data-testid="ops-a2a-load-btn"
                >
                  {a2aBusy ? '读取中…' : '读取 A2A 只读名片'}
                </button>
              </div>
              {a2aErr && <p className="inline-err" role="alert">{a2aErr}</p>}
              {a2aCard && (
                <div data-testid="ops-a2a-card">
                  <div className="ops-chips">
                    <span className="pill pill--ok">{a2aCard.schemaVersion}</span>
                    <span className="pill">A2A {a2aCard.protocolVersion} · v{a2aCard.version}</span>
                    <span className="pill pill--ok">
                      只读投影：{String(Boolean(a2aCard.capabilities?.readOnlyTaskProjection))}
                    </span>
                  </div>
                  <ul className="ops-list mt-sm">
                    {a2aCard.skills.map((sk) => (
                      <li key={sk.id} className="ops-list__row">
                        <div>
                          <code>{sk.id}</code> · <b>{sk.name}</b>
                          <div className="note">{sk.description}</div>
                        </div>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {tab === 'edge' && (
        <div className="ops-pane" data-testid="ops-pane-edge">
          {uiMode === 'guided' && <p className="note">{GUIDED_TOOLTIPS.injection_guard}</p>}
          <div className="ops-grid">
            <div className="ops-card" data-testid="ops-injection-guard-card">
              <strong>执行层间接提示注入防御态势（Rust Edge v2.3.0）</strong>
              <p className="note">
                双分级扫描（高危隐藏字符/边界逃逸实时中和 · 中危仅告警 · 正常安全文档零误报），已接入 Docling 摄取、仓库考古与 AC Worker 上下文三入口。
              </p>
              <div className="ops-actions">
                <button
                  type="button"
                  className="admin-btn"
                  disabled={haBusy}
                  onClick={loadHa}
                  data-testid="ops-refresh-injection-btn"
                >
                  {haBusy ? '刷新中…' : '刷新防注入遥测'}
                </button>
              </div>
              {haStatus?.injection_guard && (
                <div className="mt-sm">
                  <div className="ops-chips">
                    <span className="pill pill--ok">
                      扫描引擎：{haStatus.injection_guard.edge_engine}
                    </span>
                    <span className="pill">累计扫描：{haStatus.injection_guard.scans_total}</span>
                    <span
                      className={`pill ${haStatus.injection_guard.blocked_sanitized_total > 0 ? 'pill--warn' : 'pill--ok'}`}
                    >
                      高危中和：{haStatus.injection_guard.blocked_sanitized_total}
                    </span>
                    <span className="pill">中危告警：{haStatus.injection_guard.warn_total}</span>
                    <span className="pill pill--ok">洁净放行：{haStatus.injection_guard.clean_total}</span>
                  </div>
                  {Object.keys(haStatus.injection_guard.by_source ?? {}).length > 0 && (
                    <div className="ops-chips mt-sm">
                      {Object.entries(haStatus.injection_guard.by_source).map(([src, cnt]) => (
                        <span className="pill" key={src}>
                          {src}: {cnt}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>

            <div className="ops-card">
              <strong>一键导出脱敏现场诊断包（Rust Edge v2.3.0）</strong>
              <p className="note">
                自动剥离客户事件账本、凭据与多行 PEM 私钥；若服务器配置了专用签名键，自动附带 RFC 2104 HMAC-SHA256 防篡改签名。
              </p>
              <button
                type="button"
                className="admin-btn admin-btn--primary"
                disabled={sbBusy}
                onClick={exportSupportBundle}
                data-testid="ops-export-support-bundle-btn"
              >
                {sbBusy ? '正在生成脱敏支持包…' : '生成并下载脱敏诊断包 (.zip)'}
              </button>
            </div>

            <div className="ops-card">
              <strong>离线归档一键验真（合规包 / HA 逻辑备份 / 气隙包）</strong>
              <p className="note">
                选择任意 Bandi 导出的 `.zip` 文件，服务端零落盘调用 Rust <code>bandi-edge</code> 校验逐文件 SHA-256、事件哈希链及 Part 11 留痕复核锚点。
              </p>
              <label className="admin-btn" data-testid="ops-verify-archive-label">
                <span>{verifyBusy ? '正在离线验真…' : '选择 ZIP 归档进行验真'}</span>
                <input
                  type="file"
                  accept=".zip,application/zip"
                  style={{ display: 'none' }}
                  disabled={verifyBusy}
                  onChange={onSelectArchive}
                  data-testid="ops-verify-archive-input"
                />
              </label>
            </div>
          </div>
          {sbErr && <p className="inline-err" role="alert">{sbErr}</p>}
          {sbRes && (
            <div className="ops-verdict is-ok" data-testid="ops-support-bundle-result">
              <strong>✓ 已导出（引擎：{sbRes.engine} · 通道：{sbRes.transport}）</strong>
              <p className="note">
                文件 {sbRes.filename} · {Math.max(1, Math.round(sbRes.bytes / 1024))} KiB · SHA-256{' '}
                <code>{sbRes.sha256 ? `${sbRes.sha256.slice(0, 14)}…` : '—'}</code> · HMAC 签名：
                {sbRes.signed ? `已签名${sbRes.hmac_alg ? ` (${sbRes.hmac_alg})` : ''}` : '未配置专用密钥（仅 SHA-256 清单）'}
              </p>
            </div>
          )}
          {verifyErr && <p className="inline-err" role="alert">{verifyErr}</p>}
          {verifyRes && (
            <div
              className={`ops-verdict ${verifyRes.verification.ok ? 'is-ok' : 'is-bad'}`}
              data-testid="ops-verify-archive-result"
            >
              <strong>
                {verifyRes.verification.ok
                  ? `✓ 验真通过（${verifyRes.kind} · ${verifyRes.verification.engine || 'edge'}）`
                  : `✗ 验真失败（${verifyRes.verification.code || 'corrupt'}）`}
              </strong>
              <p className="note">
                {verifyRes.verification.ok
                  ? `文件 ${verifyRes.filename} · 条目 ${verifyRes.verification.file_count ?? '—'} · 摘要 ${(verifyRes.verification.bundle_sha256 || '').slice(0, 16)}`
                  : verifyRes.verification.error || '归档完整性校验未通过'}
              </p>
            </div>
          )}
        </div>
      )}

      {tab === 'index' && (
        <div className="ops-pane" data-testid="ops-pane-index">
          <div className="ops-actions">
            <button type="button" className="admin-btn" disabled={idxBusy} onClick={loadIndex}>
              刷新索引状态
            </button>
            <button
              type="button"
              className="admin-btn admin-btn--primary"
              disabled={idxBusy}
              onClick={triggerRebuildIndex}
              data-testid="ops-rebuild-index-btn"
            >
              {idxBusy ? '重建中…' : '重建只读查询索引'}
            </button>
          </div>
          {idxErr && <p className="inline-err" role="alert">{idxErr}</p>}
          {idxData && (
            <div className="ops-card" data-testid="ops-index-status">
              <strong>只读查询索引状态</strong>
              <pre className="ops-pre">{JSON.stringify(idxData.index, null, 2)}</pre>
            </div>
          )}
        </div>
      )}
      </div>
    </Panel>
  )
}
