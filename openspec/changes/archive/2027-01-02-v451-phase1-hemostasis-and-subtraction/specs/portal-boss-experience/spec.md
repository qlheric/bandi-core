## ADDED Requirements

### Requirement: Three-State Honesty Disclosure Resilience and Non-Destructive Snapshot Refresh
客户门户前端（`fde-portal`）SHALL 严守诚实披露不可静默消失与不打断审阅原则：
1. 获取 `/api/portal/attestation` 的状态 MUST 严格区分为 `loaded`、`not_supported`（仅 404）与 `fetch_error`（网络错误或 5xx），绝不将异常静默吞成 `null`；处于 `fetch_error` 时 MUST 常驻醒目警示卡提供重试按钮并禁用最终签收操作；
2. 收到 SSE 快照更新事件时 MUST 不静默调用整页重载清空未提交批注或 OTP 输入，而是展示顶部非阻断刷新横幅；同时所有签认弹窗 MUST 冻结打开弹窗时的 `snapshot_sha256` 传给后端校验。

#### Scenario: Network or 5xx error on attestation endpoint renders persistent warning and blocks signoff
- **WHEN** 客户门户加载期间 `/api/portal/attestation` 返回 HTTP 502 或网络异常
- **THEN** 页面 MUST 渲染“暂无法核实环境真伪披露”常驻警示卡（含一键重试），且 MUST 禁用最终签认提交按钮，绝不隐藏披露区制造无缺口假象

#### Scenario: Concurrent snapshot publish shows non-blocking refresh banner without wiping open form
- **WHEN** 客户正在门户填写驳回理由或查看签认弹窗时，SSE 推送了新的快照发布事件
- **THEN** 页面 MUST 在顶部展示非阻断新版提示横幅而非静默重载清空表单；若客户提交基于旧版本的弹窗，请求携带的冻结 `snapshot_sha256` MUST 被后端以 `409 snapshot_stale` 拦截并清晰提示刷新核对
