import { useState } from 'react'
import type React from 'react'
import {
  createSystemSupportBundle,
  getMcpInvocations,
  getSystemHaStatus,
  getSystemIndexStatus,
  rebuildSystemIndex,
  runSystemBackupDrill,
  verifySystemArchive,
} from '../api'
import { errorText, Panel } from './shared'
import type {
  ArchiveVerifyResponse,
  HaSystemStatus,
  McpInvocationsResponse,
  SupportBundleResponse,
  SystemBackupDrillResponse,
  SystemIndexStatusResponse,
} from '../types'

type OpsTab = 'dr' | 'mcp' | 'edge' | 'index'

const MAX_VERIFY_FILE_BYTES = 11 * 1024 * 1024

function bytesToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer)
  const chunk = 0x8000
  let binary = ''
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk))
  }
  return window.btoa(binary)
}

function triggerBase64ZipDownload(filename: string, b64: string): void {
  const binary = window.atob(b64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }
  const blob = new Blob([bytes], { type: 'application/zip' })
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
 * v3.4.0 生产运维与可观测性工作台（严格懒加载于 GlobalGovernanceView，零首屏主包增量）。
 * 一次性贯通 5 大核心运维能力：
 * 1) HA 流式逻辑备份与沙箱恢复演练 + PG 连接池 / Edge Doctor 态势
 * 2) MCP 2026 无状态发现元数据、NO_CONTENT 审计流水与受 PEP 门控 Elicitation 待审提案
 * 3) Rust bandi-edge v2.2.0 一键 HMAC 签名诊断包下载 & 浏览器端离线归档（合规包/备份/气隙包）验真
 * 4) 系统只读查询索引健康状态与一键重建
 */
export function OpsObservabilityPanel({
  onOpenProject,
}: {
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

  // 2) MCP 2026 Audit & Proposals
  const [mcpData, setMcpData] = useState<McpInvocationsResponse | null>(null)
  const [mcpBusy, setMcpBusy] = useState(false)
  const [mcpErr, setMcpErr] = useState('')

  // 3) Rust Edge Support Bundle & Offline Archive Verify
  const [sbBusy, setSbBusy] = useState(false)
  const [sbErr, setSbErr] = useState('')
  const [sbRes, setSbRes] = useState<SupportBundleResponse['support_bundle'] | null>(null)
  const [verifyBusy, setVerifyBusy] = useState(false)
  const [verifyErr, setVerifyErr] = useState('')
  const [verifyRes, setVerifyRes] = useState<ArchiveVerifyResponse | null>(null)

  // 4) System Index
  const [idxData, setIdxData] = useState<SystemIndexStatusResponse | null>(null)
  const [idxBusy, setIdxBusy] = useState(false)
  const [idxErr, setIdxErr] = useState('')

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

  const exportSupportBundle = () => {
    if (sbBusy) return
    setSbBusy(true)
    setSbErr('')
    createSystemSupportBundle({ sign: true })
      .then((res) => {
        setSbRes(res.support_bundle)
        triggerBase64ZipDownload(res.filename, res.content_base64)
      })
      .catch((cause: unknown) => setSbErr(errorText(cause)))
      .finally(() => setSbBusy(false))
  }

  const onSelectArchive = (ev: React.ChangeEvent<HTMLInputElement>) => {
    const file = ev.target.files?.[0]
    ev.target.value = ''
    if (!file) return
    if (file.size === 0 || file.size > MAX_VERIFY_FILE_BYTES) {
      setVerifyErr('归档体积须在 1 字节至 11 MiB 之间（适配 Base64 传输上限）')
      return
    }
    setVerifyBusy(true)
    setVerifyErr('')
    setVerifyRes(null)
    file
      .arrayBuffer()
      .then((buf) => verifySystemArchive({ filename: file.name, content_base64: bytesToBase64(buf) }))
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
      kicker="OPS · V3.4"
      title="生产运维 · 灾备演练 · MCP 2026 与 Rust 边缘验真中心"
      action={<span className="pill">v3.4.0 · 零首屏开销</span>}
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
          MCP 2026 审计台
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'edge'}
          className={`ops-tab ${tab === 'edge' ? 'is-active' : ''}`}
          onClick={() => setTab('edge')}
          data-testid="ops-tab-edge"
        >
          Edge 诊断与验包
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

      {tab === 'dr' && (
        <div className="ops-pane" data-testid="ops-pane-dr">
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
            </div>
          )}
        </div>
      )}

      {tab === 'mcp' && (
        <div className="ops-pane" data-testid="ops-pane-mcp">
          <div className="ops-actions">
            <button type="button" className="admin-btn" disabled={mcpBusy} onClick={loadMcp} data-testid="ops-refresh-mcp-btn">
              {mcpBusy ? '加载中…' : '刷新 MCP 2026 审计台'}
            </button>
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
                      Elicitation 人审拦截：{mcpData.protected_resource.elicitation_supported ? '已启用' : '关闭'}
                    </span>
                    <span className="pill">内容策略：{mcpData.capture_content}</span>
                  </div>
                </div>
              )}

              <div className="ops-card">
                <strong>待人工审批的 MCP 提案（{mcpData.proposals_count ?? 0}）</strong>
                {(mcpData.proposals ?? []).length === 0 ? (
                  <p className="note">当前无待审 MCP 提案。外部 AI 通过受控提案工具发起的请求将在此排队，绝不越权直写。</p>
                ) : (
                  <ul className="ops-list">
                    {(mcpData.proposals ?? []).map((prop) => (
                      <li key={prop.proposal_id} className="ops-list__row">
                        <div>
                          <b>{prop.engagement_id}</b> · <code>{prop.action_type}</code> · {prop.summary}
                          <div className="note">
                            发起人：{prop.requested_by} · {prop.created_at} · 未改动交付态
                          </div>
                        </div>
                        {onOpenProject && (
                          <button
                            type="button"
                            className="admin-btn"
                            onClick={() => onOpenProject(prop.engagement_id)}
                          >
                            前往审批
                          </button>
                        )}
                      </li>
                    ))}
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
        </div>
      )}

      {tab === 'edge' && (
        <div className="ops-pane" data-testid="ops-pane-edge">
          <div className="ops-grid">
            <div className="ops-card">
              <strong>一键导出脱敏现场诊断包（Rust Edge v2.2.0）</strong>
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
              {sbErr && <p className="inline-err" role="alert">{sbErr}</p>}
              {sbRes && (
                <div className="ops-verdict is-ok" data-testid="ops-support-bundle-result">
                  <strong>✓ 已导出（引擎：{sbRes.engine}）</strong>
                  <p className="note">
                    文件 {sbRes.file_count} 个 · 脱敏 {sbRes.redacted_lines} 行 · HMAC 签名：
                    {sbRes.signed ? `已签名 (${sbRes.hmac_alg})` : '未配置专用密钥（仅 SHA-256 清单）'}
                  </p>
                </div>
              )}
            </div>

            <div className="ops-card">
              <strong>离线归档一键验真（合规包 / HA 逻辑备份 / 气隙包）</strong>
              <p className="note">
                选择任意 Bandi 导出的 `.zip` 文件，服务端零落盘调用 Rust <code>bandi-edge</code> 校验逐文件 SHA-256、整包摘要与事件哈希链。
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
          </div>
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
    </Panel>
  )
}
