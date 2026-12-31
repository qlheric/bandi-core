import { useEffect, useState } from 'react'
import { dispatchAcPatchImport } from '../api'
import type { AcceptanceCriterion, AllowedWorkspaceOption, DockerRunnerKind } from '../types'
import { errorText } from './shared'

function pickInitialWorkspace(allowedWorkspaces: AllowedWorkspaceOption[]): string {
  const ext = allowedWorkspaces.find((w) => (w.workspace_id || '').trim() && w.workspace_id.trim() !== '.')
  if (ext) return ext.workspace_id.trim()
  return (allowedWorkspaces[0]?.workspace_id || '.').trim()
}

/**
 * v4.4 按需懒加载「导入外部补丁入沙箱」面板（零首包增重）：
 * 将外部强 Agent 产出的 JSON 或 SEARCH/REPLACE 补丁送入班底隔离沙箱走 Tier-0 / 可选 Tier-1 验真，
 * 原工作区零修改，完成后由独立四眼复核人签认并导出离线交接包。
 */
export default function PatchImportModal({
  engagementId,
  acOptions,
  defaultAcId,
  allowedWorkspaces,
  onImported,
  onClose,
  onNotify,
}: {
  engagementId: string
  acOptions: AcceptanceCriterion[]
  defaultAcId: string
  allowedWorkspaces: AllowedWorkspaceOption[]
  onImported?: (runId: string) => void
  onClose: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const [acId, setAcId] = useState(defaultAcId || acOptions[0]?.ac_id || '')
  const [workspace, setWorkspace] = useState(() => pickInitialWorkspace(allowedWorkspaces))
  const [rawPatchText, setRawPatchText] = useState('')
  const [instruction, setInstruction] = useState('')
  const [runDocker, setRunDocker] = useState(false)
  const [dockerRunner, setDockerRunner] = useState<DockerRunnerKind>('pytest')
  const [targetsRaw, setTargetsRaw] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    const validIds = new Set(acOptions.map((a) => a.ac_id))
    if (!acId || !validIds.has(acId)) {
      setAcId(defaultAcId || acOptions[0]?.ac_id || '')
    }
  }, [acId, defaultAcId, acOptions])

  useEffect(() => {
    const validWs = new Set(allowedWorkspaces.map((w) => w.workspace_id.trim()).filter(Boolean))
    if (allowedWorkspaces.length > 0 && (!workspace || workspace === '.' || !validWs.has(workspace))) {
      setWorkspace(pickInitialWorkspace(allowedWorkspaces))
    }
  }, [allowedWorkspaces, workspace])

  const onSubmit = async () => {
    if (!acId) return setErr('请选择目标验收标准（AC）')
    if (!rawPatchText.trim()) return setErr('请粘贴 JSON 数组或 FILE/SEARCH/REPLACE 格式补丁内容')
    setBusy(true)
    setErr('')
    try {
      const targets = targetsRaw
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean)
      const res = await dispatchAcPatchImport(engagementId, {
        ac_id: acId,
        workspace: workspace || '.',
        raw_patch_text: rawPatchText,
        instruction: instruction.trim() || undefined,
        run_docker_tests: runDocker,
        docker_runner: runDocker ? dockerRunner : undefined,
        docker_test_targets: runDocker && targets.length ? targets : undefined,
      })
      const rid = res.ac_run.run_id
      onImported?.(rid)
      if (res.ac_run.status !== 'completed') {
        const failMsg = `外部补丁 ${rid} 沙箱验真未通过（status=${res.ac_run.status}），请核对失败诊断或修订后重新提交`
        setErr(failMsg)
        onNotify?.('error', failMsg)
        return
      }
      onNotify?.('ok', `已将外部补丁导入隔离沙箱验真通过：${rid}`)
      onClose()
    } catch (cause: unknown) {
      const msg = errorText(cause)
      setErr(msg)
      onNotify?.('error', msg)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="ops-card mt-sm" data-testid="patch-import-modal">
      <div className="row-between">
        <div>
          <strong>导入外部强 Agent 补丁入隔离沙箱（v4.4）</strong>
          <div className="note">
            支持 JSON 数组或 <code>FILE: ... SEARCH/REPLACE</code> 块；仅在隔离影子树验真，绝不直接改写原工作区。
          </div>
        </div>
        <button type="button" className="ghost-btn" onClick={onClose} disabled={busy}>
          收起
        </button>
      </div>

      {err && <p className="inline-err mt-xs" role="alert">{err}</p>}

      <div className="form-grid mt-xs">
        <label>
          <span>目标 AC</span>
          <select value={acId} onChange={(e) => setAcId(e.target.value)} disabled={busy} data-testid="patch-import-ac">
            {acOptions.map((a) => (
              <option key={a.ac_id} value={a.ac_id}>
                {a.ac_id} · {a.statement.slice(0, 36)}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>允许只读工作区</span>
          <select
            value={workspace}
            onChange={(e) => setWorkspace(e.target.value)}
            disabled={busy}
            data-testid="patch-import-workspace"
          >
            {allowedWorkspaces.map((ws) => (
              <option key={ws.workspace_id} value={ws.workspace_id}>
                {ws.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      <label className="mt-xs" style={{ display: 'block' }}>
        <span>补丁正文（JSON 或 SEARCH/REPLACE 块）</span>
        <textarea
          rows={6}
          value={rawPatchText}
          onChange={(e) => setRawPatchText(e.target.value)}
          disabled={busy}
          placeholder={'FILE: path/to/file.py\n<<<<<<< SEARCH\nold_line\n=======\nnew_line\n>>>>>>> REPLACE'}
          data-testid="patch-import-textarea"
          style={{ width: '100%', fontFamily: 'monospace' }}
        />
      </label>

      <label className="mt-xs" style={{ display: 'block' }}>
        <span>补充说明（可选）</span>
        <input
          type="text"
          value={instruction}
          onChange={(e) => setInstruction(e.target.value)}
          disabled={busy}
          placeholder="例如：由 Claude Code / Codex 生成的 B2 回归修复补丁"
          style={{ width: '100%' }}
        />
      </label>

      <div className="ops-actions mt-xs">
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <input
            type="checkbox"
            checked={runDocker}
            onChange={(e) => setRunDocker(e.target.checked)}
            disabled={busy}
          />
          <span>同时执行 Tier-1 断网 Docker 隔离测试</span>
        </label>
        {runDocker && (
          <select value={dockerRunner} onChange={(e) => setDockerRunner(e.target.value as DockerRunnerKind)} disabled={busy}>
            <option value="pytest">pytest</option>
            <option value="unittest">unittest</option>
            <option value="npm_test">npm_test</option>
            <option value="go_test">go_test</option>
          </select>
        )}
      </div>

      {runDocker && (
        <label className="mt-xs" style={{ display: 'block' }}>
          <span>测试目标路径（每行一条，可选）</span>
          <textarea
            rows={2}
            value={targetsRaw}
            onChange={(e) => setTargetsRaw(e.target.value)}
            disabled={busy}
            placeholder="tests/test_target.py"
            style={{ width: '100%', fontFamily: 'monospace' }}
          />
        </label>
      )}

      <div className="ops-actions mt-xs">
        <button
          type="button"
          className="admin-btn admin-btn--primary"
          disabled={busy || !rawPatchText.trim()}
          onClick={() => void onSubmit()}
          data-testid="patch-import-submit-btn"
        >
          {busy ? '沙箱验真中…' : '导入沙箱并运行验真'}
        </button>
      </div>
    </section>
  )
}
