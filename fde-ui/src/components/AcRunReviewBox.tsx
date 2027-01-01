import { lazy, Suspense, useState } from 'react'
import { WORKER_MODE_LABELS } from './AcBatchLauncher'
import type { WorkerMode } from './AcBatchLauncher'
import type { AcceptanceCriterion, AllowedWorkspaceOption, EngagementDetail } from '../types'

const PatchDiffViewer = lazy(() => import('./PatchDiffViewer'))
const GoldenShadowEvalPanel = lazy(() => import('./GoldenShadowEvalPanel'))
const PatchImportModal = lazy(() => import('./PatchImportModal'))

type AcRunItem = NonNullable<EngagementDetail['ac_runs_summary']>['runs'][number]

export function AcRunReviewBox({
  engagementId,
  acOptions,
  defaultAcId,
  runs,
  busy,
  allowedWorkspaces,
  getDefaultWorkspace,
  onTriggerAiReview,
  onReview,
  onPromote,
  onChanged,
  onNotify,
}: {
  engagementId: string
  acOptions: AcceptanceCriterion[]
  defaultAcId: string
  runs: AcRunItem[]
  busy: boolean
  allowedWorkspaces: AllowedWorkspaceOption[]
  getDefaultWorkspace: () => string | undefined
  onTriggerAiReview: (runId: string) => void
  onReview: (runId: string, decision: 'approved' | 'rejected') => void
  onPromote: (runId: string) => void
  onChanged?: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const [expandedPatchRunId, setExpandedPatchRunId] = useState('')
  const [showGoldenEval, setShowGoldenEval] = useState(false)
  const [goldenSeedRunId, setGoldenSeedRunId] = useState('')
  const [showPatchImport, setShowPatchImport] = useState(false)

  return (
    <>
    <div className="admin-table">
      {runs.map((run) => {
        const humanFourEyes = Boolean(
          run.review?.cross_family_verified &&
            run.review.reviewer_model_family &&
            run.review.reviewer_model_family !== run.builder_model_family,
        )
        const aiCrossFamily = Boolean(
          run.ai_review?.cross_family_verified &&
            run.ai_review.verifier_model_family &&
            run.ai_review.verifier_model_family !== run.builder_model_family,
        )
        const sodApproved = Boolean(humanFourEyes && run.review?.decision === 'approved')
        const canSeedGolden = run.status === 'failed' || run.review?.decision === 'rejected'
        return (
          <div className="admin-row row-top" key={run.run_id} data-testid={`ac-run-row-${run.run_id}`}>
            <div className="admin-row__main">
              <div className="inbox-row__head">
                <b>{run.ac_id} · {run.run_id}</b>
                <span className="pill">{WORKER_MODE_LABELS[run.mode as WorkerMode] ?? run.mode}</span>
                {aiCrossFamily && run.ai_review && (
                  <span className="pill pill--warn" data-testid="ac-badge-ai-cross-family" title="跨模型家族只读 AI 辅助实审（不替代独立人类签认）">
                    AI 跨家族实审：{run.builder_model_family} ≠ {run.ai_review.verifier_model_family}
                    {run.ai_review.verifier_mode === 'local_model_readonly' ? ' · 本地模型实审' : ''}
                  </span>
                )}
                {run.ai_review?.rubric_binding?.plugin_drift_between_exec_and_review && (
                  <span className="pill pill--bad" data-testid="ac-badge-plugin-drift" title="执行与复核期间挂载的能力包快照发生变化，建议重新执行或复核">⚠ 插件快照漂移</span>
                )}
                {run.ai_review?.rubric_binding && !run.ai_review.rubric_binding.plugin_drift_between_exec_and_review && run.ai_review.rubric_binding.applied_rubric_ids.length > 0 && (
                  <span className="pill pill--ok" data-testid="ac-badge-rubrics-applied" title={`已注入 Rubric：${run.ai_review.rubric_binding.applied_rubric_ids.join(', ')}`}>
                    Rubric ×{run.ai_review.rubric_binding.applied_rubric_ids.length}
                  </span>
                )}
                {humanFourEyes && run.review && (
                  <span className="pill pill--ok" data-testid="ac-badge-human-four-eyes" title="金融四眼原则：构建模型家族与独立复核模型家族相互回避，且派单人与人类签认人相互独立">
                    人类四眼双家族签认：{run.builder_model_family} ≠ {run.review.reviewer_model_family} · 派单人 ≠ 签认人
                  </span>
                )}
              </div>
              <small>
                构建员工：{run.builder_agent_id}（{run.builder_model_family}） · 上下文指纹{' '}
                <code title={run.context_sha256}>{run.context_sha256.slice(0, 10)}…</code> · 产物指纹{' '}
                <code title={run.artifact_sha256}>{run.artifact_sha256.slice(0, 10)}…</code>
              </small>
              <small>执行摘要：{run.summary}</small>
              <small>
                三态结论：核实事实 {run.findings.facts_cited.length} · 暂时推测 {run.findings.assumptions.length} · 待确认问题 {run.findings.open_questions.length}
              </small>
              {run.ai_review && (
                <details className="ai-review-box mt-xs" data-testid={`ac-ai-review-${run.run_id}`}>
                  <summary className="summary-toggle">
                    跨家族 AI 实审报告（{run.ai_review.verdict} · {run.ai_review.verifier_agent_id}/{run.ai_review.verifier_model_family} · {run.ai_review.verifier_mode} · 指纹{' '}
                    <code title={run.ai_review.review_artifact_sha256}>{run.ai_review.review_artifact_sha256.slice(0, 10)}…</code>）
                  </summary>
                  <p className="note mt-xs">{run.ai_review.summary}</p>
                  {run.ai_review.rubric_binding && (
                    <div className="note mt-xs" data-testid={`ac-ai-rubrics-${run.run_id}`}>
                      <b>插件 Rubric 绑定：</b>
                      已应用 {run.ai_review.rubric_binding.applied_rubric_ids.length} 份（{run.ai_review.rubric_binding.applied_rubric_ids.join(', ') || '无'}）
                      {run.ai_review.rubric_binding.applied_redline_codes.length > 0 && <> · 红线 {run.ai_review.rubric_binding.applied_redline_codes.join(', ')}</>}
                      {run.ai_review.rubric_binding.plugin_drift_between_exec_and_review && <> · <b>检测到执行与复核间插件漂移</b></>}
                    </div>
                  )}
                  {run.ai_review.findings.length > 0 && (
                    <ul className="admin-blockers">{run.ai_review.findings.map((f, i) => <li key={i}>{f}</li>)}</ul>
                  )}
                  {run.ai_review.risks.length > 0 && (
                    <ul className="admin-blockers">{run.ai_review.risks.map((rk, i) => <li key={i}>⚠ {rk}</li>)}</ul>
                  )}
                </details>
              )}
              {run.review && (
                <small>
                  独立复核：{run.review.decision === 'approved' ? '已通过' : '已驳回'} · 复核人 {run.review.reviewer_actor}（
                  {run.review.reviewer_agent_id}/{run.review.reviewer_model_family}
                  {run.review.review_mode ? ` · ${run.review.review_mode}` : ''}） · 事件 {run.review.event_id}
                </small>
              )}
              {run.promoted_evidence_id && <small className="text-ok">已转为内部证据：{run.promoted_evidence_id}</small>}
              {run.patch_proposal && (
                <div className="mt-xs">
                  <button
                    type="button"
                    className="ghost-btn"
                    onClick={() => setExpandedPatchRunId((prev) => (prev === run.run_id ? '' : run.run_id))}
                    data-testid={`ac-run-patch-toggle-${run.run_id}`}
                  >
                    {expandedPatchRunId === run.run_id
                      ? '收起补丁 Diff 审阅器'
                      : `查看沙箱补丁 Diff（${run.patch_proposal.changed_files.length} 文件 · +${run.patch_proposal.diff_stats.lines_added}/-${run.patch_proposal.diff_stats.lines_removed}）`}
                  </button>
                </div>
              )}
            </div>
            <div className="admin-row__actions actions-col">
              {run.status === 'completed' && !run.ai_review && !run.promoted_evidence_id && (
                <button className="admin-btn" type="button" disabled={busy} onClick={() => onTriggerAiReview(run.run_id)} data-testid={`ac-run-ai-review-btn-${run.run_id}`}>
                  跨家族 AI 实审
                </button>
              )}
              {run.status === 'completed' && !run.promoted_evidence_id && (!run.review || run.review.decision === 'rejected') && (
                <>
                  <button className="admin-btn admin-btn--primary" type="button" disabled={busy} onClick={() => onReview(run.run_id, 'approved')}>独立复核通过</button>
                  <button className="admin-btn" type="button" disabled={busy} onClick={() => onReview(run.run_id, 'rejected')}>驳回</button>
                </>
              )}
              {run.review?.decision === 'approved' && !run.promoted_evidence_id && (
                <button className="admin-btn admin-btn--primary" type="button" disabled={busy} onClick={() => onPromote(run.run_id)}>转为证据</button>
              )}
              {canSeedGolden && (
                <button
                  className="ghost-btn"
                  type="button"
                  onClick={() => {
                    setGoldenSeedRunId(run.run_id)
                    setShowGoldenEval(true)
                  }}
                  data-testid={`ac-run-seed-golden-${run.run_id}`}
                >
                  沉淀为黄金用例
                </button>
              )}
            </div>
            {run.patch_proposal && expandedPatchRunId === run.run_id && (
              <div className="admin-row__full">
                <Suspense fallback={<p className="note mt-xs">正在加载补丁 Diff 审阅器…</p>}>
                  <PatchDiffViewer
                    engagementId={engagementId}
                    runId={run.run_id}
                    sodApproved={sodApproved}
                    parentRunId={run.parent_run_id}
                    takeoverKind={run.takeover_kind}
                    patchAuthorActor={run.patch_author_actor}
                    defaultWorkspace={getDefaultWorkspace()}
                    allowedWorkspaces={allowedWorkspaces}
                    onDerivedRunCreated={() => onChanged?.()}
                    onClose={() => setExpandedPatchRunId('')}
                    onNotify={onNotify}
                  />
                </Suspense>
              </div>
            )}
          </div>
        )
      })}
      {!runs.length && <p className="note">尚无验收标准级 AI 员工执行记录。</p>}
    </div>

    <div className="ops-actions mt-sm">
      {acOptions.length > 0 && (
        <button
          type="button"
          className="admin-btn"
          onClick={() => setShowPatchImport((v) => !v)}
          data-testid="toggle-patch-import-btn"
        >
          {showPatchImport ? '收起外部补丁导入' : '导入外部补丁入沙箱（按需懒加载）'}
        </button>
      )}
      <button
        type="button"
        className="ghost-btn"
        onClick={() => setShowGoldenEval((v) => !v)}
        data-testid="toggle-golden-shadow-eval-btn"
      >
        {showGoldenEval ? '收起黄金回归集与 Shadow-Diff 门禁面板' : '展开黄金回归集 × 5 维盲态 Shadow-Diff 防退化面板（按需懒加载）'}
      </button>
    </div>
    {showPatchImport && acOptions.length > 0 && (
      <Suspense fallback={<p className="note mt-xs">正在加载外部补丁导入弹窗…</p>}>
        <PatchImportModal
          engagementId={engagementId}
          acOptions={acOptions}
          defaultAcId={defaultAcId}
          allowedWorkspaces={allowedWorkspaces}
          onImported={() => onChanged?.()}
          onClose={() => setShowPatchImport(false)}
          onNotify={onNotify}
        />
      </Suspense>
    )}
    {showGoldenEval && (
      <Suspense fallback={<p className="note mt-xs">正在加载黄金回归集与 Shadow-Diff 面板…</p>}>
        <GoldenShadowEvalPanel
          engagementId={engagementId}
          runs={runs}
          allowedWorkspaces={allowedWorkspaces}
          initialSourceRunId={goldenSeedRunId}
          onNotify={onNotify}
        />
      </Suspense>
    )}
    </>
  )
}
