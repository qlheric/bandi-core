import type { EngagementDetail, PluginMountSummary } from '../types'
import { Panel } from './shared'

const STATUS_LABEL: Record<string, string> = {
  active: '已原子挂载',
  none: '未挂载能力包',
  corrupt: '快照损坏（阻断发布）',
}

const STATUS_PILL: Record<string, string> = {
  active: 'pill--ok',
  none: '',
  corrupt: 'pill--bad',
}

export function PluginMountPanel({
  detail,
  embedded = false,
}: {
  detail: EngagementDetail
  embedded?: boolean
}) {
  const pm: PluginMountSummary | undefined = detail.plugin_mount
  const receipts = detail.external_receipts_summary
  const status = pm?.status ?? 'none'
  const plugins = pm?.plugins ?? []
  const toolRunTotal = receipts?.tool_run_count ?? 0
  const toolRunVerified = receipts?.verified_tool_run_count ?? 0
  const toolRunBlocking = receipts?.tool_run_blocking_count ?? 0

  const content = (
    <>
      <div className="row-between" style={{ flexWrap: 'wrap', gap: '0.45rem', marginBottom: '0.55rem' }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.35rem', alignItems: 'center' }}>
          <span className={`pill ${STATUS_PILL[status] ?? ''}`} data-testid="plugin-mount-status">
            {STATUS_LABEL[status] ?? status}
          </span>
          {pm?.requires_local_only && (
            <span className="pill pill--ok" data-testid="plugin-local-only-badge" title="所有已挂载能力包单调收紧为仅允许本地隔离执行器">
              本地物理隔离锁（requires_local_only）
            </span>
          )}
          {pm?.trust_tier === 'untrusted_dev' && (
            <span className="pill pill--bad" data-testid="plugin-untrusted-badge">
              开发演练态（untrusted_dev · 阻断发布）
            </span>
          )}
          {pm?.trust_tier === 'trusted' && (
            <span className="pill pill--ok">内核四眼信任（trusted）</span>
          )}
        </div>
        {pm?.active_bundle_sha256 && (
          <small className="mono" title={`不可变快照 SHA-256：${pm.active_bundle_sha256}`}>
            快照 <code>{pm.active_bundle_sha256.slice(0, 12)}…</code>
          </small>
        )}
      </div>

      {status === 'corrupt' && (
        <p className="warning" data-testid="plugin-corrupt-alert">
          插件挂载快照验真失败：{pm?.error || '原始字节与指针哈希不一致'}（已 fail-closed 阻断发布）。
        </p>
      )}

      {status === 'none' && (
        <p className="note">
          当前项目未挂载外部能力包（兼容 v2.1.0 零漂移模式）。可通过 <code>fde plugins-mount</code> 挂载经四眼信任登记的横向/行业能力包。
        </p>
      )}

      {status === 'active' && (
        <>
          <ul className="packet-list">
            <li>
              <span>挂载包数 / Rubric 注入总量</span>
              <b>
                {plugins.length} 个包 · {pm?.rubrics_count ?? 0} 份 Rubric（{pm?.total_rubric_bytes ?? 0} B / 16,384 B）
              </b>
            </li>
            <li>
              <span>生效红线 / 允许只读工具</span>
              <b>
                {pm?.redlines_count ?? 0} 条红线 · {(pm?.allowed_local_tools ?? []).join(', ') || '全部默认只读工具'}
              </b>
            </li>
            <li>
              <span>ToolReceipt v1.0 验真账</span>
              <b data-testid="plugin-tool-receipt-counts">
                已验真 {toolRunVerified} / 共 {toolRunTotal}
                {toolRunBlocking > 0 ? `（🔴 阻塞 ${toolRunBlocking}）` : '（0 阻塞）'}
              </b>
            </li>
          </ul>

          {plugins.length > 0 && (
            <div style={{ marginTop: '0.5rem' }}>
              {plugins.map((p) => (
                <div
                  key={`${p.plugin_id}@${p.version}`}
                  data-testid={`mounted-plugin-${p.plugin_id}`}
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    gap: '0.5rem',
                    fontSize: '0.82rem',
                    padding: '0.26rem 0',
                    borderBottom: '1px solid var(--line)',
                  }}
                >
                  <span>
                    <strong>
                      {p.plugin_id}@{p.version}
                    </strong>{' '}
                    · {p.plugin_kind === 'vertical' ? '行业包' : '工程专长包'} · content{' '}
                    <code title={p.content_sha256}>{p.content_sha256.slice(0, 12)}</code> · {p.rubrics_count} Rubrics
                  </span>
                  <span className={`pill ${p.requires_local_only ? 'pill--ok' : ''}`}>
                    {p.requires_local_only ? 'LOCAL ONLY' : (p.allowed_data_levels ?? []).join('/')}
                  </span>
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </>
  )

  if (embedded) return content
  return (
    <Panel kicker="PLUGIN SLOTS · LOCAL ONLY · TOOL RECEIPT" title="可插拔能力包与 ToolReceipt 治理态（v2.2+）">
      {content}
    </Panel>
  )
}
