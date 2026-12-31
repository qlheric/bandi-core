# V2 项目协作说明与专属纪律

> 2026-12-30（经老大明确指示）：原「手脑交接契约（`.handoff` 大脑/手单据流程）」已清除；多模型协作改为通过 `agent-cast` 直接协同，同时继续严格遵守以下 V2 项目专属纪律。

## V2 项目专属纪律

- **五份契约只读**（`vendor/**`）。要升级：跑 `scripts/pull_contract.ps1` 显式升级 + 重生成 `FREEZE.sha256`，
  然后在回执里贴 `check_contract_drift.py` 的 exit 0。**V2 不定义第六份契约。**
- **契约字节即身份**：`vendor/**` 在 `.gitattributes` 里标了 `-text`，禁止换行归一化 —— 否则新克隆和指纹对不上。
- **依赖只进本仓 `.venv`**：绝不 `pip install` 进 `G:\workagent1\stock-tool\backend\.venv`（生产环境）。
- **凭据零入库**：`.gitignore` 先全排除再白名单；交接件/代码/日志/git 里一律不写 key。
- **T2 是硬门**：`M1Client` 的 stub 不换成真 HTTP，不许进 T3。
- **六条红线**见 `README.md`（R1 无第二状态机 / R2 不自己实现幂等·预算·审计 / R3 危险动作走 PEP /
  R4 outcome_unknown 禁自动重试 / R5 skills 不自写重试 / **R6 判成败只看 `turn_end.reason.kind`，禁用 stderr 判失败**）。
- **真跑才算数**：回执里的「我测过了」必须配可复制命令 + 真实输出；阴性对照要能红。
- **`v3.3.0` 遗留退役留痕（2026-12-27 · 老大明确拍板 Q2=B + 方案 A）**：
  - 经老大正式授权，已完成 31 个 FDE/Portal 单测与 7 个浏览器 E2E 测试向独立零旧依赖运行时 `v2/fde/http_app.py` 迁移，并正式退役飞书旧触达包（`v2/touch/`）、旧控制台服务器与 3D 剧院前端（`v2/console/server.py`、`v2/console/console*.js`、`v2/console/index.html`）、34 个零引用老旧 `v2/console/*` 模块、56 个纯旧兼容单测、旧飞书/旧控制台脚本及 `[legacy-feishu]`（`lark-oapi`）依赖；
  - 审慎保留极简 `v2/bridge/` 与 `v2/chain.py` 契约翻译核，保障 `vendor/**` 五份只读契约、`tests/conformance/` 12/12 与 R4 `outcome_unknown` 回归校验 100% 原生完整。
  - `scripts/audit_legacy_retirement.py --check-retired-clean` 纳入防回流守卫，严禁新代码重新引入已退役模块。

---
*V2 · T0 · 2026-11-04 · 修订于 v3.3.0 (2026-12-27)*
