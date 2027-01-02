## ADDED Requirements

### Requirement: Unambiguous Single-Purpose Cloud Egress Environment Flags
系统 SHALL 使用无歧义单义环境变量控制全局云端出站与未定级派发策略：`BANDI_ALLOW_APPROVED_CLOUD_L1`（`1/true/yes/on` 允许已获 `approved_cloud_l1_only` 授权的 `L1` 项目走公网出站；`0/false/off` 全局关闭所有非本地出站）与 `BANDI_REQUIRE_LOCAL_ONLY_STRICT`（`1/true/yes/on` 关闭历史无归属任务未定级豁免并强制严格私有化策略）；系统 MUST 为已弃用的双义环境变量 `BANDI_STRICT_CLOUD_DATA_LEVEL` 保留一个版本的向后兼容读取并输出明确弃用告警，消除跨模块反向语义陷阱。

#### Scenario: Single-purpose flag cleanly blocks or permits approved L1 cloud egress without cross-module inversion
- **WHEN** `BANDI_ALLOW_APPROVED_CLOUD_L1=0` 且 `BANDI_REQUIRE_LOCAL_ONLY_STRICT=1` 同时配置，并分别通过 `preflight` 检查与 `egress_guard.enforce_egress` 评估 `L1 + approved_cloud_l1_only` 项目出站
- **THEN** `preflight` MUST 判定严格私有化策略生效（`pass`），且 `enforce_egress` MUST 一致阻断非本地出站，两处模块不再产生相互矛盾的语义解释

#### Scenario: Synchronous AC worker dispatch enforces unified egress guard without bypass
- **WHEN** 调用方通过 `v2/fde/ac_worker.py` 的同步 `dispatch_ac_run` 路径派发非本地执行器或外部回执，且项目出口策略或全局环境开关禁止出站
- **THEN** 系统 MUST 经过 `egress_guard.enforce_egress()` 统一校验并 fail-closed 拒绝派发，严禁绕过出口守卫执行
