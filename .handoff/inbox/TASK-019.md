# TASK-019（V2）· 备用机独立装配验证

| 项 | 值 |
|---|---|
| 状态 | 已完成 |
| 执行者 | 老大（备用机实跑）+ DSH（判据核验与落库） |
| 日期 | 2026-11-06 01:41 |
| 依据 | 交接件 §五 T10 备用机判据：「`copier copy` → `verify.py` 两级全绿 → `touchstone.py` 零凭据 → 起得来 → 投一个事件 → 30 秒内跑完」 |

## 1. 环境（备用机，与开发机不同）

| 项 | 备用机 | 开发机 |
|---|---|---|
| 主机 | `QLHPERSONAIAI`（GPD，Windows 10.0.26300） | 开发机 |
| PowerShell | **5.1**（无 pwsh 7） | 7 |
| Python | **3.14.10**（离线装包内 `python-3.14.7-amd64.exe` 升级后） | 3.14.7 |
| JDK | **Temurin 21**（`H:\develop\jdk\jdk-21`） | 25 |
| 包路径 | `H:\v2-backup-bundle` | `G:\Agentwork_dist\v2-backup-bundle` |
| 网络 | **离线**（依赖全部来自包内 wheelhouse） | — |

## 2. 实测结果（老大终端原文，未经我改动词）

```text
== 1/5 找 Python（需要 3.12 / 3.13 / 3.14）
  使用: py -3.14  (Python 3.14.10)
== 2/5 建 venv（已存在则跳过）
== 3/5 离线安装依赖（--no-index，全部来自 wheelhouse）
  依赖就绪
== 4/5 起 M1（便携运行时，不需要 Maven）
  java: H:\develop\jdk\jdk-21\bin\java.exe
  M1 up: http://127.0.0.1:18085
== 5/5 verify 两级（运行层 + 制度层）
[OK] R1 R2 R6 / RECEIPTS 18 张 / CREDENTIALS 零命中
制度层：5/5 项通过
[OK] contract OK: 34 个文件与 FREEZE.sha256 一致
[OK] conformance conformance 全绿（300 passed, 1 warning in 11.18s）
[OK] m1 http://127.0.0.1:18085/healthz ⇒ 200，ok=true，未降级
[OK] event-e2e run_id=run_7b8a07fe-ed58-48ae-af45-04c210e0f6ca，耗时 0.10s（< 30s）
运行层：4/4 项通过
  M1 已停止
[PASS] 两级验收全绿（exit 0）
```

## 3. 判据逐条

| 判据 | 结果 |
|---|---|
| 起得来（M1 便携运行时，JDK21，无 Maven） | ✅ `/healthz` 200、`ok=true`、未降级 |
| 两级 verify 全绿 | ✅ 运行层 4/4 + 制度层 5/5 |
| 凭据零命中 | ✅（`touchstone` 在 CREDENTIALS 项内） |
| 投一个事件 | ✅ `run_7b8a07fe…` |
| 30 秒内跑完 | ✅ **0.10s** |
| 纯离线依赖 | ✅ wheelhouse 安装成功（`--no-index`） |
| 无 pwsh 7 也能跑 | ✅ PS5.1 兼容启动器在备用机真跑通 |

## 4. 已知瑕疵（不影响验收）
- 备用机是 GBK 控制台 ⇒ `contract` 一行的中文显示为乱码（`34 ���ļ���`），**判据看 exit code 与结构不受影响**；后续可给 verify 加 UTF-8 强转（非阻断）。
- pytest 有 1 条 warning（cache warning），非失败。

## 5. 结论
**T10a「可装配包」在独立第二台机器上从零装配、离线依赖、便携 M1、两级验收全部通过**——这是"能交给别人用"的第一个硬证据。
T10 仍待 **≥2 家外部技术回应**（T10b），不因此结案。
