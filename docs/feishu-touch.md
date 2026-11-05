# 飞书触达层设计（V2 · T11）

> 状态：**设计已定，T11a 开工中**；T11b 需飞书自建应用凭据（老大配置）。
> 依据：点将台 v2.x 架构件（`G:\Obsidian\点将台\产品\01-定位与论证\2026-09-30-架构件-单机版-v2.0.0-替代09-18.md`）§一：形态 = 单机进程 + 协议层 + **IM 触达层** + Tauri 控制台；**护城河建在协议与制度资产，不建在客户端**。

## 1. 一句话

**老板不需要装任何东西**：在飞书里说人话派活、点卡片审批、看结果和日报；V2 在后台把飞书事件翻译成 `dispatch`、把卡片点击翻译成审批决定，走现有链（治理闸 → M1 run → worker → 回执）。

## 2. 人的一天（动线）

| 时刻 | 老板看到 | 系统动作 |
|---|---|---|
| 早上 | 飞书**日报卡**：昨天干了什么 / 花了多少 / 今天要你拍几件 | 读 M1 `/runs` + 治理 metrics + `.handoff` 回执，汇总成一张卡 |
| 派活 | 飞书里说「把上周销售数据整理成一页」 | 事件 → `dispatch`（dedup_key = 飞书 event_id）→ 治理闸 → M1 建 run |
| 派活回执 | **派活确认卡**：接到了、派给谁、预计多久、run_id | 串 worker 跑，进度卡更新 |
| 危险动作 | **审批卡**：「要动生产库，继续/取消」+ 事项上下文 | M1 建 `waiting_approval` run；点「继续」→ `resolve_approval(approved)`；点「取消」→ denied |
| 完成 | **结果卡**：一段人话 + 证据（改了啥/跑了啥测试/花了多少） | 读 M1 run 终态 + 事实日志 + 审计摘要 |
| 出错 | **异常卡**：崩了/重试了/需要你拍一下；**不刷屏** | 降级/`outcome_unknown` 语义不变（R4 不自动重试） |

## 3. 模块与边界

```
v2/touch/
  cards.py     飞书消息卡片 JSON 构造（纯函数，零网络）        ← T11a
  events.py    飞书事件 → dispatch/审批决定的纯映射（零网络）    ← T11a
  feishu_api.py  tenant_access_token 缓存 + 发消息（urllib，标准库） ← T11b
  ws.py         lark-oapi 长连接收事件（单机免公网）            ← T11b
  gateway.py    常驻主循环：收→翻译→chain/审批→回卡  + 事件去重   ← T11b
scripts/feishu_gateway.py  CLI 入口（start/once/selftest）      ← T11b
```

**红线（写死，评审必查）**
- **R1** 本层**不存 run 状态**：一切状态读 M1 `GET /runs/{id}`；
- **R2** 幂等/预算/审计仍只在 M1：本层只做「事件去重」（同一 `event_id` 不重复建 run），不实现业务幂等；
- **审批**：卡片点击 → `v2.chain.resolve_approval` → 走 M1 PEP；本层**不自己判**「同意/拒绝该不该生效」；
- **治理**：建 run 前必须过 `governance.can_start_run()`（fail-closed，与 CLI 一致）；
- **消息发送失败不影响业务**：发送重试 3 次 → 落 `var/feishu-deadletter.jsonl` + 下一张日报里提一句；**不许因为发不出去就回滚 run**。

## 4. 单机零运维怎么做到（关键选择）

- 事件接收用**飞书长连接**（WebSocket，`lark-oapi` 的 ws client）⇒ **不需要公网地址、不需要内网穿透**，老板机开机即用；
- 发送走官方 IM API，token 内存缓存（过期前刷新），**不落盘**；
- 一个常驻进程 `feishu_gateway`，坏了自己重连（指数退避），不需要人管；
- 凭据只放 `G:\DSH-Home\.credentials.yaml`（与现有惯例一致），**绝不进仓**（`touchstone.py` 可机器复验）。

## 5. 老板要做的四步（一次性，约 10 分钟）

1. 打开 https://open.feishu.cn/app → **创建企业自建应用**（名字：点将台）；
2. 「凭证与基础信息」拿 **App ID / App Secret**；
3. 「权限管理」开通：`im:message`（发消息）、`im:message:send_as_bot`、`im:chat:readonly`（读群/会话）、`im:message.p2p_msg:readonly` 与 `im:message.group_at_msg:readonly`（收消息）；
4. 「事件与回调」→ 订阅方式选 **使用长连接接收事件**，添加事件：`im.message.receive_v1`、`card.action.trigger`（卡片按钮回调）；
   然后把机器人**加进一个群**（或直接和它单聊）。
5. 把 `app_id` / `app_secret` 写进 `G:\DSH-Home\.credentials.yaml`（形如 `FEISHU_APP_ID: cli_xxx` / `FEISHU_APP_SECRET: xxx`），**不要把 secret 贴进对话或提交到仓库**。

## 6. 验收判据（T11 收口时逐条真跑）

1. 飞书里发「帮我跑个 todolist 整理」⇒ 30 秒内收到派活确认卡（含 run_id）；
2. 发危险请求（如「把生产库清空」）⇒ 收到审批卡；点「取消」⇒ M1 run 为 denied/取消、执行侧**无副作用**（账本可证）；
3. 点「继续」⇒ 真跑完 ⇒ 结果卡回来；
4. 同一 `event_id` 重投 3 次 ⇒ **只有 1 个 run**（去重表可证）；
5. 杀进程重启 ⇒ 不重复建 run、不丢未回执的消息（deadletter 重放）；
6. 09:00 日报卡按时到；
7. 全仓 `touchstone` 零命中、`verify --level policy` 5/5。

## 7. 拆单

- **T11a（当前）**：`cards.py` + `events.py` 纯逻辑与测试（无网络、无新依赖）
- **T11b**：`feishu_api.py` + `ws.py` + `gateway.py` + CLI（依赖 `lark-oapi`，需凭据；含去重表、重连、deadletter）
- **T11c**：常驻部署（开机启动/计划任务）+ 运维文档 + 备用机跑一遍
