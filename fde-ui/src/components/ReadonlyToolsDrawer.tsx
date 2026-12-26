import { useEffect, useId, useState } from 'react'
import type React from 'react'
import { getReadonlyToolsCatalog, getSystemHaStatus, listAllowedWorkspaces, runReadonlyTool } from '../api'
import { errorText } from './shared'
import { SlideOverSheet } from './SlideOverSheet'
import { CopyShaChip } from './TelemetryCharts'
import type {
  AllowedWorkspaceOption,
  HaSystemStatus,
  ReadonlyToolRunResponse,
  ReadonlyToolsCatalogResponse,
} from '../types'

export function ReadonlyToolsDrawer({
  open,
  engagementId,
  onClose,
  onNotify,
}: {
  open: boolean
  engagementId: string
  onClose: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const idPrefix = useId()
  const [catalog, setCatalog] = useState<ReadonlyToolsCatalogResponse | null>(null)
  const [workspaces, setWorkspaces] = useState<AllowedWorkspaceOption[]>([])
  const [selectedTool, setSelectedTool] = useState('edge_pii_csv_scan')
  const [workspaceDir, setWorkspaceDir] = useState('.')
  const [relPath, setRelPath] = useState('.')
  const [scanMode, setScanMode] = useState('auto')
  const [sqlAction, setSqlAction] = useState('schema')
  const [sqlQuery, setSqlQuery] = useState('SELECT name FROM sqlite_master LIMIT 10')
  const [gitAction, setGitAction] = useState('status')
  const [wasmFunc, setWasmFunc] = useState('add')
  const [wasmArgs, setWasmArgs] = useState('19,23')
  const [wasmFuel, setWasmFuel] = useState('200000')
  const [haStatus, setHaStatus] = useState<HaSystemStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [runRes, setRunRes] = useState<ReadonlyToolRunResponse | null>(null)

  useEffect(() => {
    if (!open || !engagementId) return
    setErr('')
    getReadonlyToolsCatalog(engagementId)
      .then((res) => {
        setCatalog(res)
        if (res.tools.length > 0 && !res.tools.some((t) => t.tool_id === selectedTool)) {
          setSelectedTool(res.tools[0].tool_id)
        }
      })
      .catch((cause: unknown) => setErr(errorText(cause)))

    listAllowedWorkspaces(engagementId)
      .then((res) => setWorkspaces(res.workspaces))
      .catch(() => {
        /* 回退默认受管目录 '.' */
      })

    getSystemHaStatus()
      .then((res) => setHaStatus(res))
      .catch(() => {
        /* HA 状态仅辅助展示，不影响只读工具运行 */
      })
  }, [open, engagementId])

  const activeTool = catalog?.tools.find((t) => t.tool_id === selectedTool) ?? null

  const onRun = async (ev: React.FormEvent) => {
    ev.preventDefault()
    if (busy) return
    setBusy(true)
    setErr('')
    setRunRes(null)
    let args: Record<string, unknown> = {}
    if (selectedTool === 'edge_pii_csv_scan') {
      args = { mode: scanMode, rel_path: relPath.trim() || '.' }
    } else if (selectedTool === 'readonly_sqlite_inspect') {
      args = {
        rel_path: relPath.trim(),
        action: sqlAction,
        sql: sqlAction === 'query' ? sqlQuery.trim() : '',
        max_rows: 100,
      }
    } else if (selectedTool === 'readonly_git_inspect') {
      args = { action: gitAction, limit: 10 }
    } else if (selectedTool === 'readonly_docling_parse') {
      args = { rel_path: relPath.trim() }
    } else if (selectedTool === 'wasm_sandbox_exec') {
      const parsedArgs = wasmArgs
        .split(',')
        .map((s) => s.trim())
        .filter((s) => s.length > 0)
        .map((s) => Number.parseInt(s, 10))
        .filter((n) => Number.isFinite(n))
      args = {
        rel_path: relPath.trim(),
        func: wasmFunc.trim(),
        int_args: parsedArgs,
        fuel_limit: Number.parseInt(wasmFuel, 10) || 200000,
      }
    }
    try {
      const res = await runReadonlyTool(engagementId, {
        tool_id: selectedTool,
        workspace_dir: workspaceDir || '.',
        args,
      })
      setRunRes(res)
      onNotify?.('ok', `只读工具 ${selectedTool} 执行完成（verdict=${res.verdict}）`)
    } catch (cause: unknown) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  return (
    <SlideOverSheet
      open={open}
      busy={busy}
      width="lg"
      kicker="策略收口只读 MCP 工具宿主 · v2.5.0"
      title="隔离只读工具沙箱"
      subtitle="零写库/零写仓权限；全部结果自动脱敏 PII 并生成 ToolReceipt v1.0 SHA-256 指纹。"
      testId="readonly-tools-drawer"
      onClose={onClose}
    >
      {catalog && (
        <div className="admin-row__actions" style={{ flexWrap: 'wrap', marginBottom: '12px' }}>
          <span className="pill">
            密级策略：<b>{catalog.data_level}</b>
          </span>
          <span className="pill">
            边缘加速：
            <b>
              {catalog.edge_engine.engine === 'rust_bandi_edge'
                ? `Rust bandi-edge v${catalog.edge_engine.version}`
                : 'Python 标准库回退'}
            </b>
          </span>
          <span className="pill">
            文档引擎：<b>{catalog.docling_bridge.sidecar_configured ? 'Docling MIT' : '标准库离线回退'}</b>
          </span>
          {haStatus && (
            <>
              <span className="pill">
                存储架构：
                <b>
                  {haStatus.storage.active_backend === 'postgres'
                    ? 'PostgreSQL Active-Active 多活'
                    : 'File-First 单写 + Portal 无状态 HA'}
                </b>
              </span>
              <span className="pill">
                WASM 沙箱：
                <b>{haStatus.wasm_sandbox.available ? 'Rust 零导入燃料计量就绪' : '未编译二进制'}</b>
              </span>
            </>
          )}
        </div>
      )}

      <form className="admin-form" onSubmit={onRun} data-testid="readonly-tools-form">
        <div className="admin-grid">
          <label htmlFor={`${idPrefix}-tool`}>
            选择只读工具
            <select
              id={`${idPrefix}-tool`}
              value={selectedTool}
              onChange={(e) => setSelectedTool(e.target.value)}
              data-testid="readonly-tool-select"
            >
              {(catalog?.tools ?? []).map((t) => (
                <option key={t.tool_id} value={t.tool_id} disabled={!t.enabled}>
                  {t.title} ({t.tool_id}){!t.enabled ? ' [策略禁行]' : ''}
                </option>
              ))}
            </select>
          </label>

          <label htmlFor={`${idPrefix}-ws`}>
            白名单只读工作区
            <select
              id={`${idPrefix}-ws`}
              value={workspaceDir}
              onChange={(e) => setWorkspaceDir(e.target.value)}
            >
              {workspaces.length === 0 ? (
                <option value=".">当前项目受管目录（.）</option>
              ) : (
                workspaces.map((ws) => (
                  <option key={ws.workspace_id} value={ws.workspace_id}>
                    {ws.label}
                  </option>
                ))
              )}
            </select>
          </label>
        </div>

        {activeTool && <p className="note">{activeTool.description}</p>}

        {(selectedTool === 'edge_pii_csv_scan' ||
          selectedTool === 'readonly_sqlite_inspect' ||
          selectedTool === 'readonly_docling_parse' ||
          selectedTool === 'wasm_sandbox_exec') && (
          <label htmlFor={`${idPrefix}-rel`}>
            工作区内相对路径（严禁绝对路径或 ..）
            <input
              id={`${idPrefix}-rel`}
              value={relPath}
              onChange={(e) => setRelPath(e.target.value)}
              placeholder={
                selectedTool === 'readonly_sqlite_inspect'
                  ? '例如：sample.db'
                  : selectedTool === 'readonly_docling_parse'
                    ? '例如：spec.docx'
                    : selectedTool === 'wasm_sandbox_exec'
                      ? '例如：rule.wasm'
                      : '默认 .（扫描整个工作区）或 data.csv'
              }
              required={selectedTool !== 'edge_pii_csv_scan'}
            />
          </label>
        )}

        {selectedTool === 'wasm_sandbox_exec' && (
          <div className="admin-grid">
            <label htmlFor={`${idPrefix}-wasm-fn`}>
              导出函数名
              <input
                id={`${idPrefix}-wasm-fn`}
                value={wasmFunc}
                onChange={(e) => setWasmFunc(e.target.value)}
                required
              />
            </label>
            <label htmlFor={`${idPrefix}-wasm-args`}>
              整数参数（逗号分隔）
              <input
                id={`${idPrefix}-wasm-args`}
                value={wasmArgs}
                onChange={(e) => setWasmArgs(e.target.value)}
                placeholder="19,23"
              />
            </label>
            <label htmlFor={`${idPrefix}-wasm-fuel`}>
              指令燃料上限（防死循环）
              <input
                id={`${idPrefix}-wasm-fuel`}
                type="number"
                min={1}
                max={2000000}
                value={wasmFuel}
                onChange={(e) => setWasmFuel(e.target.value)}
              />
            </label>
          </div>
        )}

        {selectedTool === 'edge_pii_csv_scan' && (
          <label htmlFor={`${idPrefix}-scan-mode`}>
            扫描模式
            <select id={`${idPrefix}-scan-mode`} value={scanMode} onChange={(e) => setScanMode(e.target.value)}>
              <option value="auto">自动识别（.csv 走表格预检，其余走 PII 扫描）</option>
              <option value="pii">PII / 密钥 / 绝对路径扫描</option>
              <option value="csv">CSV 结构 / 空值 / 去重 / PII 预检</option>
            </select>
          </label>
        )}

        {selectedTool === 'readonly_sqlite_inspect' && (
          <>
            <label htmlFor={`${idPrefix}-sql-act`}>
              检查动作
              <select id={`${idPrefix}-sql-act`} value={sqlAction} onChange={(e) => setSqlAction(e.target.value)}>
                <option value="schema">表结构与行数统计（schema）</option>
                <option value="query">受控只读查询（仅允许 SELECT / WITH / EXPLAIN）</option>
              </select>
            </label>
            {sqlAction === 'query' && (
              <label htmlFor={`${idPrefix}-sql-q`}>
                只读 SQL（写操作与 DDL 将被 fail-closed 拦截）
                <textarea
                  id={`${idPrefix}-sql-q`}
                  rows={3}
                  value={sqlQuery}
                  onChange={(e) => setSqlQuery(e.target.value)}
                  required
                />
              </label>
            )}
          </>
        )}

        {selectedTool === 'readonly_git_inspect' && (
          <label htmlFor={`${idPrefix}-git-act`}>
            Git 只读子命令
            <select id={`${idPrefix}-git-act`} value={gitAction} onChange={(e) => setGitAction(e.target.value)}>
              <option value="status">工作区状态（git status --short --branch）</option>
              <option value="log">最近 10 条提交（git log --oneline）</option>
              <option value="diff_stat">变更统计（git diff --stat）</option>
            </select>
          </label>
        )}

        {err && (
          <p className="admin-error" role="alert">
            {err}
          </p>
        )}

        <div className="admin-row__actions">
          <button
            className="admin-btn admin-btn--primary"
            type="submit"
            disabled={busy || !activeTool?.enabled}
            data-testid="readonly-tool-run-btn"
          >
            {busy ? '只读执行中…' : '执行只读工具并生成回执'}
          </button>
          <button className="admin-btn" type="button" onClick={onClose}>
            关闭
          </button>
        </div>
      </form>

      {runRes && (
        <div className="mt-md" aria-live="polite" data-testid="readonly-tool-result">
          <div className="admin-row__actions" style={{ flexWrap: 'wrap', marginBottom: '8px' }}>
            <span className={`pill ${runRes.verdict.toLowerCase() === 'pass' ? 'pill--ok' : 'pill--warn'}`}>
              裁决：{runRes.verdict}
            </span>
            <CopyShaChip sha={runRes.tool_receipt_preview.command_digest} label="Cmd Digest" />
            <CopyShaChip sha={runRes.tool_receipt_preview.artifact_sha256} label="Artifact SHA" />
          </div>
          <pre
            style={{
              maxHeight: '260px',
              overflow: 'auto',
              padding: '10px',
              borderRadius: '6px',
              background: 'var(--bg-subtle, rgba(128,128,128,0.08))',
              fontSize: '12px',
            }}
          >
            {JSON.stringify(runRes.result, null, 2)}
          </pre>
        </div>
      )}
    </SlideOverSheet>
  )
}
