/**
 * v3.4.0 统一声明式业务白话词典（单内核双预设：绝不拆双套前端代码）。
 *
 * - `guided`（小微 / 非开发默认）：将 ARD / CSA / PEP / Shadow Run / L3 等工程黑话转为业务直白说明；
 * - `expert`（大企业 / 研发合规全量）：保留完整工程与法规术语（ARD / FDA CSA / 21 CFR Part 11 / PEP）。
 */

import type { ViewKey } from '../components/CommandPalette'

export type UiMode = 'guided' | 'expert'

export interface ViewMetaCopy {
  index: string
  title: string
  sub: string
}

const EXPERT_VIEW_META: Record<ViewKey, ViewMetaCopy> = {
  inbox: { index: '全局', title: '待我处理', sub: '跨项目阻塞、MCP 待审提案与逾期复盘聚合收件箱' },
  list: { index: '全局', title: '全部项目', sub: '客户交付看板、组合态势与新建项目' },
  governance: { index: '全局', title: '全局治理', sub: '模板资产库、团队操作员、MCP 2026 四眼审批、Part 11 留痕复核、A2A 与 HA 灾备中心' },
  overview: { index: '01', title: '态势总览', sub: '阶段聚焦、验收就绪、门禁放行与交接准备' },
  ard: { index: '02', title: '资料与需求', sub: '仓库只读摄取、业务上下文台账、需求契约（ARD/CSA）与验收标准' },
  evidence: { index: '03', title: 'AI 工位与证据', sub: '按验收标准派发 AI 员工（实时 SSE 推流）、独立复核、证据账本与上线包' },
  admin: { index: '04', title: '发布与签收', sub: '不可变门户快照、Part 11 签署追踪、一次性邀请、证据白名单与变更单' },
}

const GUIDED_VIEW_META: Record<ViewKey, ViewMetaCopy> = {
  inbox: { index: '全局', title: '待我处理', sub: '按紧急度排好今天需要你拍板、审批 AI 提案或回复客户的事项' },
  list: { index: '全局', title: '全部项目', sub: '新建交付项目、查看整体进度；点右侧“3 步向导”可 3 分钟开箱' },
  governance: { index: '全局', title: '全局治理', sub: '团队成员、一键备份演练、AI 提案审批、定期留痕签认与现场排障诊断' },
  overview: { index: '01', title: '态势总览', sub: '看清当前做到哪一步、还差什么能上线、以及给客户的交付状态' },
  ard: { index: '02', title: '资料与需求', sub: '上传客户资料并写清“做什么 / 不做什么 / 怎么算验收通过”，避免后期扯皮' },
  evidence: { index: '03', title: 'AI 工位与证据', sub: '派 AI 干活并实时看进度，把测试截图或报告挂到验收项自动防篡改存证' },
  admin: { index: '04', title: '发布与签收', sub: '发链接请客户线上签字验收、管理变更单并导出最终交接包' },
}

export function resolveViewMeta(
  view: ViewKey,
  mode: UiMode,
  expertMeta: Record<ViewKey, ViewMetaCopy>,
): ViewMetaCopy {
  return mode === 'guided' ? GUIDED_VIEW_META[view] : expertMeta[view]
}

export function getViewMeta(view: ViewKey, mode: UiMode): ViewMetaCopy {
  return resolveViewMeta(view, mode, EXPERT_VIEW_META)
}

export const PLAIN_GLOSSARY: ReadonlyArray<{ expert: string; plain: string }> = [
  { expert: 'ARD', plain: '需求与验收确认书' },
  { expert: 'AC', plain: '验收标准条目' },
  { expert: 'CSA 风险分级', plain: '业务风险影响等级' },
  { expert: 'PEP 门禁', plain: '必须人工拍板的审批卡点' },
  { expert: 'Shadow Run', plain: '正式上线前的影子预演' },
  { expert: 'MCP 提案审批', plain: '外部 AI 发起动作前必须经负责人四眼拍板' },
  { expert: 'Part 11 留痕复核', plain: '定期核对操作防篡改链条并由独立复核人签认' },
  { expert: 'A2A 只读名片', plain: '对外声明只读协作能力与任务进度的标准发现接口' },
  { expert: '零共享盘 HA', plain: '全部业务状态落 PostgreSQL、大文件落对象存储，多台机器免挂载共享网盘同时接流量' },
  { expert: '边缘防注入扫描', plain: '客户文档与仓库进 AI 前自动剥离隐藏字符与标签逃逸攻击，不误伤正常安全规范' },
]

export const GUIDED_TOOLTIPS: Readonly<Record<string, string>> = {
  mcp_approval: '外部 AI 工具绝不会直接修改交付状态；只有经过独立负责人点击“批准”后才会留痕归档，且发起人不能自批。',
  trail_review: '签署前系统会自动重算整条事件哈希链，只要发现任何篡改会立即阻断签认；合规包同步带出 EU AI Act 技术映射表。',
  ha_dr: '支持一键将本地目录无损迁移至高可用数据库，并可从历史逻辑备份恢复至全新空库（绝不静默清空非空库）。全部持久化状态域已支持零共享盘双活。',
  injection_guard: '客户上传的文档、代码库和 AI 回执在进入模型上下文前，自动由 Rust 边缘引擎中和隐藏字符与边界逃逸标签，同时对正常安全文档保持零误报。',
}
