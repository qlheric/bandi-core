import { useState } from 'react'
import type { EngagementSummary } from '../types'

/** 64 位 SHA-256 指纹芯片：默认折叠显示前 12 位，一键复制完整摘要，非技术人员不被长哈希干扰。 */
export function CopyShaChip({ label = 'SHA', sha }: { label?: string; sha: string }) {
  const [copied, setCopied] = useState(false)
  if (!sha) return null
  const onCopy = () => {
    void navigator.clipboard?.writeText(sha).then(() => {
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    })
  }
  return (
    <button
      type="button"
      className="sha-chip"
      title={`点击复制完整 ${label}：${sha}`}
      onClick={onCopy}
      data-testid="copy-sha-chip"
    >
      <span>{label}</span>
      <code>{sha.slice(0, 12)}…</code>
      <span>{copied ? '已复制' : '复制'}</span>
    </button>
  )
}

/** 轻量纯 SVG 验收覆盖率环形图（零第三方图表库，高对比度浅/暗双主题自适应）。 */
export function CoverageRingCard({
  pct,
  covered,
  total,
  releaseReady,
  blockersCount,
}: {
  pct: number
  covered: number
  total: number
  releaseReady: boolean
  blockersCount: number
}) {
  const clamped = Math.max(0, Math.min(100, Math.round(pct)))
  const radius = 24
  const circumference = 2 * Math.PI * radius
  const dashOffset = circumference * (1 - clamped / 100)
  return (
    <div className="svg-card" data-testid="svg-coverage-ring">
      <svg width="62" height="62" viewBox="0 0 64 64" aria-label={`验收覆盖率 ${clamped}%`}>
        <circle
          cx="32"
          cy="32"
          r={radius}
          fill="none"
          stroke="var(--line-soft)"
          strokeWidth="6"
        />
        <circle
          cx="32"
          cy="32"
          r={radius}
          fill="none"
          stroke={clamped === 100 && total > 0 ? 'var(--green)' : 'var(--cyan)'}
          strokeWidth="6"
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={dashOffset}
          transform="rotate(-90 32 32)"
        />
        <text
          x="32"
          y="36"
          textAnchor="middle"
          fontSize="13"
          fontWeight="700"
          fill="var(--ink)"
          fontFamily="var(--mono)"
        >
          {clamped}%
        </text>
      </svg>
      <div className="svg-card__meta">
        <strong>验收覆盖与交付就绪</strong>
        <small>
          已覆盖 {covered} / {total} 条 AC ·{' '}
          {releaseReady ? '放行门禁已就绪' : `${blockersCount} 项放行阻塞待清零`}
        </small>
      </div>
    </div>
  )
}

const PHASE_SLOTS: Array<{ key: string; short: string; color: string }> = [
  { key: 'phase0', short: 'P0', color: 'var(--steel-dark)' },
  { key: 'phase1', short: 'P1', color: 'var(--cyan)' },
  { key: 'phase2', short: 'P2', color: 'var(--amber)' },
  { key: 'phase3', short: 'P3', color: 'var(--cyan-dim)' },
  { key: 'phase4', short: 'P4', color: 'var(--green)' },
]

/** 组合阶段分布纯 SVG 迷你柱状图（直接消费后端 lifecycle.internal_phase 投影，零前端硬编码旧阶段表）。 */
export function PortfolioStageChart({ items }: { items: EngagementSummary[] }) {
  if (items.length === 0) return null
  const counts = PHASE_SLOTS.map((slot) => {
    const matched = items.filter((it) => it.lifecycle?.internal_phase?.key === slot.key)
    const label = matched[0]?.lifecycle?.internal_phase?.short || slot.short
    return { ...slot, label, count: matched.length }
  })
  const maxVal = Math.max(1, ...counts.map((c) => c.count))
  const readyCount = items.filter((it) => it.delivery_gates?.release_ready).length

  return (
    <div className="svg-telemetry" data-testid="svg-portfolio-stage-chart">
      <div className="svg-card">
        <svg width="150" height="58" viewBox="0 0 150 58" aria-label="交付阶段分布图">
          {counts.map((c, idx) => {
            const barH = Math.max(4, Math.round((c.count / maxVal) * 34))
            const x = idx * 29 + 4
            const y = 40 - barH
            return (
              <g key={c.key}>
                <rect x={x} y={y} width="20" height={barH} rx="2" fill={c.color} opacity={c.count > 0 ? 0.9 : 0.22} />
                <text x={x + 10} y="53" textAnchor="middle" fontSize="9.5" fill="var(--ink-dim)" fontFamily="var(--mono)">
                  {c.label}
                </text>
              </g>
            )
          })}
        </svg>
        <div className="svg-card__meta">
          <strong>阶段分布（{items.length} 项目）</strong>
          <small>
            放行就绪 {readyCount} 个 · L3 强监管 {items.filter((i) => i.data_level === 'L3').length} 个
          </small>
        </div>
      </div>
    </div>
  )
}
