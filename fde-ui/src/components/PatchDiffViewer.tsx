import { useEffect, useState } from 'react'
import { downloadPatchHandoffPackZip, getAcRunPatch } from '../api'
import type { AcPatchDetail, PatchHandoffDownloadResult } from '../types'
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
  onClose,
  onNotify,
}: {
  engagementId: string
  runId: string
  sodApproved?: boolean
  onClose: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const [patch, setPatch] = useState<AcPatchDetail | null>(null)
  const [busy, setBusy] = useState(true)
  const [exporting, setExporting] = useState(false)
  const [handoffResult, setHandoffResult] = useState<PatchHandoffDownloadResult | null>(null)
  const [err, setErr] = useState('')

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
        <p className="admin-ok mt-xs" data-testid="patch-handoff-result">
          已下载 <code>{handoffResult.filename}</code>（{handoffResult.bytes} B · ZIP SHA{' '}
          <code>{handoffResult.zip_sha256.slice(0, 14)}…</code>）· 断网独立验真：
          <code>bandi-edge verify-patch-pack {handoffResult.filename}</code>
        </p>
      )}

      {patch && (
        <div className="mt-xs">
          <div className="ops-chips">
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
