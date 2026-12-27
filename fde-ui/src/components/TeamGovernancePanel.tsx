import { useEffect, useState } from 'react'
import {
  createOperator,
  extractPatternTemplate,
  getSystemSecurityStatus,
  listOperators,
  revokeOperator,
  runSystemBackupDrill,
  runSystemPreflight,
  setLegalHold,
} from '../api'
import { ActionConfirmModal, useConfirmDialog } from './ActionConfirmModal'
import { AgentRoutingPanel } from './AgentRoutingPanel'
import { errorText } from './shared'
import { TemplateLifecyclePanel } from './TemplateLifecyclePanel'
import type {
  EngagementSummary,
  OperatorRole,
  SystemBackupDrillResponse,
  SystemPreflightReport,
  SystemSecurityStatus,
  TeamOperatorCreateResponse,
  TeamOperatorMeta,
} from '../types'

export function TeamGovernancePanel({
  engagementId = '',
  engagements = [],
  globalOnly = false,
  onChanged,
}: {
  engagementId?: string
  engagements?: EngagementSummary[]
  globalOnly?: boolean
  onChanged?: () => void
}) {
  const [operators, setOperators] = useState<TeamOperatorMeta[]>([])
  const [, setOpListBusy] = useState(false)
  const [opBusy, setOpBusy] = useState(false)
  const [opErr, setOpErr] = useState('')
  const [opRestricted, setOpRestricted] = useState(false)
  const [opId, setOpId] = useState('')
  const [opEmail, setOpEmail] = useState('')
  const [opName, setOpName] = useState('')
  const [opRole, setOpRole] = useState<OperatorRole>('fde')
  const [opScopes, setOpScopes] = useState('')
  const [createdOp, setCreatedOp] = useState<TeamOperatorCreateResponse | null>(null)
  const [revBusy, setRevBusy] = useState('')

  // Legal Hold
  const [lhReason, setLhReason] = useState('')
  const [lhBusy, setLhBusy] = useState(false)
  const [lhErr, setLhErr] = useState('')
  const [lhMsg, setLhMsg] = useState('')

  // 一键脱敏沉淀 pattern 模板
  const [tplId, setTplId] = useState('')
  const [tplName, setTplName] = useState('')
  const [tplOwner, setTplOwner] = useState('fde-team')
  const [tplVer, setTplVer] = useState('0.1.0')
  const [tplBusy, setTplBusy] = useState(false)
  const [tplErr, setTplErr] = useState('')
  const [tplMsg, setTplMsg] = useState('')

  // v0.5 安全态势与灾备恢复演练
  const [secStatus, setSecStatus] = useState<SystemSecurityStatus | null>(null)
  const [secErr, setSecErr] = useState('')
  const [bkBusy, setBkBusy] = useState(false)
  const [bkErr, setBkErr] = useState('')
  const [bkResult, setBkResult] = useState<SystemBackupDrillResponse | null>(null)
  const [preBusy, setPreBusy] = useState(false)
  const [preErr, setPreErr] = useState('')
  const [preProbeLocal, setPreProbeLocal] = useState(false)
  const [preReport, setPreReport] = useState<SystemPreflightReport | null>(null)
  const { confirmAction, modalProps } = useConfirmDialog()

  const refreshOperators = () => {
    setOpListBusy(true)
    setOpErr('')
    setOpRestricted(false)
    listOperators()
      .then((rows) => setOperators(rows))
      .catch((cause: unknown) => {
        const msg = errorText(cause)
        if (msg.includes('403') || msg.includes('forbidden') || msg.includes('仅限') || msg.includes('无权')) {
          setOpRestricted(true)
          setOperators([])
        } else {
          setOpErr(msg)
        }
      })
      .finally(() => setOpListBusy(false))
  }

  useEffect(() => {
    refreshOperators()
    getSystemSecurityStatus()
      .then((status) => setSecStatus(status))
      .catch((cause: unknown) => setSecErr(errorText(cause)))
  }, [])

  const onBackupDrill = () => {
    if (bkBusy) return
    setBkBusy(true)
    setBkErr('')
    runSystemBackupDrill()
      .then((res) => setBkResult(res))
      .catch((cause: unknown) => setBkErr(errorText(cause)))
      .finally(() => setBkBusy(false))
  }

  const onRunPreflight = (strict: boolean) => {
    if (preBusy) return
    setPreBusy(true)
    setPreErr('')
    runSystemPreflight({ engagementId, strict, probeLocal: preProbeLocal })
      .then((res) => setPreReport(res.preflight))
      .catch((cause: unknown) => setPreErr(errorText(cause)))
      .finally(() => setPreBusy(false))
  }

  const onCreateOperator = (event: React.FormEvent) => {
    event.preventDefault()
    if (opBusy) return
    setOpBusy(true)
    setOpErr('')
    setCreatedOp(null)
    const scopes = opScopes
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
    createOperator({
      operator_id: opId.trim(),
      email: opEmail.trim(),
      name: opName.trim(),
      role: opRole,
      engagement_scopes: scopes.length ? scopes : undefined,
    })
      .then((res) => {
        setCreatedOp(res)
        setOpId('')
        setOpEmail('')
        setOpName('')
        setOpScopes('')
        refreshOperators()
      })
      .catch((cause: unknown) => setOpErr(errorText(cause)))
      .finally(() => setOpBusy(false))
  }

  const onRevoke = async (targetId: string) => {
    if (revBusy) return
    const ok = await confirmAction({
      kicker: '撤销操作员令牌',
      title: `确认撤销操作员 ${targetId}`,
      description: '撤销后其个人令牌立即失效且不可恢复，如需再次访问须重新签发新令牌。',
      confirmLabel: '确认撤销令牌',
      tone: 'danger',
    })
    if (!ok) return
    setRevBusy(targetId)
    setOpErr('')
    revokeOperator(targetId)
      .then(() => refreshOperators())
      .catch((cause: unknown) => setOpErr(errorText(cause)))
      .finally(() => setRevBusy(''))
  }

  const onLegalHold = async (enabled: boolean) => {
    if (lhBusy) return
    const reason = lhReason.trim()
    if (!reason) {
      setLhErr('请填写保全/解除原因')
      return
    }
    if (!enabled) {
      const ok = await confirmAction({
        kicker: '解除法务保全 · 高风险确认',
        title: '确认解除法务保全（Legal Hold）',
        description: `解除原因：${reason}。解除后该项目将不再阻止受控清理/销毁流程，请确认法务或审计保全期已结束。`,
        confirmLabel: '确认解除保全',
        tone: 'danger',
      })
      if (!ok) return
    }
    setLhBusy(true)
    setLhErr('')
    setLhMsg('')
    setLegalHold(engagementId, { enabled, reason })
      .then((res) => {
        setLhMsg(`Legal Hold 已${res.legal_hold.enabled ? '开启（阻止销毁）' : '解除'}`)
        setLhReason('')
        onChanged?.()
      })
      .catch((cause: unknown) => setLhErr(errorText(cause)))
      .finally(() => setLhBusy(false))
  }

  const onExtractTemplate = (event: React.FormEvent) => {
    event.preventDefault()
    if (tplBusy) return
    setTplBusy(true)
    setTplErr('')
    setTplMsg('')
    extractPatternTemplate(engagementId, {
      template_id: tplId.trim(),
      name: tplName.trim(),
      owner: tplOwner.trim(),
      version: tplVer.trim() || '0.1.0',
    })
      .then((res) => {
        setTplMsg(`已脱敏沉淀为 pattern 模板 ${String(res.saved.template_id ?? tplId)}@${String(res.saved.version ?? tplVer)}（不含客户名/邮箱）`)
        setTplId('')
        setTplName('')
        onChanged?.()
      })
      .catch((cause: unknown) => setTplErr(errorText(cause)))
      .finally(() => setTplBusy(false))
  }

  return (
    <div className="admin-grid panel-spacer" data-testid="panel-team-governance">
      <ActionConfirmModal {...modalProps} />
      <div className="panel" data-testid="panel-team-operators">
        <div className="panel__head">
          <div>
            <span className="panel__kicker">角色权限管控 · 仅负责人 / 管理员</span>
            <h3>团队与操作员管理</h3>
          </div>
        </div>
        <div className="panel__body">
        <p className="admin-hint">
          命名操作员令牌仅落盘 SHA-256 哈希；审计员/复核人仅只读（写操作拦截 403），普通 FDE 禁止越权紧急 Lead 首签（403）。
        </p>
        {opRestricted && (
          <p className="note" data-testid="team-operators-restricted">
            当前账号角色无权查看或签发团队操作员（仅 fde_lead / tenant_admin 可管理操作员）。
          </p>
        )}
        {opErr && <p className="admin-error">操作失败：{opErr}</p>}
        {createdOp && (
          <div className="admin-once" data-testid="operator-once-token">
            <strong>一次性操作员令牌（仅显示本次，关闭即消失，绝不写入浏览器存储）</strong>
            <textarea readOnly rows={2} value={createdOp.token} />
            <button className="admin-btn" type="button" onClick={() => setCreatedOp(null)}>
              我已保存，清除显示
            </button>
          </div>
        )}
        <form className="admin-form" onSubmit={onCreateOperator} data-testid="operator-create-form">
          <label className="admin-field">
            <span>操作员编号 *</span>
            <input value={opId} onChange={(e) => setOpId(e.target.value)} required placeholder="如 fde-zhang" />
          </label>
          <label className="admin-field">
            <span>邮箱 *</span>
            <input value={opEmail} onChange={(e) => setOpEmail(e.target.value)} required placeholder="zhang@team.local" />
          </label>
          <label className="admin-field">
            <span>姓名 *</span>
            <input value={opName} onChange={(e) => setOpName(e.target.value)} required placeholder="张工" />
          </label>
          <label className="admin-field">
            <span>角色权限</span>
            <select value={opRole} onChange={(e) => setOpRole(e.target.value as OperatorRole)}>
              <option value="fde">fde（常规交付读写）</option>
              <option value="fde_lead">fde_lead（可紧急首签/成员管理）</option>
              <option value="reviewer">reviewer（只读评审）</option>
              <option value="auditor">auditor（只读审计）</option>
              <option value="tenant_admin">tenant_admin（全权管理）</option>
            </select>
          </label>
          <label className="admin-field">
            <span>可见项目范围（可选，逗号分隔，留空表示全部项目）</span>
            <input
              value={opScopes}
              onChange={(e) => setOpScopes(e.target.value)}
              placeholder="如 eng-acme-01, eng-beta-02"
            />
          </label>
          <button className="admin-btn admin-btn--primary" type="submit" disabled={opBusy}>
            {opBusy ? '处理中…' : '签发操作员令牌'}
          </button>
        </form>
        <div className="admin-table mt-md">
          {operators.map((op) => (
            <div className="admin-row" key={op.operator_id}>
              <div className="admin-row__main">
                <b>{op.name}（{op.role}）</b>
                <small>
                  {op.email} · {op.revoked_at ? `已撤销 ${op.revoked_at}` : '有效'} · 范围：
                  {op.engagement_scopes && op.engagement_scopes.length ? op.engagement_scopes.join(', ') : '全部'}
                </small>
                <code>{op.operator_id}</code>
              </div>
              {!op.revoked_at && (
                <button
                  className="admin-btn admin-btn--danger"
                  type="button"
                  disabled={revBusy === op.operator_id}
                  onClick={() => void onRevoke(op.operator_id)}
                >
                  {revBusy === op.operator_id ? '撤销中…' : '撤销'}
                </button>
              )}
            </div>
          ))}
          {!operators.length && <p className="note">尚未签发命名操作员（当前仅使用主 X-Console-Token）。</p>}
        </div>
        </div>
      </div>

      {!globalOnly && engagementId && (
      <div className="panel" data-testid="panel-legal-hold">
        <div className="panel__head">
          <div>
            <span className="panel__kicker">法务保全与资产脱敏沉淀</span>
            <h3>法务保全与模式沉淀</h3>
          </div>
        </div>
        <div className="panel__body">
        {lhErr && <p className="admin-error">法务保全失败：{lhErr}</p>}
        {lhMsg && <p className="admin-ok">{lhMsg}</p>}
        <div className="admin-form">
          <label className="admin-field">
            <span>法务保全原因</span>
            <input value={lhReason} onChange={(e) => setLhReason(e.target.value)} placeholder="如 监管审计期保全" />
          </label>
          <div className="admin-row__actions">
            <button className="admin-btn admin-btn--warn" type="button" disabled={lhBusy} onClick={() => void onLegalHold(true)}>
              开启法务保全
            </button>
            <button className="admin-btn admin-btn--danger" type="button" disabled={lhBusy} onClick={() => void onLegalHold(false)}>
              解除法务保全
            </button>
          </div>
        </div>

        <hr className="divider-subtle" />

        {tplErr && <p className="admin-error">沉淀失败：{tplErr}</p>}
        {tplMsg && <p className="admin-ok">{tplMsg}</p>}
        <form className="admin-form" onSubmit={onExtractTemplate}>
          <p className="admin-hint">一键脱敏剥离客户名、邮箱与协议引用，仅生成模式（pattern）草案，绝不自动升格或认证。</p>
          <label className="admin-field">
            <span>模板编号 *</span>
            <input value={tplId} onChange={(e) => setTplId(e.target.value)} required placeholder="如 pg-index-advisor-pattern" />
          </label>
          <label className="admin-field">
            <span>模板名称 *</span>
            <input value={tplName} onChange={(e) => setTplName(e.target.value)} required placeholder="只读索引顾问模式" />
          </label>
          <label className="admin-field">
            <span>负责人 / 初始版本</span>
            <div className="row-inline">
              <input value={tplOwner} onChange={(e) => setTplOwner(e.target.value)} required />
              <input value={tplVer} onChange={(e) => setTplVer(e.target.value)} required />
            </div>
          </label>
          <button className="admin-btn admin-btn--primary" type="submit" disabled={tplBusy}>
            {tplBusy ? '沉淀中…' : '脱敏沉淀为模式草案'}
          </button>
        </form>
        </div>
      </div>
      )}

      <div className="panel" data-testid="panel-security-backup">
        <div className="panel__head">
          <div>
            <span className="panel__kicker">私有化安全态势与契约校验</span>
            <h3>安全态势与灾备演练</h3>
          </div>
        </div>
        <div className="panel__body">
          <p className="admin-hint">
            只读安全态势（绝不回显明文密钥）；一键备份将在独立空沙箱目录验签并校验全部事件哈希链。
          </p>
          {secErr && <p className="admin-error">态势读取失败：{secErr}</p>}
          <div className="sec-status-slot">
          {secStatus ? (
            <>
              <div className="gate-strip mb-sm">
                <div><span>SSO 模式</span><b>{secStatus.sso.mode}</b></div>
                <div><span>主令牌来源</span><b>{secStatus.token_source}</b></div>
                <div><span>秘密后端</span><b>{secStatus.secret_provider.provider}</b></div>
                <div><span>SDD 契约</span><b>{secStatus.contract_schema.version} · {secStatus.contract_schema.sha256_prefix || '—'}</b></div>
              </div>
              <p className="note">
                当前操作员：{secStatus.actor.operator_id}（{secStatus.actor.role} / {secStatus.actor.auth_kind}）
              </p>
            </>
          ) : (
            <p className="note">正在读取私有化安全态势…</p>
          )}
          </div>
          <div className="row-inline">
            <button className="admin-btn admin-btn--primary" type="button" disabled={bkBusy} onClick={onBackupDrill}>
              {bkBusy ? '备份与沙箱演练中…' : '生成备份并做沙箱恢复演练'}
            </button>
            <button className="admin-btn" type="button" disabled={preBusy} onClick={() => onRunPreflight(false)}>
              {preBusy ? '预检中…' : '运行交付预检'}
            </button>
            <button className="admin-btn" type="button" disabled={preBusy} onClick={() => onRunPreflight(true)}>
              {preBusy ? '预检中…' : '严格私有化预检'}
            </button>
            <label className="inline-check">
              <input
                type="checkbox"
                checked={preProbeLocal}
                onChange={(e) => setPreProbeLocal(e.target.checked)}
              />
              <span>含本地模型探针</span>
            </label>
          </div>
          {bkErr && <p className="admin-error">演练失败：{bkErr}</p>}
          {bkResult && (
            <p className="admin-ok">
              备份 {bkResult.backup.filename}（{bkResult.backup.file_count} 文件，sha256={bkResult.backup.bundle_sha256.slice(0, 12)}）·
              沙箱恢复演练：{bkResult.drill.drill_passed ? '演练通过' : '发现损坏'}（恢复项目 {bkResult.drill.restored_engagements.length} 个）
            </p>
          )}
          {preErr && <p className="admin-error">预检失败：{preErr}</p>}
          {preReport && (
            <div className="mt-sm">
              <p className={preReport.ready ? 'admin-ok' : 'admin-error'}>
                v1.0 预检（{preReport.strict_privatization ? '严格私有化' : '常规'}）：
                {preReport.ready ? '无阻断项' : '存在阻断项'} · 通过 {preReport.summary.pass} / 警告 {preReport.summary.warn} / 失败 {preReport.summary.fail}
              </p>
              <div className="admin-table">
                {preReport.checks.map((c) => (
                  <div className="admin-row" key={c.name}>
                    <div className="admin-row__main">
                      <b>[{c.status.toUpperCase()}] {c.name}</b>
                      <small>{c.detail}{c.remediation ? ` → ${c.remediation}` : ''}</small>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>

      <AgentRoutingPanel engagementId={globalOnly ? undefined : (engagementId || undefined)} />
      <TemplateLifecyclePanel
        engagementId={globalOnly ? '' : engagementId}
        engagements={engagements}
        onChanged={onChanged}
      />
    </div>
  )
}
