import { useState } from 'react'
import { createArd, lockArd } from '../api'
import { ActionConfirmModal, useConfirmDialog } from '../components/ActionConfirmModal'
import { ContextLedgerPanel } from '../components/ContextLedgerPanel'
import { EmptyState, errorText, Panel } from '../components/shared'
import type { EngagementDetail } from '../types'

interface AcDraftRow {
  ac_id: string
  statement: string
  verification: string
  owner: string
}

export function ArdView({
  detail,
  onChanged,
  onDispatchAc,
}: {
  detail: EngagementDetail
  onChanged?: () => void
  onDispatchAc?: (acId: string) => void
}) {
  const [lockBusy, setLockBusy] = useState(false)
  const [lockErr, setLockErr] = useState('')
  const [showCreate, setShowCreate] = useState(false)
  const [problem, setProblem] = useState(detail.ard?.problem ?? '')
  const [scope, setScope] = useState(detail.ard?.scope ?? '')
  const [nonGoalsText, setNonGoalsText] = useState(detail.ard?.non_goals?.join('\n') ?? '不自动执行生产 DDL')
  const [acRows, setAcRows] = useState<AcDraftRow[]>(() =>
    detail.ard?.acceptance?.length
      ? detail.ard.acceptance.map((a) => ({
          ac_id: a.ac_id,
          statement: a.statement,
          verification: a.verification,
          owner: a.owner || 'client_dri',
        }))
      : [{ ac_id: 'AC-1', statement: '', verification: '', owner: 'client_dri' }],
  )
  const [createBusy, setCreateBusy] = useState(false)
  const [createErr, setCreateErr] = useState('')
  const [createMsg, setCreateMsg] = useState('')
  const { confirmAction, modalProps } = useConfirmDialog()

  const ard = detail.ard
  const preLockWarnings = detail.context_ledger?.pre_lock_warnings ?? []
  const impactedSet = new Set(detail.context_ledger?.impacted_ac_ids ?? [])

  const applyIntakeAcDrafts = (drafts: Array<{ ac_id: string; statement: string; verification: string }>) => {
    if (!drafts.length) return
    setAcRows(
      drafts.slice(0, 12).map((d) => ({
        ac_id: d.ac_id,
        statement: d.statement,
        verification: d.verification,
        owner: detail.intake?.client_dri || 'client_dri',
      })),
    )
    setShowCreate(true)
    setCreateMsg(`已将 ${Math.min(drafts.length, 12)} 条仓库摄取候选 AC 载入新建 ARD 草稿，请人工核对后保存。`)
  }

  const onLock = async () => {
    if (!ard || lockBusy || ard.status !== 'draft') return
    const ok = await confirmAction({
      kicker: 'ARD BASELINE LOCK',
      title: `确认锁定 ARD v${ard.version}`,
      description: `确认锁定 ARD v${ard.version}？锁版后将作为客户发布与验收签认的不可变基线，后续变更需走新版本修订。`,
      confirmLabel: `锁定 ARD v${ard.version}`,
    })
    if (!ok) return
    setLockBusy(true)
    setLockErr('')
    lockArd(detail.engagement.engagement_id, ard.version)
      .then(() => {
        setCreateMsg(`已锁定 ARD v${ard.version}（status=locked），可作为客户发布候选基线。`)
        onChanged?.()
      })
      .catch((cause: unknown) => setLockErr(errorText(cause)))
      .finally(() => setLockBusy(false))
  }

  const updateAcRow = (idx: number, field: keyof AcDraftRow, value: string) => {
    setAcRows((prev) => prev.map((row, i) => (i === idx ? { ...row, [field]: value } : row)))
  }

  const addAcRow = () => {
    setAcRows((prev) => [
      ...prev,
      { ac_id: `AC-${prev.length + 1}`, statement: '', verification: '', owner: 'client_dri' },
    ])
  }

  const removeAcRow = (idx: number) => {
    setAcRows((prev) => (prev.length > 1 ? prev.filter((_, i) => i !== idx) : prev))
  }

  const onCreateArd = (event: React.FormEvent) => {
    event.preventDefault()
    if (createBusy) return
    const nonGoals = nonGoalsText
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean)
    const acceptance = acRows.map((row) => ({
      ac_id: row.ac_id.trim(),
      statement: row.statement.trim(),
      verification: row.verification.trim(),
      owner: row.owner.trim(),
    }))
    setCreateBusy(true)
    setCreateErr('')
    setCreateMsg('')
    createArd(detail.engagement.engagement_id, {
      problem: problem.trim(),
      scope: scope.trim(),
      non_goals: nonGoals,
      acceptance,
    })
      .then((res) => {
        setCreateMsg(`已创建 ARD v${res.ard.version}（status=${res.ard.status}）`)
        setShowCreate(false)
        onChanged?.()
      })
      .catch((cause: unknown) => setCreateErr(errorText(cause)))
      .finally(() => setCreateBusy(false))
  }

  const createForm = (
    <Panel title="DRAFT NEW ARD VERSION" kicker="REQUIREMENT AUTHORING">
      {createErr && <p className="admin-error">创建 ARD 失败：{createErr}</p>}
      <form className="admin-form" onSubmit={onCreateArd}>
        <label className="admin-field">
          <span>业务问题（Problem）*</span>
          <textarea rows={2} value={problem} onChange={(e) => setProblem(e.target.value)} required placeholder="描述客户当前核心痛点与现状基线" />
        </label>
        <label className="admin-field">
          <span>交付范围（Scope）*</span>
          <textarea rows={2} value={scope} onChange={(e) => setScope(e.target.value)} required placeholder="明确本阶段交付边界" />
        </label>
        <label className="admin-field">
          <span>非目标（Non-Goals，每行一条）*</span>
          <textarea rows={2} value={nonGoalsText} onChange={(e) => setNonGoalsText(e.target.value)} required />
        </label>
        <div className="admin-field">
          <span>验收标准（AC / DoD）*</span>
          <div className="admin-table">
            {acRows.map((row, idx) => (
              <div className="admin-row" key={idx}>
                <div className="admin-row__main" style={{ width: '100%' }}>
                  <input
                    value={row.ac_id}
                    onChange={(e) => updateAcRow(idx, 'ac_id', e.target.value)}
                    aria-label={`验收标准编号 ${idx + 1}`}
                    placeholder={`AC-${idx + 1}`}
                    required
                  />
                  <input
                    value={row.statement}
                    onChange={(e) => updateAcRow(idx, 'statement', e.target.value)}
                    aria-label={`验收描述 ${idx + 1}`}
                    placeholder="可验证的验收描述"
                    required
                  />
                  <input
                    value={row.verification}
                    onChange={(e) => updateAcRow(idx, 'verification', e.target.value)}
                    aria-label={`验证方式 ${idx + 1}`}
                    placeholder="验证方式（命令 / 评测 / 复核）"
                    required
                  />
                </div>
                {acRows.length > 1 && (
                  <button className="admin-btn" type="button" onClick={() => removeAcRow(idx)}>
                    移除
                  </button>
                )}
              </div>
            ))}
          </div>
          <button className="admin-btn" type="button" onClick={addAcRow}>
            + 添加 AC
          </button>
        </div>
        <div className="admin-row__actions">
          <button className="admin-btn admin-btn--primary" type="submit" disabled={createBusy}>
            {createBusy ? '保存中…' : '保存新 ARD 草稿'}
          </button>
          <button className="admin-btn" type="button" onClick={() => setShowCreate(false)}>
            取消
          </button>
        </div>
      </form>
    </Panel>
  )

  if (!ard) {
    return (
      <div className="ard-grid">
        {createMsg && <p className="admin-ok">{createMsg}</p>}
        <ContextLedgerPanel detail={detail} onChanged={onChanged} onApplyAcDrafts={applyIntakeAcDrafts} />
        {showCreate ? (
          createForm
        ) : (
          <Panel
            title="ARD 尚未生成"
            kicker="REQUIREMENT CONTRACT"
            action={
              <button className="admin-btn admin-btn--primary" type="button" onClick={() => setShowCreate(true)}>
                + 新建 ARD v1
              </button>
            }
          >
            <EmptyState title="ARD 尚未生成" body="可先在上方运行“只读摄取仓库”自动提取上下文与 AC 候选，再点击右上角新建 ARD v1。" />
          </Panel>
        )}
      </div>
    )
  }

  return (
    <div className="ard-grid">
      <ActionConfirmModal {...modalProps} />
      {createMsg && <p className="admin-ok">{createMsg}</p>}
      {preLockWarnings.length > 0 && (
        <div className="warning" style={{ gridColumn: '1 / -1' }}>
          <b>锁版前上下文校验提示（非阻断，建议核对）：</b>
          {preLockWarnings.join('；')}
        </div>
      )}
      <div style={{ gridColumn: '1 / -1' }}>
        <ContextLedgerPanel
          key={`ctx-${detail.engagement.engagement_id}`}
          detail={detail}
          onChanged={onChanged}
          onApplyAcDrafts={applyIntakeAcDrafts}
        />
      </div>
      {showCreate && createForm}
      <Panel
        title={`ARD v${ard.version}`}
        kicker="REQUIREMENT CONTRACT"
        action={
          <div className="admin-row__actions">
            <span className={`status-chip status-chip--${ard.status}`}>{ard.status.toUpperCase()}</span>
            {ard.status === 'draft' && (
              <button className="admin-btn admin-btn--primary" type="button" onClick={() => void onLock()} disabled={lockBusy}>
                {lockBusy ? '锁定中…' : `锁定 ARD v${ard.version}`}
              </button>
            )}
            <button className="admin-btn" type="button" onClick={() => setShowCreate((v) => !v)}>
              {showCreate ? '收起新建' : `+ 新建 v${ard.version + 1}`}
            </button>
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
                <span>
                  {ac.ac_id}
                  {impactedSet.has(ac.ac_id) ? ' · 待回查' : ''}
                </span>
                <span className={ac.covered ? 'ok' : 'gap'}>{ac.covered ? 'COVERED' : 'GAP'}</span>
              </header>
              <b>{ac.statement}</b>
              <p>{ac.verification}</p>
              <footer style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem' }}>
                <span>
                  {ac.evidence_ids.length ? ac.evidence_ids.map((id) => <code key={id}>{id}</code>) : 'NO EVIDENCE'}
                </span>
                {onDispatchAc && (
                  <button className="admin-btn" type="button" onClick={() => onDispatchAc(ac.ac_id)}>
                    派发 AI 员工 →
                  </button>
                )}
              </footer>
            </article>
          ))}
        </div>
      </Panel>
    </div>
  )
}
