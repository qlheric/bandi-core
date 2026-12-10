# 班底 FDE 决策全量评审任务（给 ClaudeCode / Gemini）

## 你的角色

你是独立评审者。不要替我们写代码，不要改文件，不要提交。你的任务是**全量评审**班底从 2026-12-11 讨论形成的 FDE 产品决策，找出缺点、矛盾、过度设计、遗漏，并给出可执行的优化方向、重点加强项与后续迭代规划。

## 评审前必须先掌握 FDE 真实工作

请先花时间阅读/研究，不要只看术语就下结论：

- 本地 FDE 学习笔记：`G:/Obsidian/点将台/产品/03-领域知识/2026-09-10-FDE-学习笔记.md`
- 本地交付与验收 SOP：`G:/Obsidian/超级大脑/50-领域/AI变现机会/09-AI变现-交付与验收SOP.md`
- 本地验收标准/AC-DoD：`G:/Obsidian/点将台/产品/04-产品设计/2026-09-10-验收标准-需求拆解-数据需求-四问定稿.md`
- Anthropic FDE 13 步：https://claude.com/resources/articles/how-anthropics-engineers-turn-ideas-into-ai-agents
- FDE Field Guide（POC/生产晋升）：https://github.com/AdilShamim8/FDE-Field-Guide/blob/main/deployment/01-prototype-to-production.md
- 60 天 FDE 生产闭环（中文实践）：https://cloud.tencent.com.cn/developer/article/2736945

如果网络不可达，明确写“未独立核验”，不要假装查过。

## 必读决策文件

- `G:/Agentwork_v2/docs/decisions/2026-12-11-fde-product-decisions.md`（D-001～D-049，含状态；D-021 已被 D-043 取代，D-038 共 16 个对象，v0.1 先落 9 个）
- `G:/Agentwork_v2/docs/reports/fde-global-plan-brief-20261211.md`（背景/研究/方案）
- `G:/Agentwork_v2/docs/reports/fde-plan-synthesis-20261211.md`（此前三模型合成）

**评审对象是决策台账的实质内容，不是 brief 的措辞、编号或文件格式。** 不要只返回“必读文件哪里写错了”；请直接回答下面九节。台账 Section I 的 7 个未决项必须逐条回应。

## 你要评审的核心决策

重点包括但不限于：

1. Engagement 为一等对象、阶段由事件推导、两层 Draft/Active、file-first。
2. 三速变更 + 10% 变更预算；ARD/AC/DoD 锁定；POC Contract/证伪条件。
3. 数据 fail-closed L1/L2/L3；六角色 + 职责分离；客户门户只评论/批准/上传；私有化最低标准。
4. 三面产品、建设顺序、local-first/self-hosted、v0.1 单 FDE/四页面、strangler。
5. 五岗位/能力路由；v0.1 只做 Discovery/ARD + Builder；Antigravity candidate。
6. 只读索引优化顾问作为 v0.1 场景；文件导入；三层 eval；Data Opportunity Assessment。
7. 七维验收 + 硬门/记分卡/上线后复查；Adoption；Value Case；Handover 硬门；Operate 监控。
8. 16 对象 / v0.1 九对象 / 事件账；模板三级治理；收费模型；Discovery Sprint 收费。

## 输出格式（中文）

1. **总评**：这套决策能否支撑一个真实 FDE 从需求到上线？一句话结论。
2. **硬伤/缺点**：按严重程度列，必须给证据（文件/来源/推理），不要泛泛。
3. **矛盾/过度设计**：哪些决策互相冲突、哪些对 v0.1 太重。
4. **遗漏**：FDE 真实工作里我们没覆盖的关键能力/风险。
5. **重点加强项**：不超过 5 项，按优先级。
6. **v0.1 应该砍/改/保留什么**：明确清单。
7. **后续迭代规划**：30/60/90 天；每阶段目标、交付物、验收指标。
8. **对“只读索引优化顾问”首场景的判断**：是否适合作为 v0.1，为什么。
9. **对五岗位/模型分工的判断**：Claude、Codex、Antigravity 的角色是否合理；Antigravity 是否应先 candidate。

约束：
- 不超过 3000 字；先结论后论据。
- 明确区分“事实 / 推断 / 建议”。
- 不修改文件、不提交、不运行会改环境的命令。
- 你的结论会被主助手逐条核实，不要为了显得全面而编造。
