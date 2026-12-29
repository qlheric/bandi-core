import { useEffect, useState } from 'react'
import { downloadPatchHandoffPackZip, escalateAcRunPatch, getAcRunPatch, takeoverAcRunPatch } from '../api'
import type { AcPatchDetail, AllowedWorkspaceOption, DockerRunnerKind, PatchHandoffDownloadResult } from '../types'
import { errorText } from './shared'

function triggerDiffDownload(runId: string, diffText: string): void {
  const blob = new Blob([diffText], { type: 'text/x-diff; charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${runId}.patch.diff`
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/**
 * 懒加载沙箱化补丁提案 Diff 审阅器（v4.2.0 升级）：
 * - 通过 React.lazy 按需加载，零首包体积增重；
 * - 强制走读时 SHA-256 验真端点 GET /api/fde/engagements/{eid}/ac-runs/{rid}/patch；
 * - 展示反作弊锁状态、TDRL 逐轮自修时间轴、独立四眼批准后一键导出离线可回滚补丁交接包 ZIP。
 */
export function PatchDiffViewer({
  engagementId,
  runId,
  sodApproved = false,
  parentRunId = '',
  takeoverKind = '',
  patchAuthorActor = '',
  defaultWorkspace = '',
  allowedWorkspaces = [],
  onDerivedRunCreated,
  onClose,
  onNotify,
}: {
  engagementId: string
  runId: string
  sodApproved?: boolean
  parentRunId?: string
  takeoverKind?: string
  patchAuthorActor?: string
  defaultWorkspace?: string
  allowedWorkspaces?: AllowedWorkspaceOption[]
  onDerivedRunCreated?: (newRunId: string) => void
  onClose: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const [patch, setPatch] = useState<AcPatchDetail | null>(null)
  const [busy, setBusy] = useState(true)
  const [exporting, setExporting] = useState(false)
  const [handoffResult, setHandoffResult] = useState<PatchHandoffDownloadResult | null>(null)
  const [err, setErr] = useState('')
  const [showTakeover, setShowTakeover] = useState(false)
  const [showEscalate, setShowEscalate] = useState(false)
  const [wsInput, setWsInput] = useState(defaultWorkspace || allowedWorkspaces[0]?.workspace_id || '')
  const [rawPatchText, setRawPatchText] = useState('')
  const [takeoverNote, setTakeoverNote] = useState('')
  const [targetExecutor, setTargetExecutor] = useState('worker:local-mlx-32b')
  const [dockerRunner, setDockerRunner] = useState<DockerRunnerKind>('unittest')
  const [runDocker, setRunDocker] = useState(false)
  const [actionBusy, setActionBusy] = useState(false)

  useEffect(() => {
    let alive = true
    setBusy(true)
    setErr('')
    setPatch(null)
    setHandoffResult(null)
    getAcRunPatch(engagementId, runId)
      .then((res) => {
        if (!alive) return
        setPatch(res.patch)
      })
      .catch((cause: unknown) => {
        if (!alive) return
        setErr(errorText(cause))
      })
      .finally(() => {
        if (alive) setBusy(false)
      })
    return () => {
      alive = false
    }
  }, [engagementId, runId])

  const copySha = (sha: string) => {
    if (!navigator.clipboard) {
      onNotify?.('info', '浏览器未开启剪贴板权限，请手动复制补丁 SHA-256。')
      return
    }
    navigator.clipboard
      .writeText(sha)
      .then(() => onNotify?.('ok', `已复制补丁指纹 ${sha.slice(0, 12)}…`))
      .catch((clipErr: unknown) => {
        console.warn('[bandi-patch] clipboard copy failed:', clipErr)
        onNotify?.('info', '无法写入剪贴板，请手动复制补丁指纹。')
      })
  }

  const onExportHandoffPack = async () => {
    if (exporting || !patch || !sodApproved) return
    setExporting(true)
    setErr('')
    try {
      const res = await downloadPatchHandoffPackZip(engagementId, runId)
      setHandoffResult(res)
      onNotify?.(
        'ok',
        `已导出离线可回滚补丁交接包 ${res.filename}（${res.bytes} B · ZIP SHA ${res.zip_sha256.slice(0, 12)}…）`,
      )
    } catch (cause: unknown) {
      setErr(errorText(cause))
    } finally {
      setExporting(false)
    }
  }

  const onSubmitTakeover = async () => {
    const ws = wsInput.trim()
    if (!ws || !rawPatchText.trim() || actionBusy) {
      setErr('请填写只读工作区路径/标识与 SEARCH/REPLACE 补丁内容。')
      return
    }
    setActionBusy(true)
    setErr('')
    try {
      const res = await takeoverAcRunPatch(engagementId, runId, {
        workspace: ws,
        raw_patch_text: rawPatchText,
        instruction: takeoverNote.trim() || undefined,
        run_docker_tests: runDocker,
        docker_runner: dockerRunner,
      })
      setShowTakeover(false)
      setRawPatchText('')
      onNotify?.('ok', `已派生不可变 HITL 接管子执行 ${res.ac_run.run_id}（状态：${res.ac_run.status}，需独立他人四眼复核）`)
      onDerivedRunCreated?.(res.ac_run.run_id)
    } catch (cause: unknown) {
      setErr(errorText(cause))
    } finally {
      setActionBusy(false)
    }
  }

  const onSubmitEscalate = async () => {
    const ws = wsInput.trim()
    if (!ws || !targetExecutor.trim() || actionBusy) {
      setErr('请填写只读工作区路径/标识与本地升级执行器（如 worker:local-mlx-32b）。')
      return
    }
    setActionBusy(true)
    setErr('')
    try {
      const res = await escalateAcRunPatch(engagementId, runId, {
        workspace: ws,
        target_executor: targetExecutor.trim(),
        instruction: takeoverNote.trim() || undefined,
        patch_strategy: 'planned_multifile',
        run_docker_tests: runDocker,
        docker_runner: dockerRunner,
      })
      setShowEscalate(false)
      onNotify?.('ok', `已使用 ${targetExecutor.trim()} 派生跨文件续跑子执行 ${res.ac_run.run_id}（状态：${res.ac_run.status}）`)
      onDerivedRunCreated?.(res.ac_run.run_id)
    } catch (cause: unknown) {
      setErr(errorText(cause))
    } finally {
      setActionBusy(false)
    }
  }

  const gitApplyHint = handoffResult
    ? `bandi apply-pack ${handoffResult.filename} --target-repo <repo> --git-branch bandi/${runId} --worktree ../wt-${runId}`
    : ''

  const attempts = patch?.attempt_history ?? []

  return (
    <section className="ops-card mt-xs" data-testid={`patch-diff-viewer-${runId}`}>
      <div className="row-between">
        <div>
          <strong>沙箱化可验证代码补丁提案 · {runId}</strong>
          <div className="note">
            R3 只读守卫：原客户代码库零修改、绝不自动 apply；经四眼独立复核批准后可导出离线可回滚交接包 ZIP。
          </div>
        </div>
        <div className="ops-actions">
          {patch && (
            <>
              <button
                type="button"
                className="ghost-btn"
                onClick={() => copySha(patch.patch_sha256)}
                data-testid="patch-copy-sha-btn"
              >
                复制 SHA-256
              </button>
              <button
                type="button"
                className="admin-btn"
                onClick={() => triggerDiffDownload(runId, patch.unified_diff)}
                data-testid="patch-download-diff-btn"
              >
                下载 .diff
              </button>
              <button
                type="button"
                className="admin-btn admin-btn--primary"
                disabled={!sodApproved || !patch.passed || exporting}
                title={
                  !sodApproved
                    ? 'R3 四眼门禁：须先经独立人类复核批准后方可导出离线交接包'
                    : !patch.passed
                      ? '补丁尚未通过静态/测试门禁'
                      : '导出含 SHA-256 清单与自动回滚脚本的离线交接包 ZIP'
                }
                onClick={() => void onExportHandoffPack()}
                data-testid="patch-download-handoff-btn"
              >
                {exporting ? '打包验真中…' : '导出离线交接包 ZIP'}
              </button>
            </>
          )}
          <button type="button" className="ghost-btn" onClick={onClose}>
            收起
          </button>
        </div>
      </div>

      {busy && <p className="note mt-xs">正在重算并核验 patch_sha256 完整性…</p>}
      {err && (
        <p className="inline-err mt-xs" role="alert">
          读取或导出补丁失败：{err}
        </p>
      )}

      {handoffResult && (
        <div className="admin-ok mt-xs" data-testid="patch-handoff-result">
          <div>
            已下载 <code>{handoffResult.filename}</code>（{handoffResult.bytes} B · ZIP SHA{' '}
            <code>{handoffResult.zip_sha256.slice(0, 14)}…</code>）· 断网独立验真：
            <code>bandi-edge verify-patch-pack {handoffResult.filename}</code>
          </div>
          <div className="mt-xs" data-testid="patch-git-apply-hint">
            Git 隔离分支一键落地（防钩子 RCE + 自动回滚）：<code>{gitApplyHint}</code>
          </div>
        </div>
      )}

      {patch && (
        <div className="mt-xs">
          <div className="ops-chips">
            {parentRunId && (
              <span className="pill pill--warn" data-testid="patch-lineage-badge">
                不可变谱系：继承自 {parentRunId}（{takeoverKind === 'human_patch_edit' ? '人工 HITL 接管' : takeoverKind === 'model_escalation' ? '异构模型升级' : takeoverKind || '派生'}
                {patchAuthorActor ? ` · 编写人 ${patchAuthorActor}` : ''}）
              </span>
            )}
            {patch.multifile_focus?.triggered && (
              <span className="pill pill--ok" data-testid="patch-multifile-focus-badge">
                1-Hop 跨文件聚焦：{patch.multifile_focus.focus_files.join(', ')}
              </span>
            )}
            <span className="pill" title={patch.patch_sha256}>
              patch_sha256: <code>{patch.patch_sha256.slice(0, 14)}…</code>
            </span>
            <span className="pill">
              文件 {patch.diff_stats.files_changed} · +{patch.diff_stats.lines_added} / -{patch.diff_stats.lines_removed}
            </span>
            <span
              className={`pill ${patch.allow_test_file_edits ? 'pill--warn' : 'pill--ok'}`}
              data-testid="patch-anticheat-badge"
            >
              {patch.allow_test_file_edits ? '⚠ 已授权修改测试路径' : '反作弊锁：测试文件禁改'}
            </span>
            {patch.repo_map_sha256 && (
              <span className="pill" title={`Repo-Map 稳定前缀 SHA: ${patch.repo_map_sha256}`}>
                Repo-Map <code>{patch.repo_map_sha256.slice(0, 10)}</code>
              </span>
            )}
            {patch.tier0_report && (
              <span className={`pill ${patch.tier0_report.passed ? 'pill--ok' : 'pill--bad'}`}>
                Tier-0 静态/AST/Rust：{patch.tier0_report.passed ? '通过' : `拦截 ${patch.tier0_report.blocker_count} 项`}
              </span>
            )}
            {patch.tier1_report ? (
              <span
                className={`pill ${
                  patch.tier1_report.passed
                    ? 'pill--ok'
                    : patch.tier1_report.status === 'disabled'
                      ? ''
                      : 'pill--bad'
                }`}
              >
                Tier-1 Docker 单测：{patch.tier1_report.status}
                {typeof patch.tier1_report.tests_executed === 'number'
                  ? ` · ${patch.tier1_report.tests_executed} 用例`
                  : ''}
                {typeof patch.tier1_report.duration_ms === 'number' ? ` (${patch.tier1_report.duration_ms}ms)` : ''}
              </span>
            ) : (
              <span className="pill">Tier-1 Docker：未请求（仅静态验真）</span>
            )}
          </div>

          {attempts.length > 0 && (
            <details open={attempts.length > 1} className="mt-xs" data-testid="patch-tdrl-timeline">
              <summary className="summary-toggle">
                TDRL 有界自修时间轴（共 {attempts.length} 轮尝试
                {patch.tdrl_stopped_reason ? ` · 早停：${patch.tdrl_stopped_reason}` : ''}）
              </summary>
              <ol className="transcript-list">
                {attempts.map((a, idx) => (
                  <li key={idx} className="transcript-item">
                    <div className="transcript-item__head">
                      <span className="mono">第 {a.attempt} 轮</span>
                      <span className="pill">{a.phase}</span>
                      {a.patch_sha256 && <code>{a.patch_sha256.slice(0, 10)}</code>}
                      {a.tier0_passed !== undefined && (
                        <span className={`pill ${a.tier0_passed ? 'pill--ok' : 'pill--bad'}`}>
                          T0 {a.tier0_passed ? '通过' : '拦截'}
                        </span>
                      )}
                      {a.tier1_status && <span className="pill">T1 {a.tier1_status}</span>}
                      {typeof a.duration_ms === 'number' && <small>{a.duration_ms}ms</small>}
                    </div>
                    {a.failure_summary && <small>{a.failure_summary}</small>}
                  </li>
                ))}
              </ol>
            </details>
          )}

          {patch.tier0_report?.honest_note && (
            <p className="note mt-xs">{patch.tier0_report.honest_note}</p>
          )}

          {patch.tier0_report && patch.tier0_report.blockers.length > 0 && (
            <ul className="admin-blockers mt-xs">
              {patch.tier0_report.blockers.map((b, idx) => (
                <li key={idx}>
                  <b>[{b.rule}]</b> {b.path}:{b.line} — {b.message}
                </li>
              ))}
            </ul>
          )}

          {patch.tier1_report?.output_excerpt && (
            <details className="mt-xs">
              <summary className="summary-toggle">查看 Tier-1 隔离 Docker 单测脱敏输出</summary>
              <pre className="code-preview" style={{ maxHeight: 160, overflowY: 'auto' }}>
                {patch.tier1_report.output_excerpt}
              </pre>
            </details>
          )}

            <div className="ops-actions mt-xs" data-testid="patch-hitl-actions">
              <button
                type="button"
                className="ghost-btn"
                onClick={() => {
                  setShowTakeover((v) => !v)
                  setShowEscalate(false)
                }}
                data-testid="patch-open-takeover-btn"
              >
                {showTakeover ? '收起人工 HITL 接管' : '人工接管微调（HITL 派生新 run）'}
              </button>
              <button
                type="button"
                className="ghost-btn"
                onClick={() => {
                  setShowEscalate((v) => !v)
                  setShowTakeover(false)
                }}
                data-testid="patch-open-escalate-btn"
              >
                {showEscalate ? '收起模型升级续跑' : '升级更强本地模型续跑（1-Hop 跨文件）'}
              </button>
            </div>

            {showTakeover && (
              <div className="ops-card mt-xs" data-testid="patch-takeover-drawer">
                <strong>HITL 人工接管微调（绝不覆盖父 run · 强制重验 · 接管人禁自批 SoD）</strong>
                <div className="admin-form-grid mt-xs">
                  <label>
                    只读工作区
                    <input
                      type="text"
                      value={wsInput}
                      onChange={(e) => setWsInput(e.target.value)}
                      placeholder="allowed:1:... 或安全工作区相对路径"
                      data-testid="patch-takeover-workspace-input"
                    />
                  </label>
                  <label>
                    接管说明（可选）
                    <input
                      type="text"
                      value={takeoverNote}
                      onChange={(e) => setTakeoverNote(e.target.value)}
                      placeholder="简述人工修正要点"
                    />
                  </label>
                  <label>
                    <input type="checkbox" checked={runDocker} onChange={(e) => setRunDocker(e.target.checked)} /> 启用 Tier-1 隔离 Docker 单测
                  </label>
                  {runDocker && (
                    <label>
                      Docker 运行器
                      <select value={dockerRunner} onChange={(e) => setDockerRunner(e.target.value as DockerRunnerKind)}>
                        <option value="unittest">unittest</option>
                        <option value="pytest">pytest</option>
                        <option value="node_test">node_test</option>
                        <option value="npm_test">npm_test</option>
                        <option value="go_test">go_test</option>
                        <option value="cargo_test">cargo_test</option>
                      </select>
                    </label>
                  )}
                </div>
                <label className="mt-xs" style={{ display: 'block' }}>
                  SEARCH / REPLACE 补丁块（FILE: 路径 + &lt;&lt;&lt;&lt;&lt;&lt;&lt; SEARCH / ======= / &gt;&gt;&gt;&gt;&gt;&gt;&gt; REPLACE）
                  <textarea
                    rows={6}
                    value={rawPatchText}
                    onChange={(e) => setRawPatchText(e.target.value)}
                    placeholder={'FILE: src/example.py\n<<<<<<< SEARCH\nold_code()\n=======\nnew_code()\n>>>>>>> REPLACE'}
                    data-testid="patch-takeover-textarea"
                  />
                </label>
                <div className="ops-actions mt-xs">
                  <button
                    type="button"
                    className="admin-btn admin-btn--primary"
                    disabled={actionBusy}
                    onClick={() => void onSubmitTakeover()}
                    data-testid="patch-takeover-submit-btn"
                  >
                    {actionBusy ? '沙箱重验中…' : '提交 HITL 接管并重跑双层验真'}
                  </button>
                </div>
              </div>
            )}

            {showEscalate && (
              <div className="ops-card mt-xs" data-testid="patch-escalate-drawer">
                <strong>异构本地模型升级续跑（继承父诊断 + 1-Hop 跨文件聚焦 · 严守 L2/L3 本地隔离）</strong>
                <div className="admin-form-grid mt-xs">
                  <label>
                    只读工作区
                    <input type="text" value={wsInput} onChange={(e) => setWsInput(e.target.value)} />
                  </label>
                  <label>
                    目标本地隔离执行器（worker:local-*）
                    <input
                      type="text"
                      value={targetExecutor}
                      onChange={(e) => setTargetExecutor(e.target.value)}
                      placeholder="worker:local-mlx-32b / worker:local-vllm"
                      data-testid="patch-escalate-executor-input"
                    />
                  </label>
                  <label>
                    补充指令（可选）
                    <input type="text" value={takeoverNote} onChange={(e) => setTakeoverNote(e.target.value)} />
                  </label>
                  <label>
                    <input type="checkbox" checked={runDocker} onChange={(e) => setRunDocker(e.target.checked)} /> 启用 Tier-1 隔离 Docker 单测
                  </label>
                </div>
                <div className="ops-actions mt-xs">
                  <button
                    type="button"
                    className="admin-btn admin-btn--primary"
                    disabled={actionBusy}
                    onClick={() => void onSubmitEscalate()}
                    data-testid="patch-escalate-submit-btn"
                  >
                    {actionBusy ? '模型续跑中…' : '启动更强本地模型跨文件续跑'}
                  </button>
                </div>
              </div>
            )}

            <div
              className="code-preview mt-xs"
              style={{ maxHeight: 320, overflowY: 'auto', fontFamily: 'monospace', fontSize: 12, lineHeight: 1.45 }}
              data-testid="patch-diff-lines"
            >
            {(() => {
              let inHunk = false
              return patch.unified_diff.split('\n').map((rawLine, idx) => {
                const line = rawLine.replace(/\r$/, '')
                const isFileHeader =
                  !inHunk && (line.startsWith('--- ') || line.startsWith('+++ '))
                const isHunk = line.startsWith('@@')
                if (isHunk) {
                  inHunk = true
                } else if (line.startsWith('--- ') && (line.startsWith('--- a/') || line === '--- /dev/null')) {
                  inHunk = false
                }
                const isAdd = inHunk && !isHunk && line.startsWith('+')
                const isDel = inHunk && !isHunk && line.startsWith('-')
                const style = isFileHeader
                  ? { opacity: 0.72, fontWeight: 600, display: 'block', padding: '0 6px' }
                  : isAdd
                    ? { background: 'rgba(16, 185, 129, 0.14)', color: 'inherit', display: 'block', padding: '0 6px' }
                    : isDel
                      ? { background: 'rgba(239, 68, 68, 0.14)', color: 'inherit', display: 'block', padding: '0 6px' }
                      : isHunk
                        ? { background: 'rgba(59, 130, 246, 0.12)', fontWeight: 600, display: 'block', padding: '0 6px' }
                        : { display: 'block', padding: '0 6px' }
                return (
                  <span key={idx} style={style}>
                    {line || ' '}
                  </span>
                )
              })
            })()}
          </div>

          {patch.apply_command_hint && (
            <p className="note mt-xs">
              线下人工落地参考：<code>{patch.apply_command_hint}</code>
            </p>
          )}
        </div>
      )}
    </section>
  )
}

export default PatchDiffViewer
