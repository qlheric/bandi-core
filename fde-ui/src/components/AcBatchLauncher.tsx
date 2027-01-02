import { useEffect, useState } from 'react'
import type React from 'react'
import type { AcBatchDispatchResponse } from '../api'
import type {
  AllowedWorkspaceOption,
  DataLevel,
  DockerRunnerKind,
  EngagementDetail,
} from '../types'

export type WorkerMode =
  | 'deterministic_workspace_check'
  | 'local_readonly_loop'
  | 'local_patch_proposal'
  | 'external_cli_receipt'

export const WORKER_MODE_LABELS: Record<WorkerMode, string> = {
  deterministic_workspace_check: '本地确定性工作区核查',
  local_readonly_loop: '私有化本地模型只读循环',
  local_patch_proposal: '沙箱化可验证代码补丁提案（R3 零改原仓）',
  external_cli_receipt: '外部跨家族 CLI 回执接入（仅 L1）',
}

const DOCKER_RUNNER_OPTIONS: Array<{ value: DockerRunnerKind; label: string }> = [
  { value: 'unittest', label: 'Python unittest（零依赖）' },
  { value: 'pytest', label: 'Python pytest（隔离 -I）' },
  { value: 'node_test', label: 'Node.js node --test（原生零依赖）' },
  { value: 'npm_test', label: 'npm test --offline（预置只读依赖）' },
  { value: 'go_test', label: 'Go go test -mod=readonly' },
  { value: 'cargo_test', label: 'Rust cargo test --offline' },
]

export interface SingleDispatchPayload {
  ac_id: string
  mode: WorkerMode
  workspace?: string
  instruction?: string
  external_receipt?: Record<string, unknown>
  auto_ai_review: boolean
  enable_mcp_readonly_tools: boolean
  stream_tokens: boolean
  run_docker_tests: boolean
  docker_runner?: DockerRunnerKind
  docker_test_targets?: string[]
  max_repair_rounds?: number
}

export interface BatchDispatchPayload {
  ac_ids: string[]
  depends_on?: Record<string, string[]>
  mode: 'deterministic_workspace_check' | 'local_readonly_loop' | 'local_patch_proposal'
  workspace?: string
  instruction?: string
  auto_ai_review: boolean
  max_concurrency: number
  enable_mcp_readonly_tools: boolean
  stream_tokens: boolean
  run_docker_tests: boolean
  docker_runner?: DockerRunnerKind
  docker_test_targets?: string[]
  max_repair_rounds?: number
}

export type LauncherDraftOptions = Omit<SingleDispatchPayload, 'ac_id' | 'mode' | 'instruction'>

export function AcBatchLauncher({
  acOptions,
  dataLevel,
  allowedWorkspaces,
  acId,
  setAcId,
  initialInstruction,
  mode,
  setMode,
  previewSha,
  previewPrompt,
  batchResult,
  busy,
  jobIsActive,
  stepIndex,
  stepTotal,
  onPreviewContext,
  onDispatchSingle,
  onDispatchBatch,
  onDraftSync,
  onError,
  onWatchJob,
}: {
  acOptions: EngagementDetail['acceptance']
  dataLevel: DataLevel
  allowedWorkspaces: AllowedWorkspaceOption[]
  acId: string
  setAcId: (v: string) => void
  initialInstruction?: string
  mode: WorkerMode
  setMode: (m: WorkerMode) => void
  previewSha: string
  previewPrompt: string
  batchResult: AcBatchDispatchResponse | null
  busy: boolean
  jobIsActive: boolean
  stepIndex: number
  stepTotal: number
  onPreviewContext: () => void
  onDispatchSingle: (payload: SingleDispatchPayload) => Promise<boolean>
  onDispatchBatch: (payload: BatchDispatchPayload) => Promise<boolean>
  onDraftSync?: (draft: LauncherDraftOptions) => void
  onError: (msg: string) => void
  onWatchJob: (job: AcBatchDispatchResponse['jobs'][number]) => void
}) {
  const [dispatchKind, setDispatchKind] = useState<'single' | 'batch'>('single')
  const [batchAcIds, setBatchAcIds] = useState<string[]>([])
  const [batchDependsText, setBatchDependsText] = useState('')
  const [batchConcurrency, setBatchConcurrency] = useState(4)
  const [autoAiReview, setAutoAiReview] = useState(true)
  const [enableMcpTools, setEnableMcpTools] = useState(false)
  const [streamTokens, setStreamTokens] = useState(true)
  const [runDockerTests, setRunDockerTests] = useState(false)
  const [dockerRunner, setDockerRunner] = useState<DockerRunnerKind>('unittest')
  const [dockerTargetsText, setDockerTargetsText] = useState('')
  const [maxRepairRounds, setMaxRepairRounds] = useState(2)
  const [workspace, setWorkspace] = useState('')
  const [customSubdir, setCustomSubdir] = useState('')
  const [instruction, setInstruction] = useState(initialInstruction ?? '')
  const [receiptJson, setReceiptJson] = useState('')
  const [modeManual, setModeManual] = useState(false)

  useEffect(() => {
    if (initialInstruction) {
      setInstruction(initialInstruction)
      setDispatchKind('single')
    }
  }, [initialInstruction])

  const modeVerb = modeManual ? '已手动切换为' : '已默认选用'
  const autoRouteExplain =
    dataLevel === 'L1'
      ? `当前密级 ${dataLevel}，${modeVerb}「${WORKER_MODE_LABELS[mode]}」，可直接切换执行模式与白名单只读工作区。`
      : `当前密级 ${dataLevel}，${modeVerb}「${WORKER_MODE_LABELS[mode]}」（严格零出网，仅允许本地核查或私有化本地模型，已禁用外部云端回执）。`

  const usesLocalModel = mode === 'local_readonly_loop' || mode === 'local_patch_proposal'

  useEffect(() => {
    if (!onDraftSync) return
    const resolvedWorkspace = workspace === '__custom_relative__' ? customSubdir.trim() : workspace.trim()
    const targets = dockerTargetsText.split(/[,\s]+/).map((s) => s.trim()).filter(Boolean)
    let parsedReceipt: Record<string, unknown> | undefined
    if (receiptJson.trim()) {
      try {
        const obj = JSON.parse(receiptJson)
        if (obj && typeof obj === 'object' && !Array.isArray(obj)) {
          parsedReceipt = obj as Record<string, unknown>
        }
      } catch {
        /* 仅在合法 JSON 时同步回执草稿 */
      }
    }
    onDraftSync({
      workspace: resolvedWorkspace || undefined,
      external_receipt: parsedReceipt,
      auto_ai_review: autoAiReview,
      enable_mcp_readonly_tools: enableMcpTools,
      stream_tokens: streamTokens,
      run_docker_tests: runDockerTests,
      docker_runner: dockerRunner,
      docker_test_targets: targets.length > 0 ? targets : undefined,
      max_repair_rounds: maxRepairRounds,
    })
  }, [
    onDraftSync,
    workspace,
    customSubdir,
    receiptJson,
    autoAiReview,
    enableMcpTools,
    streamTokens,
    runDockerTests,
    dockerRunner,
    dockerTargetsText,
    maxRepairRounds,
  ])

  const parseDockerTargets = (): string[] | undefined => {
    const list = dockerTargetsText.split(/[,\s]+/).map((s) => s.trim()).filter(Boolean)
    return list.length > 0 ? list : undefined
  }

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault()
    const resolvedWorkspace = workspace === '__custom_relative__' ? customSubdir.trim() : workspace.trim()
    const isPatch = mode === 'local_patch_proposal'

    if (dispatchKind === 'batch') {
      // P0-01 止血：严禁把“用户主动清空”静默回退为全量派发
      if (batchAcIds.length === 0) {
        onError('请至少勾选 1 个验收标准，清空勾选不会自动派发全部 AC')
        return
      }
      if (mode === 'external_cli_receipt') {
        onError('批量 DAG 派发不支持 external_cli_receipt 模式，请切换为单 AC 派发或选择本地批量执行模式')
        return
      }
      const selectedSet = new Set(batchAcIds)
      const deps: Record<string, string[]> = {}
      const rawDeps = batchDependsText.trim()
      if (rawDeps) {
        for (const part of rawDeps.split(/[;\n]+/)) {
          const seg = part.trim()
          if (!seg) continue
          if (!seg.includes(':')) {
            onError(`拓扑依赖语法无效：「${seg}」，正确格式为 AC-3:AC-1,AC-2`)
            return
          }
          const [lhsRaw, rhsRaw] = seg.split(':', 2)
          const lhs = lhsRaw.trim()
          const prereqs = rhsRaw.split(',').map((x) => x.trim()).filter(Boolean)
          if (!lhs || prereqs.length === 0) {
            onError(`拓扑依赖缺少目标或前置 AC：「${seg}」`)
            return
          }
          if (!selectedSet.has(lhs) || prereqs.some((p) => !selectedSet.has(p))) {
            onError(`拓扑依赖引用了未勾选的 AC：「${seg}」`)
            return
          }
          if (prereqs.includes(lhs)) {
            onError(`拓扑依赖存在自循环：「${lhs}」不能依赖自身`)
            return
          }
          deps[lhs] = prereqs
        }
      }
      const batchMode: BatchDispatchPayload['mode'] = mode
      void onDispatchBatch({
        ac_ids: batchAcIds,
        depends_on: Object.keys(deps).length > 0 ? deps : undefined,
        mode: batchMode,
        workspace: resolvedWorkspace || undefined,
        instruction: instruction.trim() || undefined,
        auto_ai_review: autoAiReview,
        max_concurrency: batchConcurrency,
        enable_mcp_readonly_tools: batchMode !== 'deterministic_workspace_check' ? enableMcpTools : false,
        stream_tokens: batchMode !== 'deterministic_workspace_check' ? streamTokens : false,
        run_docker_tests: isPatch ? runDockerTests : false,
        docker_runner: isPatch ? dockerRunner : undefined,
        docker_test_targets: isPatch ? parseDockerTargets() : undefined,
        max_repair_rounds: isPatch ? maxRepairRounds : undefined,
      })
      return
    }

    if (!acId) {
      onError('请先选择一个验收标准')
      return
    }
    let extReceipt: Record<string, unknown> | undefined
    if (mode === 'external_cli_receipt') {
      try {
        const parsed = JSON.parse(receiptJson)
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          throw new Error('回执必须是 JSON 对象')
        }
        extReceipt = parsed as Record<string, unknown>
      } catch (parseErr: unknown) {
        onError(`外部回执 JSON 解析失败：${parseErr instanceof Error ? parseErr.message : String(parseErr)}`)
        return
      }
    }
    void onDispatchSingle({
      ac_id: acId,
      mode,
      workspace: resolvedWorkspace || undefined,
      instruction: instruction.trim() || undefined,
      external_receipt: extReceipt,
      auto_ai_review: autoAiReview,
      enable_mcp_readonly_tools: usesLocalModel ? enableMcpTools : false,
      stream_tokens: usesLocalModel ? streamTokens : false,
      run_docker_tests: isPatch ? runDockerTests : false,
      docker_runner: isPatch ? dockerRunner : undefined,
      docker_test_targets: isPatch ? parseDockerTargets() : undefined,
      max_repair_rounds: isPatch ? maxRepairRounds : undefined,
    }).then((ok) => {
      if (ok) setInstruction('')
    })
  }

  return (
    <form className="admin-form mb-md" onSubmit={handleSubmit} data-testid="ac-worker-form">
      <div className="ops-actions admin-field--full" role="group" aria-label="派单模式切换">
        <button
          type="button"
          className={`admin-btn ${dispatchKind === 'single' ? 'admin-btn--primary' : ''}`}
          onClick={() => setDispatchKind('single')}
          data-testid="ac-worker-kind-single"
        >
          单 AC 精准派发
        </button>
        <button
          type="button"
          className={`admin-btn ${dispatchKind === 'batch' ? 'admin-btn--primary' : ''}`}
          onClick={() => {
            setDispatchKind('batch')
            if (batchAcIds.length === 0) setBatchAcIds(acOptions.map((a) => a.ac_id))
            if (mode === 'external_cli_receipt') setMode('deterministic_workspace_check')
          }}
          data-testid="ac-worker-kind-batch"
        >
          多 AC DAG 批量扇出（{acOptions.length} 条）
        </button>
      </div>

      {dispatchKind === 'single' ? (
        <div className="form-grid-2 admin-field--full">
          <label className="admin-field">
            <span>目标验收标准 *</span>
            <select value={acId} onChange={(e) => setAcId(e.target.value)} required data-testid="ac-worker-ac-select">
              {acOptions.map((ac) => (
                <option key={ac.ac_id} value={ac.ac_id}>
                  {ac.ac_id} · {ac.statement.slice(0, 36)}
                </option>
              ))}
            </select>
          </label>
          <label className="admin-field">
            <span>补充任务指令（可选）</span>
            <input value={instruction} onChange={(e) => setInstruction(e.target.value)} placeholder="例如：核对回测是否存在前视数据泄漏" />
          </label>
        </div>
      ) : (
        <div className="admin-field--full" data-testid="ac-worker-batch-panel">
          <div className="ops-chips mb-xs">
            <button
              type="button"
              className="ghost-btn"
              onClick={() => setBatchAcIds(acOptions.map((a) => a.ac_id))}
              data-testid="ac-batch-select-all-btn"
            >
              全选
            </button>
            <button
              type="button"
              className="ghost-btn"
              onClick={() => setBatchAcIds([])}
              data-testid="ac-batch-clear-all-btn"
            >
              清空勾选
            </button>
            {acOptions.map((ac) => {
              const checked = batchAcIds.includes(ac.ac_id)
              return (
                <label key={ac.ac_id} className="inline-check" style={{ marginRight: 10 }}>
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={(e) =>
                      setBatchAcIds((prev) => (e.target.checked ? [...prev, ac.ac_id] : prev.filter((x) => x !== ac.ac_id)))
                    }
                  />
                  <span>{ac.ac_id}</span>
                </label>
              )
            })}
          </div>
          <div className="form-grid-2">
            <label className="admin-field">
              <span>拓扑前置依赖（可选，格式 AC-3:AC-1,AC-2）</span>
              <input value={batchDependsText} onChange={(e) => setBatchDependsText(e.target.value)} placeholder="留空则全量第 0 层并发扇出" data-testid="ac-batch-depends-input" />
            </label>
            <label className="admin-field">
              <span>同层并发度（1–8）</span>
              <input type="number" min={1} max={8} value={batchConcurrency} onChange={(e) => setBatchConcurrency(Math.max(1, Math.min(8, Number(e.target.value) || 4)))} />
            </label>
          </div>
          <label className="admin-field mt-xs">
            <span>共享批次任务指令（可选）</span>
            <input value={instruction} onChange={(e) => setInstruction(e.target.value)} placeholder="例如：共享前缀 KV-Cache 批量核查全部验收标准" />
          </label>
        </div>
      )}

      <p className="note admin-field--full" data-testid="ac-worker-auto-route-hint">{autoRouteExplain}</p>

      <div className="form-grid-2 admin-field--full" data-testid="ac-worker-primary-exec-options">
        <label className="admin-field">
          <span>执行模式（当前密级 {dataLevel}）</span>
          <select
            value={mode}
            onChange={(e) => {
              setModeManual(true)
              setMode(e.target.value as WorkerMode)
            }}
            data-testid="ac-worker-mode-select"
          >
            <option value="deterministic_workspace_check">本地确定性工作区核查（全密级）</option>
            <option value="local_readonly_loop">私有化本地模型只读循环（零出网）</option>
            <option value="local_patch_proposal">沙箱化可验证代码补丁提案（R3 零修改原仓）</option>
            <option value="external_cli_receipt" disabled={dataLevel !== 'L1' || dispatchKind === 'batch'}>
              外部跨家族 CLI 回执接入（仅单 AC · L1 允许）
            </option>
          </select>
        </label>

        {mode !== 'external_cli_receipt' && (
          <label className="admin-field">
            <span>白名单只读工作区（{usesLocalModel ? '必填' : '可选'}）</span>
            <select value={workspace} onChange={(e) => setWorkspace(e.target.value)} required={usesLocalModel} aria-label="选择 AC 执行只读工作区">
              <option value="">{usesLocalModel ? '请选择白名单只读工作区…' : '（不挂载外部目录，仅按台账核查）'}</option>
              {allowedWorkspaces.map((ws) => (
                <option key={ws.workspace_id} value={ws.workspace_id}>{ws.label}</option>
              ))}
              <option value="__custom_relative__">自定义当前项目内相对子目录…</option>
            </select>
          </label>
        )}

        {mode !== 'external_cli_receipt' && workspace === '__custom_relative__' && (
          <label className="admin-field admin-field--full">
            <span>项目内安全相对子目录 *</span>
            <input value={customSubdir} onChange={(e) => setCustomSubdir(e.target.value)} placeholder="例如 repo 或 src（仅允许项目内相对路径）" required />
          </label>
        )}
      </div>

      <label className="inline-check admin-field--full">
        <input type="checkbox" checked={autoAiReview} onChange={(e) => setAutoAiReview(e.target.checked)} data-testid="ac-worker-auto-ai-review-toggle" />
        <span>执行完成后自动触发跨模型家族只读 AI 实审（生成 review-artifact.md + SHA-256 绑定事件账，仍须人类独立复核拍板）</span>
      </label>

      <details
        open={mode === 'local_patch_proposal' || mode === 'external_cli_receipt'}
        className="admin-field--full advanced-disclosure"
        data-testid="ac-worker-advanced"
      >
        <summary className="summary-toggle">高级执行选项（多语言 Docker TDRL 自修 / 只读 MCP / 实时 Token 流）</summary>
        <div className="form-grid-2 mt-xs">

          {usesLocalModel && (
            <div className="admin-field admin-field--full">
              <label className="inline-check">
                <input type="checkbox" checked={enableMcpTools} onChange={(e) => setEnableMcpTools(e.target.checked)} data-testid="ac-worker-mcp-tools-toggle" />
                <span>启用受控只读 MCP 工具（SQLite/CSV/Git/Docling/Rust WASM 沙箱，策略收口防越权）</span>
              </label>
              <label className="inline-check mt-xs">
                <input type="checkbox" checked={streamTokens} onChange={(e) => setStreamTokens(e.target.checked)} data-testid="ac-worker-stream-tokens-toggle" />
                <span>开启实时 Token SSE 流（仅内存有界环形推送，零 DB 写放大）</span>
              </label>

              {mode === 'local_patch_proposal' && (
                <div className="mt-xs" data-testid="ac-worker-patch-docker-box">
                  <div className="form-grid-2">
                    <label className="admin-field">
                      <span>TDRL 有界测试自修轮数（0–2）</span>
                      <select value={maxRepairRounds} onChange={(e) => setMaxRepairRounds(Math.max(0, Math.min(2, Number(e.target.value) || 0)))} data-testid="ac-worker-tdrl-rounds">
                        <option value={2}>最多 2 轮自修（推荐 · 共 3 次尝试）</option>
                        <option value={1}>最多 1 轮自修（共 2 次尝试）</option>
                        <option value={0}>0 轮（仅 1-Shot 单次生成）</option>
                      </select>
                    </label>
                    <div className="note" style={{ alignSelf: 'end', marginBottom: 4 }}>
                      已自动开启 <b>Rust Repo-Map 稳定前缀</b> 与 <b>反作弊测试文件禁改锁</b>（原仓 0 字节写入）。
                    </div>
                  </div>
                  <label className="inline-check mt-xs">
                    <input type="checkbox" checked={runDockerTests} onChange={(e) => setRunDockerTests(e.target.checked)} data-testid="ac-worker-docker-verify-toggle" />
                    <span>启用 Tier-1 离线隔离 Docker 多语言单测（--network=none --read-only）</span>
                  </label>
                  {runDockerTests && (
                    <div className="form-grid-2 mt-xs">
                      <label className="admin-field">
                        <span>多语言隔离测试运行器（6 种）</span>
                        <select value={dockerRunner} onChange={(e) => setDockerRunner(e.target.value as DockerRunnerKind)} data-testid="ac-worker-docker-runner-select">
                          {DOCKER_RUNNER_OPTIONS.map((opt) => (
                            <option key={opt.value} value={opt.value}>{opt.label}</option>
                          ))}
                        </select>
                      </label>
                      <label className="admin-field">
                        <span>指定安全相对测试路径（可选，空格/逗号分隔）</span>
                        <input value={dockerTargetsText} onChange={(e) => setDockerTargetsText(e.target.value)} placeholder="留空则按所选语言框架自动发现测试" />
                      </label>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {mode === 'external_cli_receipt' && (
            <label className="admin-field admin-field--full">
              <span>L1 外部跨家族回执 JSON（含 summary / artifact_ref / artifact_sha256）*</span>
              <textarea rows={3} value={receiptJson} onChange={(e) => setReceiptJson(e.target.value)} placeholder='{"summary":"...","artifact_ref":"reports/ac1.md","artifact_sha256":"<64位十六进制>","facts_cited":["..."]}' required />
            </label>
          )}
        </div>
      </details>

      <div className="admin-row__actions admin-field--full">
        <button className="admin-btn" type="button" disabled={busy} onClick={onPreviewContext}>预览四层上下文包</button>
        <button
          className="admin-btn admin-btn--primary"
          type="submit"
          disabled={
            busy ||
            (dispatchKind === 'single' && jobIsActive) ||
            (dispatchKind === 'batch' && batchAcIds.length === 0)
          }
          data-testid="ac-worker-dispatch-btn"
        >
          {dispatchKind === 'batch'
            ? busy ? 'DAG 扇出中…' : `DAG 批量派发（${batchAcIds.length} 条 AC）`
            : jobIsActive ? `正在执行（${stepIndex}/${stepTotal} 步）…` : busy ? '投递中…' : '异步派发 AI 员工'}
        </button>
      </div>

      {batchResult && (
        <div className="ops-card admin-field--full mt-xs" data-testid="ac-batch-result-card">
          <strong>DAG 批次 {batchResult.batch_id}（共 {batchResult.count} 条 AC · {batchResult.layers.length} 层）</strong>
          <div className="ops-chips mt-xs">
            {batchResult.layers.map((layer, idx) => (
              <span key={idx} className="pill">L{idx}: {layer.join(' + ')}</span>
            ))}
          </div>
          <div className="ops-chips mt-xs">
            {batchResult.jobs.map((j) => (
              <button key={j.run_id} type="button" className="ghost-btn" onClick={() => onWatchJob(j)}>
                观测 {j.ac_id} ({j.run_id.slice(-6)})
              </button>
            ))}
          </div>
        </div>
      )}

      {previewPrompt && (
        <details open className="admin-field--full mt-xs">
          <summary className="summary-toggle">
            上下文约束包预览（上下文指纹 <code title={previewSha}>{previewSha.slice(0, 16)}…</code>）
          </summary>
          <pre className="code-preview">{previewPrompt}</pre>
        </details>
      )}
    </form>
  )
}
