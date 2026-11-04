"""Worker 适配层：把一条 prompt 交给 `dsh --profile headless` 真跑，回收结构化结果。

目前只有一个实现：`headless.py`（`run_headless` / `WorkerResult`）。

红线提醒（详见仓根 `AGENTS.md` / `README.md`）：
  * **R6**：判成败**只看** `turn_end.reason.kind` —— 禁用「错误输出流非空 = 失败」。
  * **R1**：本层不持有第二个 run 状态机，只做「跑一次 + 读结果」。
  * **R2**：本层不自己实现幂等 / 预算 / 审计链。
"""

from .headless import WorkerResult, run_headless

__all__ = ["WorkerResult", "run_headless"]
