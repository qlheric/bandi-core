import { useEffect, useState } from 'react'
import { getTemplate, listTemplates } from '../api'
import { templateLevelLabel, templateLimitations } from './adminHelpers'
import { errorText } from './shared'
import type { TemplateCatalogItem, TemplateDetailResponse } from '../types'

/**
 * 全局模板目录（纯只读展示；不依赖当前项目）。
 * 严守只读边界：仅经 GET /api/fde/templates 读取，不提供任何保存/认证/升格入口。
 */
export function TemplateCatalogPanel({ refreshKey = '' }: { refreshKey?: string }) {
  const [templates, setTemplates] = useState<TemplateCatalogItem[]>([])
  const [templatesBusy, setTemplatesBusy] = useState(false)
  const [templatesErr, setTemplatesErr] = useState('')
  const [tplLevel, setTplLevel] = useState('')
  const [tplOwner, setTplOwner] = useState('')
  const [tplCustomer, setTplCustomer] = useState('')
  const [tplEligibleOnly, setTplEligibleOnly] = useState(false)
  const [tplSelectedKey, setTplSelectedKey] = useState('')
  const [tplDetail, setTplDetail] = useState<TemplateDetailResponse | null>(null)
  const [tplDetailBusy, setTplDetailBusy] = useState(false)
  const [tplDetailErr, setTplDetailErr] = useState('')

  const loadTemplates = () => {
    setTemplatesBusy(true)
    setTemplatesErr('')
    listTemplates({
      level: tplLevel,
      owner: tplOwner,
      customer: tplCustomer,
      eligible_only: tplEligibleOnly,
    })
      .then((rows) => {
        setTemplates(rows)
        const keys = rows.map((row) => `${row.template_id}@${row.version}`)
        setTplSelectedKey((prev) => {
          if (prev && keys.includes(prev)) return prev
          setTplDetail(null)
          return ''
        })
      })
      .catch((cause: unknown) => setTemplatesErr(errorText(cause)))
      .finally(() => setTemplatesBusy(false))
  }

  const onViewTemplate = (item: TemplateCatalogItem) => {
    const key = `${item.template_id}@${item.version}`
    setTplSelectedKey(key)
    setTplDetail(null)
    setTplDetailErr('')
    setTplDetailBusy(true)
    getTemplate(item.template_id, item.version)
      .then(setTplDetail)
      .catch((cause: unknown) => setTplDetailErr(errorText(cause)))
      .finally(() => setTplDetailBusy(false))
  }

  useEffect(() => {
    loadTemplates()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshKey])

  return (
    <div className="panel admin-tpl" data-testid="panel-template-catalog">
      <header className="panel__head">
        <div>
          <span className="panel__kicker">全局复用资产库 · 纯只读</span>
          <h2>复用模板目录</h2>
        </div>
        <button
          className="ghost-btn"
          type="button"
          onClick={loadTemplates}
          disabled={templatesBusy}
          data-testid="tpl-refresh-btn"
        >
          {templatesBusy ? '读取中…' : '刷新模板'}
        </button>
      </header>
      <p className="admin-hint">
        仅内部工作台只读展示全局模板目录（不依赖当前项目）；契约评估合格（eligible）不等于人工认证或对外承诺。模板文件只经命令行（<code>scripts/fde_templates.py save</code>）写入，本面板不提供任何写入或状态变更入口。
      </p>
      <div className="admin-form admin-tpl__filters">
        <label>
          <span>等级</span>
          <select value={tplLevel} onChange={(e) => setTplLevel(e.target.value)} data-testid="tpl-filter-level">
            <option value="">全部</option>
            <option value="pattern">模式（pattern）</option>
            <option value="accelerator">加速器（accelerator）</option>
            <option value="certified_solution">认证方案（certified_solution）</option>
          </select>
        </label>
        <label>
          <span>负责人</span>
          <input
            type="text"
            value={tplOwner}
            onChange={(e) => setTplOwner(e.target.value)}
            placeholder="负责人精确匹配"
            autoComplete="off"
            data-testid="tpl-filter-owner"
          />
        </label>
        <label>
          <span>复用客户</span>
          <input
            type="text"
            value={tplCustomer}
            onChange={(e) => setTplCustomer(e.target.value)}
            placeholder="脱敏客户代号"
            autoComplete="off"
            data-testid="tpl-filter-customer"
          />
        </label>
        <label>
          <span>门禁筛选</span>
          <select
            value={tplEligibleOnly ? '1' : '0'}
            onChange={(e) => setTplEligibleOnly(e.target.value === '1')}
            data-testid="tpl-filter-eligible"
          >
            <option value="0">全部（含未满足门禁）</option>
            <option value="1">仅契约合格（eligible=true）</option>
          </select>
        </label>
        <button
          className="admin-btn"
          type="button"
          onClick={loadTemplates}
          disabled={templatesBusy}
          data-testid="tpl-apply-filter-btn"
        >
          {templatesBusy ? '读取中…' : '应用过滤'}
        </button>
      </div>
      {templatesErr && <p className="admin-error">读取模板目录失败：{templatesErr}</p>}
      <div className="tpl-list-slot">
      {templates.length > 0 ? (
        <div className="admin-table">
          {templates.map((row) => {
            const key = `${row.template_id}@${row.version}`
            const selected = key === tplSelectedKey
            return (
              <div
                className={`admin-row admin-tpl__row ${selected ? 'is-selected' : ''}`}
                key={key}
                data-testid={`tpl-row-${key}`}
              >
                <div className="admin-row__main">
                  <b>{row.name || row.template_id}</b>
                  <small>
                    等级 {templateLevelLabel(row.level)}（{row.level}） · 版本 {row.version} · 负责人 {row.owner} · 核验于 {row.measured_at}
                  </small>
                  <small>
                    <span
                      className={`admin-tpl__badge ${row.eligible ? 'is-eligible' : 'is-blocked'}`}
                      data-eligible={row.eligible ? 'true' : 'false'}
                    >
                      {row.eligible ? '契约评估合格（eligible=true）' : '未满足契约门禁（eligible=false）'}
                    </span>
                    {' '}· 成功复用 {row.successful_reuses}/{row.required_successful_reuses} · 不同客户 {row.distinct_customers.length}/{row.required_distinct_customers} · 回流引用 {row.feedback_ref_count}
                  </small>
                  {row.blocked_reasons.length > 0 && (
                    <small>阻塞原因（blocked_reasons）：{row.blocked_reasons.join('；')}</small>
                  )}
                  {row.distinct_customers.length > 0 && (
                    <small>成功复用客户：{row.distinct_customers.join(', ')}</small>
                  )}
                  <code>{row.template_id}@{row.version}</code>
                </div>
                <div className="admin-row__actions">
                  <button
                    className={`admin-btn ${selected ? 'is-active' : ''}`}
                    type="button"
                    onClick={() => onViewTemplate(row)}
                    disabled={tplDetailBusy && selected}
                    data-testid={`tpl-detail-btn-${key}`}
                  >
                    {selected ? '查看中 / 已选' : '查看详情'}
                  </button>
                </div>
              </div>
            )
          })}
        </div>
      ) : (
        <p className="note">{templatesBusy ? '正在读取模板目录…' : '尚无模板（请通过命令行 scripts/fde_templates.py save 导入）'}</p>
      )}
      </div>
      {tplDetailErr && <p className="admin-error">读取模板详情失败：{tplDetailErr}</p>}
      {tplDetailBusy && <p className="note">正在读取模板详情…</p>}
      {tplDetail && (
        <div className="admin-tpl__detail" data-testid="tpl-detail-panel">
          <strong>模板详情（只读）· {tplSelectedKey}</strong>
          <p className="admin-hint">
            契约评估（eligible={String(tplDetail.report.eligible)}） · 成功复用 {tplDetail.report.successful_reuses}/{tplDetail.report.required_successful_reuses} · 不同客户 {tplDetail.report.distinct_customers.length}/{tplDetail.report.required_distinct_customers} · 回流引用 {tplDetail.report.feedback_ref_count}
          </p>
          {tplDetail.report.blocked_reasons.length > 0 ? (
            <>
              <p className="admin-hint">阻塞原因（blocked_reasons）：</p>
              <ul className="admin-blockers">
                {tplDetail.report.blocked_reasons.map((reason) => (
                  <li key={reason}>{reason}</li>
                ))}
              </ul>
            </>
          ) : (
            <p className="admin-hint">阻塞原因（blocked_reasons）：无（契约评估通过，不等于人工认证或对外承诺）</p>
          )}
          <p className="admin-hint">
            已知局限（limitations）：{templateLimitations(tplDetail.template).join('；') || '—'}
          </p>
          <pre className="admin-tpl__json">{JSON.stringify(tplDetail.template, null, 2)}</pre>
        </div>
      )}
    </div>
  )
}
