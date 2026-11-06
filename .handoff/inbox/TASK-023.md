# TASK-023（V2；T11b-3）· 引导期「认领即用」：老板第一条消息就能派活

| 项 | 值 |
|---|---|
| 状态 | **已完成（真机全过）**（2026-11-06 08:50：老板飞书两句话 → 认领 open_id `ou_e0aa1377…` → run `run_adf26322` 真建 → 白名单锁定 → 网关重启生效 → 第二句 `run_0e4ba345` 真建 + 接单卡真回到飞书） |
| _Boundary:_ | 只许改：`v2\touch\gateway.py`、`v2\touch\config.py`、`scripts\feishu_allow.py`、`tests\unit\test_touch_config.py`、`tests\unit\test_touch_gateway.py`、`.handoff\outbox\RESULT-023.md` |
| _Depends:_ | T11b-2（432 绿；网关与 M1 真在跑）；`T11b-2-verdict.md` 的两处拍板 |
| 依据 | T11b-2 实测：`owner_open_ids` 空 ⇒ 一切入站「无权限」；但老板第一次发消息不该被拒 |

## 1. 目标（一句话）

**引导期（owner 名单为空且 `var/feishu-bootstrap-chat.txt` 指向的会话）**：老板第一条消息**直接派活**，同时把 sender open_id 记进 `var/feishu-first-sender.json` 并打警告日志；锁白名单后引导通道自动关闭。

## 2. 要改什么

### 2.1 `v2/touch/config.py`
- 加纯函数/方法：`is_bootstrap(config, chat_id) -> bool`（owner 空 + bootstrap chat 命中）；
- `record_first_sender` 保持现有行为（幂等：已记录同 open_id ⇒ 不重复写；不同 open_id ⇒ 追加 `others[]` 并打警告，**不许静默覆盖**）。

### 2.2 `v2/touch/gateway.py`
- `handle_message` 鉴权顺序改为：
  1. `open_id in owner_open_ids` ⇒ 放行（原有）；
  2. 否则若 `is_bootstrap(config, msg.chat_id)` ⇒ **放行** + `record_first_sender(open_id)` + 发一条**一次性**提示文本「已认领：这个会话已绑定为老板的指令入口（后续可用 scripts/feishu_allow.py --confirm 锁死）」，然后正常派单；
  3. 否则 ⇒ 拒绝（原有「无权限」）；
  - 提示文本**每条 bootstrap 消息都发会刷屏** ⇒ 只在**首次记录**时发（`record_first_sender` 返回 `first_time: bool` 或对比写前后）。
- `handle_card_action` 同理：owner 空 + bootstrap chat 的点击 ⇒ 接受（记 first-sender），否则「无权限」。

### 2.3 `scripts/feishu_allow.py`
- 保持 `--confirm` 语义；新增 `--show`（只读打印 allow 文件当前内容，不含 secret）；
- `--confirm` 后**提示需要重启网关**（不回显 open_id 全值，只显示前 8 位）。

### 2.4 测试（追加到既有文件，≥6 条）
1. owner 空 + bootstrap chat ⇒ 消息被接受、runner 被调 1 次、first-sender 写入；
2. owner 空 + 非 bootstrap chat ⇒ 仍「无权限」、runner 0 次；
3. 第二条 bootstrap 消息 ⇒ 不重复写 first-sender、不再发"已认领"提示、仍正常派单；
4. owner 非空 + bootstrap chat + owner 名单不含该 sender ⇒ 拒绝（锁死生效）；
5. 卡片点击：owner 空 + bootstrap ⇒ resolver 被调；非 bootstrap ⇒ toast error；
6. `record_first_sender` 遇到**不同** open_id ⇒ 追加到 `others` 且不覆盖原 owner（警告）。

## 3. 判据
1. `pytest tests -q` 全绿（432 基线一条不许红）。
2. `python scripts/feishu_allow.py --show` 能打印当前配置（不含 secret）。
3. **真机**：重启网关后，我在飞书发一句 ⇒ 收到「已认领」+ 派活确认卡，M1 `GET /runs/{id}` 能查到 run；`var/feishu-first-sender.json` 里有 open_id（贴前 8 位即可）。
4. 契约零改动。

## 4. 纪律
先写代码再跑测试；**改完通知脑侧**（脑侧会重启网关做真机验证）；不 commit/push/改 TASK 状态；secret 不打印不落盘。
