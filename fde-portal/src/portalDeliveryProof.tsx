import { fmtTime } from './portalHelpers'
import { Panel, StateChip } from './portalPages'
import type { PortalDeliveryVerificationAttestation } from './types'

function fmtPct(v: number): string {
  return `${Math.round(v * 1000) / 10}%`
}

/** 懒加载甲方可读「交付验证与升级对比铁证」卡（100% 源自独立 /api/portal/attestation，零首包增重） */
export function DeliveryVerificationProofCard({
  dv,
}: {
  dv: PortalDeliveryVerificationAttestation
}) {
  const dvTone =
    dv.status === 'corrupt' || dv.status === 'degraded' || dv.regression_blocked
      ? 'rejected'
      : dv.status === 'verified' || dv.verified_patch_count > 0
        ? 'approved'
        : 'pending'
  const dvText =
    dv.status === 'corrupt'
      ? '验真异常（已阻断）'
      : dv.status === 'degraded'
        ? '部分补丁失效/已撤回'
        : dv.regression_blocked
          ? '检测到退化（已阻断）'
          : dv.latest_shadow_diff
            ? '升级对比通过 · 0 退化'
            : dv.verified_patch_count > 0
              ? '沙箱补丁已四眼验真'
              : '黄金回归集就绪'

  return (
    <Panel
      title="交付验证与升级对比铁证"
      code="PROOF"
      aside={<StateChip state={dvTone} label={dvText} />}
    >
      <div data-testid="portal-delivery-verification-proof">
        {(dv.status === 'corrupt' || dv.status === 'degraded' || dv.invalidated_patch_count > 0) && (
          <div className="warn small" style={{ marginBottom: '0.6rem' }}>
            {dv.status === 'corrupt'
              ? '交付验证账本完整性校验异常，已停止展示未经核验数据并通知交付团队排查。'
              : `检测到 ${dv.invalidated_patch_count} 份补丁签批或校验状态已变化，当前仅展示实时重验通过的补丁。`}
          </div>
        )}

        <div className="mono small dim" style={{ marginBottom: '0.6rem' }}>
          黄金回归用例：{dv.golden_case_count} 条 · 盲态升级对比：{dv.shadow_diff_count} 次 · 已验真代码补丁：{dv.verified_patch_count} 份
          {dv.verified_patches_truncated ? `（仅展示前 ${dv.verified_patches.length} 份）` : ''}
        </div>

        {dv.latest_shadow_diff && (
          <div className="mono small" style={{ marginBottom: '0.6rem' }} data-testid="portal-shadow-diff-summary">
            升级前后通过率：<strong>{fmtPct(dv.latest_shadow_diff.pass_rate_before)}</strong> →{' '}
            <strong>{fmtPct(dv.latest_shadow_diff.pass_rate_after)}</strong>（
            {dv.latest_shadow_diff.pass_rate_delta >= 0 ? '+' : ''}
            {fmtPct(dv.latest_shadow_diff.pass_rate_delta)}） · 新增退化：
            <strong>{dv.latest_shadow_diff.newly_failed_count}</strong> · 新修通过：
            <strong>{dv.latest_shadow_diff.newly_fixed_count}</strong>
            {dv.latest_shadow_diff.created_at ? ` · ${fmtTime(dv.latest_shadow_diff.created_at)}` : ''}
          </div>
        )}

        {dv.verified_patches.length > 0 && (
          <ul className="todo" data-testid="portal-verified-patches-list">
            {dv.verified_patches.map((vp, idx) => (
              <li key={`${vp.ac_id}-${vp.patch_sha256_prefix}-${idx}`}>
                <strong>{vp.ac_id}</strong> · 补丁指纹{' '}
                <span className="mono">{vp.patch_sha256_prefix}…</span> ·{' '}
                <span className="mono small dim">
                  Tier-0 静态验真：{vp.tier0_passed ? '通过' : '未通过'} · Tier-1 隔离单测：{vp.tier1_status} · 改动 {vp.changed_files_count} 文件 · 四眼独立批准
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Panel>
  )
}

export default DeliveryVerificationProofCard
