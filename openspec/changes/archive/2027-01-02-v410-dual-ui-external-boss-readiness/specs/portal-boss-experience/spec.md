# Spec Delta

## ADDED Requirements

### Requirement: Plain-Language Boss Signoff Dialogs and Single Top-Bar Perspective Toggle
客户门户（`fde-portal`）SHALL 全站仅在顶栏保留唯一「老板白话 / 审计视图」切换按钮，消除正文内重复视角开关；在 `boss_plain` 视角下，批准/驳回确认框、导航标签、角色与密级徽章及首屏进度卡 MUST 全部使用非技术老板易懂的白话文案（彻底隐藏 `21 CFR Part 11`、`RFC 6238`、`TOTP`、`SHA-256`、`STG/ARD/EVD/GOL` 及英文角色缩写），提交时自动携带合法 `approval`/`rejection` 签名含义落盘；切换至 `tech_audit` 时 MUST 完整展示 Part 11 签名含义下拉、64 位哈希、内部短码与离线验签指引。

#### Scenario: Boss plain mode hides regulatory and cryptographic jargon while preserving backend audit fields
- **WHEN** 外部老板以默认 `boss_plain` 视角浏览 `01 项目进度`、`02 验收清单`、`03 交付成果` 与 `04 提意见与终验` 并打开确认弹窗
- **THEN** 界面可见文本 MUST 不出现 `21 CFR Part 11`、`RFC 6238`、`TOTP`、`SHA-256` 或重复视角开关，点击认可后后端审批记录 MUST 仍完整写入合法 `signature_meaning` 与快照指纹

#### Scenario: Switching to audit view restores full compliance and hash controls
- **WHEN** 客户或审计师点击顶栏唯一视角按钮切换至 `tech_audit`
- **THEN** 确认弹窗与证据页面 MUST 完整显示 `21 CFR Part 11` 签名含义选择、64 位 SHA-256 哈希与离线验签指引

### Requirement: Inline Visual Deliverable Preview on Acceptance List and Clean Gallery View
`02 验收清单` SHALL 在每条 AC 卡片下方直接内嵌关联的客户可见交付成果预览（图片缩略图支持原生 `<dialog>` 高清大图灯箱放大与多图快捷切换，文本/报告支持一键展开摘要，沙箱原型支持一键预览），使设计师老板无需跨页核对编号即可同屏看要求、看成品并拍板；`03 交付成果` 在 `boss_plain` 视角下 SHALL 默认以清爽图文画廊展示成果卡片，仅在 `tech_audit` 视角展示原始 SHA-256 明细表与命令行验签指引。

#### Scenario: Boss previews deliverable image in lightbox directly inside AC row
- **WHEN** 某条已发布 AC 关联了客户可见图片证据，老板打开 `02 验收清单` 并点击该 AC 卡片下的缩略图
- **THEN** 界面 MUST 在原生 `<dialog>` 灯箱中清晰展示高清交付成果图，且 `03 交付成果` 在白话模式下以图文画廊呈现而非冷冰冰的 SHA-256 纯文本表

### Requirement: Anti-Lockout Password Setup Banner, Equal Dual-Entry Gate, and Mobile Responsiveness
当客户通过一次性专属链接进入门户且尚未激活长期口令时，门户顶部 SHALL 展示一条温和可关闭的快捷设密提示条，弹窗仅需输入两次密码即可完成激活（不暴露 `RFC 6238 TOTP` 术语）；门户入场门禁页 SHALL 平等并列展示「用邮箱与密码直接登录」与「粘贴顾问新发专属链接」双入口；在 `390×844` 移动窄屏下，侧栏 MUST 自动折叠为顶部紧凑导航条，草稿袋浮条不遮挡底部按钮且主容器无横向溢出。

#### Scenario: First-time invite user activates password from top banner and re-logs in cleanly
- **WHEN** 外部老板凭一次性链接首次进入门户，通过顶部设密条设置密码后退出，并在新窗口用邮箱与密码重新登录
- **THEN** 门户 MUST 成功激活账号并在新窗口完成免邀请链接登录，且登录门禁页平等呈现密码登录与链接进入两个入口

#### Scenario: Mobile viewport 390x844 renders single-column portal without horizontal overflow
- **WHEN** 在 `390×844` 视口打开客户门户并浏览验收清单与草稿袋
- **THEN** 导航栏 MUST 转为顶部紧凑条，卡片单列排布且 `document.documentElement.scrollWidth <= window.innerWidth`
