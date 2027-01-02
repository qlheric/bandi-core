// 客户账号激活（个人强口令 + 离线 RFC 6238 TOTP）与无 SMTP 离线 Go-Live 双签通道（按需懒加载 chunk）。
// 严守静态契约：零外部 URL、零本地持久化存储、零控制台输出、所有口令与核验码仅驻留组件内存。

import { useState } from 'react'
import type { FormEvent } from 'react'
import * as api from './api'
import { activateAccount, decideGoLiveOffline } from './portalExtrasApi'
import { approvalRoleLabel } from './portalHelpers'
import { Panel, StateChip } from './portalPages'
import { SignatureMeaningField } from './portalRoutePages'
import type { PortalAct } from './portalPages'
import type { EngagementView, PortalAttestation, SessionView } from './types'

export function OfflineGoLiveForm({
  view,
  session,
  attestation,
  act,
}: {
  view: EngagementView
  session: SessionView
  attestation: PortalAttestation | null
  act: PortalAct
}) {
  const caps = attestation?.go_live_auth_capabilities
  const myStep = session.approval_role
  const [authMode, setAuthMode] = useState<'offline_code' | 'totp'>(() => (caps?.totp_enrolled ? 'totp' : 'offline_code'))
  const [codeId, setCodeId] = useState('')
  const [offlineCode, setOfflineCode] = useState('')
  const [totpCode, setTotpCode] = useState('')
  const [meaning, setMeaning] = useState(() => (myStep === 'risk' ? 'risk_signoff' : 'approval'))
  const [glBusy, setGlBusy] = useState(false)
  const [glErr, setGlErr] = useState('')

  const handleOfflineApprove = async (ev: FormEvent) => {
    ev.preventDefault()
    if (glBusy) return
    setGlBusy(true)
    setGlErr('')
    try {
      const ok = await act(
        () =>
          decideGoLiveOffline(view.snapshot_sha256, authMode, {
            offlineCodeId: authMode === 'offline_code' ? codeId.trim() : undefined,
            offlineCode: authMode === 'offline_code' ? offlineCode.trim() : undefined,
            totpCode: authMode === 'totp' ? totpCode.trim() : undefined,
            signatureMeaning: meaning,
            signerDisplayName: session.name || session.email,
          }),
        `已通过离线核验以${approvalRoleLabel(myStep)}身份完成 Go-Live 批准`,
      )
      if (ok) {
        setCodeId('')
        setOfflineCode('')
        setTotpCode('')
      }
    } catch (err) {
      setGlErr(err instanceof api.PortalApiError ? `${err.message}（${err.code}）` : '离线批准失败')
    } finally {
      setGlBusy(false)
    }
  }

  return (
    <div data-testid="portal-offline-golive-inline">
      <p className="small dim">
        私有化/内网环境未配置公网 SMTP 时，可直接使用交付顾问发给您的<strong>绑定式一次性离线核验码</strong>，或您已绑定的<strong>离线 TOTP 动态码</strong>完成最终双签（仍严格绑定当前快照与角色）。
      </p>
      <div className="btn-row" style={{ marginBottom: 10 }}>
        <button
          type="button"
          className={`btn ${authMode === 'offline_code' ? '' : 'btn-ghost'}`}
          onClick={() => setAuthMode('offline_code')}
        >
          FDE 离线核验码
        </button>
        <button
          type="button"
          className={`btn ${authMode === 'totp' ? '' : 'btn-ghost'}`}
          onClick={() => setAuthMode('totp')}
        >
          已绑定离线 TOTP
        </button>
      </div>
      <form className="otp-flow" onSubmit={(ev) => void handleOfflineApprove(ev)} data-testid="portal-offline-golive-form">
        {authMode === 'offline_code' ? (
          <>
            <label className="otp-input">
              <span className="mono small dim">核验码编号（code_id）</span>
              <input className="input mono" type="text" value={codeId} onChange={(e) => setCodeId(e.target.value)} disabled={glBusy} placeholder="如 olc_xxxx" autoComplete="off" />
            </label>
            <label className="otp-input">
              <span className="mono small dim">一次性核验码（8 位）</span>
              <input className="input mono" type="password" value={offlineCode} onChange={(e) => setOfflineCode(e.target.value)} disabled={glBusy} placeholder="输入一次性离线核验码" autoComplete="one-time-code" />
            </label>
          </>
        ) : (
          <label className="otp-input">
            <span className="mono small dim">身份验证器 6 位动态码（RFC 6238 TOTP）</span>
            <input
              className="input mono"
              type="password"
              inputMode="numeric"
              maxLength={6}
              value={totpCode}
              onChange={(e) => setTotpCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
              disabled={glBusy}
              placeholder="6 位数字"
              autoComplete="one-time-code"
            />
          </label>
        )}
        <SignatureMeaningField value={meaning} onChange={setMeaning} signerName={session.name || session.email} disabled={glBusy} />
        <div className="btn-row">
          <button
            type="submit"
            className="btn btn-ok"
            disabled={
              glBusy ||
              (authMode === 'offline_code' ? !codeId.trim() || !offlineCode.trim() : !api.isOtpCode(totpCode))
            }
          >
            {glBusy ? '核验批准中…' : `离线核验并以${approvalRoleLabel(myStep)}身份批准 Go-Live`}
          </button>
        </div>
        {glErr && <div className="warn small" role="alert">{glErr}</div>}
      </form>
    </div>
  )
}

export default function PortalAccountPanel({
  view,
  session,
  attestation,
  perspective = 'boss_plain',
  act,
  reload,
}: {
  view: EngagementView
  session: SessionView
  attestation: PortalAttestation | null
  perspective?: 'boss_plain' | 'tech_audit'
  act: PortalAct
  reload: () => Promise<void>
}) {
  const caps = attestation?.go_live_auth_capabilities
  const gl = view.approvals?.go_live
  const isApprover = session.role === 'client_approver'
  const myStep = session.approval_role
  const myTurn =
    !!gl &&
    (((gl.state === 'pending_business' || gl.state === 'outdated') && myStep === 'business') ||
      (gl.state === 'pending_risk' && myStep === 'risk'))
  const smtpReady = Boolean(view.smtp_ready)
  const isBoss = perspective === 'boss_plain'
  const soloFast = Boolean(view.solo_signoff_allowed || view.governance_tier_mode === 'solo_fast')

  // 账号激活与凭据轮换状态（仅组件内存）
  const [curPw, setCurPw] = useState('')
  const [curTotp, setCurTotp] = useState('')
  const [newPw, setNewPw] = useState('')
  const [enableTotp, setEnableTotp] = useState(false)
  const [actBusy, setActBusy] = useState(false)
  const [actErr, setActErr] = useState('')
  const [actDone, setActDone] = useState<{ secret?: string; uri?: string } | null>(null)

  const handleActivate = async (ev: FormEvent) => {
    ev.preventDefault()
    if (actBusy) return
    if (newPw.length < 12) {
      setActErr('个人口令至少 12 位，必须同时包含字母与数字，且不可包含常见弱口令或邮箱前缀。')
      return
    }
    if (caps?.account_activated && !curPw) {
      setActErr('修改已激活账号口令或重绑 TOTP 须先输入当前个人口令。')
      return
    }
    if (caps?.account_activated && caps?.totp_enrolled && !api.isOtpCode(curTotp)) {
      setActErr('已启用离线 TOTP 的账号修改安全凭据须输入当前 6 位动态码。')
      return
    }
    setActBusy(true)
    setActErr('')
    try {
      const res = await activateAccount(newPw, enableTotp, curPw, curTotp)
      setCurPw('')
      setCurTotp('')
      setNewPw('')
      setActDone({ secret: res.totp_secret, uri: res.otpauth_uri })
      await reload()
    } catch (err) {
      setActErr(err instanceof api.PortalApiError ? `${err.message}（${err.code}）` : '激活失败，请稍后重试')
    } finally {
      setActBusy(false)
    }
  }

  return (
    <>
      {isApprover && myStep && myTurn && smtpReady && !soloFast && (
        <Panel
          title="无公网邮箱 · 离线 Go-Live 双签通道（备用）"
          code="OFF"
          aside={
            <StateChip
              state={caps?.offline_code_available || caps?.totp_enrolled ? 'approved' : 'pending'}
              label={caps?.totp_enrolled ? '支持离线动态码 / 核验码' : '支持一次性离线核验码'}
            />
          }
        >
          <OfflineGoLiveForm view={view} session={session} attestation={attestation} act={act} />
        </Panel>
      )}

      <Panel
        title={isBoss ? '我的登录密码设置（换电脑/手机随时进入）' : '长期账号激活与离线动态码（免反复索要邀请链接）'}
        code="ACC"
        aside={
          <StateChip
            state={caps?.account_activated ? 'approved' : 'pending'}
            label={
              caps?.account_activated
                ? !isBoss && caps.totp_enrolled
                  ? '已激活 · 含动态码'
                  : '已设置登录密码'
                : '尚未设置密码'
            }
          />
        }
      >
        <p className="small dim">
          {isBoss
            ? '设置登录密码后，下次换电脑或手机可直接用邮箱和密码登录本项目，无需再次联系顾问重新发送链接。'
            : '设置 ≥12 位个人强口令后，下次会话过期时可直接在登录页用“邮箱 + 个人口令”自助续登，无需再次联系交付顾问重发邀请链接；若邀请被撤销，该账号也将同步失效。'}
        </p>
        <form className="otp-flow" onSubmit={(ev) => void handleActivate(ev)} data-testid="portal-activate-account-form">
          {caps?.account_activated && (
            <>
              <label className="otp-input">
                <span className="mono small dim">{isBoss ? '当前登录密码' : '当前个人口令（修改安全凭据须先复验）'}</span>
                <input
                  className="input"
                  type="password"
                  value={curPw}
                  onChange={(e) => setCurPw(e.target.value)}
                  disabled={actBusy}
                  placeholder={isBoss ? '输入当前密码' : '输入当前正在使用的个人口令'}
                  autoComplete="current-password"
                />
              </label>
              {caps.totp_enrolled && (
                <label className="otp-input">
                  <span className="mono small dim">当前 6 位离线动态码</span>
                  <input
                    className="input mono"
                    type="password"
                    inputMode="numeric"
                    maxLength={6}
                    value={curTotp}
                    onChange={(e) => setCurTotp(e.target.value.replace(/\D/g, '').slice(0, 6))}
                    disabled={actBusy}
                    placeholder="输入当前身份验证器 6 位数字"
                    autoComplete="one-time-code"
                  />
                </label>
              )}
            </>
          )}
          <label className="otp-input">
            <span className="mono small dim">
              {isBoss ? '新登录密码（至少 12 位，含字母与数字）' : '设置个人强口令（≥12 位，同时含字母与数字，禁弱口令/邮箱前缀）'}
            </span>
            <input
              className="input"
              type="password"
              value={newPw}
              onChange={(e) => setNewPw(e.target.value)}
              disabled={actBusy}
              placeholder="输入至少 12 位密码"
              autoComplete="new-password"
            />
          </label>
          {(!isBoss || !soloFast) && (
            <label className="small" style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <input
                type="checkbox"
                checked={enableTotp}
                disabled={actBusy}
                onChange={(e) => setEnableTotp(e.target.checked)}
              />
              <span>同时绑定离线身份验证器（RFC 6238 TOTP，可用于无邮箱离线 Go-Live 双签）</span>
            </label>
          )}
          <div className="btn-row">
            <button type="submit" className="btn" disabled={actBusy || newPw.length < 12}>
              {actBusy ? '保存中…' : caps?.account_activated ? (isBoss ? '更新登录密码' : '更新强口令 / 绑定 TOTP') : (isBoss ? '保存登录密码' : '激活个人账号')}
            </button>
          </div>
          {actErr && <div className="warn small" role="alert">{actErr}</div>}
          {actDone && (
            <div className="small" role="status" data-testid="portal-activate-success">
              <strong>{isBoss ? '登录密码已保存成功。' : '个人账号已激活。'}</strong>
              {actDone.secret && (
                <div className="mono small" style={{ marginTop: 6 }}>
                  <div>一次性动态码密钥（仅展示本次，请立即录入身份验证器）：<code>{actDone.secret}</code></div>
                </div>
              )}
            </div>
          )}
        </form>
      </Panel>
    </>
  )
}
