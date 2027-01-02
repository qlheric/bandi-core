import { useState } from 'react'
import { publishRelease } from '../api'
import { ActionConfirmModal, useConfirmDialog } from './ActionConfirmModal'
import { blockerBaseCode, blockerLabel, errorText, Panel } from './shared'
import type { EngagementDetail, ReleasePreview } from '../types'

/**
 * 航空 MEL（最低设备清单）门禁分栏：
 * 将发布阻塞拆分为「不可豁免红线」与「合规复盘 / 签认跟进项」，避免放行边界模糊。
 */
const MEL_COMPLIANCE_FOLLOWUP_CODES = new Set([
  'emergency_post_review_overdue',
  'client_signoff_pending',
  'handover_gate_unmet',
  'operate_config_incomplete',
])

export function classifyMelBlockers(blockers: string[]): {
  redLines: string[]
  complianceItems: string[]
} {
  const redLines: string[] = []
  const complianceItems: string[] = []
  for (const code of blockers) {
    if (MEL_COMPLIANCE_FOLLOWUP_CODES.has(blockerBaseCode(code))) complianceItems.push(code)
    else redLines.push(code)
  }
  return { redLines, complianceItems }
}

export function ReleasePanel({
  engagementId,
  detail,
  preview,
  previewBusy,
  previewErr,
  onReloadPreview,
  onChanged,
  onNotify,
}: {
  engagementId: string
  detail: EngagementDetail
  preview: ReleasePreview | null
  previewBusy: boolean
  previewErr: string
  onReloadPreview: () => void
  onChanged: () => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const [publishBusy, setPublishBusy] = useState(false)
  const [publishMsg, setPublishMsg] = useState('')
  const [publishErr, setPublishErr] = useState('')
  const { confirmAction, modalProps } = useConfirmDialog()

  const blockers = preview?.publish_blockers ?? []
  const publishWarnings = preview?.publish_warnings ?? []
  const { redLines, complianceItems } = classifyMelBlockers(blockers)
  const clientVisibleValidCount = detail.evidence.filter(
    (e) => e.visibility === 'client' && !e.invalidated_by && !e.stale_after_ard_revision,
  ).length
  const rejectedFeedback = Object.values(detail.client_ac_feedback ?? {}).filter((f) => f.state === 'rejected')

  const onPublish = () => {
    if (publishBusy || previewBusy || preview === null || blockers.length > 0) return
    const lockedCandidateSha = preview.candidate_sha256
    void confirmAction({
      kicker: '客户门户发布门禁',
      title: '确认发布到客户门户',
      description: `确认将当前白名单候选（指纹 ${lockedCandidateSha.slice(0, 12)}…，客户可见有效证据 ${clientVisibleValidCount} 条）发布到客户门户？若期间数据变更，系统将自动拦截防版本漂移。`,
      confirmLabel: '确认发布快照',
    }).then((ok) => {
      if (!ok) return
      setPublishBusy(true)
      setPublishErr('')
      setPublishMsg('')
      publishRelease(engagementId, undefined, lockedCandidateSha)
        .then((res) => {
          const text = `已发布不可变快照：指纹 ${res.snapshot_sha256.slice(0, 12)}…（捕获于 ${res.captured_at}）`
          setPublishMsg(text)
          onNotify?.('ok', text)
          onChanged()
          onReloadPreview()
        })
        .catch((cause: unknown) => {
          const msg = errorText(cause)
          setPublishErr(msg)
          onNotify?.('error', `发布失败：${msg}`)
        })
        .finally(() => setPublishBusy(false))
    })
  }

  return (
    <Panel
      id="section-release"
      testId="panel-release"
      title="发布到客户门户"
      kicker="不可变快照发布 · 仅内部工作台"
      action={
        <button
          className="ghost-btn"
          type="button"
          onClick={onReloadPreview}
          disabled={previewBusy}
          data-testid="release-refresh-btn"
        >
          {previewBusy ? '读取中…' : '刷新预览'}
        </button>
      }
    >
      <ActionConfirmModal {...modalProps} />
      <p className="admin-hint">
        预览只读：对比当前已发布版本与白名单候选；发布必须显式点击并确认。操作仅内部工作台有权限。
      </p>
      {rejectedFeedback.length > 0 && (
        <div className="warning mel-box mel-box--red mb-sm" data-testid="release-client-rejected-alert">
          <strong>客户门户已驳回 {rejectedFeedback.length} 条验收标准（需整改重修后发布新快照）</strong>
          <ul className="admin-blockers">
            {rejectedFeedback.map((fb) => (
              <li key={fb.ac_id}>
                <b>{fb.ac_id}</b>（{fb.approver} · {fb.at}）：{fb.comment || '未填写原因'}
              </li>
            ))}
          </ul>
        </div>
      )}
      {clientVisibleValidCount === 0 && (
        <p className="warning" data-testid="release-zero-client-evidence-warn">
          提示：当前客户可见有效证据为 0 条。请先在下方「证据可见性白名单」将有效证据切换为「客户可见」，再发布客户门户快照。
        </p>
      )}
      {publishWarnings.length > 0 && (
        <div className="warning mel-box mel-box--amber mb-sm" data-testid="release-stale-client-evidence-warn">
          <strong>发布前证据收敛提醒（{publishWarnings.length} 项 · 发现客户可见证据含待办/过期表述）</strong>
          <ul className="admin-blockers">
            {publishWarnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </div>
      )}
      {previewErr && <p className="admin-error">预览失败：{previewErr}</p>}
      {preview && (
        <>
          <ul className="packet-list" data-testid="release-kv-list">
            <li data-testid="release-kv-published">
              <span>当前已发布指纹</span>
              <b title={preview.published?.snapshot_sha256 || ''}>
                {preview.published ? `${preview.published.snapshot_sha256.slice(0, 12)}…` : '（尚未发布）'}
              </b>
            </li>
            {preview.published && (
              <>
                <li>
                  <span>发布时间</span>
                  <b>{preview.published.published_at || '—'}</b>
                </li>
                <li>
                  <span>发布人</span>
                  <b>{preview.published.published_by || '—'}</b>
                </li>
              </>
            )}
            <li data-testid="release-kv-candidate">
              <span>候选快照指纹</span>
              <b title={preview.candidate_sha256}>{preview.candidate_sha256.slice(0, 12)}…</b>
            </li>
            <li>
              <span>候选内容摘要</span>
              <b>
                {detail.ard ? `需求契约 v${detail.ard.version}（${detail.ard.status === 'locked' ? '已锁定' : '草稿'}）` : '无需求契约'}
                {' · '}
                客户可见有效证据 {clientVisibleValidCount} 条
                {' · '}
                上线包 {detail.packet?.status === 'ready' ? '已就绪' : detail.packet?.status === 'draft' ? '草稿' : '未生成'}
              </b>
            </li>
            <li data-testid="release-kv-changed">
              <span>是否有变化</span>
              <b>{preview.changed ? '是（可发布新版本）' : '否（与当前发布一致）'}</b>
            </li>
          </ul>
          {blockers.length > 0 && (
            <div className="mel-grid" data-testid="release-mel-blockers">
              {redLines.length > 0 && (
                <div className="warning mel-box mel-box--red">
                  <strong>不可豁免红线（{redLines.length} 项 · 必须先清零）</strong>
                  <ul className="admin-blockers">
                    {redLines.map((item) => (
                      <li key={item} title={item}>
                        {blockerLabel(item)}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {complianceItems.length > 0 && (
                <div className="warning mel-box mel-box--amber">
                  <strong>合规复盘 / 签认跟进项（{complianceItems.length} 项 · 须附签认或复盘记录）</strong>
                  <ul className="admin-blockers">
                    {complianceItems.map((item) => (
                      <li key={item} title={item}>
                        {blockerLabel(item)}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </>
      )}
      <div className="admin-actions">
        <button
          className="admin-btn admin-btn--primary"
          type="button"
          onClick={onPublish}
          disabled={publishBusy || previewBusy || preview === null || blockers.length > 0}
          data-testid="release-publish-btn"
        >
          {publishBusy
            ? '发布中…'
            : preview === null
              ? '请先完成预览核验'
              : '发布到客户门户（生成不可变快照）'}
        </button>
      </div>
      {publishMsg && <p className="admin-ok" data-testid="release-ok-msg">{publishMsg}</p>}
      {publishErr && <p className="admin-error">发布失败：{publishErr}</p>}
    </Panel>
  )
}
