# 作战室 3D：从“炫”到“准”

## 参考（学什么）

### VibeCoding 大赏里的直接参照

- [诗云 Poetry Cloud](https://shiyun.cohenjikan.com/) / [源码](https://github.com/Cohenjikan/shiyun)：**全屏即世界**，不是把 3D 塞进卡片。整片星系由真实数据点组成，顶部只留极小控制条，底部只留一行操作提示；点星才进内容。我们学的不是“星”，是**世界占满画布、控件退到边缘、信息按需出现**。
- [Mineradio](https://github.com/slmf-ksld/Mineradio)：电影镜头、粒子、液态玻璃；重点是**深度和运动**，不是发光边框。
- [VibeLoft](https://vibeloft.ai/)：整个社区用“登机/座位/行李”一个隐喻贯穿；设计先有世界观，再有组件。


- [3D Force-Directed Graph](https://github.com/vasturiano/3d-force-graph)：空间图首先要有明确的**相机/轨道/节点命中**，不是把球堆在屏幕里；OrbitControls 与 auto-orbit 是独立能力，不能默认一直转。
- [Mission Control design system](https://github.com/Ayush-Mahadik/open-design/blob/main/design-systems/mission-control/DESIGN.md)：深海军蓝底、等宽数据字、单一琥珀警示色；技术感来自**层级与信息密度**，不是彩虹光效。
- [HTML Overlay Labels via 3D→2D Projection](https://github.com/kryptobaseddev/cleo/blob/main/.cleo/agent-outputs/T670-worker-labels.md)：3D 标签应该用 HTML overlay 投影到屏幕，而不是给每个节点做一张会缩放的贴图。
- 本机 `bigscreen-frontend` 手册（`G:\workagent1\bigscreen3d`）：**低调、克制、优雅**；动效由数据触发；边框不做移动光源；深底低饱和冷色 + 霓虹点缀；OLED 上辉光收 15%。

## v1 为什么丑

1. 实心高饱和球体：像玩具，不像仪表。
2. Sprite 标签带黑底、随透视放大：近处巨大、远处糊，重叠严重。
3. 相机太贴地平线：节点挤在画面底部，上方大空。
4. 历史失败任务全量入场：红球和裸 run id 把“当前态势”淹了。
5. 装饰性自转/脉冲没有数据含义。

## v3 的取舍（全屏世界）

- 作战室改为 **full-bleed**：Pane 铺满内容区，标题/计数/筛选浮在画布上，不再有纸面大标题和边框卡片。
- 背景改为 **三条旋臂的星系尘埃**（14k 点、真实加法混合），不是随机星点；星云用低透明 sprite 做体积。
- 中央核心加白色聚光 + 青色大气；Agent 保持线框晶体，任务仍是星点。
- 流水线压成底部 **filmstrip**，半透明玻璃；无依赖时默认折叠，只留一行“依赖未记录 · 展开”。
- 控件只保留：范围、重置、四个计数、底部图例/悬停读数。

## v2 的取舍

- **底**：`#02040a` 近黑，冷灰网格 + 同心环，琥珀只做“人/中心”焦点。
- **形体**：中心线框二十面体；Agent 线框八面体；任务为小光点/环，不再用大球。
- **光**：Canvas 径向渐变 + additive sprite；没有 bloom 后处理，避免发灰。
- **标签**：HTML overlay 投影，9px mono、左侧细竖线、无底色；任务名截断。
- **相机**：高位 3/4 俯视（y≈8.6, z≈18.6），让环展开；拖动旋转、滚轮缩放。
- **默认只看活跃**：历史需手动切「含历史」；没有活跃任务时明确写“已隐藏 N 条历史”。
- **动效**：只有活跃任务的环有脉冲；无活跃任务时不自转；`prefers-reduced-motion` 关闭脉冲/自转。
- **HUD**：窄、半透明、发丝边；悬停读数 + 计数 + 图例。

## v2.1 顺序层（回答“谁先谁后”）

3D 只负责关系，顺序单独用底部「流水线」表达：

- 按 `depends_on` 做拓扑分层，同一层 = 可并行；
- 每行一个 Agent 泳道，每列一个 STEP；卡片带 L 编号；
- 依赖用 SVG 曲线 + 箭头连；关键路径橙色；
- `waiting_dependency` 用虚线卡片；
- 没有 `depends_on` 时明确写「依赖未记录 · 全部按并行展示」，不假装排得出先后；
- 3D 任务按层放内→外圈，标签带 `L1/L2`，只做**粗略先后**，精确顺序看流水线；
- 建任务表单可选依赖任务 ID；`delegate` 也接受 `depends_on`，后端校验引用存在/去重/不能自依赖。

## Agent 招牌 3D 形体（v3.1）

不再共用八面体；每个 Agent 用自己的品牌符号做程序化 3D，颜色取品牌主色，标签同色：

| Agent | 形体 | 依据 |
|---|---|---|
| Claude Code | 8 芒星 / 放射星形 | Anthropic Claude 的星芒标记 |
| Cursor Agent | 等距立方体线框 | Cursor 的立体方块标 |
| OpenCode | 方框 + `>_` | [OpenCode 品牌](https://opencode.ai/brand) 的方框字形 |
| Codex CLI | 六瓣环花 | OpenAI 花结的抽象 |
| Kimi Code | K 字挤出 | [Kimi 品牌](https://www.kimi.com/en/resources/kimi-brand) 的 K |
| MiniMax Code | M 字挤出 | [MiniMax 品牌](https://www.minimax.io/brand-vi) 的 M |
| Hermes | 翼杖 / 双翼 | Hermes 信使意象 |
| DSH（脑） | 鲸侧影 | DeepSeek 鲸 |

边界：几何仍是程序化 3D，但每个模型正面挂**官方标识徽章**（`v2/console/vendor/logos/`，本地 SVG），按品牌色做圆形底；标识归属各自公司，仅用于识别，不冒充官方背书。每个模型带品牌色基环、光晕、慢速自转和数据驱动的轻微浮动。

## 已完成（后续工程）

- 已有任务的依赖编辑：`POST /api/tasks/{id}/dependencies`，DAG 校验、拒绝成环；任务抽屉「编辑依赖」。
- SSE：`GET /api/events` 推任务/流水 revision；前端 `EventSource` 刷新，失败回落 15s 轮询。

## 还没做

- 力导向布局（当前是分层环 + 依赖曲线；节点多了会重叠）。
- 选中节点的侧栏（现在点击直接开任务抽屉）。
- 真实多 Agent 计划/飞书链路的端到端演练（目前只有组件验证，缺真实业务数据）。
- 移动端/触控的轨道手势。
- Agent 模型的品牌资产化（目前是程序化几何；后续可接官方 SVG 做浮雕，但需先过商标口径）。
- 真正的每 Agent 负载/队列深度可视化（需要后端聚合）。
