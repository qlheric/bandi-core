# TASK-010（V2；T5a-1 微修）· 门禁用例封闭化 + `.gitignore` 制度豁免

| 项 | 值 |
|---|---|
| 状态 | 已完成（RESULT-010 已落盘） |
| _Boundary:_ | 只许改：`scripts\delivery_gate.py`、`tests\integration\test_delivery_gate.py`、`.handoff\outbox\RESULT-010.md` |
| _Depends:_ | T5a 已提交（`a325ce3`，221 测试里 219 绿 2 红） |
| 依据 | 脑侧实测：提交后 `test_all_pass_subset_exits_zero_and_writes_verdict` 与 `test_same_head_twice_is_idempotent` 变红（不是实现坏，是**用例把真仓当前状态当假设**） |

## 1. 两个真问题（脑侧定位）

1. **用例不封闭**：这两条用例在**真仓**上跑门禁，一旦真仓 HEAD 的变更超出 TASK-009 的 `_Boundary:_`（脑侧后来提交了 `.gitignore`），`scope` 步就红 ⇒ 用例跟着红。**门禁在脏树上红是正确行为**，坏的是用例依赖外部状态。
2. **制度文件被当业务越界**：`.gitignore`、`.handoff/`（脑侧单据）、`vendor/`（drift 精确管）不应由 `scope` 步当"越界业务文件"处理；现在只豁免了后两者，`.gitignore` 没有。

## 2. 要改什么

### 2.1 `delivery_gate.py`：`scope` 步加"制度文件"豁免

- 越界列表里**排除**：`.gitignore`、`.gitattributes`、`vendor/**`（已有）、`.handoff/**`（已有）。
- 被豁免的文件要在该步 detail 里**列出来**（写"已豁免（制度/单据）"），不静默吞。
- 注释写清理由：制度文件与单据不由 TASK 卡边界定义。

### 2.2 两条用例改封闭

- `test_all_pass_subset_exits_zero_and_writes_verdict`、`test_same_head_twice_is_idempotent`：
  **在 pytest 的 `tmp_path` 里建临时 git 仓**（`git init` + 初始提交 + 一份最小 TASK 卡 + 一份干净工作树），在临时仓里跑门禁，断言与真仓状态无关。
- 其余用例保持现状（它们已用临时 git 仓或 monkeypatch）。

## 3. 判据

| # | 期望 |
|---|---|
| 1 | `.\.venv\Scripts\python.exe -m pytest tests -q` **全绿**（当前真仓 HEAD 已是 `a325ce3`，这几条必须在这棵树上过） |
| 2 | **提交后复跑**：我（脑）会在提交这条微修后再跑一次全量，必须仍绿（证明封闭性） |
| 3 | `git status --porcelain -- vendor` 空；不改 vendor/M1/既有测试 |
| 4 | 回执 `.handoff/outbox/RESULT-010.md` 七节（可短，含"临时仓里跑"的证据） |
| 5 | 改完后**你不能 commit**；脑侧提交，提交后我再跑一遍全量 |

## 4. 纪律

先写代码再跑测试；不新增依赖；不 commit/push/改 TASK 状态；遇到错误原样报停。
