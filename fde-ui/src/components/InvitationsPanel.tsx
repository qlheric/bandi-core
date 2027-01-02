import { useRef, useState } from 'react'
import type React from 'react'
import { issueInvite, issueOfflineGoLiveCode, revokeInvite } from '../api'
import { ActionConfirmModal, useConfirmDialog } from './ActionConfirmModal'
import { inviteState } from './adminHelpers'
import { errorText, Panel } from './shared'
import { SlideOverSheet } from './SlideOverSheet'
import type { InviteIssueResponse, InviteMeta } from '../types'

export function InvitationsPanel({
  engagementId,
  invites,
  invitesBusy,
  invitesErr,
  issued,
  onSetIssued,
  onReloadInvites,
  onNotify,
}: {
  engagementId: string
  invites: InviteMeta[]
  invitesBusy: boolean
  invitesErr: string
  issued: InviteIssueResponse | null
  onSetIssued: (val: InviteIssueResponse | null) => void
  onReloadInvites: (clearIssued?: boolean) => void
  onNotify?: (tone: 'ok' | 'error' | 'info', text: string) => void
}) {
  const [sheetOpen, setSheetOpen] = useState(false)
  const [email, setEmail] = useState('')
  const [name, setName] = useState('')
  const [role, setRole] = useState<'client_reviewer' | 'client_approver'>('client_reviewer')
  const [approvalRole, setApprovalRole] = useState<'' | 'business' | 'risk'>('')
  const [ttlHours, setTtlHours] = useState('72')
  const [portalBaseUrl, setPortalBaseUrl] = useState('')
  const [issueBusy, setIssueBusy] = useState(false)
  const [issueErr, setIssueErr] = useState('')
  const [revokeBusy, setRevokeBusy] = useState('')
  const [revokeErr, setRevokeErr] = useState('')
  const [offlineOpen, setOfflineOpen] = useState(false)
  const [offlineEmail, setOfflineEmail] = useState('')
  const [offlineStep, setOfflineStep] = useState<'business' | 'risk'>('business')
  const [offlineBusy, setOfflineBusy] = useState(false)
  const [offlineErr, setOfflineErr] = useState('')
  const [offlineOnce, setOfflineOnce] = useState<{
    code_id: string
    code: string
    email: string
    step: string
    expires_at: string
  } | null>(null)
  const inviteTextareaRef = useRef<HTMLTextAreaElement | null>(null)
  const { confirmAction, modalProps } = useConfirmDialog()

  const onCopyWechatGuide = () => {
    const link = inviteTextareaRef.current?.value?.trim() || ''
    if (!link) return
    const text = [
      '您好，项目阶段成果已准备好，请点击下方专属验收链接查看图片/文件并逐项确认：',
      link,
      '提示：首次进入后建议顺手点顶部横幅设置一个登录密码，以后随时可直接用邮箱和密码回看进度。',
    ].join('\n')
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      void navigator.clipboard
        .writeText(text)
        .then(() => onNotify?.('ok', '已复制给老板发微信的完整说明与一次性链接'))
        .catch(() => onNotify?.('info', '请直接从下方文本框手动复制链接发给客户'))
    } else {
      onNotify?.('info', '当前环境不支持剪贴板直写，请直接复制下方文本框内容')
    }
  }

  const onIssue = (event: React.FormEvent) => {
    event.preventDefault()
    if (issueBusy) return
    const ttl = Number(ttlHours)
    if (!Number.isFinite(ttl) || ttl <= 0) {
      setIssueErr('有效期小时数必须大于 0')
      return
    }
    setIssueBusy(true)
    setIssueErr('')
    onSetIssued(null)
    issueInvite(engagementId, {
      email: email.trim(),
      name: name.trim(),
      role,
      approval_role: role === 'client_reviewer' ? '' : approvalRole,
      ttl_hours: ttl,
      ...(portalBaseUrl.trim() ? { portal_base_url: portalBaseUrl.trim() } : {}),
    })
      .then((res) => {
        onSetIssued(res)
        setEmail('')
        setName('')
        setSheetOpen(false)
        onNotify?.('ok', `已签发一次性邀请链接（仅本次显示，请立即发送给 ${res.email}）`)
        onReloadInvites(false)
      })
      .catch((cause: unknown) => setIssueErr(errorText(cause)))
      .finally(() => setIssueBusy(false))
  }

  const onRevoke = (inviteId: string) => {
    if (revokeBusy) return
    void confirmAction({
      kicker: '撤销客户邀请',
      title: '确认撤销该客户邀请',
      description: '确认撤销该邀请？其关联的未撤销客户会话也会一并立即失效。',
      confirmLabel: '确认撤销',
      tone: 'danger',
    }).then((ok) => {
      if (!ok) return
      setRevokeBusy(inviteId)
      setRevokeErr('')
      revokeInvite(engagementId, inviteId)
        .then(() => {
          onNotify?.('ok', '客户邀请与关联会话已撤销')
          onReloadInvites(true)
        })
        .catch((cause: unknown) => setRevokeErr(errorText(cause)))
        .finally(() => setRevokeBusy(''))
    })
  }

  const onIssueOfflineCode = (event: React.FormEvent) => {
    event.preventDefault()
    if (offlineBusy) return
    if (!offlineEmail.trim()) {
      setOfflineErr('请填写受邀客户邮箱')
      return
    }
    setOfflineBusy(true)
    setOfflineErr('')
    setOfflineOnce(null)
    issueOfflineGoLiveCode(engagementId, { email: offlineEmail.trim(), step: offlineStep })
      .then((res) => {
        setOfflineOnce(res.offline_code)
        setOfflineEmail('')
        setOfflineOpen(false)
        onNotify?.('ok', `已签发一次性离线 Go-Live 核验码（仅本次显示，请通过独立渠道交付 ${res.offline_code.email}）`)
      })
      .catch((cause: unknown) => setOfflineErr(errorText(cause)))
      .finally(() => setOfflineBusy(false))
  }

  return (
    <Panel
      id="section-invitations"
      testId="panel-invitations"
      title="客户邀请管理"
      kicker="一次性邀请链接 · 仅驻留内存"
      action={
        <div className="admin-row__actions">
          <button
            className="admin-btn admin-btn--primary"
            type="button"
            onClick={() => {
              setIssueErr('')
              setSheetOpen(true)
            }}
            data-testid="open-invite-sheet-btn"
          >
            + 签发邀请
          </button>
          <button
            className="admin-btn"
            type="button"
            onClick={() => {
              setOfflineErr('')
              setOfflineOpen(true)
            }}
            data-testid="open-offline-code-sheet-btn"
          >
            + 离线 Go-Live 码
          </button>
          <button
            className="ghost-btn"
            type="button"
            onClick={() => {
              setOfflineOnce(null)
              onReloadInvites(true)
            }}
            disabled={invitesBusy}
            data-testid="invites-refresh-btn"
          >
            {invitesBusy ? '读取中…' : '刷新列表'}
          </button>
        </div>
      }
    >
      <ActionConfirmModal {...modalProps} />
      <SlideOverSheet
        open={offlineOpen}
        busy={offlineBusy}
        title="签发一次性离线 Go-Live 核验码"
        kicker="无公网 SMTP 离线双签 · 绑定当前快照"
        subtitle="生成后仅在页面内存显示一次，用于当面/独立渠道交付批准人完成 Go-Live 双签。"
        testId="sheet-issue-offline-code"
        width="sm"
        onClose={() => setOfflineOpen(false)}
      >
        <form className="admin-form" onSubmit={onIssueOfflineCode} data-testid="offline-code-form">
          <label className="admin-field">
            <span>客户批准人邮箱 *</span>
            <input
              type="text"
              value={offlineEmail}
              onChange={(e) => setOfflineEmail(e.target.value)}
              placeholder="boss@client.example"
              autoComplete="off"
              required
            />
          </label>
          <label className="admin-field">
            <span>Go-Live 双签步骤</span>
            <select value={offlineStep} onChange={(e) => setOfflineStep(e.target.value as 'business' | 'risk')}>
              <option value="business">业务批准人（business）</option>
              <option value="risk">风控批准人（risk）</option>
            </select>
          </label>
          {offlineErr && <p className="admin-error">签发失败：{offlineErr}</p>}
          <div className="admin-row__actions">
            <button className="admin-btn admin-btn--primary" type="submit" disabled={offlineBusy}>
              {offlineBusy ? '签发中…' : '签发离线核验码'}
            </button>
            <button className="admin-btn" type="button" onClick={() => setOfflineOpen(false)}>
              取消
            </button>
          </div>
        </form>
      </SlideOverSheet>
      <SlideOverSheet
        open={sheetOpen}
        busy={issueBusy}
        title="签发客户一次性邀请"
        kicker="一项目一邀请 · 零持久化"
        subtitle="生成后链接仅在页面内存展示一次，刷新或切走即消失。"
        testId="sheet-issue-invite"
        width="sm"
        onClose={() => setSheetOpen(false)}
      >
        <form className="admin-form" onSubmit={onIssue} data-testid="invite-issue-form">
          <label className="admin-field">
            <span>客户邮箱 *</span>
            <input
              type="text"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="client@example.com"
              autoComplete="off"
              data-testid="invite-email-input"
              required
            />
          </label>
          <label className="admin-field">
            <span>联系人姓名 *</span>
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="客户联系人"
              autoComplete="off"
              data-testid="invite-name-input"
              required
            />
          </label>
          <label className="admin-field">
            <span>门户角色</span>
            <select
              value={role}
              onChange={(e) => {
                const next = e.target.value as 'client_reviewer' | 'client_approver'
                setRole(next)
                if (next === 'client_reviewer') setApprovalRole('')
              }}
              data-testid="invite-role-select"
            >
              <option value="client_reviewer">审阅人（仅评论 · client_reviewer）</option>
              <option value="client_approver">批准人（可签收 · client_approver）</option>
            </select>
          </label>
          <label className="admin-field">
            <span>双签职能</span>
            <select
              value={approvalRole}
              onChange={(e) => setApprovalRole(e.target.value as '' | 'business' | 'risk')}
              disabled={role === 'client_reviewer'}
              data-testid="invite-approval-role-select"
            >
              <option value="">（无）</option>
              <option value="business">业务批准人（business）</option>
              <option value="risk">风控批准人（risk）</option>
            </select>
          </label>
          <label className="admin-field">
            <span>有效时长（小时 · 推荐 72h）</span>
            <input
              type="number"
              min="1"
              value={ttlHours}
              onChange={(e) => setTtlHours(e.target.value)}
              data-testid="invite-ttl-input"
            />
            <div className="admin-row__actions">
              <button className="ghost-btn" type="button" onClick={() => setTtlHours('24')}>24h</button>
              <button className="ghost-btn" type="button" onClick={() => setTtlHours('72')}>72h（推荐）</button>
              <button className="ghost-btn" type="button" onClick={() => setTtlHours('168')}>168h（7天）</button>
            </div>
          </label>
          <label className="admin-field">
            <span>客户门户公网地址（可选，留空用服务端默认）</span>
            <input
              type="url"
              value={portalBaseUrl}
              onChange={(e) => setPortalBaseUrl(e.target.value)}
              placeholder="如 https://portal.customer.example"
              autoComplete="off"
              data-testid="invite-portal-base-url-input"
            />
          </label>
          {issueErr && <p className="admin-error">签发失败：{issueErr}</p>}
          <div className="admin-row__actions">
            <button
              className="admin-btn admin-btn--primary"
              type="submit"
              disabled={issueBusy}
              data-testid="invite-submit-btn"
            >
              {issueBusy ? '签发中…' : '签发邀请'}
            </button>
            <button className="admin-btn" type="button" onClick={() => setSheetOpen(false)}>
              取消
            </button>
          </div>
        </form>
      </SlideOverSheet>

      {offlineOnce && (
        <div className="admin-once" role="status" data-testid="offline-code-once-box">
          <strong>一次性离线 Go-Live 核验码（仅本次显示）</strong>
          <p className="admin-hint">
            编号 <code>{offlineOnce.code_id}</code> · 核验码 <code>{offlineOnce.code}</code>（仅驻留内存，请通过独立渠道发给 {offlineOnce.email}，步骤 {offlineOnce.step}，过期 {offlineOnce.expires_at}）。
          </p>
        </div>
      )}
      {issued && (
        <div className="admin-once" role="status" data-testid="invite-once-box">
          <strong>一次性邀请链接（仅本次显示）</strong>
          <p className="admin-hint">
            只显示一次，刷新/切走后不再显示，请立即发送；不要写入仓库/日志/聊天。
            链接只在当前页面内存中，未写入浏览器本地存储、Cookie 或地址栏。
          </p>
          <textarea readOnly ref={inviteTextareaRef} rows={3} value={issued.invite_url} aria-label="一次性邀请链接" />
          <div className="admin-row__actions mt-xs">
            <button
              type="button"
              className="admin-btn admin-btn--primary"
              onClick={onCopyWechatGuide}
              data-testid="copy-wechat-invite-btn"
            >
              一键复制给老板发微信的说明
            </button>
          </div>
          <small>
            {issued.email} · {issued.role}
            {issued.approval_role ? ` / ${issued.approval_role}` : ''} · 过期 {issued.expires_at}
          </small>
        </div>
      )}
      {revokeErr && <p className="admin-error">撤销失败：{revokeErr}</p>}
      {invitesErr && <p className="admin-error">读取邀请失败：{invitesErr}</p>}
      {invites.length > 0 ? (
        <div className="admin-table">
          {invites.map((row) => {
            const state = inviteState(row)
            const canRevoke = !row.revoked_at && !row.used_at
            return (
              <div className="admin-row" key={row.invite_id} data-testid={`invite-row-${row.email}`}>
                <div className="admin-row__main">
                  <b>{row.email}</b>
                  <small>
                    {row.name} · {row.role}
                    {row.approval_role ? ` / ${row.approval_role}` : ''} · {state} · 过期 {row.expires_at || '—'}
                  </small>
                  <code>{row.invite_id}</code>
                </div>
                <button
                  className="admin-btn"
                  type="button"
                  disabled={!canRevoke || revokeBusy === row.invite_id}
                  onClick={() => onRevoke(row.invite_id)}
                  data-testid={`invite-revoke-${row.email}`}
                >
                  {revokeBusy === row.invite_id ? '撤销中…' : '撤销'}
                </button>
              </div>
            )
          })}
        </div>
      ) : (
        <p className="note">还没有邀请记录。点击右上角「+ 签发邀请」生成客户专属链接。</p>
      )}
    </Panel>
  )
}
