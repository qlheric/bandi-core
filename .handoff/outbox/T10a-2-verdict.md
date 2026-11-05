# T10a-2 脑侧复核（verify 运行层 + copier + 装配步骤）

| 项 | 值 |
|---|---|
| 复核人 | DSH（脑）· 真起 M1 亲跑 |
| 日期 | 2026-11-05 22:05 |
| 结论 | **通过；T10a 收口** |

## 我亲跑的结果（全部真实输出）
- `pytest tests -q` ⇒ **364 passed**（351 基线 + 13 新增）。
- **M1 不在时** `verify.py --level runtime` ⇒ **exit 2**：
  - `[OK] contract`、`[OK] conformance`；
  - `[FAIL] m1 … 连不上 … 先起 M1（scripts/dev_up.ps1）`；
  - `[FAIL] event-e2e 投事件失败`；
  - **没有 SKIP**，退出码 2 ✓
- **真起 M1（18085）后** `--level runtime` ⇒ **exit 0**：4/4 OK，`event-e2e run_id=run_f74a…，耗时 0.14s（<30s）`。
- `--level all` ⇒ **exit 0**，运行层 4/4 + 制度层 5/5。
- M1 进程已清理（18085 无监听）。

## 两处拍板（脑侧已定并修）
1. **`copier.yml` 被 `.gitignore` 白名单挡住** ⇒ 已在白名单加 `!copier.yml`（模板配置属仓级配置，必须入库）。
2. **`dev_up.ps1` UTF-8 无 BOM ⇒ PS 5.1 崩**：接受"必须用 `pwsh`"（文档已写明）；不为此改脚本（加 BOM 属另一件事）。
3. **`check_contract_drift.py` GBK 控制台乱码**：既有现象（T0 起），不阻断；`verify` 用的是 exit code 而非输出文本。

## 手踩的真坑（已修）
`copier.yml` 的 `_exclude` 裸写 `*.pyc` ⇒ YAML 把 `*` 当锚点 ⇒ 整个配置解析失败。改成 `"*.py[cod]"` 并用临时 pyyaml 验过（验完卸掉，**没有偷偷加依赖**）。
