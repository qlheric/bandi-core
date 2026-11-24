# 班底前端工具选型（2026-11-23）

## 现状

- 控制台是**单文件** `v2/console/index.html`（约 254 KB），浅色长坐面板；`pane-theater` 已使用 **Three.js** 做 3D 作战室。
- 业务页/看板不依赖 3D；之前 Three.js 在首屏同步加载，普通页面也为它付下载/解析成本。
- 已改为：Three.js 在切到「全局」时才动态加载；加载失败只影响作战室，不影响业务页。

## 工具判断

| 工具 | 结论 | 原因 |
|---|---|---|
| Three.js | **保留，已按需加载** | 现有作战室在用；不要为首屏加载 |
| Tween.js | 可选，二选一 | 只在 3D 相机/对象需要缓动时用；优先 CSS/Web Animations |
| Anime.js | 可选，二选一 | 适合 DOM 编排动画；不要和 Tween.js 同时引入 |
| TSL Textures | 暂不引入 | 自定义材质/着色器才需要；业务控制台没有这个需求 |
| Remotion | 独立管道 | 用于生成演示/日报视频，不进控制台 bundle |
| Ammo.js | 不引入 | 物理引擎；控制台没有物理场景 |
| SuperCollider | 不引入 | 音频合成服务；最多用 WebAudio 做提示音 |
| FFmpeg | 后端/独立管道 | 用于媒体导出/压缩；不是前端运行时依赖 |

## 已完成（2026-11-23）

1. HTML 壳拆为 `index.html` + `console.css` + `console.js` + `console-ui.js` + `console-board.js` + `console-theater.js` + `console-task.js`；`console.js` 改为 ES module，纯 UI 函数进 `console-ui.js`，业务看板进 `console-board.js`，3D 作战室进 `console-theater.js`，任务抽屉、创建表单与任务动作进 `console-task.js`；服务端提供本地路由，**仍零构建/无 CDN**。逻辑单页测试走 `index_text()`。
2. 3D 的 Three.js 按需加载；页面 `visibilitychange` 时暂停 `requestAnimationFrame`，切回时恢复。
3. 业务页补跳转链接、`:focus-visible` 焦点环、看板 `aria-busy`、侧栏方向键/Home/End；`--ink-faint` 提高到更可读的对比度。
4. 看板首次加载显示 skeleton；没有业务单时显示明确空态，不拿空列冒充“加载中”。
5. 任务抽屉在 `waiting_dependency` / 有依赖的 `todo` 上显示“等待上一阶段”，说明不会派单、不会重复执行。
6. 任务抽屉、创建表单、依赖编辑与任务动作都独立到 `console-task.js`；补 `review/submitted`、`verified`、`auth_required` 阶段提示。

## 下一步

1. 页面拆分已收口；下一步做视觉/交互细节和浏览器级冒烟（切页、创建任务、抽屉动作）。
2. 给任务抽屉补更多阶段空态（如 `review` 等上一位评审人）。
3. 如果做日报视频，再用 Remotion/FFmpeg 做独立产物，不耦合控制台。

## 纪律

- 不为了“看起来牛”引入 3D/物理/音频库；每个库都要有明确产品动作和可核收益。
- 控制台首先回答“我现在要拍板什么、哪条业务卡住”，其次才是视觉氛围。




