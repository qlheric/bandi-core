import { useCallback, useEffect, useMemo, useState } from 'react'
import type React from 'react'
import { fetchAuthedResponse } from '../api/core'
import {
  cancelHarnessSession,
  fetchHarnessEngines,
  fetchHarnessSense,
  followupHarnessSession,
  forkHarnessCheckpoint,
  getHarnessSession,
  harnessPatchPackPath,
  listHarnessSessions,
  promoteHarnessSession,
  resolveHarnessPermission,
  runHarnessBlindReview,
  startHarnessSession,
  type HarnessBlindReviewRecord,
  type HarnessEngineOption,
  type HarnessEventItem,
  type HarnessSenseResponse,
  type HarnessSessionHeader,
} from '../api/harness'
import { clearActiveHarnessJob, setActiveHarnessJob } from '../state/harnessJobStore'
import type { EngagementDetail } from '../types'
import { errorText } from './shared'

const READONLY_TOOLS = new Set(['read_file', 'search_workspace', 'bandi_sense'])

const PHASE_ZH: Record<string, string> = {
  ready: '就绪',
  running: '沙箱执行中',
  cancelling: '正在申请取消',
  awaiting_permission: '待权限审批',
  awaiting_review: '待独立四眼复核',
  promoted: '已晋升入账',
  stopped: '已熔断停机',
  cancelled: '已中止',
  failed: '执行失败',
}

type TimelineBlock =
  | { kind: 'readonly_group'; key: string; items: HarnessEventItem[] }
  | { kind: 'single'; key: string; item: HarnessEventItem }

function groupTimelineEvents(events: HarnessEventItem[]): TimelineBlock[] {
  const blocks: TimelineBlock[] = []
  let readBuf: HarnessEventItem[] = []
  const flushRead = () => {
    if (!readBuf.length) return
    blocks.push({ kind: 'readonly_group', key: `rg-${readBuf[0].seq}-${readBuf[readBuf.length - 1].seq}`, items: readBuf })
    readBuf = []
  }

  for (const ev of events) {
    const toolName = String(ev.data?.tool || '')
    const isReadOnlyEvent =
      (ev.kind === 'tool_call' || ev.kind === 'tool_result') &&
      READONLY_TOOLS.has(toolName) &&
      ev.data?.error == null &&
      (typeof ev.data?.result !== 'object' || (ev.data?.result as Record<string, unknown> | null)?.ok !== false)
    if (isReadOnlyEvent) {
      readBuf.push(ev)
      continue
    }
    flushRead()
    blocks.push({ kind: 'single', key: `ev-${ev.seq}`, item: ev })
  }
  flushRead()
  return blocks
}

export function HarnessStudioPanel({
  detail,
  initialAcId = '',
  initialGoal = '',
  onChanged,
  onNotify,
}: {
  detail: EngagementDetail
  initialAcId?: string
  initialGoal?: string
  onChanged?: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const eid = detail.engagement.engagement_id
  const acList = detail.acceptance ?? []
  const [acId, setAcId] = useState(initialAcId || acList[0]?.ac_id || '')
  const [goal, setGoal] = useState(initialGoal || '')
  const [workspaceRef, setWorkspaceRef] = useState('.')
  const [senseInfo, setSenseInfo] = useState<HarnessSenseResponse | null>(null)
  const [senseErr, setSenseErr] = useState('')
  const [engines, setEngines] = useState<HarnessEngineOption[]>([])
  const [selectedEngine, setSelectedEngine] = useState('builtin')
  const [reviewerEngine, setReviewerEngine] = useState('')

  // 高级设置默认折叠（少就是快）
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [providerKind, setProviderKind] = useState<'openai_compat' | 'anthropic'>('openai_compat')
  const [baseUrl, setBaseUrl] = useState('http://127.0.0.1:11434/v1')
  const [model, setModel] = useState('qwen2.5-coder:14b')
  const [apiKeyEnv, setApiKeyEnv] = useState('')
  const [track, setTrack] = useState<'code_patch' | 'noncode_eval'>('code_patch')
  const [noncodeSuiteRel, setNoncodeSuiteRel] = useState('')
  const [runDocker, setRunDocker] = useState(false)
  const [useAcp, setUseAcp] = useState(false)
  const [acpActive, setAcpActive] = useState(false)
  const [followupGoal, setFollowupGoal] = useState('')
  const [promoteComment, setPromoteComment] = useState('')

  const [sessions, setSessions] = useState<HarnessSessionHeader[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [activeSession, setActiveSession] = useState<HarnessSessionHeader | null>(null)
  const [events, setEvents] = useState<HarnessEventItem[]>([])
  const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({})
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [cancelNotice, setCancelNotice] = useState('')
  const [pepNote, setPepNote] = useState('')

  useEffect(() => {
    if (initialAcId) setAcId(initialAcId)
  }, [initialAcId])

  useEffect(() => {
    if (initialGoal) setGoal(initialGoal)
  }, [initialGoal])

  const selectedAc = useMemo(() => acList.find((a) => a.ac_id === acId) ?? null, [acList, acId])

  const refreshSessions = useCallback(
    async (pickId?: string) => {
      try {
        const res = await listHarnessSessions(eid)
        setSessions(res.sessions)
        const targetId = pickId || selectedId || res.sessions[0]?.session_id || ''
        if (targetId) {
          setSelectedId(targetId)
          const loaded = await getHarnessSession(eid, targetId)
          setActiveSession(loaded.session)
          setEvents(loaded.events)
          setAcpActive(Boolean(loaded.acp_active))
          if (['running', 'cancelling', 'awaiting_permission', 'awaiting_review'].includes(loaded.session.phase)) {
            setActiveHarnessJob({
              engagementId: eid,
              sessionId: loaded.session.session_id,
              acId: loaded.session.ac_id,
              phase: loaded.session.phase,
              label: loaded.session.goal.slice(0, 32),
              cancelRequested: loaded.session.cancel_requested,
            })
          } else {
            clearActiveHarnessJob(loaded.session.session_id)
          }
        } else {
          setActiveSession(null)
          setEvents([])
        }
      } catch (cause) {
        setErr(errorText(cause))
      }
    },
    [eid, selectedId],
  )

  const runSense = useCallback(
    async (ws = workspaceRef) => {
      setSenseErr('')
      try {
        const res = await fetchHarnessSense(eid, ws)
        setSenseInfo(res)
        if (res.sense.suggested_track) {
          setTrack(res.sense.suggested_track)
        }
      } catch (cause) {
        setSenseErr(errorText(cause))
      }
    },
    [eid, workspaceRef],
  )

  useEffect(() => {
    void refreshSessions()
    void runSense(workspaceRef)
    void fetchHarnessEngines(eid)
      .then((res) => setEngines(res.engines || []))
      .catch(() => setEngines([]))
  }, [eid]) // eslint-disable-line react-hooks/exhaustive-deps

  // 仅在活跃 running/cancelling 时订阅 SSE 实时增量事件，进入终态立刻断开（静置零定时器零重渲染）
  const activePhase = activeSession?.phase || ''
  const activeSid = activeSession?.session_id || ''
  useEffect(() => {
    if (!activeSid || (activePhase !== 'running' && activePhase !== 'cancelling')) return
    let cancelled = false
    const ac = new AbortController()
    const streamUrl = `/api/fde/engagements/${encodeURIComponent(eid)}/harness/sessions/${encodeURIComponent(activeSid)}/stream?after_seq=${events.length}`
    void (async () => {
      try {
        const resp = await fetchAuthedResponse(streamUrl, { method: 'GET' }, 180_000)
        const reader = resp.body?.getReader()
        if (!reader) return
        const decoder = new TextDecoder()
        let buf = ''
        while (!cancelled) {
          const { done, value } = await reader.read()
          if (done) break
          buf += decoder.decode(value, { stream: true })
          const frames = buf.split('\n\n')
          buf = frames.pop() || ''
          for (const frame of frames) {
            const dataLine = frame.split('\n').find((l) => l.startsWith('data:'))
            if (!dataLine) continue
            const raw = dataLine.slice(5).trim()
            if (!raw) continue
            try {
              const obj = JSON.parse(raw) as Record<string, unknown>
              if (typeof obj.seq === 'number' && typeof obj.kind === 'string') {
                setEvents((prev) => (prev.some((e) => e.seq === obj.seq) ? prev : [...prev, obj as unknown as HarnessEventItem]))
              } else if (typeof obj.phase === 'string') {
                void refreshSessions(activeSid)
              }
            } catch {
              /* 忽略心跳与非 JSON 帧 */
            }
          }
        }
      } catch {
        /* 断线不静默吞状态，用户可随时点刷新 */
      } finally {
        if (!cancelled) void refreshSessions(activeSid)
      }
    })()
    return () => {
      cancelled = true
      ac.abort()
    }
  }, [eid, activeSid, activePhase]) // eslint-disable-line react-hooks/exhaustive-deps

  const onLaunch = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!acId.trim() || !goal.trim()) {
      setErr('请先选择目标验收标准并填写本轮交付目标。')
      return
    }
    setBusy(true)
    setErr('')
    setCancelNotice('')
    try {
      const res = await startHarnessSession(eid, {
        ac_id: acId.trim(),
        goal: goal.trim(),
        engine: selectedEngine,
        transport: selectedEngine === 'agy' && useAcp ? 'acp_stdio' : 'stream_cli',
        artifact_track: track,
        provider_kind: providerKind,
        base_url: selectedEngine === 'builtin' ? baseUrl.trim() : undefined,
        model: model.trim() || undefined,
        api_key_env: apiKeyEnv.trim() || undefined,
        workspace: workspaceRef.trim() || '.',
        noncode_suite_rel: noncodeSuiteRel.trim() || undefined,
        run_docker_tests: runDocker,
        run_sync: false,
      })
      if (res.session) {
        setActiveSession(res.session)
        setSelectedId(res.session.session_id)
        setEvents(res.events || [])
        setActiveHarnessJob({
          engagementId: eid,
          sessionId: res.session.session_id,
          acId: res.session.ac_id,
          phase: res.session.phase,
          label: res.session.goal.slice(0, 32),
          cancelRequested: false,
        })
        onNotify?.('ok', `已启动受控 Harness 会话 ${res.session.session_id}`)
        await refreshSessions(res.session.session_id)
      } else {
        onNotify?.('ok', `已在隔离沙箱派发轨道 2 引擎（${selectedEngine}），稍后自动汇聚结果`)
        await refreshSessions()
      }
    } catch (cause) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  const onCancel = async () => {
    if (!activeSession) return
    setBusy(true)
    setErr('')
    try {
      const res = await cancelHarnessSession(eid, activeSession.session_id)
      setActiveSession(res.session)
      setCancelNotice(res.status_text || '正在申请取消')
      setActiveHarnessJob({
        engagementId: eid,
        sessionId: res.session.session_id,
        acId: res.session.ac_id,
        phase: res.session.phase,
        label: res.session.goal.slice(0, 32),
        cancelRequested: true,
      })
      onNotify?.('info', res.status_text || '正在申请取消')
    } catch (cause) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  const onResolvePep = async (decision: 'approved' | 'denied') => {
    if (!activeSession?.pending_permission) return
    setBusy(true)
    setErr('')
    try {
      const res = await resolveHarnessPermission(eid, activeSession.session_id, {
        permission_id: activeSession.pending_permission.permission_id,
        decision,
        note: pepNote.trim(),
        base_url: decision === 'approved' ? baseUrl.trim() : undefined,
        api_key_env: apiKeyEnv.trim() || undefined,
      })
      setActiveSession(res.session)
      setEvents(res.events)
      setPepNote('')
      onNotify?.('ok', decision === 'approved' ? '已批准该条命令并继续沙箱执行' : '已拒绝该条命令并安全中止')
      onChanged?.()
      await refreshSessions(res.session.session_id)
    } catch (cause) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  const onForkAt = async (seq: number) => {
    if (!activeSession) return
    setBusy(true)
    setErr('')
    try {
      const res = await forkHarnessCheckpoint(eid, activeSession.session_id, {
        checkpoint_seq: seq,
        note: `从事件 #${seq} 派生探索分支`,
      })
      onNotify?.('ok', `已基于检查点 #${seq} 派生新会话 ${res.session.session_id}（原会话未改写）`)
      await refreshSessions(res.session.session_id)
    } catch (cause) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  const timelineBlocks = useMemo(() => groupTimelineEvents(events), [events])
  const ver = activeSession?.verification_summary ?? null
  const latestDiff = useMemo(() => {
    for (let i = events.length - 1; i >= 0; i -= 1) {
      const d = events[i]?.data?.unified_diff
      if (typeof d === 'string' && d.trim()) return d
    }
    return ''
  }, [events])

  const latestBlindReview = useMemo<HarnessBlindReviewRecord | null>(() => {
    for (let i = events.length - 1; i >= 0; i -= 1) {
      const br = events[i]?.data?.blind_review
      if (br && typeof br === 'object') return br as HarnessBlindReviewRecord
    }
    return null
  }, [events])

  const selectedEngineMeta = useMemo(
    () => engines.find((e) => e.engine_id === selectedEngine) || null,
    [engines, selectedEngine],
  )
  const availableReviewers = useMemo(() => {
    const pk = activeSession?.provider_kind || ''
    const builderEng = pk.startsWith('track2:') ? pk.slice(7) : ''
    const builderFam = engines.find((e) => e.engine_id === builderEng)?.model_family || ''
    return engines.filter((e) => e.track === 'track2' && e.available && (!builderFam || e.model_family !== builderFam))
  }, [engines, activeSession])

  const onRunBlindReview = async () => {
    if (!activeSession) return
    const targetRev = reviewerEngine || availableReviewers[0]?.engine_id || ''
    if (!targetRev) return
    setBusy(true)
    setErr('')
    try {
      const res = await runHarnessBlindReview(eid, activeSession.session_id, { reviewer_engine: targetRev })
      setActiveSession(res.session)
      setEvents(res.events)
      onNotify?.('ok', `跨家族盲审完成（${res.blind_review.reviewer_engine}）：${res.blind_review.verdict}`)
    } catch (cause) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  const onPromoteSession = async () => {
    if (!activeSession) return
    setBusy(true)
    setErr('')
    try {
      const res = await promoteHarnessSession(eid, activeSession.session_id, {
        comment: promoteComment.trim() || undefined,
      })
      setActiveSession(res.session)
      setEvents(res.events)
      setPromoteComment('')
      onNotify?.('ok', `已通过独立四眼晋升为正式证据：${res.promotion.evidence_id}`)
      onChanged?.()
      await refreshSessions(res.session.session_id)
    } catch (cause) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  const onDownloadPatchPack = async () => {
    if (!activeSession) return
    setBusy(true)
    setErr('')
    try {
      const resp = await fetchAuthedResponse(harnessPatchPackPath(eid, activeSession.session_id), { method: 'GET' })
      if (!resp.ok) {
        const body = await resp.text()
        throw new Error(body || `下载补丁交接包失败（HTTP ${resp.status}）`)
      }
      const blob = await resp.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `bandi-patch-handoff-${eid}-${activeSession.session_id}.zip`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      onNotify?.('ok', '已下载离线防篡改补丁交接包（可直接用于 bandi apply-pack --dry-run）')
    } catch (cause) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  const onFollowupAcp = async () => {
    if (!activeSession || !followupGoal.trim()) return
    setBusy(true)
    setErr('')
    try {
      const res = await followupHarnessSession(eid, activeSession.session_id, {
        goal: followupGoal.trim(),
        run_docker_tests: runDocker,
        run_sync: false,
      })
      setActiveSession(res.session)
      setFollowupGoal('')
      onNotify?.('ok', '已向同沙箱 agy ACP 热会话派发追问回合')
      await refreshSessions(activeSession.session_id)
    } catch (cause) {
      setErr(errorText(cause))
    } finally {
      setBusy(false)
    }
  }

  const detectedSuites = senseInfo?.sense.detected_noncode_suites ?? []

  return (
    <section className="panel harness-studio" data-testid="harness-studio-panel">
      <div className="harness-studio__head">
        <div>
          <span className="kicker">受控执行核 · 隔离沙箱 · 洁净影子树重验</span>
          <h2>班底 Harness 工作台</h2>
        </div>
        <div className="harness-studio__chips" data-testid="harness-sense-chips">
          <span className={`pill ${senseInfo?.sense.needs_scope_confirmation ? 'pill--warn' : 'pill--ok'}`}>
            {senseInfo?.sense.scope_chip || '正在探测工作区环境…'}
          </span>
          <span className="pill">轨道：{track === 'noncode_eval' ? '非代码评测' : '代码补丁'}</span>
          <span className="pill">工具原语：{senseInfo?.tool_primitives.length ?? 6} 个</span>
          <button type="button" className="ghost-btn" onClick={() => void refreshSessions()}>
            刷新会话
          </button>
        </div>
      </div>

      {senseErr && <p className="note">环境探测提示：{senseErr}</p>}
      {err && <p className="admin-error">{err}</p>}
      {cancelNotice && <p className="note" data-testid="harness-cancel-notice">{cancelNotice}</p>}

      <div className="harness-studio__grid">
        {/* 左栏：会话与检查点树 */}
        <aside className="harness-col harness-col--sessions" data-testid="harness-sessions-col">
          <div className="harness-col__title">会话与检查点（{sessions.length}）</div>
          {sessions.length === 0 ? (
            <p className="note">尚无受控执行会话。在中间输入交付目标即可在隔离沙箱内启动。</p>
          ) : (
            <ul className="harness-session-list">
              {sessions.map((s) => (
                <li key={s.session_id}>
                  <button
                    type="button"
                    className={`harness-session-item ${s.session_id === selectedId ? 'is-active' : ''}`}
                    onClick={() => void refreshSessions(s.session_id)}
                  >
                    <div className="harness-session-item__top">
                      <strong>{s.ac_id}</strong>
                      <span className="pill">{PHASE_ZH[s.phase] || s.phase}</span>
                    </div>
                    <p>{s.goal.slice(0, 64)}</p>
                    <small>
                      {s.step_count} 步 · {s.total_tokens} tok
                      {s.parent_session_id ? ` · 派生自 #${s.parent_checkpoint_seq}` : ''}
                    </small>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </aside>

        {/* 中栏：折叠工具轨迹 + PEP 审批卡 + 单框目标输入 */}
        <div className="harness-col harness-col--timeline" data-testid="harness-timeline-col">
          <div className="harness-col__title">
            执行轨迹
            {activeSession && (
              <span className="note">
                {' '}· {activeSession.session_id} · {activeSession.workspace_mode === 'sanitized_clone' ? '脱敏隔离副本' : '只读影子副本'}
              </span>
            )}
          </div>

          {activeSession?.pending_permission && (
            <div className="pep-card" data-testid="harness-pep-card">
              <div className="pep-card__head">待人类现时审批（不可绕过 PEP）</div>
              <p className="note">{activeSession.pending_permission.reason}</p>
              <pre className="pep-card__cmd">{activeSession.pending_permission.command}</pre>
              <input
                type="text"
                value={pepNote}
                onChange={(e) => setPepNote(e.target.value)}
                placeholder="审批备注（可选）"
                aria-label="权限审批备注"
              />
              <div className="admin-row__actions mt-xs">
                <button
                  type="button"
                  className="admin-btn admin-btn--primary"
                  disabled={busy}
                  onClick={() => void onResolvePep('approved')}
                  data-testid="harness-pep-approve-btn"
                >
                  批准仅执行本次
                </button>
                <button
                  type="button"
                  className="admin-btn"
                  disabled={busy}
                  onClick={() => void onResolvePep('denied')}
                  data-testid="harness-pep-deny-btn"
                >
                  拒绝并中止
                </button>
              </div>
            </div>
          )}

          <div className="harness-timeline">
            {timelineBlocks.length === 0 ? (
              <p className="note">选中会话或发起新任务后，此处将按序展示只读折叠胶囊、修改动作与检查点。</p>
            ) : (
              timelineBlocks.map((blk) => {
                if (blk.kind === 'readonly_group') {
                  const open = Boolean(expandedGroups[blk.key])
                  return (
                    <div key={blk.key} className="tool-capsule" data-testid="harness-readonly-capsule">
                      <button
                        type="button"
                        className="tool-capsule__toggle"
                        onClick={() => setExpandedGroups((prev) => ({ ...prev, [blk.key]: !open }))}
                      >
                        <span>已只读探索 {blk.items.length} 条记录（read / search / sense）</span>
                        <b>{open ? '收起' : '展开细节'}</b>
                      </button>
                      {open && (
                        <ul className="tool-capsule__list">
                          {blk.items.map((ev) => (
                            <li key={ev.seq}>
                              <code>#{ev.seq}</code> [{ev.kind}] {String(ev.data?.tool || '')}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  )
                }
                const ev = blk.item
                return (
                  <div key={blk.key} className={`harness-ev harness-ev--${ev.kind}`}>
                    <div className="harness-ev__head">
                      <span>
                        <code>#{ev.seq}</code> <b>{ev.kind}</b>
                      </span>
                      <button
                        type="button"
                        className="ghost-btn"
                        disabled={busy}
                        onClick={() => void onForkAt(ev.seq)}
                        title="不改写当前会话，从该事件检查点派生独立新分支"
                      >
                        基于此检查点派生新轮次
                      </button>
                    </div>
                    <pre className="harness-ev__body">{JSON.stringify(ev.data, null, 2).slice(0, 600)}</pre>
                  </div>
                )
              })
            )}
          </div>

          <form className="harness-composer" onSubmit={onLaunch} data-testid="harness-composer-form">
            <div className="harness-composer__row">
              <select
                className="harness-ac-select"
                value={acId}
                onChange={(e) => setAcId(e.target.value)}
                aria-label="目标验收标准"
                title={selectedAc ? `${selectedAc.ac_id} · ${selectedAc.statement}` : acId}
                data-testid="harness-ac-select"
              >
                {acList.length ? (
                  acList.map((a) => (
                    <option key={a.ac_id} value={a.ac_id} title={a.statement}>
                      {a.ac_id} · {a.statement.length > 24 ? `${a.statement.slice(0, 24)}…` : a.statement}
                    </option>
                  ))
                ) : (
                  <option value="AC-1">AC-1</option>
                )}
              </select>
              <select
                value={selectedEngine}
                onChange={(e) => setSelectedEngine(e.target.value)}
                aria-label="执行引擎选择"
                data-testid="harness-engine-select"
              >
                {engines.length ? (
                  engines.map((eng) => (
                    <option key={eng.engine_id} value={eng.engine_id} disabled={!eng.available}>
                      {eng.display_name}{eng.available ? '' : '（当前不可用）'}
                    </option>
                  ))
                ) : (
                  <option value="builtin">内置主权核（轨道 1 · 零依赖）</option>
                )}
              </select>
              {selectedEngine === 'agy' && (
                <label className="note" style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  <input
                    type="checkbox"
                    checked={useAcp}
                    onChange={(e) => setUseAcp(e.target.checked)}
                    data-testid="harness-acp-toggle"
                  />
                  ACP 交互多轮
                </label>
              )}
              <button
                type="button"
                className="ghost-btn"
                onClick={() => setShowAdvanced((v) => !v)}
                data-testid="harness-advanced-toggle"
              >
                {showAdvanced ? '收起高级参数' : '高级参数'}
              </button>
            </div>
            {selectedAc && (
              <p className="harness-ac-hint" title={selectedAc.statement} data-testid="harness-ac-full-hint">
                当前验收项：{selectedAc.ac_id} · {selectedAc.statement}
              </p>
            )}
            {selectedEngineMeta && !selectedEngineMeta.available && selectedEngineMeta.blocked_reason && (
              <p className="note" data-testid="harness-engine-blocked-reason">{selectedEngineMeta.blocked_reason}</p>
            )}

            {showAdvanced && (
              <div className="harness-advanced" data-testid="harness-advanced-drawer">
                <label className="admin-field">
                  <span>协议与模型端点（默认本地，公网自动走脱敏隔离副本）</span>
                  <div className="harness-composer__row">
                    <select
                      value={providerKind}
                      onChange={(e) => setProviderKind(e.target.value as 'openai_compat' | 'anthropic')}
                    >
                      <option value="openai_compat">OpenAI 兼容协议</option>
                      <option value="anthropic">Anthropic Messages</option>
                    </select>
                    <input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="http://127.0.0.1:11434/v1" />
                  </div>
                </label>
                <div className="harness-composer__row">
                  <label className="admin-field">
                    <span>模型名称</span>
                    <input value={model} onChange={(e) => setModel(e.target.value)} placeholder="模型名" />
                  </label>
                  <label className="admin-field">
                    <span>API Key 环境变量名（绝不传明文）</span>
                    <input value={apiKeyEnv} onChange={(e) => setApiKeyEnv(e.target.value)} placeholder="如 OPENAI_API_KEY" />
                  </label>
                </div>
                <div className="harness-composer__row">
                  <label className="admin-field">
                    <span>工作区标识</span>
                    <input value={workspaceRef} onChange={(e) => setWorkspaceRef(e.target.value)} placeholder="." />
                  </label>
                  <label className="admin-field">
                    <span>交付轨道</span>
                    <select value={track} onChange={(e) => setTrack(e.target.value as 'code_patch' | 'noncode_eval')}>
                      <option value="code_patch">代码补丁（patch_sandbox 重验）</option>
                      <option value="noncode_eval">非代码评测（noncode_eval 重验）</option>
                    </select>
                  </label>
                </div>
                {track === 'code_patch' ? (
                  <label className="admin-field">
                    <span>
                      <input
                        type="checkbox"
                        checked={runDocker}
                        onChange={(e) => setRunDocker(e.target.checked)}
                        data-testid="harness-docker-toggle"
                      />{' '}
                      启用 Tier-1 断网 Docker 容器真测（不可用时按门禁失败）
                    </span>
                  </label>
                ) : (
                  <label className="admin-field">
                    <span>非代码确定性试点套件路径（无套件将按门禁拒绝放行）</span>
                    {detectedSuites.length > 0 ? (
                      <select
                        value={noncodeSuiteRel || detectedSuites[0]}
                        onChange={(e) => setNoncodeSuiteRel(e.target.value)}
                        data-testid="harness-noncode-suite-select"
                      >
                        {detectedSuites.map((s) => (
                          <option key={s} value={s}>{s}</option>
                        ))}
                      </select>
                    ) : (
                      <input value={noncodeSuiteRel} onChange={(e) => setNoncodeSuiteRel(e.target.value)} placeholder=".bandi/noncode-suite.json" />
                    )}
                  </label>
                )}
              </div>
            )}

            <textarea
              rows={2}
              value={goal}
              onChange={(e) => setGoal(e.target.value)}
              placeholder="用一句自然语言描述要交付的目标，系统自动在隔离沙箱内执行并在全新洁净影子树重验…"
              data-testid="harness-goal-input"
            />
            <div className="admin-row__actions">
              <button
                type="submit"
                className="admin-btn admin-btn--primary"
                disabled={busy}
                data-testid="harness-launch-btn"
              >
                {busy ? '处理中…' : '在隔离沙箱启动执行'}
              </button>
              {activeSession && ['running', 'awaiting_permission'].includes(activeSession.phase) && (
                <button
                  type="button"
                  className="admin-btn"
                  disabled={busy}
                  onClick={() => void onCancel()}
                  data-testid="harness-cancel-btn"
                >
                  {activeSession.cancel_requested ? '正在申请取消' : '申请中止'}
                </button>
              )}
            </div>
          </form>
        </div>

        {/* 右栏：代码 / 非代码双模产物检视与同屏四眼复核提醒 */}
        <aside className="harness-col harness-col--inspector" data-testid="harness-inspector-col">
          <div className="harness-col__title">产物检视与独立复核（4 问先答）</div>
          {!activeSession ? (
            <p className="note">等待选中或执行会话以展示洁净影子树重验报告。</p>
          ) : (
            <div className="harness-inspector">
              <div className="harness-q">
                <span>1. 改了什么 / 交付了什么</span>
                <b>{activeSession.goal}</b>
                <small>
                  阶段：{PHASE_ZH[activeSession.phase] || activeSession.phase}
                  {activeSession.turn_end_reason ? ` · ${activeSession.turn_end_reason.detail}` : ''}
                </small>
              </div>
              <div className="harness-q">
                <span>2. 动了哪些文件</span>
                {ver?.changed_files?.length ? (
                  <ul>
                    {ver.changed_files.map((f) => (
                      <li key={f}><code>{f}</code></li>
                    ))}
                  </ul>
                ) : (
                  <p className="note">暂无已重验变更文件。</p>
                )}
                {ver?.patch_sha256 && <small>补丁指纹：<code>{ver.patch_sha256.slice(0, 16)}…</code></small>}
                {latestDiff && (
                  <details className="mt-xs" data-testid="harness-diff-preview">
                    <summary className="note">查看洁净影子树重验 Diff（{latestDiff.split('\n').length} 行）</summary>
                    <pre className="harness-ev__body">{latestDiff.slice(0, 8000)}</pre>
                  </details>
                )}
              </div>
              <div className="harness-q">
                <span>3. 过了哪些验证（全新洁净影子树）</span>
                {ver ? (
                  ver.track === 'noncode_eval' ? (
                    <div className="note" data-testid="harness-noncode-breakdown">
                      <div>
                        非代码评测：{ver.verdict || (ver.passed ? '通过' : '未通过')}
                        {typeof ver.pass_rate === 'number' ? ` · 通过率 ${Math.round(ver.pass_rate * 100)}%` : ''}
                        {ver.total_cases ? `（${ver.total_cases} 条）` : ''}
                        {ver.reason === 'noncode_suite_required' ? ' · 缺少确定性试点套件（已拦截）' : ''}
                      </div>
                      <div>
                        红线违规：{ver.redline_violations ?? 0} · 诚实拒答失败：{ver.failed_abstention_cases?.length ?? 0} · 核心用例失败：{ver.failed_core_cases?.length ?? 0}
                      </div>
                    </div>
                  ) : (
                    <p className="note">
                      Tier-0 静态与反作弊：{ver.tier0_passed ? '通过' : '未通过'}（阻断 {ver.tier0_blockers ?? 0}） · Tier-1 容器：{ver.tier1_executed ? (ver.tier1_passed ? '通过' : '未通过') : '未启用'}
                    </p>
                  )
                ) : (
                  <p className="note">尚未进入洁净影子树终验阶段。</p>
                )}
              </div>
              <div className="harness-q">
                <span>4. 还有哪些未验 / 下一步</span>
                {activeSession.phase === 'promoted' && activeSession.promotion ? (
                  <div className="mt-xs" data-testid="harness-promoted-badge">
                    <b>已独立四眼晋升正式证据：{activeSession.promotion.evidence_id}</b>
                    <p className="note">
                      复核人：{activeSession.promotion.reviewed_by} · 实测验证标记：{activeSession.promotion.verified_by_runner ? '已由容器/确定性试点验真' : '仅静态/待实测补证'}
                    </p>
                    {activeSession.artifact_track === 'code_patch' && (
                      <button
                        type="button"
                        className="admin-btn admin-btn--primary mt-xs"
                        disabled={busy}
                        onClick={() => void onDownloadPatchPack()}
                        data-testid="harness-download-pack-btn"
                      >
                        下载离线防篡改补丁包 (.zip)
                      </button>
                    )}
                  </div>
                ) : (
                  <>
                    <p className="note">
                      本执行核严禁自批与自动晋升（<code>auto_approved=false</code>）。请由独立复核人审阅后晋升入账（服务端强制校验复核人异于发起人）。
                    </p>
                    {activeSession.phase === 'awaiting_review' && acpActive && (
                      <div className="harness-composer__row mt-xs" data-testid="harness-acp-followup-box">
                        <input
                          type="text"
                          value={followupGoal}
                          onChange={(e) => setFollowupGoal(e.target.value)}
                          placeholder="向同一热 ACP 沙箱追加下一轮修改指令…"
                          aria-label="同沙箱多轮追问指令"
                          data-testid="harness-followup-input"
                        />
                        <button
                          type="button"
                          className="admin-btn"
                          disabled={busy || !followupGoal.trim()}
                          onClick={() => void onFollowupAcp()}
                          data-testid="harness-followup-btn"
                        >
                          同沙箱追问
                        </button>
                      </div>
                    )}
                    {activeSession.phase === 'awaiting_review' && ver?.passed && (
                      <div className="mt-xs" data-testid="harness-promote-box">
                        <input
                          type="text"
                          value={promoteComment}
                          onChange={(e) => setPromoteComment(e.target.value)}
                          placeholder="独立四眼复核意见（可选）"
                          aria-label="独立四眼复核意见"
                        />
                        <button
                          type="button"
                          className="admin-btn admin-btn--primary mt-xs"
                          disabled={busy}
                          onClick={() => void onPromoteSession()}
                          data-testid="harness-promote-btn"
                        >
                          独立四眼复核并晋升为正式证据
                        </button>
                      </div>
                    )}
                  </>
                )}
                {latestBlindReview && (
                  <div className="mt-xs" data-testid="harness-blind-review-result">
                    <b>跨家族只读盲审（{latestBlindReview.reviewer_engine} / {latestBlindReview.reviewer_family}）：{latestBlindReview.verdict}</b>
                    <p className="note">{latestBlindReview.summary}</p>
                  </div>
                )}
                {activeSession.phase === 'awaiting_review' && latestDiff && availableReviewers.length > 0 && (
                  <div className="harness-composer__row mt-xs">
                    <select
                      value={reviewerEngine || availableReviewers[0].engine_id}
                      onChange={(e) => setReviewerEngine(e.target.value)}
                      aria-label="选择异构盲审引擎"
                    >
                      {availableReviewers.map((r) => (
                        <option key={r.engine_id} value={r.engine_id}>
                          异构盲审：{r.display_name}（{r.model_family}）
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      className="admin-btn"
                      disabled={busy}
                      onClick={() => void onRunBlindReview()}
                      data-testid="harness-blind-review-btn"
                    >
                      发起跨家族只读盲审
                    </button>
                  </div>
                )}
              </div>
            </div>
          )}
        </aside>
      </div>
    </section>
  )
}
