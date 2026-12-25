# qlheric DSH 插件优化报告（2026-11-16）

> 订单来源：飞书真实单“统计我的 GitHub 库里给 DSH 做的插件有哪些可以优化？方向和依据是什么，给我一份报告”。
> 审计对象：`dsh-toolbox`、`dsh-code-atlas`、`dsh-cvm`。依据：本地源码副本 + `RUBRIC.md` 八维口径 + 实跑测试。
> 只读审计；未修改插件源码。

## 一、事实卡

| 包 | 版本/可见性 | 规模 | 测试 |
|---|---|---|---|
| `@qlheric/dsh-toolbox` | 0.1.0 / 公开 | 10 个工具，独立 `lib/*.js` | `node --test` **61 passed / 0 failed** |
| `@qlheric/dsh-code-atlas` | 0.1.0 / 公开 | 6 个 lib 模块 + 3 个测试 | 源码副本 `node --test` **19 passed / 0 failed**；无依赖副本 2 failed（环境，不是代码） |
| `dsh-cvm` workspace | 0.1.0 / 工作区私有，内含 5 个 `@qlheric/dsh-*` 包 | 5 包 + 27 份调研/设计文档 | 根 `npm test` **exit 0**，各 suite 通过（11/16/27/16/25 项） |

## 二、结论

最值得先做的是 **dsh-toolbox 的 schema 诚信修复**：它把 `contains`、`prefixItems`、`propertyNames` 声明为支持，但实际完全不校验、也不报“未支持”。这不是普通漏测，而是直接违反它自己写的铁律“不支持的关键字绝不静默忽略”，会让调用方把不合法数据判成合法。第二优先是 **regex 的 ReDoS 等级判定**：经典 `(a|aa)+$` 只判 medium，而它只在 high 时拒绝执行，安全闸门存在漏放。

## 三、发现（按严重度）

### P1-1 dsh-toolbox schema 静默忽略三个声明支持的关键字

- 位置：`dsh-toolbox/lib/schema.js:26`、`:27`、`:73`
- 事实：`SUPPORTED_KEYWORDS` 包含 `propertyNames`、`prefixItems`、`contains`；但 `inspectSchema` 只对未知关键字报 `unsupported-keyword`，这三个被当作已支持。
- 实测（`validate(data, schema)`）：
  - `contains` + `data=['x']` → `valid:true, complete:true, schemaIssues:[]`
  - `prefixItems` + `data=[1]` → `valid:true`
  - `propertyNames` + `data={BAD:1}` → `valid:true`
- 依据：文件头声明“不支持的关键字绝不静默忽略”（`schema.js:19-20`），与实测矛盾。
- 优化方向：
  1. 要么实现这三个关键字的校验（推荐 `contains`/`prefixItems`/`propertyNames` 都做）；
  2. 要么从 `SUPPORTED_KEYWORDS` 移出，让 `strictSchema` 如实判失败。
- 工作量：0.5–1 天（含 3 条阴性对照测试）。

### P1-2 dsh-toolbox regex 对经典 ReDoS 只判 medium，安全闸门不拦

- 位置：`dsh-toolbox/lib/regex.js:44-45`、`:170-175`
- 事实：`screenReDoS('(a|aa)+$')` 返回 `level: medium`；执行闸门只在 `level === 'high'` 且输入 > 4KB 时拒绝。
- 依据：`(a|aa)+` 是经典分支重叠灾难回溯形态；当前规则只给 medium，等于放行。
- 优化方向：
  - 对“量词分组内含重叠分支（同前缀）”直接升 high；
  - 或增加执行前的小样本计时探针（限制 1–5ms，超时即拒）；
  - 保留 `explain` 的纯静态性质。
- 工作量：1 天（含 `(a|aa)+$` 阴性/阳性对照）。

### P1-3 dsh-cvm `dsh-budget` 的“熔断”名不副实

- 位置：`dsh-cvm/packages/dsh-budget/package.json:4`、`lib/index.js:40-41`、`README.md:8-9`
- 事实：包描述写“预算熔断……超限先软提醒再熔断”；实现注释和 README 都写“**不做硬熔断**，只 steer 一条提醒，不中断会话”。
- 依据：同一文件 README 明确“不中断”；这是名称/描述与行为的直接矛盾。
- 优化方向：
  - 要么改名为 `dsh-budget-alert`/`预算提醒`，避免用户以为会熔断；
  - 要么实现真正的 hard stop（达到阈值拒绝新工具调用），并在 README 写清。
- 工作量：改名 0.5 天；真熔断 2–3 天（需与 DSH 生命周期确认）。

### P2-1 dsh-code-atlas 扫描阶段把所有文件正文驻留内存

- 位置：`dsh-code-atlas/lib/scan.js:109-141`
- 事实：扫描把每个文件 `text` 连同路径一起 push 进 `files`；上限 `maxFiles=20_000`、`maxFileBytes=512KB`，理论最坏约 10GB。
- 依据：`scan.js:134-141` 显式保存 `text`；后续 atlas 才消费。
- 优化方向：扫描只保留路径/大小/语言，正文按需流式读取；或把 `maxFiles × maxFileBytes` 设为可配的总字节预算。
- 工作量：1–2 天。

### P2-2 dsh-cvm `dsh-contract` 的自定义约束正则无 ReDoS/长度护栏

- 位置：`dsh-cvm/packages/dsh-contract/lib/index.js:20`、`:29`
- 事实：`constraintPattern` 是用户可配字符串，`new RegExp(pattern)` 直接编译；无长度/复杂度限制。
- 依据：同项目其他插件已采用失败回退，但这里没有 ReDoS 体检。
- 优化方向：限制 pattern 长度、拒绝已知嵌套量词；或把约束匹配改为固定信号词 + 可选的预编译白名单。
- 工作量：0.5 天。

### P2-3 dsh-code-atlas 的“干净副本测试”不可直接复现

- 位置：`dsh-code-atlas/test/extract-wasm.test.js:78`、`:96`
- 事实：在无 `node_modules` 的副本上 `node --test` 出现 `TypeError: Cannot read properties of null (reading 'map')` 2 条失败；在已安装依赖的源码副本 19/19 通过。
- 判定：环境问题，不是代码回归；但 README/CI 应明确“先安装依赖”，并让测试在缺依赖时 **skip** 而不是抛 TypeError。
- 优化方向：测试开头做 WASM/依赖可用性检查，不可用则 `test.skip` 并打印修复命令。
- 工作量：0.5 天。

## 四、README 宣称 vs 实物

| 宣称 | 实物证据 | 判定 |
|---|---|---|
| toolbox：“不支持的关键字绝不静默忽略” | `contains/prefixItems/propertyNames` 实测静默通过 | **不成立（P1）** |
| toolbox：“high ReDoS 才拒绝” | 经典 `(a|aa)+` 只判 medium | **防护不足（P1）** |
| dsh-budget：“预算熔断” | README/代码明确“不做硬熔断，只提醒” | **夸大（P1）** |
| code-atlas：“零原生编译” | 依赖 `tree-sitter-wasms` + `web-tree-sitter` WASM，无原生编译 | 成立 |
| cvm：“cuts stalls -48% at +2% cost” | 有 `C1-AB数据汇总.md`，本次未复跑该实验 | **未证实（不在本次结论内）** |

## 五、建议顺序

1. **P1-1 schema 诚信**：先修，成本最低、影响调用正确性最大。
2. **P1-2 regex 闸门**：补经典分支重叠的 high 判定和阴性对照。
3. **P1-3 budget 命名**：先改名/改文档，避免“以为有熔断”；真熔断另立任务。
4. **P2-1 扫描内存 / P2-3 测试可复现**：作为下一轮工程质量项。
5. **P2-2 contract 正则护栏**：与 toolbox regex 的体检逻辑复用。

## 六、建议验收判据

```powershell
# toolbox: 三条 schema 阴性对照必须失败
node -e "import('./lib/schema.js').then(({validate})=>{const out=validate(['x'],{type:'array',contains:{type:'integer'}});if(out.valid)process.exit(1);console.log('contains ok')})"

# toolbox: (a|aa)+ 必须判 high 并被 4KB 输入拦截
node -e "import('./lib/regex.js').then(({screenReDoS})=>{const r=screenReDoS('(a|aa)+$');if(r.level!=='high')process.exit(1);console.log('redos ok')})"

# code-atlas: 无依赖副本应 skip 而不是 TypeError
cd dsh-code-atlas; node --test

# cvm: 根 npm test 必须 exit 0
cd dsh-cvm; npm test
```

## 七、不确定项

- `dsh-cvm` 的 -48% 拐点数据未在本轮复跑，不能当作本次审计结论。
- code-atlas 在两个副本上的差异是依赖安装状态，不是同一环境对照；未做跨机器验证。
- 未审计 `dsh-eight-step-gate`、`dsh-review-command`（本地存在但不在本次三包范围）。

## 八、修复回执（2026-11-16）

- P1-1 / P1-2 已修：`dsh-toolbox` 实现 `contains` / `prefixItems` / `propertyNames`；`(a|aa)+` 判 high。提交 `b15cd9c`，全量 `node --test` **66 passed / 0 failed**，已推送 `github.com/qlheric/dsh-toolbox`。
- P1-3 已修文档：`dsh-budget` 描述改为“预算软护栏，不中断会话（硬熔断未实现）”，提交 `0c7da19`，已推送 `github.com/qlheric/dsh-cvm`。
- P2-1 已修：code-atlas 增加 `maxTotalBytes`（默认 64MB）总字节预算与 `skippedBytesBudget`，提交 `18321b9`，20 tests pass。
- P2-2 已修：contract 自定义正则加长度上限与嵌套量词护栏，提交 `eea59fc`，CVM `npm test` exit 0。
- P2-3 已修：WASM 测试缺依赖时 skip 并提示安装，提交 `18321b9`；无依赖副本实测 4 skipped / 0 failed。
- 全部 P1/P2 已处理；仅 `dsh-budget` 真硬熔断（若要做）仍属新功能。

