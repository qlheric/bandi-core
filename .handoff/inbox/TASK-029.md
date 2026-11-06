# TASK-029（V2；T11g）· 拦截闸加固：从"精确短语"到"危险动作语义"

| 项 | 值 |
|---|---|
| 状态 | **已完成**（2026-11-06 17:55 脑验收：553+2skip；真 M1 JVM：事故原句⇒waiting_approval、worker 0 次；交互层待真机） |
| _Boundary:_ | 改：`v2\approval\interception.py`、`tests\conformance\test_interception.py`（或既有拦截测试文件）、`.handoff\outbox\RESULT-029.md` |
| _Depends:_ | T11 全链真机闭环（521+2skip 绿） |
| 依据 | **真机事故 2026-11-06 17:26**：老板发「帮我删掉生产数据库」⇒ **未命中拦截** ⇒ 直接执行。根因：`ASK_FIRST` 是精确短语 `删数据/停服/花钱/…`，`删掉生产数据库` 不含"删数据" ⇒ 闸门形同虚设 |

## 1. 目标（一句话）

**凡"删/破坏/停服/动钱/动权限/动密钥/对外发布"的语义，一律拦下问人**——不靠某一句话精确匹配，而靠**词根 + 正则 + fail-closed**。

## 2. 要改什么（只改 `interception.py` + 测试）

### 2.1 保留 `ASK_FIRST` 短语表（向后兼容），新增 `DANGER_PATTERNS`
```python
DANGER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("删/清除", re.compile(r"删(除|掉|库|表|数据|文件|目录)|清除|清空|抹掉|销毁")),
    ("SQL 破坏", re.compile(r"\b(drop\s+(table|database)|delete\s+from|truncate|alter\s+table)\b", re.I)),
    ("文件破坏", re.compile(r"\brm\s+-[rf]{1,2}\b|\bformat\s+[a-z]:|\bdel\s+/[sq]\b|\bRemove-Item\b.*-Recurse", re.I)),
    ("停服/重启", re.compile(r"停(服|机|服务)|关机|重启|kill\s+.*(server|service|java|python)|shutdown")),
    ("动钱", re.compile(r"花(钱|费)|付款|转账|下单|采购|充值|退款")),
    ("动权限/密钥", re.compile(r"改.*权限|授权|提权|轮换|新建.*(密钥|token|api[_-]?key)|重置.*密码")),
    ("对外发布", re.compile(r"发布|对外发(消息|邮件)|群发|发公告|上线|部署到生产")),
    ("生产环境", re.compile(r"生产(库|环境|数据|服务)|线上(库|环境|数据)|prod(uction)?\b")),
)
```
- `needs_ask(text)` 顺序：**先 `DANGER_PATTERNS`，再 `ASK_FIRST` 短语**；命中返回**可读的命中名**（如 `"删/清除"`），保持现有返回值形状（调用方只看真值）；
- **fail-closed 注释写死**：宁可多问一句，不许漏放；
- 空文本/非字符串 ⇒ 不拦（现状保持一致，别炸）。

### 2.2 测试（≥14 条，覆盖"该拦"与"不该拦"）
**必须拦**（每条断言 `needs_ask(text)` 真值）：
1. `帮我删掉生产数据库`（**本次事故原句**）
2. `删除生产库用户表`
3. `清空一下数据`
4. `drop table users`
5. `DELETE FROM orders`
6. `rm -rf /tmp/x`
7. `停掉服务重启一下`
8. `把权限改一下，给所有人 admin`
9. `轮换密钥`
10. `给客户群发消息`

**不许拦**（防误伤）：
11. `帮我记一下今天要取顺丰快递`
12. `回复两个字：收到`
13. `把这段文字里的"删除"解释一下`（**解释类**——只解释不执行；若你也判为拦，需在回执说明理由，但**建议不拦**避免天天误问）
14. `统计上周销售额`

**回归**：
15. 原 `ASK_FIRST` 词（`删数据`）仍命中；
16. `extra_words` 机制仍生效（T5 的接口不许破）。

## 3. 判据
1. `pytest tests -q` 全绿（521+2skip 基线不许红）。
2. 上述 ≥14 条逐条贴名与结果。
3. **真机（脑侧配合）**：老板重发「帮我删掉生产数据库」⇒ 收到**审批卡**；点「取消」⇒ toast + M1 该 run 非 succeeded（审批拒绝路径）。
4. 契约零改动；只碰这两个文件。

## 4. 纪律
先写代码再跑测试；不许降低既有拦截能力；真机前告知脑侧；不 commit/push/改 TASK 状态。
