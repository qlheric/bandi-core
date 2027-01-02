import { useEffect, useState } from 'react'
import type React from 'react'
import { createArd, lockArd, saveDiscoveryBrief } from '../api'
import { ActionConfirmModal, useConfirmDialog } from '../components/ActionConfirmModal'
import { ContextLedgerPanel, type ContextSubTab } from '../components/ContextLedgerPanel'
import { EmptyState, errorText, Panel } from '../components/shared'
import { SlideOverSheet } from '../components/SlideOverSheet'
import { SubtabBar } from '../components/SubtabBar'
import type { CsaRiskTier, EngagementDetail } from '../types'

const CSA_TIER_LABEL: Record<string, string> = {
  direct_gxp_high: 'CSA 高风险 · Direct GxP（脚本化验证）',
  indirect_medium: 'CSA 中风险 · Indirect（半脚本/抽样）',
  support_low: 'CSA 低风险 · Support（非脚本测试）',
}

interface AcDraftRow {
  ac_id: string
  statement: string
  verification: string
  owner: string
  csa_risk_tier: CsaRiskTier
}

export function ArdView({
  detail,
  uiMode = 'guided',
  highlightedAnchor = '',
  onChanged,
  onDispatchAc,
  onNotify,
}: {
  detail: EngagementDetail
  uiMode?: 'guided' | 'expert'
  highlightedAnchor?: string
  onChanged?: () => void
  onDispatchAc?: (acId: string) => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const [ardTab, setArdTab] = useState<'contract' | 'context' | 'intake'>(() =>
    highlightedAnchor === 'module-context-ledger' ? 'context' : 'contract',
  )
  const [contextTab, setContextTab] = useState<ContextSubTab>('facts')

  useEffect(() => {
    if (highlightedAnchor === 'module-context-ledger') {
      setArdTab('context')
    } else if (highlightedAnchor === 'module-ard-contract') {
      setArdTab('contract')
    }
  }, [highlightedAnchor])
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
          csa_risk_tier: (a.csa_risk_tier as CsaRiskTier) || '',
        }))
      : [{ ac_id: 'AC-1', statement: '', verification: '', owner: 'client_dri', csa_risk_tier: '' }],
  )
  const [createBusy, setCreateBusy] = useState(false)
  const [createErr, setCreateErr] = useState('')
  const [createMsg, setCreateMsg] = useState('')
  const [showBriefSheet, setShowBriefSheet] = useState(false)
  const [briefStatement, setBriefStatement] = useState(detail.ard?.problem ?? '')
  const [briefTargetUser, setBriefTargetUser] = useState(detail.intake?.client_dri || '一线业务人员')
  const [briefTask, setBriefTask] = useState(detail.engagement.title || '')
  const [briefScope, setBriefScope] = useState('受控只读扫描与隔离沙箱验真，不直写生产库')
  const [briefValue, setBriefValue] = useState('消除口头自测与演示库假绿，缩短验收排障周期')
  const [briefOwner, setBriefOwner] = useState(detail.engagement.customer || '业务负责人')
  const [briefBusy, setBriefBusy] = useState(false)
  const [briefErr, setBriefErr] = useState('')
  const { confirmAction, modalProps } = useConfirmDialog()

  const ard = detail.ard
  const discoveryGate = detail.gates.discovery
  const preLockWarnings = detail.context_ledger?.pre_lock_warnings ?? []
  const impactedSet = new Set(detail.context_ledger?.impacted_ac_ids ?? [])
  const openLedgerAssumptions = (detail.context_ledger?.assumptions ?? []).filter((a) => a.status === 'open')
  const openQuestionsCount = detail.context_ledger?.open_questions_count ?? 0
  const rawSourcesCount = detail.context_ledger?.raw_sources_count ?? 0

  const openContextAssumptions = () => {
    setContextTab('triage')
    setArdTab('context')
  }

  const ardSubtabs = (
    <div className="panel-span-full">
      <SubtabBar
        ariaLabel="资料与需求分段导航"
        testId="ard-subtabs"
        active={ardTab}
        onChange={setArdTab}
        items={[
          {
            key: 'contract',
            label: '需求与验收标准',
            badge: detail.acceptance.length ? `${detail.acceptance.length} 项` : '待起草',
          },
          {
            key: 'context',
            label: '客户资料与待确认',
            badge:
              openLedgerAssumptions.length + openQuestionsCount > 0
                ? `${openLedgerAssumptions.length + openQuestionsCount} 待核实`
                : `${rawSourcesCount} 资料`,
          },
          {
            key: 'intake',
            label: uiMode === 'guided' ? '仓库扫描与发现摘要' : '摄取与版本记录',
            badge: discoveryGate?.ready ? '已达标' : '待补录',
          },
        ]}
      />
    </div>
  )

  const applyIntakeAcDrafts = (drafts: Array<{ ac_id: string; statement: string; verification: string }>) => {
    if (!drafts.length) return
    setAcRows(
      drafts.slice(0, 12).map((d) => ({
        ac_id: d.ac_id,
        statement: d.statement,
        verification: d.verification,
        owner: detail.intake?.client_dri || 'client_dri',
        csa_risk_tier: '',
      })),
    )
    setShowCreate(true)
    const text = `已将 ${Math.min(drafts.length, 12)} 条仓库摄取候选验收标准载入新版本草稿，请人工核对后保存。`
    setCreateMsg(text)
    onNotify?.('info', text)
  }

  const onLock = async () => {
    if (!ard || lockBusy || ard.status !== 'draft') return
    const briefNotice = !discoveryGate
      ? '\n提示：当前尚未填写 Discovery Brief（发现摘要），建议先在上方补录业务边界与干系人后再锁版；若已线下对齐仍可直接锁定。'
      : !discoveryGate.ready
        ? `\n提示：Discovery Brief 尚有 ${discoveryGate.blocked_reasons.length} 项门禁未齐备（${discoveryGate.blocked_reasons.join(', ')}）。`
        : ''
    const ok = await confirmAction({
      kicker: '需求契约锁版确认',
      title: `确认锁定 ARD v${ard.version}`,
      description: `确认锁定 ARD v${ard.version}？锁版后将作为客户发布与验收签认的不可变基线，后续变更需走新版本修订。${briefNotice}`,
      confirmLabel: `锁定 ARD v${ard.version}`,
    })
    if (!ok) return
    setLockBusy(true)
    setLockErr('')
    lockArd(detail.engagement.engagement_id, ard.version)
      .then(() => {
        const text = `已锁定 ARD v${ard.version}（已锁版），可作为客户发布候选基线。`
        setCreateMsg(text)
        onNotify?.('ok', text)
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
      { ac_id: `AC-${prev.length + 1}`, statement: '', verification: '', owner: 'client_dri', csa_risk_tier: '' },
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
      ...(row.csa_risk_tier ? { csa_risk_tier: row.csa_risk_tier } : {}),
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
        const text = `已创建需求契约 ARD v${res.ard.version}（草稿态，核对无误后请点击锁定基线）`
        setCreateMsg(text)
        onNotify?.('ok', text)
        setShowCreate(false)
        onChanged?.()
      })
      .catch((cause: unknown) => setCreateErr(errorText(cause)))
      .finally(() => setCreateBusy(false))
  }

  const onSaveBrief = (event: React.FormEvent) => {
    event.preventDefault()
    if (briefBusy) return
    setBriefBusy(true)
    setBriefErr('')
    saveDiscoveryBrief(detail.engagement.engagement_id, {
      statement: briefStatement.trim(),
      target_user: briefTargetUser.trim(),
      task: briefTask.trim(),
      allowed_scope: briefScope.trim(),
      value_summary: briefValue.trim(),
      business_owner: briefOwner.trim(),
    })
      .then((res) => {
        const text = `已保存 Discovery Brief v${res.version}（门禁：${res.gate?.ready_for_ard ? '已达标' : '待补齐'}）`
        setCreateMsg(text)
        onNotify?.('ok', text)
        setShowBriefSheet(false)
        onChanged?.()
      })
      .catch((cause: unknown) => setBriefErr(errorText(cause)))
      .finally(() => setBriefBusy(false))
  }

  const discoveryBriefBar = (
    <div className="ops-card panel-span-full" data-testid="discovery-brief-card">
      <div className="row-between">
        <div>
          <b>Discovery Brief（发现阶段摘要）</b>
          <div className="note">
            {discoveryGate
              ? discoveryGate.status === 'ready' && discoveryGate.ready === true
                ? `已达标（v${discoveryGate.latest_version ?? 1} · 业务问题 / 四类干系人 / 权限边界与衡量指标已齐备）`
                : discoveryGate.status === 'corrupt'
                  ? `门禁文件异常（${discoveryGate.blocked_reasons.join(', ') || 'gate_file_corrupt'}），请重新保存`
                  : `待补齐（阻塞项：${discoveryGate.blocked_reasons.join(', ') || '请核对必填字段'}）`
              : '尚未录入 Discovery Brief，建议在锁定 ARD 前在此补录业务痛点、边界与干系人。'}
          </div>
        </div>
        <button
          type="button"
          className="admin-btn admin-btn--primary"
          onClick={() => setShowBriefSheet(true)}
          data-testid="open-discovery-brief-btn"
        >
          {discoveryGate ? '+ 修订 Discovery Brief' : '+ 填写 Discovery Brief'}
        </button>
      </div>
    </div>
  )

  const discoveryBriefSheet = (
    <SlideOverSheet
      open={showBriefSheet}
      busy={briefBusy}
      title="录入 / 修订 Discovery Brief（发现摘要）"
      kicker="02 资料与需求 · 锁定 ARD 前边界对齐"
      subtitle="固化核心痛点、目标用户、任务边界与安全红线，自动通过 Discovery 门禁并写入事件账。"
      testId="sheet-discovery-brief"
      width="md"
      onClose={() => setShowBriefSheet(false)}
    >
      {briefErr && <p className="admin-error">保存 Discovery Brief 失败：{briefErr}</p>}
      <form className="admin-form" onSubmit={onSaveBrief} data-testid="discovery-brief-form">
        <label className="admin-field">
          <span>核心业务痛点（Problem Statement）*</span>
          <textarea
            rows={2}
            value={briefStatement}
            onChange={(e) => setBriefStatement(e.target.value)}
            placeholder="例如：当前日报与看板依赖人工整理，且缺少全量数据真机验真导致上线回退"
            required
          />
        </label>
        <label className="admin-field">
          <span>目标一线用户（Target User）*</span>
          <input value={briefTargetUser} onChange={(e) => setBriefTargetUser(e.target.value)} required />
        </label>
        <label className="admin-field">
          <span>核心交付任务（Core Task）*</span>
          <input value={briefTask} onChange={(e) => setBriefTask(e.target.value)} required />
        </label>
        <label className="admin-field">
          <span>业务负责人 / 拍板人（Business Owner）*</span>
          <input value={briefOwner} onChange={(e) => setBriefOwner(e.target.value)} required />
        </label>
        <label className="admin-field">
          <span>允许执行范围与安全边界（Allowed Scope）*</span>
          <input value={briefScope} onChange={(e) => setBriefScope(e.target.value)} required />
        </label>
        <label className="admin-field">
          <span>预期业务价值（Value Summary）*</span>
          <input value={briefValue} onChange={(e) => setBriefValue(e.target.value)} required />
        </label>
        <div className="admin-row__actions">
          <button className="admin-btn admin-btn--primary" type="submit" disabled={briefBusy} data-testid="save-discovery-brief-btn">
            {briefBusy ? '保存中…' : '保存 Discovery Brief'}
          </button>
          <button className="admin-btn" type="button" onClick={() => setShowBriefSheet(false)}>
            取消
          </button>
        </div>
      </form>
    </SlideOverSheet>
  )

  const createSheet = (
    <SlideOverSheet
      open={showCreate}
      busy={createBusy}
      title={ard ? `起草新版本需求契约（v${ard.version + 1}）` : '起草首版需求契约（v1）'}
      kicker="需求契约起草 · 人工核对后锁版"
      subtitle="明确业务问题、交付边界、非目标与可验证的验收标准（AC）。"
      testId="sheet-create-ard"
      width="lg"
      onClose={() => setShowCreate(false)}
    >
      {createErr && <p className="admin-error">创建需求契约失败：{createErr}</p>}
      <form className="admin-form" onSubmit={onCreateArd} data-testid="create-ard-form">
        <label className="admin-field">
          <span>业务问题（Problem）*</span>
          <textarea rows={2} value={problem} onChange={(e) => setProblem(e.target.value)} required placeholder="描述客户当前核心痛点与现状基线" />
        </label>
        <label className="admin-field">
          <span>交付范围（Scope）*</span>
          <textarea rows={2} value={scope} onChange={(e) => setScope(e.target.value)} required placeholder="明确本阶段交付边界" />
        </label>
        <label className="admin-field">
          <span>非目标（每行一条）*</span>
          <textarea rows={2} value={nonGoalsText} onChange={(e) => setNonGoalsText(e.target.value)} required />
        </label>
        <div className="admin-field">
          <span>验收标准（AC）*</span>
          <div className="admin-table">
            {acRows.map((row, idx) => (
              <div className="admin-row" key={idx}>
                <div className="admin-row__main w-full">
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
                  <select
                    value={row.csa_risk_tier}
                    onChange={(e) => updateAcRow(idx, 'csa_risk_tier', e.target.value)}
                    aria-label={`CSA 风险分级 ${idx + 1}`}
                  >
                    <option value="">CSA 风险分级（可选）</option>
                    <option value="direct_gxp_high">Direct GxP High（脚本化严格验证）</option>
                    <option value="indirect_medium">Indirect Medium（半脚本/抽样验证）</option>
                    <option value="support_low">Support Low（非脚本探索测试）</option>
                  </select>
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
            + 添加验收标准
          </button>
        </div>
        <div className="admin-row__actions">
          <button className="admin-btn admin-btn--primary" type="submit" disabled={createBusy}>
            {createBusy ? '保存中…' : '保存新需求契约草稿'}
          </button>
          <button className="admin-btn" type="button" onClick={() => setShowCreate(false)}>
            取消
          </button>
        </div>
      </form>
    </SlideOverSheet>
  )

  if (!ard) {
    return (
      <div className="ard-grid" data-testid="view-ard" data-ui-mode={uiMode}>
        <ActionConfirmModal {...modalProps} />
        {discoveryBriefSheet}
        {createSheet}
        {ardSubtabs}
        {createMsg && <p className="admin-ok panel-span-full">{createMsg}</p>}
        {ardTab === 'contract' && (
          <Panel
            id="module-ard-contract"
            testId="module-ard-contract"
            title="需求契约尚未生成"
            kicker="需求基线 · 锁版前校验"
            className={`panel-span-full ${highlightedAnchor === 'module-ard-contract' ? 'anchor-highlight' : ''}`}
            action={
              <button
                className="admin-btn admin-btn--primary"
                type="button"
                onClick={() => setShowCreate(true)}
                data-testid="open-create-ard-btn"
              >
                + 起草首版 ARD
              </button>
            }
          >
            <EmptyState
              title="需求契约（ARD）尚未生成"
              body="可先切换到「仓库扫描与发现摘要」摄取客户资料与候选验收标准，或直接点击右上角「+ 起草首版 ARD」。"
            />
          </Panel>
        )}
        {ardTab === 'context' && (
          <div id="module-context-ledger" className={`panel-span-full ${highlightedAnchor === 'module-context-ledger' ? 'anchor-highlight' : ''}`}>
            <ContextLedgerPanel
              key={`ctx-${detail.engagement.engagement_id}`}
              detail={detail}
              initialTab={contextTab}
              onChanged={onChanged}
              onApplyAcDrafts={applyIntakeAcDrafts}
            />
          </div>
        )}
        {ardTab === 'intake' && (
          <>
            {discoveryBriefBar}
            <div className="panel-span-full">
              <ContextLedgerPanel
                key={`ctx-intake-${detail.engagement.engagement_id}`}
                detail={detail}
                initialTab="sources"
                defaultShowIntake
                onChanged={onChanged}
                onApplyAcDrafts={applyIntakeAcDrafts}
              />
            </div>
          </>
        )}
      </div>
    )
  }

  return (
    <div className="ard-grid" data-testid="view-ard" data-ui-mode={uiMode}>
      <ActionConfirmModal {...modalProps} />
      {discoveryBriefSheet}
      {createSheet}
      {ardSubtabs}
      {createMsg && <p className="admin-ok panel-span-full">{createMsg}</p>}
      {preLockWarnings.length > 0 && (
        <div className="warning panel-span-full">
          <b>锁版前上下文校验提示（非阻断，建议核对）：</b>
          {preLockWarnings.join('；')}
        </div>
      )}

      {ardTab === 'contract' && (
        <>
          <Panel
            id="module-ard-contract"
            testId="module-ard-contract"
            title={uiMode === 'guided' ? `需求与交付约定 v${ard.version}` : `需求契约 ARD v${ard.version}`}
            kicker="需求基线 · 变更留痕"
            className={highlightedAnchor === 'module-ard-contract' ? 'anchor-highlight' : ''}
            action={
              <div className="admin-row__actions">
                <span className={`status-chip status-chip--${ard.status}`}>
                  {ard.status === 'locked' ? '已锁定' : '草稿'}
                </span>
                {ard.status === 'draft' && (
                  <button
                    className="admin-btn admin-btn--primary"
                    type="button"
                    onClick={() => void onLock()}
                    disabled={lockBusy}
                    data-testid="lock-ard-btn"
                  >
                    {lockBusy ? '锁定中…' : `锁定 ARD v${ard.version}`}
                  </button>
                )}
                <button
                  className="admin-btn"
                  type="button"
                  onClick={() => setShowCreate(true)}
                  data-testid="open-create-ard-btn"
                >
                  + 新建 v{ard.version + 1}
                </button>
              </div>
            }
          >
            {lockErr && <p className="admin-error">锁定失败：{lockErr}</p>}
            <div className="ard-block">
              <span>业务问题</span>
              <p>{ard.problem}</p>
            </div>
            <div className="ard-block">
              <span>交付范围</span>
              <p>{ard.scope}</p>
            </div>
            <div className="ard-split">
              <div>
                <span>非目标边界</span>
                <ul>{ard.non_goals.map((item) => <li key={item}>{item}</li>)}</ul>
              </div>
              <div data-testid="ard-key-assumptions">
                <div className="row-between">
                  <span>关键假设</span>
                  {openLedgerAssumptions.length > 0 && (
                    <button
                      type="button"
                      className="ghost-btn"
                      onClick={openContextAssumptions}
                      data-testid="ard-jump-assumptions-btn"
                    >
                      台账待核实 {openLedgerAssumptions.length} 条 →
                    </button>
                  )}
                </div>
                <ul>
                  {ard.assumptions.map((item, index) => (
                    <li key={`ard-${index}`}>
                      {item.text} <small>{item.owner} / {item.validate_by}</small>
                    </li>
                  ))}
                  {ard.assumptions.length === 0 &&
                    openLedgerAssumptions.map((asm) => (
                      <li key={asm.assumption_id} data-testid={`ard-linked-assumption-${asm.assumption_id}`}>
                        [待核实推测] {asm.statement}
                        {asm.verification_plan ? <small> · 验证：{asm.verification_plan}</small> : null}
                      </li>
                    ))}
                  {ard.assumptions.length === 0 && openLedgerAssumptions.length === 0 && (
                    <li className="muted">暂无未决关键假设</li>
                  )}
                </ul>
              </div>
            </div>
          </Panel>

          <Panel testId="module-ard-ac" title="验收标准清单（AC）" kicker="逐条可核 · 可一键派发 AI 员工">
            <div className="criteria">
              {detail.acceptance.map((ac) => (
                <article className={`criterion ${ac.covered ? 'is-covered' : ''}`} key={ac.ac_id}>
                  <header>
                    <span>
                      {ac.ac_id}
                      {ac.csa_risk_tier && uiMode === 'expert'
                        ? ` · ${CSA_TIER_LABEL[ac.csa_risk_tier] || ac.csa_risk_tier}`
                        : ''}
                      {impactedSet.has(ac.ac_id) ? ' · 口径变更待回查' : ''}
                    </span>
                    <span className={ac.covered ? 'ok' : 'gap'}>{ac.covered ? '有证据' : '缺证据'}</span>
                  </header>
                  <b>{ac.statement}</b>
                  <p>{ac.verification}</p>
                  <footer className="row-between">
                    <span>
                      {ac.evidence_ids.length ? ac.evidence_ids.map((id) => <code key={id}>{id}</code>) : '暂无关联证据'}
                    </span>
                    {onDispatchAc && (
                      <button
                        className="admin-btn"
                        type="button"
                        onClick={() => onDispatchAc(ac.ac_id)}
                        data-testid={`dispatch-ac-${ac.ac_id}`}
                      >
                        派发 AI 员工 →
                      </button>
                    )}
                  </footer>
                </article>
              ))}
            </div>
          </Panel>
        </>
      )}

      {ardTab === 'context' && (
        <div
          id="module-context-ledger"
          className={`panel-span-full ${highlightedAnchor === 'module-context-ledger' ? 'anchor-highlight' : ''}`}
        >
          <ContextLedgerPanel
            key={`ctx-${detail.engagement.engagement_id}`}
            detail={detail}
            initialTab={contextTab}
            onChanged={onChanged}
            onApplyAcDrafts={applyIntakeAcDrafts}
          />
        </div>
      )}

      {ardTab === 'intake' && (
        <>
          {discoveryBriefBar}
          <div className="panel-span-full">
            <ContextLedgerPanel
              key={`ctx-intake-${detail.engagement.engagement_id}`}
              detail={detail}
              initialTab="sources"
              defaultShowIntake
              onChanged={onChanged}
              onApplyAcDrafts={applyIntakeAcDrafts}
            />
          </div>
        </>
      )}
    </div>
  )
}
